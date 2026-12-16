# -*- coding: utf-8 -*-
"""Word (.docx): crear desde JSON o editar un original sin rehacerlo."""
from __future__ import annotations

import argparse
import bisect
import copy
import io
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from xml.sax.saxutils import escape as _escapar_xml

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Emu, Inches, Pt, RGBColor
from lxml import etree

# Configurar encoding en Windows para prevenir UnicodeEncodeError en la consola
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


# Piezas comunes

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS = {
    "w": W_NS,
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}
_XML_ESPACIO = "{http://www.w3.org/XML/1998/namespace}space"


@lru_cache(maxsize=None)
def _xp(expresion: str):
    # XPath compilado con los prefijos de `_NS`: vale sobre cualquier nodo,
    # también los que python-docx no expone con `.xpath` (`w:sdt`, `w:fldSimple`).
    return etree.XPath(expresion, namespaces=_NS)


def _x(nodo, expresion: str):
    return _xp(expresion)(nodo)


def _local(nodo) -> str:
    etiqueta = getattr(nodo, "tag", "")
    return etiqueta.rsplit("}", 1)[-1] if isinstance(etiqueta, str) else ""


# Orden de los hijos según el esquema: Word rechaza un hijo fuera de su sitio
# («contenido ilegible»), así que los añadidos a mano van en su posición.
_ORDEN_PPR = ("pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr",
              "suppressLineNumbers", "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap",
              "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd",
              "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc",
              "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr",
              "sectPr", "pPrChange")
_ORDEN_RPR = ("rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline",
              "shadow", "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing",
              "w", "kern", "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText",
              "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout", "specVanish", "oMath")
_ORDEN_TCPR = ("cnfStyle", "tcW", "gridSpan", "hMerge", "vMerge", "tcBorders", "shd", "noWrap", "tcMar",
               "textDirection", "tcFitText", "vAlign", "hideMark", "headers", "cellIns", "cellDel", "cellMerge",
               "tcPrChange")
_ORDEN_TBLPR = ("tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize", "tblStyleColBandSize",
                "tblW", "jc", "tblCellSpacing", "tblInd", "tblBorders", "shd", "tblLayout", "tblCellMar",
                "tblLook", "tblCaption", "tblDescription")
_ORDEN_TRPR = ("cnfStyle", "divId", "gridBefore", "gridAfter", "wBefore", "wAfter", "cantSplit", "trHeight",
               "tblHeader", "tblCellSpacing", "jc", "hidden", "ins", "del", "trPrChange")
# La marca de párrafo (`w:pPr/w:rPr`) lleva delante sus revisiones (CT_ParaRPr).
_ORDEN_RPR_MARCA = ("ins", "del", "moveFrom", "moveTo") + _ORDEN_RPR + ("rPrChange",)
# Elementos de `w:settings` que van después de `w:updateFields` (ECMA-376, CT_Settings).
_TRAS_UPDATEFIELDS = ("hdrShapeDefaults", "footnotePr", "endnotePr", "compat", "docVars", "rsids", "mathPr",
                      "attachedSchema", "themeFontLang", "clrSchemeMapping", "doNotIncludeSubdocsInStats",
                      "doNotAutoCompressPictures", "forceUpgrade", "captions", "readModeInkLockDown",
                      "smartTagType", "schemaLibrary", "shapeDefaults", "doNotEmbedSmartTags", "decimalSymbol",
                      "listSeparator")
# Elementos de `w:settings` que van antes de `w:trackRevisions` (CT_Settings).
_ANTES_DE_TRACKREVISIONS = ("writeProtection", "view", "zoom", "removePersonalInformation", "removeDateAndTime",
                            "doNotDisplayPageBoundaries", "displayBackgroundShape", "printPostScriptOverText",
                            "printFractionalCharacterWidth", "printFormsData", "embedTrueTypeFonts",
                            "embedSystemFonts", "saveSubsetFonts", "saveFormsData", "mirrorMargins",
                            "alignBordersAndEdges", "bordersDoNotSurroundHeader", "bordersDoNotSurroundFooter",
                            "gutterAtTop", "hideSpellingErrors", "hideGrammaticalErrors", "activeWritingStyle",
                            "proofState", "formsDesign", "attachedTemplate", "linkStyles", "stylePaneFormatFilter",
                            "stylePaneSortMethod", "documentType", "mailMerge", "revisionView")


def _poner_hijo(padre, hijo, orden):
    """Pone `hijo` en `padre` en su sitio del esquema, quitando el que hubiera igual."""
    nombre = _local(hijo)
    for viejo in [h for h in padre if _local(h) == nombre]:
        padre.remove(viejo)
    puesto = orden.index(nombre) if nombre in orden else len(orden)
    for h in padre:
        n = _local(h)
        if n in orden and orden.index(n) > puesto:
            h.addprevious(hijo)
            return hijo
    padre.append(hijo)
    return hijo


def _w(etiqueta: str, **atributos):
    """Un elemento `w:<etiqueta>` con sus atributos `w:` (`val="x"` -> `w:val="x"`)."""
    el = OxmlElement("w:" + etiqueta)
    for clave, valor in atributos.items():
        el.set(qn("w:" + clave), str(valor))
    return el


def _hex(valor, defecto: str = "1F3A5F") -> str:
    s = str(valor or "").strip().lstrip("#")
    if len(s) == 3 and all(c in "0123456789abcdefABCDEF" for c in s):
        s = "".join(c * 2 for c in s)
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return s.upper()
    return defecto


def hex_to_rgb(hex_str):
    """Convierte un color en hexadecimal (con o sin #) a RGBColor de python-docx."""
    s = _hex(hex_str, "333333")
    return RGBColor(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _mezclar(a: str, b: str, t: float) -> str:
    """`a` llevado hacia `b` en la proporción `t` (0 = a, 1 = b)."""
    a, b = _hex(a), _hex(b)
    pa = [int(a[i:i + 2], 16) for i in (0, 2, 4)]
    pb = [int(b[i:i + 2], 16) for i in (0, 2, 4)]
    return "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(pa, pb))


def _luminancia(h: str) -> float:
    def canal(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    h = _hex(h)
    r, g, b = (canal(int(h[i:i + 2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contraste(a: str, b: str) -> float:
    la, lb = sorted((_luminancia(a), _luminancia(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _apto_para_blanco(h: str) -> str:
    """Oscurece el color lo justo para que un texto blanco encima se lea (4,5:1).
    Se usa de fondo en la portada y en la cabecera de las tablas.
    """
    h = _hex(h)
    for _ in range(20):
        if _contraste(h, "FFFFFF") >= 4.5:
            break
        h = _mezclar(h, "000000", 0.12)
    return h


def set_cell_margins(cell, top=100, bottom=100, left=150, right=150):
    """Establece padding interno en celdas de Word (en dxa: 1 pt = 20 dxa)."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for lado, valor in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        tcMar.append(_w(lado, w=int(valor), type="dxa"))
    _poner_hijo(tcPr, tcMar, _ORDEN_TCPR)


def add_paragraph_border(paragraph, color_hex="1B365D", size=12, border_type="bottom", space=6):
    """Un borde de color arriba o abajo de un párrafo, para dividir sin párrafos vacíos."""
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = pPr.find(qn("w:pBdr"))
    if pBdr is None:
        pBdr = _poner_hijo(pPr, OxmlElement("w:pBdr"), _ORDEN_PPR)
    lado = border_type if border_type in ("top", "bottom", "left", "right") else "bottom"
    for viejo in pBdr.findall(qn("w:" + lado)):
        pBdr.remove(viejo)
    borde = _w(lado, val="single", sz=int(size), space=int(space), color=_hex(color_hex))
    orden = ("top", "left", "bottom", "right", "between", "bar")
    _poner_hijo(pBdr, borde, orden)


def _sombrear(celda, color: str) -> None:
    tcPr = celda._tc.get_or_add_tcPr()
    _poner_hijo(tcPr, _w("shd", val="clear", color="auto", fill=_hex(color)), _ORDEN_TCPR)


def _margenes_celda(celda, arriba=70, abajo=70, izquierda=115, derecha=115) -> None:
    set_cell_margins(celda, arriba, abajo, izquierda, derecha)


def _bordes_celda(celda, **lados) -> None:
    """Bordes de la celda. `top=(sz, color)` pone el borde; `left=None` lo quita."""
    tcPr = celda._tc.get_or_add_tcPr()
    bordes = OxmlElement("w:tcBorders")
    for lado in ("top", "left", "bottom", "right"):
        if lado not in lados:
            continue
        valor = lados[lado]
        if valor is None:
            bordes.append(_w(lado, val="nil"))
        else:
            sz, color = valor
            bordes.append(_w(lado, val="single", sz=int(sz), space="0", color=_hex(color)))
    _poner_hijo(tcPr, bordes, _ORDEN_TCPR)


_MODOS_DE_BORDE = {"grid": "grid", "cuadricula": "grid", "rejilla": "grid", "todas": "grid", "todos": "grid",
                   "all": "grid", "completa": "grid",
                   "horizontal": "horizontal", "horizontales": "horizontal", "filas": "horizontal", "rows": "horizontal",
                   "outline": "outline", "marco": "outline", "exterior": "outline", "borde": "outline", "box": "outline",
                   "none": "none", "ninguno": "none", "ninguna": "none", "sin": "none", "no": "none"}


def _modo_de_borde(valor) -> str | None:
    if valor is None or valor is True:
        return None
    if valor is False:
        return "none"
    return _MODOS_DE_BORDE.get(_sin_tildes(str(valor)).strip().lower())


def _bordes_de_tabla(tabla, modo: str, color: str = "000000", grosor: int = 4) -> None:
    """Aplica `borders` por encima del estilo: `grid` todas, `horizontal` solo las de filas,
    `outline` el marco, `none` ninguna. La celda gana al estilo condicional.
    """
    color, grosor = _hex(color, "000000"), max(2, int(grosor or 4))
    filas = list(tabla.rows)

    def raya(lado, si):
        return _w(lado, val="single", sz=grosor, space="0", color=color) if si else _w(lado, val="nil")

    todas, dentro = modo == "grid", modo in ("grid", "horizontal")
    bordes = OxmlElement("w:tblBorders")
    for lado, si in (("top", modo != "none"), ("left", todas or modo == "outline"), ("bottom", modo != "none"),
                     ("right", todas or modo == "outline"), ("insideH", dentro), ("insideV", todas)):
        bordes.append(raya(lado, si))
    _poner_hijo(tabla._tbl.tblPr, bordes, _ORDEN_TBLPR)
    for r, fila in enumerate(filas):
        celdas = fila.cells
        columnas = {}
        for c, celda in enumerate(celdas):
            lo, hi = columnas.get(id(celda._tc), (c, c))
            columnas[id(celda._tc)] = (min(lo, c), max(hi, c))
        vistas = set()
        for c, celda in enumerate(celdas):
            if id(celda._tc) in vistas:
                continue
            vistas.add(id(celda._tc))
            lo, hi = columnas[id(celda._tc)]
            arriba, abajo, izquierda, derecha = r == 0, r == len(filas) - 1, lo == 0, hi == len(celdas) - 1
            if modo == "grid":
                lados = {"top": True, "left": True, "bottom": True, "right": True}
            elif modo == "horizontal":
                lados = {"top": True, "left": False, "bottom": True, "right": False}
            elif modo == "outline":
                lados = {"top": arriba, "left": izquierda, "bottom": abajo, "right": derecha}
            else:
                lados = {"top": False, "left": False, "bottom": False, "right": False}
            tcPr = celda._tc.get_or_add_tcPr()
            tcb = OxmlElement("w:tcBorders")
            for lado in ("top", "left", "bottom", "right"):
                tcb.append(raya(lado, lados[lado]))
            _poner_hijo(tcPr, tcb, _ORDEN_TCPR)


def _cabecera_pedida(lz, el: dict):
    """Cabecera de `table` pedida en el JSON: `header_fill` (hex o "none"), `header_color`,
    `header_bold`. None si no pide nada. Sin letra dada, se elige la legible sobre el fondo.
    """
    fondo = el.get("header_fill", el.get("cabecera_fondo"))
    letra = el.get("header_color", el.get("cabecera_color"))
    negrita = el.get("header_bold", el.get("cabecera_negrita"))
    if fondo is None and letra is None and negrita is None:
        return None
    if fondo is not None:
        sin = fondo is False or _sin_tildes(str(fondo)).strip().lower() in ("", "none", "ninguno", "ninguna", "sin", "no", "blanco", "white")
        fondo = "FFFFFF" if sin else _hex(fondo, "FFFFFF")
    if letra is not None:
        letra = _hex(letra, "1A1A1A")
    elif fondo is not None:
        letra = "FFFFFF" if _contraste("FFFFFF", fondo) >= _contraste("1A1A1A", fondo) else "1A1A1A"
    if negrita is not None:
        negrita = bool(negrita)
    elif fondo is not None and not lz.cabecera_base:
        negrita = bool(lz.preset["cabecera_negrita"])  # negrita del estilo (APA no la lleva)
    return {"fondo": fondo, "letra": letra, "negrita": negrita}


def _numero_en(valor, defecto=None):
    """El número de un valor que puede venir como texto («7 cm», «12pt», «0,5»); `defecto` si no hay."""
    if valor is None or valor is False or isinstance(valor, bool):
        return defecto
    if isinstance(valor, (int, float)):
        return float(valor)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(valor))
    return float(m.group(0).replace(",", ".")) if m else defecto


def _sin_bordes(tabla) -> None:
    bordes = OxmlElement("w:tblBorders")
    for lado in ("top", "left", "bottom", "right", "insideH", "insideV"):
        bordes.append(_w(lado, val="nil"))
    _poner_hijo(tabla._tbl.tblPr, bordes, _ORDEN_TBLPR)


def _twips(emu) -> int:
    return int(round(int(emu) / 635))


def _ancho_de_tabla(tabla, ancho_emu, fijo: bool = True) -> None:
    tblPr = tabla._tbl.tblPr
    _poner_hijo(tblPr, _w("tblW", w=_twips(ancho_emu), type="dxa"), _ORDEN_TBLPR)
    if fijo:
        _poner_hijo(tblPr, _w("tblLayout", type="fixed"), _ORDEN_TBLPR)


def _vista_de_tabla(tabla, primera=True, ultima=False, bandas=False) -> None:
    valor = (0x20 if primera else 0) | (0x40 if ultima else 0) | (0 if bandas else 0x200) | 0x400
    _poner_hijo(tabla._tbl.tblPr, _w("tblLook", val=f"{valor:04X}", firstRow=int(primera), lastRow=int(ultima),
                                     firstColumn=0, lastColumn=0, noHBand=int(not bandas), noVBand=1),
                _ORDEN_TBLPR)


def _fila_entera(fila, encabezado=False) -> None:
    trPr = fila._tr.get_or_add_trPr()
    _poner_hijo(trPr, _w("cantSplit"), _ORDEN_TRPR)
    if encabezado:
        _poner_hijo(trPr, _w("tblHeader"), _ORDEN_TRPR)


# Ids (`p1…`, `t1…`, `c1…`): los de la apertura, fijos en `editar_docx`.
# Filas: las del momento; celdas antes, borrar de abajo arriba, añadir al final.

# Máximo de cambios que acepta `editar_documento` con `cambios_archivo` en una llamada.
MAX_CAMBIOS = 300
TOPE_ESTRUCTURA = 11000
TOPE_BLOQUE = 400
TOPE_CELDA = 120
MAX_FILAS_VISTAS = 40
TOPE_TABLA = 6000

# Trozos de un párrafo, en orden: el texto (`w:t`) y lo que ocupa sitio (`w:tab`, `w:br`, `w:cr`).
# Un cuadro de texto queda fuera.
_XP_TROZOS = ("./w:r/w:t | ./w:r/w:tab | ./w:r/w:br | ./w:r/w:cr | ./w:r/w:noBreakHyphen"
              " | ./w:hyperlink/w:r/w:t | ./w:hyperlink/w:r/w:tab | ./w:ins/w:r/w:t"
              " | ./w:sdt/w:sdtContent/w:r/w:t | ./w:smartTag/w:r/w:t | ./w:fldSimple/w:r/w:t"
              # Incluye lo insertado con control de cambios, con sus tabuladores y saltos,
              # también dentro de enlaces o controles.
              " | ./w:ins/w:r/w:tab | ./w:ins/w:r/w:br | ./w:ins/w:r/w:cr | ./w:ins/w:r/w:noBreakHyphen"
              " | ./w:hyperlink/w:ins/w:r/w:t | ./w:hyperlink/w:ins/w:r/w:tab | ./w:hyperlink/w:ins/w:r/w:br"
              " | ./w:sdt/w:sdtContent/w:ins/w:r/w:t | ./w:smartTag/w:ins/w:r/w:t | ./w:fldSimple/w:ins/w:r/w:t"
              " | ./w:moveTo/w:r/w:t | ./w:moveTo/w:r/w:tab")


class _CambioInvalido(ValueError):
    """Cambio mal escrito o imposible; el mensaje indica por qué."""


def _documentos():
    """Carga `core.documentos`, también cuando el generador se ejecuta suelto."""
    try:
        from core import documentos
    except ImportError:
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if raiz not in sys.path:
            sys.path.insert(0, raiz)
        from core import documentos
    return documentos


def _trozos_de(p) -> list:
    return _x(p, _XP_TROZOS)


def _texto_de(p) -> str:
    return _documentos().texto_de_trozos(_trozos_de(p))


def _texto_borrado(el) -> str:
    """Lo que una revisión pendiente tiene tachado (`w:delText`): no está en `_texto_de`."""
    return "".join(t.text or "" for t in _x(el, ".//w:delText[not(ancestor::mc:Fallback)]"))


# El tabulador y el salto de línea se muestran como ⇥ y ↵ (una línea por bloque)
# y se aceptan así en `buscar`, `por` y `texto`.
def _a_vista(texto: str) -> str:
    return (texto or "").replace("\t", "⇥").replace("\n", "↵")


def _de_vista(texto: str) -> str:
    return (texto or "").replace("⇥", "\t").replace("↵", "\n")


def _corto(texto: str, largo: int = TOPE_BLOQUE) -> str:
    texto = _a_vista(texto).strip()
    return texto if len(texto) <= largo else texto[:largo - 1].rstrip() + "…"


def _cita(texto: str, largo: int = 60) -> str:
    return f"«{_corto(texto, largo)}»"


def _campo_texto(cambio: dict, campo: str, vacio: bool = False, maximo: int = 8000) -> str:
    v = cambio.get(campo)
    if v is None or (not vacio and isinstance(v, str) and not v.strip()):
        raise _CambioInvalido(f"Falta «{campo}».")
    if isinstance(v, (dict, list)):
        raise _CambioInvalido(f"«{campo}» debe ser un texto.")
    v = str(v)
    if len(v) > maximo:
        raise _CambioInvalido(f"«{campo}» es demasiado largo (máximo {maximo} caracteres).")
    return _de_vista(v)


def _campo_entero(cambio: dict, campo: str, minimo: int, maximo: int) -> int:
    try:
        n = int(str(cambio.get(campo)).strip().lower().lstrip("ftc"))
    except (TypeError, ValueError):
        raise _CambioInvalido(f"«{campo}» debe ser un número entero.") from None
    if not minimo <= n <= maximo:
        raise _CambioInvalido(f"«{campo}» debe estar entre {minimo} y {maximo} (llegó {n}).")
    return n


class _Estilos:
    """Nombre visible de cada estilo y cuáles son títulos."""

    def __init__(self, doc):
        self.nombres, self.contorno = {}, set()
        try:
            for s in doc.styles:
                self.nombres[s.style_id] = s.name or s.style_id
                if s.type == WD_STYLE_TYPE.PARAGRAPH:
                    nivel = _x(s.element, "string(./w:pPr/w:outlineLvl/@w:val)")
                    if nivel.isdigit() and int(nivel) < 9:
                        self.contorno.add(s.style_id)
        except Exception:
            pass

    def de(self, p) -> str:
        sid = _x(p, "string(./w:pPr/w:pStyle/@w:val)")
        return self.nombres.get(sid, sid) if sid else ""

    def es_titulo(self, p) -> bool:
        nombre = self.de(p).lower()
        if nombre in ("title", "subtitle", "título", "titulo", "subtítulo", "subtitulo"):
            return True
        if re.match(r"(heading|t[ií]tulo|encabezado)\s*\d", nombre):
            return True
        nivel = _x(p, "string(./w:pPr/w:outlineLvl/@w:val)")
        if nivel.isdigit() and int(nivel) < 9:
            return True
        return _x(p, "string(./w:pPr/w:pStyle/@w:val)") in self.contorno


def _rejilla(tbl) -> list:
    """Tabla como cuadrícula: por fila, una entrada por columna. `("tc", celda)` empieza ahí;
    `("span", celda)` va combinada a lo ancho; `("cont", celda)` sigue la de arriba; `None` es
    hueco.
    """
    filas = []
    for tr in tbl.findall(qn("w:tr")):
        fila = []
        antes = _x(tr, "string(./w:trPr/w:gridBefore/@w:val)")
        fila.extend([None] * (int(antes) if antes.isdigit() else 0))
        for tc in tr.findall(qn("w:tc")):
            span = _x(tc, "string(./w:tcPr/w:gridSpan/@w:val)")
            span = int(span) if span.isdigit() and int(span) > 0 else 1
            vm = tc.find(f"{{{W_NS}}}tcPr/{{{W_NS}}}vMerge")
            continua = vm is not None and vm.get(qn("w:val"), "continue") == "continue"
            for k in range(span):
                fila.append(("cont", tc) if continua else (("span", tc) if k else ("tc", tc)))
        filas.append(fila)
    return filas


def _celda_de_rejilla(rejilla, f: int, c: int):
    """El `w:tc` que se escribe en la posición (f, c): una celda combinada responde en todas."""
    while 0 <= f < len(rejilla):
        fila = rejilla[f]
        entrada = fila[c] if c < len(fila) else None
        if entrada is None:
            return None
        if entrada[0] != "cont":
            return entrada[1]
        f -= 1
    return None


def _texto_de_celda(tc) -> str:
    partes = [_texto_de(p).strip() for p in tc.findall(qn("w:p"))]
    texto = " ¶ ".join(t for t in partes if t)
    if tc.find(qn("w:tbl")) is not None:
        texto += " (tabla anidada)"
    return texto


def _es_total(tr) -> bool:
    for tc in tr.findall(qn("w:tc")):
        texto = _texto_de_celda(tc).strip().lower()
        if texto:
            return bool(re.match(r"(sub)?total(es)?\b|gran total|total general|suma\b|sumatoria", texto))
    return False


def _papel(ancho, alto) -> str:
    try:
        a, b = sorted((int(ancho) / 360000, int(alto) / 360000))
    except (TypeError, ValueError):
        return "tamaño desconocido"
    for nombre, (x, y) in (("carta", (21.59, 27.94)), ("A4", (21.0, 29.7)), ("oficio", (21.59, 33.02)),
                           ("legal", (21.59, 35.56)), ("A5", (14.8, 21.0)), ("A3", (29.7, 42.0))):
        if abs(a - x) < 0.3 and abs(b - y) < 0.3:
            return nombre
    return f"{a:.1f}×{b:.1f} cm".replace(".", ",")


def _describir_seccion(s) -> str:
    try:
        apaisada = int(s.page_width) > int(s.page_height)
        return f"{_papel(s.page_width, s.page_height)} {'apaisada' if apaisada else 'vertical'}"
    except Exception:
        return "página sin tamaño declarado"


def _tema_de(doc) -> dict:
    """Las letras del tema (`major` para títulos, `minor` para el cuerpo); {} si no hay tema."""
    tema = {}
    try:
        raiz = etree.fromstring(doc.part.part_related_by(RT.THEME).blob)
        for clave in ("major", "minor"):
            tema[clave] = _x(raiz, f"string(.//a:{clave}Font/a:latin/@typeface)") or None
    except Exception:
        pass
    return tema


def _letra_de_estilo(doc, style_id: str, tema: dict, por_defecto: bool = True) -> dict:
    """Letra, tamaño, negrita y color de un estilo, heredados de su base.
    Con `por_defecto`, también del documento y del tema (`asciiTheme` manda sobre `ascii`).
    Un color «auto» es negro y no se hereda.
    """
    datos = {"letra": None, "tam": None, "negrita": None, "color": None}
    vistos_color = []
    estilos = doc.styles.element

    def leer(rpr):
        if rpr is None:
            return
        rf = rpr.find(qn("w:rFonts"))
        if rf is not None and datos["letra"] is None:
            del_tema = rf.get(qn("w:asciiTheme")) or ""
            if del_tema.startswith(("major", "minor")):
                datos["letra"] = tema.get(del_tema[:5])
            elif rf.get(qn("w:ascii")):
                datos["letra"] = rf.get(qn("w:ascii"))
        sz = rpr.find(qn("w:sz"))
        if sz is not None and datos["tam"] is None and str(sz.get(qn("w:val"))).isdigit():
            datos["tam"] = int(sz.get(qn("w:val"))) / 2
        b = rpr.find(qn("w:b"))
        if b is not None and datos["negrita"] is None:
            datos["negrita"] = b.get(qn("w:val")) not in ("0", "false")
        col = rpr.find(qn("w:color"))
        if col is not None and not vistos_color:
            vistos_color.append(True)
            valor = col.get(qn("w:val"))
            datos["color"] = None if valor in (None, "auto") else valor

    vistos, sid = set(), style_id
    while sid and sid not in vistos:
        vistos.add(sid)
        st = next((s for s in estilos.findall(qn("w:style")) if s.get(qn("w:styleId")) == sid), None)
        if st is None:
            break
        leer(st.find(qn("w:rPr")))
        base = st.find(qn("w:basedOn"))
        sid = base.get(qn("w:val")) if base is not None else None
    if por_defecto:
        leer(estilos.find(qn("w:docDefaults") + "/" + qn("w:rPrDefault") + "/" + qn("w:rPr")))
        if datos["letra"] is None:
            datos["letra"] = tema.get("minor")
    return datos


def _ids_de_cuerpo_y_titulos(doc) -> dict:
    """styleId del cuerpo y de los títulos 1 y 2, por nombre (también en español) o por nivel."""
    ids = {}
    for st in doc.styles.element.findall(qn("w:style")):
        if st.get(qn("w:type")) != "paragraph":
            continue
        sid = st.get(qn("w:styleId"))
        nombre = (_x(st, "string(./w:name/@w:val)") or "").lower()
        nivel = _x(st, "string(./w:pPr/w:outlineLvl/@w:val)")
        if (nombre == "normal" or st.get(qn("w:default")) in ("1", "true")) and "cuerpo" not in ids:
            ids["cuerpo"] = sid
        for n in (1, 2):
            if re.fullmatch(rf"(heading|t[ií]tulo|encabezado)\s*{n}", nombre):
                ids[f"título {n}"] = sid
            elif nivel == str(n - 1):
                ids.setdefault(f"título {n}?", sid)
    for n in (1, 2):
        if f"título {n}" not in ids and f"título {n}?" in ids:
            ids[f"título {n}"] = ids[f"título {n}?"]
    return {k: v for k, v in ids.items() if not k.endswith("?")}


def _letra_del_cuerpo(doc, estilo_tabla=None) -> tuple:
    """Devuelve (letra, tamaño) con que escribe el cuerpo de la base.
    Si el estilo de tabla trae los suyos, se usan esos; sirve para medir las tablas nuevas.
    """
    tema = _tema_de(doc)
    cuerpo = _ids_de_cuerpo_y_titulos(doc).get("cuerpo") or "Normal"
    d = _letra_de_estilo(doc, cuerpo, tema)
    letra, tam = d["letra"], d["tam"] or 11.0
    if estilo_tabla:
        t = _letra_de_estilo(doc, estilo_tabla, tema, por_defecto=False)
        letra, tam = t["letra"] or letra, t["tam"] or tam
    return letra, tam


def _linea_de_diseno(doc) -> str:
    """Resume el diseño del documento en una línea, para escribir a juego con él."""
    partes = []
    s = doc.sections[0] if len(doc.sections) else None
    margenes = []
    for medida in ("top_margin", "bottom_margin", "left_margin", "right_margin"):
        try:
            margenes.append(f"{int(getattr(s, medida)) / 360000:.1f}".replace(".", ","))
        except Exception:
            margenes.append("?")
    if any(m != "?" for m in margenes):
        partes.append("márgenes " + " / ".join(margenes) + " cm (arriba, abajo, izquierda, derecha)")
    try:
        tema = _tema_de(doc)
        ids = _ids_de_cuerpo_y_titulos(doc)
        # Un título sin uso no define el diseño: la plantilla de python-docx trae «Heading 1» azul
        # aunque el documento titule con párrafos en negrita.
        usados = set(_x(doc.element.body, ".//w:p/w:pPr/w:pStyle/@w:val"))
        tam_cuerpo, hay_titulo = 11.0, False
        for etiqueta in ("cuerpo", "título 1", "título 2"):
            if etiqueta not in ids or (etiqueta != "cuerpo" and ids[etiqueta] not in usados):
                continue
            d = _letra_de_estilo(doc, ids[etiqueta], tema)
            if etiqueta == "cuerpo":
                tam_cuerpo = d["tam"] or tam_cuerpo
            else:
                hay_titulo = True
            trozos = [d["letra"]] if d["letra"] else []
            if d["tam"]:
                trozos.append(f"{d['tam']:g} pt".replace(".", ","))
            if d["negrita"]:
                trozos.append("negrita")
            if d["color"]:
                trozos.append("color " + d["color"])
            if trozos:
                partes.append(etiqueta + " " + " ".join(trozos))
        if not hay_titulo:
            a_mano = _titulos_a_mano(doc, tam_cuerpo)
            if a_mano:
                partes.append(a_mano)
    except Exception:
        pass
    cab = _cabecera_de_la_base(doc.element.body)
    if cab:
        partes.append(f"tablas con la primera fila de fondo {cab['fondo']} y letra {cab['letra']}")
    return ("Diseño: " + "; ".join(partes) + ".") if partes else ""


def _titulos_a_mano(doc, tam_cuerpo: float) -> str:
    """Describe los títulos a mano: párrafos con formato directo, no estilo de título.
    Hacen falta al menos dos iguales. Incluye los ids para que `estilo_de` copie el formato.
    """
    grupos = {}
    for pid, p in _bloques_del_cuerpo(doc):
        if pid[0] != "p" or _x(p, "./w:pPr/w:numPr"):
            continue
        texto = _texto_de(p).strip()
        runs = [r for r in _x(p, "./w:r") if _x(r, "string(.)").strip()]
        if not runs or not texto or len(texto) > 80:
            continue
        if not all(_x(r, "./w:rPr/w:b[not(@w:val='0' or @w:val='false')]") for r in runs):
            continue
        tams = {_x(r, "string(./w:rPr/w:sz/@w:val)") for r in runs}
        colores = {_x(r, "string(./w:rPr/w:color/@w:val)").upper() for r in runs}
        if len(tams) != 1 or len(colores) != 1:
            continue
        sz, color = tams.pop(), colores.pop()
        tam = int(sz) / 2 if sz.isdigit() else tam_cuerpo
        color = color if re.fullmatch(r"[0-9A-F]{6}", color) and color != "000000" else ""
        if tam <= tam_cuerpo * 1.05 and not color:
            continue
        grupos.setdefault((tam, color), []).append(pid)
    if not grupos:
        return ""
    (tam, color), pids = max(grupos.items(), key=lambda kv: len(kv[1]))
    if len(pids) < 2:
        return ""
    forma = f"{tam:g} pt negrita".replace(".", ",") + (f" color {color}" if color else "")
    return (f"títulos a mano, sin estilo de título: {forma} ({', '.join(pids[:4])}; "
            f"uno nuevo igual, con estilo_de={pids[0]})")


def _cabecera_de_la_base(cuerpo):
    """Fondo, letra y negrita de la cabecera de la 1.ª tabla de datos (2x2+, no anidada) pintada a
    mano; None si no hay o es blanca. El fondo: el más repetido entre las celdas con fondo de su
    primera fila.
    """
    for tbl in _x(cuerpo, ".//w:tbl[not(ancestor::w:tbl)]"):
        filas = _x(tbl, "./w:tr | ./w:sdt/w:sdtContent/w:tr")
        if len(filas) < 2 or len(_x(filas[0], "./w:tc | ./w:sdt/w:sdtContent/w:tc")) < 2:
            continue
        celdas = _x(filas[0], "./w:tc | ./w:sdt/w:sdtContent/w:tc")
        fondos = [f.upper() for f in (_x(tc, "string(./w:tcPr/w:shd/@w:fill)") for tc in celdas)
                  if re.fullmatch(r"[0-9A-Fa-f]{6}", f or "")]
        if not fondos:
            return None
        fondo = Counter(fondos).most_common(1)[0][0]
        if fondo == "FFFFFF":
            return None
        pintada = next(tc for tc in celdas if _x(tc, "string(./w:tcPr/w:shd/@w:fill)").upper() == fondo)
        letra = _x(pintada, "string(.//w:r/w:rPr/w:color/@w:val)")
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", letra or "") or _contraste(letra, fondo) < 3:
            letra = "FFFFFF" if _contraste("FFFFFF", fondo) >= _contraste("1A1A1A", fondo) else "1A1A1A"
        negrita = bool(_x(pintada, ".//w:r/w:rPr/w:b[not(@w:val='0') and not(@w:val='false')]"))
        return {"fondo": fondo, "letra": letra.upper(), "negrita": negrita}
    return None


def _tiene_campo_pagina(raiz) -> bool:
    instr = " ".join(_x(raiz, ".//w:fldSimple/@w:instr") + [t.text or "" for t in _x(raiz, ".//w:instrText")])
    return bool(re.search(r"\bPAGE\b", instr))


def _partes_de_pagina(doc):
    """(número de sección, etiqueta, parte, se_ve) de cada encabezado y pie con contenido propio."""
    pares = doc.settings.element.find(qn("w:evenAndOddHeaders")) is not None
    for n, s in enumerate(doc.sections, 1):
        portada = bool(s.different_first_page_header_footer)
        for etiqueta, nombre, se_ve in (("encabezado", "header", True),
                                        ("encabezado de la primera página", "first_page_header", portada),
                                        ("encabezado de páginas pares", "even_page_header", pares),
                                        ("pie", "footer", True),
                                        ("pie de la primera página", "first_page_footer", portada),
                                        ("pie de páginas pares", "even_page_footer", pares)):
            try:
                parte = getattr(s, nombre)
                if parte.is_linked_to_previous:
                    continue
            except Exception:
                continue
            yield n, etiqueta, parte, se_ve


def _lineas_de_pagina(doc) -> list:
    lineas = []
    for n, etiqueta, parte, se_ve in _partes_de_pagina(doc):
        try:
            raiz = parte._element
        except Exception:
            continue
        textos = [t for t in (_texto_de(p).strip() for p in _x(raiz, ".//w:p[not(ancestor::mc:Fallback)]")) if t]
        marcas = []
        if _x(raiz, ".//w:drawing | .//w:pict"):
            marcas.append("imagen o logo")
        if _tiene_campo_pagina(raiz):
            marcas.append("número de página")
        if not se_ve:
            marcas.append("no se ve: " + ("la sección no tiene primera página distinta" if "primera" in etiqueta
                                          else "el documento no separa pares e impares"))
        texto = _corto(" / ".join(textos), 300) if textos else "(vacío)"
        lineas.append(f"  sección {n} · {etiqueta}: {texto}" + (f" ({'; '.join(marcas)})" if marcas else ""))
    return lineas


def _abrir_docx(ruta: str):
    try:
        return Document(ruta)
    except Exception as e:
        raise _CambioInvalido(f"No pude abrir el Word «{os.path.basename(ruta)}»: parece dañado, protegido con "
                              f"clave o no es un .docx ({e}).") from None


def _bloques_del_cuerpo(doc):
    """[(id, elemento)] del cuerpo en orden: párrafos p, tablas t y controles de contenido c."""
    cuenta = {"p": 0, "t": 0, "c": 0}
    salida = []
    for el in doc.element.body.iterchildren():
        tipo = {"p": "p", "tbl": "t", "sdt": "c"}.get(_local(el))
        if tipo:
            cuenta[tipo] += 1
            salida.append((f"{tipo}{cuenta[tipo]}", el))
    return salida


def _linea_de_parrafo(pid, p, est, seccion) -> str:
    # Solo se recortan los espacios: recortar también los tabuladores ocultaría lo que
    # hay que buscar (p. ej. «Firma:⇥⇥»).
    texto = _texto_de(p).strip(" ")
    nombre = est.de(p)
    marcas = []
    nivel = _x(p, "string(./w:pPr/w:numPr/w:ilvl/@w:val)")
    if _x(p, "./w:pPr/w:numPr"):
        marcas.append(f"lista, nivel {int(nivel) + 1 if nivel.isdigit() else 1}")
    if _x(p, ".//w:drawing | .//w:pict"):
        marcas.append("imagen")
    if p.xpath(".//*[local-name()='oMath']"):
        marcas.append("ecuación")
    if _x(p, "./w:pPr/w:pageBreakBefore[not(@w:val='0' or @w:val='false')] | .//w:br[@w:type='page']"):
        marcas.append("salto de página")
    if _x(p, "./w:pPr/w:sectPr"):
        marcas.append(f"aquí termina la sección {seccion}")
    if _x(p, "./w:pPr/w:rPr/w:del"):
        borrado = _texto_borrado(p).strip()
        marcas.append("borrado con control de cambios, pendiente" + (f": {_cita(borrado, 120)}" if borrado else ""))
    caja =[t for t in (_texto_de(q).strip() for q in _x(p, ".//w:txbxContent[not(ancestor::mc:Fallback)]//w:p")) if t]
    if caja:
        marcas.append("cuadro de texto: " + _cita(" / ".join(caja), 120))
    linea = pid + (f" [{nombre}]" if nombre and nombre.lower() != "normal" else "")
    if marcas:
        linea += f" ({'; '.join(marcas)})"
    if texto:
        linea += " " + _corto(texto)
    elif not marcas:
        linea += " (vacío)"
    return linea


def _lineas_de_tabla(tid, tbl, est) -> list:
    rejilla = _rejilla(tbl)
    filas = len(rejilla)
    columnas = max((len(f) for f in rejilla), default=0)
    estilo = _x(tbl, "string(./w:tblPr/w:tblStyle/@w:val)")
    cabeza = f"{tid} tabla {filas}x{columnas}"
    if estilo:
        cabeza += f" [{est.nombres.get(estilo, estilo)}]"
    if _x(tbl, "./w:tr[1]/w:trPr/w:tblHeader"):
        cabeza += " (la fila 1 se repite como encabezado)"
    lineas, usado = [cabeza], 0
    trs = tbl.findall(qn("w:tr"))
    for i, fila in enumerate(rejilla, 1):
        if i > MAX_FILAS_VISTAS:
            lineas.append(f"  … ({filas - MAX_FILAS_VISTAS} filas más, hasta f{filas})")
            break
        celdas = []
        if _x(trs[i - 1], "./w:trPr/w:del"):
            # Fila borrada con control de cambios: sigue numerada hasta aceptarla.
            celdas = [_corto(_texto_borrado(tc), TOPE_CELDA) for tc in trs[i - 1].findall(qn("w:tc"))]
            fila = []
            celdas[:0] = ["(borrada con control de cambios, pendiente)"]
        for entrada in fila:
            if entrada is None:
                celdas.append("—")
            elif entrada[0] == "tc":
                celdas.append(_corto(_texto_de_celda(entrada[1]), TOPE_CELDA) or "")
            else:
                celdas.append("(combinada)")
        linea = f"  f{i}: " + " | ".join(celdas)
        if usado + len(linea) > TOPE_TABLA:
            lineas.append(f"  … (faltan f{i} a f{filas}: ábrela sola con reemplazar en=\"{tid}\" o pide menos)")
            break
        lineas.append(linea)
        usado += len(linea)
    return lineas


def _linea_de_control(cid, sdt) -> str:
    alias = _x(sdt, "string(./w:sdtPr/w:alias/@w:val)") or _x(sdt, "string(./w:sdtPr/w:tag/@w:val)")
    galeria = _x(sdt, "string(./w:sdtPr/w:docPartObj/w:docPartGallery/@w:val)")
    textos = [t for t in (_texto_de(p).strip() for p in _x(sdt, ".//w:p[not(ancestor::mc:Fallback)]")) if t]
    que = "control de contenido" + (f" «{alias}»" if alias else "") + (f", {galeria}" if galeria else "")
    return f"{cid} ({que}; se cambia con reemplazar en=\"{cid}\") " + _corto(" / ".join(textos))


# Acabado del Word visto como lo verá la persona: texto y páginas, en PDF.

# Marcador sin llenar: texto en mayúsculas entre corchetes, como «[FECHA]».
# No cuentan «[ilegible]», «[PDF]», «[DVD]», «[ANEXO A]» ni «[EN LÍNEA]».
_RE_MARCADOR_SIN_LLENAR = re.compile(r"\[[A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ0-9_ /.\-]{3,40}\]")
_NO_ES_MARCADOR = ("ANEXO", "EN LÍNEA", "EN LINEA", "CD-ROM", "CD ROM", "SIC", "URL", "N/A", "DVD", "PDF", "TABLA", "FIGURA")
# La numeración de un título («1. », «2.1») no la ve python-docx si la pone Word (numPr); el PDF
# sí. Se quita de ambos lados al comparar.
_RE_NUMERACION = re.compile(r"^(?:(?:\d+(?:\.\d+)*|[ivxlc]+|[a-z])[.)]\s*|\d+(?:\.\d+)*\s+)+")


def _sin_numeracion(texto: str) -> str:
    return _RE_NUMERACION.sub("", " ".join((texto or "").split()).lower()).strip()


def _es_marcador(m: str) -> bool:
    dentro = m.strip("[]").strip()
    return (sum(c.isalpha() for c in dentro) >= 4
            and not dentro.startswith(_NO_ES_MARCADOR))
_RE_ASTERISCOS = re.compile(r"\*\*[^*\n]{1,120}\*\*|(?<![\w*])\*[^*\s][^*\n]{0,80}\*(?![\w*])")


def _restos_en_el_texto(doc) -> list:
    """Asteriscos de markdown y marcadores «[FECHA]» sin llenar, en cualquier parte del texto."""
    restos, vistos = [], set()
    raices = [doc.element.body]
    for s_ in doc.sections:
        for nombre in ("header", "footer", "first_page_header", "first_page_footer", "even_page_header", "even_page_footer"):
            try:
                parte = getattr(s_, nombre)
                if parte.is_linked_to_previous and nombre not in ("header", "footer"):
                    continue
                raices.append(parte._element)
            except Exception:
                pass
    for raiz in raices:
        for p in _x(raiz, ".//w:p"):
            t = _texto_de(p)
            if not t.strip():
                continue
            if _RE_ASTERISCOS.search(t) and ("*", t[:60]) not in vistos:
                vistos.add(("*", t[:60]))
                restos.append(f"quedan asteriscos de markdown en «{t.strip()[:60]}»: el texto va limpio "
                              f"(la negrita y la cursiva son formato, no **)")
            # Una fórmula escrita a mano (o LaTeX sin convertir) sale como texto plano.
            a_mano = re.search(r"sqrt\(|cbrt\(|√\(|∛\(|\^\(|\^\{|[A-Za-z)]\^-?\d", t) or any(
                c in _COMANDOS_MATEMATICOS for c in _RE_COMANDO_LATEX.findall(t))
            if a_mano and ("^", t[:60]) not in vistos:
                vistos.add(("^", t[:60]))
                restos.append(f"fórmula escrita a mano en «{t.strip()[:60]}»: escríbela en LaTeX entre $…$ (o un bloque "
                              f"equation) y sale como ecuación de Word; nunca «^», «sqrt(» ni comandos sin $")
            if re.search(r"\\n(?![a-z])", t) and ("n", t[:60]) not in vistos:
                vistos.add(("n", t[:60]))
                restos.append(f"queda un «\\n» literal en «{t.strip()[:60]}»: en el JSON el salto es \\n, no \\\\n")
            for m in _RE_MARCADOR_SIN_LLENAR.findall(t):
                if _es_marcador(m) and ("[", m) not in vistos:
                    vistos.add(("[", m))
                    restos.append(f"marcador sin llenar «{m}»")
    return restos


def _hallazgos_de_las_paginas(doc, pdf: bytes) -> list:
    """Fallos de maquetación en las páginas rendidas: página casi vacía, título suelto al final,
    tabla partida. Encabezado y pie (8 % arriba y abajo) no cuentan como contenido.
    """
    import fitz
    titulos = set()
    for p in doc.paragraphs:
        try:
            nombre = (p.style.name if p.style is not None else "") or ""
        except Exception:
            nombre = ""
        es_titulo = (nombre.lower().startswith(("heading", "título", "titulo", "title"))
                     or bool(p._p.xpath("./w:pPr/w:outlineLvl")))
        t = _sin_numeracion(p.text)
        if es_titulo and t:
            titulos.add(t)
    # La página del índice es corta por diseño (TOC y salto de página).
    try:
        hay_indice = any("TOC" in (it.text or "") for it in _x(doc.element.body, ".//w:instrText")) \
            or bool(_x(doc.element.body, ".//w:sdt//w:docPartGallery"))
    except Exception:
        hay_indice = False
    tablas = []
    for t in doc.tables:
        filas = list(t.rows)
        if not 2 <= len(filas) <= 15:
            continue

        def texto_de_fila(fila):
            s_ = " ".join(" ".join(c.text.split()) for c in fila.cells).strip()
            return s_ if len(s_) >= 8 else ""

        # La cabecera se repite en cada página (tblHeader): la primera fila que cuenta es la de datos.
        try:
            con_cabecera = bool(filas[0]._tr.trPr is not None and filas[0]._tr.trPr.find(qn("w:tblHeader")) is not None)
        except Exception:
            con_cabecera = False
        a = next((x for x in (texto_de_fila(f) for f in filas[1 if con_cabecera else 0:]) if x), "")
        b = next((x for x in (texto_de_fila(f) for f in reversed(filas)) if x), "")
        if a and b and a != b:
            tablas.append((a, b, len(filas)))
    hallazgos = []
    d = fitz.open(stream=pdf, filetype="pdf")
    try:
        total = d.page_count
        textos = []
        for i in range(total):
            pg = d[i]
            alto = pg.rect.height or 1
            arriba, abajo = alto * 0.08, alto * 0.92
            ancho = pg.rect.width or 1
            cajas, piezas, lineas, ultimo, contenido_y0 = [], [], 0, ("", -1.0), []
            renglones = 0  # Cuenta también los renglones de tablas y recuadros.
            bloques = pg.get_text("dict").get("blocks", [])
            # Las piezas (imágenes, dibujos grandes y tablas) van primero: el texto dentro
            # de una (rótulos, celdas) no es texto corrido.
            try:
                dibujos = [dr.get("rect") for dr in pg.get_drawings()]
            except Exception:
                dibujos = []
            try:
                dibujos += [fitz.Rect(tb.bbox) for tb in pg.find_tables().tables]   # una tabla llega en segmentos
            except Exception:
                pass
            for r in dibujos + [fitz.Rect(b_["bbox"]) for b_ in bloques if b_.get("type") == 1]:
                if r is None or r.is_empty or (r.width < 2 and r.height < 2):
                    continue
                if r.y1 <= arriba or r.y0 >= abajo:
                    continue
                cajas.append((r.x0, r.y0, r.x1, r.y1))
                if r.width >= ancho * 0.25 and r.height >= alto * 0.08:
                    piezas.append(r)
                    contenido_y0.append(r.y0)
            for b_ in bloques:
                x0, y0, x1, y1 = b_["bbox"]
                if y1 <= arriba or y0 >= abajo or b_.get("type") != 0:
                    continue
                cajas.append((x0, y0, x1, y1))
                ls = b_.get("lines") or []
                texto = " ".join(" ".join(sp.get("text", "") for sp in l_.get("spans", [])) for l_ in ls)
                if texto.strip():
                    contenido_y0.append(y0)
                dentro = any(x0 >= pz.x0 - 2 and y0 >= pz.y0 - 2 and x1 <= pz.x1 + 2 and y1 <= pz.y1 + 2 for pz in piezas)
                renglones += len(ls)
                if dentro:
                    continue
                lineas += len(ls)
                if texto.strip() and y1 > ultimo[1]:
                    ultimo = (texto, y1)
            textos.append(" ".join(pg.get_text("text").split()))
            fondo = (max(c[3] for c in cajas) / alto) if cajas else 0.0
            n = i + 1
            if hay_indice and sum(1 for t_ in titulos if t_ and t_ in textos[-1].lower()) >= 2 and n <= 3:
                continue                      # la página del índice: corta por diseño
            if 1 < n < total:
                if fondo < 0.35:
                    if renglones <= 3:  # Un capítulo que acaba arriba no es un defecto.
                        hallazgos.append(f"la página {n} queda casi vacía (lo que lleva acaba al {round(fondo * 100)} % de "
                                         f"la hoja; probablemente un salto de página manual antes de lo que sigue)")
                elif fondo < 0.55 and lineas <= 3 and cajas:
                    hallazgos.append(f"la página {n} solo lleva una pieza (una figura o una tabla) y más de la mitad "
                                     f"queda en blanco: achícala, muévela o quita el salto de página que la deja sola")
            if n < total and ultimo[0] and not any(y0 >= ultimo[1] - 2 for y0 in contenido_y0):
                # Solo se avisa si debajo del título no hay nada (ni figura ni gráfico).
                t = _sin_numeracion(ultimo[0])
                if t in titulos and len(t.split()) <= 14:
                    hallazgos.append(f"el título «{' '.join(ultimo[0].split())[:60]}» queda solo al final de la página {n}: "
                                     f"lo que titula empieza en la siguiente")
        for a, b, filas in tablas:
            con_a = {k for k, t in enumerate(textos) if a in t}
            con_b = {k for k, t in enumerate(textos) if b in t}
            if con_a and con_b and min(con_a) not in con_b and min(con_b) > min(con_a):
                desde = min(con_a)
                hasta = min(k for k in con_b if k > desde)
                hallazgos.append(f"la tabla que empieza por «{a[:40]}» ({filas} filas) se parte entre las páginas "
                                 f"{desde + 1} y {hasta + 1}")
    finally:
        d.close()
    return hallazgos


def revisar_acabado_docx(ruta: str, original=None) -> list:
    """Hallazgos del acabado como lista de textos; no lanza excepciones.
    `original` omite los que ya traía (sin números de página).
    """
    try:
        doc = Document(ruta)
    except Exception as ex:
        return [f"no pude abrirlo para revisarlo: {ex}"]
    try:
        hallazgos = _restos_en_el_texto(doc)
    except Exception:
        hallazgos = []
    try:
        from core.documentos import pdf_de_documento
        pdf, _motor, _problema = pdf_de_documento(ruta)
        if pdf:
            hallazgos += _hallazgos_de_las_paginas(doc, pdf)
    except Exception:
        pass
    mismo = False
    try:
        # Si `original` es el mismo fichero, no sirve de referencia. Una copia idéntica
        # sí: si la versión no cambió nada, no se le cuenta ningún hallazgo.
        mismo = bool(original) and os.path.normcase(os.path.abspath(str(original))) == os.path.normcase(os.path.abspath(ruta))
    except Exception:
        mismo = False
    if original and hallazgos and os.path.isfile(str(original)) and not mismo:
        try:
            doc_o = Document(original)
            ya = list(_restos_en_el_texto(doc_o))
            try:
                from core.documentos import pdf_de_documento
                pdf_o, _m, _p = pdf_de_documento(original)
                if pdf_o:
                    ya += _hallazgos_de_las_paginas(doc_o, pdf_o)
            except Exception:
                pass
            from collections import Counter
            sin_numeros = Counter(re.sub(r"\d+", "#", h) for h in ya)  # Como mucho tantas como el original.
            quedan = []
            for h in hallazgos:
                clave = re.sub(r"\d+", "#", h)
                if sin_numeros.get(clave, 0) > 0:
                    sin_numeros[clave] -= 1
                else:
                    quedan.append(h)
            hallazgos = quedan
        except Exception:
            pass
    return hallazgos


def inspeccionar_docx(ruta: str, desde: int = 0) -> str:
    """Describe un Word para el modelo: un bloque por línea, con su id estable.
    Si no caben ~11.000 caracteres, la última línea indica desde qué bloque seguir.
    """
    try:
        doc = _abrir_docx(ruta)
    except _CambioInvalido as e:
        return f"[ERROR] {e}"
    est = _Estilos(doc)
    bloques = _bloques_del_cuerpo(doc)
    lineas_bloques, seccion = [], 1
    for bid, el in bloques:
        try:
            if bid[0] == "p":
                lineas_bloques.append(_linea_de_parrafo(bid, el, est, seccion))
                if _x(el, "./w:pPr/w:sectPr"):
                    seccion += 1
            elif bid[0] == "t":
                lineas_bloques.append("\n".join(_lineas_de_tabla(bid, el, est)))
            else:
                lineas_bloques.append(_linea_de_control(bid, el))
        except Exception as e:  # un bloque raro no tumba la vista entera
            lineas_bloques.append(f"{bid} (no pude leerlo: {e})")

    n_p = sum(1 for b, _ in bloques if b[0] == "p")
    n_t = sum(1 for b, _ in bloques if b[0] == "t")
    n_c = sum(1 for b, _ in bloques if b[0] == "c")
    secciones = [_describir_seccion(s) for s in doc.sections]
    if len(set(secciones)) <= 1:
        donde = f"{len(secciones)} {'sección' if len(secciones) == 1 else 'secciones'}, {secciones[0] if secciones else '?'}"
    else:
        donde = f"{len(secciones)} secciones (" + "; ".join(f"{i}: {d}" for i, d in enumerate(secciones, 1)) + ")"
    titulos = sorted({est.nombres[s] for s in est.nombres
                      if re.match(r"(title|subtitle|heading \d|t[ií]tulo( \d)?)$", est.nombres[s].lower())
                      or s in est.contorno}, key=lambda n: (not n.lower().startswith(("title", "tít", "tit")), n))
    en_uso = Counter(est.de(el) for b, el in bloques if b[0] == "p" and est.de(el))
    cabeza = [f"Documento de Word: {donde}; {n_p} párrafos, {n_t} tablas"
              + (f", {n_c} controles de contenido" if n_c else "") + ".",
              "Estilos de título disponibles: " + (", ".join(titulos) or "ninguno") + "."
              + (" En uso: " + ", ".join(n for n, _ in en_uso.most_common(10)) + "." if en_uso else "")]
    diseno = _linea_de_diseno(doc)
    if diseno:
        cabeza.append(diseno)
    cp = doc.core_properties
    props = [f"{k} {_cita(v)}" for k, v in (("título", cp.title), ("autor", cp.author), ("asunto", cp.subject)) if v]
    if props:
        cabeza.append("Propiedades: " + ", ".join(props) + ".")
    # Lee las revisiones y los comentarios que ya trae el documento. Sin ellos,
    # el texto parecería aceptado y los comentarios no existirían.
    try:
        resumen_rev, lineas_rev = _lineas_de_revisiones(doc, bloques)
    except Exception as e:
        resumen_rev, lineas_rev = f"Revisiones: no pude leerlas ({e}).", []
    try:
        resumen_com, lineas_com = _lineas_de_comentarios(doc, bloques)
    except Exception as e:
        resumen_com, lineas_com = f"Comentarios: no pude leerlos ({e}).", []
    if _control_activado(doc):
        cabeza.append("Control de cambios ACTIVADO en el archivo: lo que cambies sale como revisión de Word (para "
                      "cambiar en limpio, primero {\"accion\": \"control_de_cambios\", \"activar\": false}).")
    for resumen in (resumen_rev, resumen_com):
        if resumen:
            cabeza.append(resumen)
    cabeza.append("Ids: pN párrafo, tN tabla (filas fN), cN control"
                  + (", revN revisión" if lineas_rev else "") + (", comN comentario" if lineas_com else "")
                  + ". ⇥ = tabulador, ↵ = salto de línea, ¶ = otro párrafo de la celda; se copian tal cual en «buscar».")
    pagina = _lineas_de_pagina(doc)
    pie = "Encabezados y pies:\n" + ("\n".join(pagina) if pagina else "  ninguno.")

    desde = max(0, int(desde or 0))
    if not desde:  # El detalle solo aparece en la primera página.
        if lineas_rev:
            pie += "\nRevisiones pendientes:\n" + "\n".join(lineas_rev)
        if lineas_com:
            pie += "\nComentarios:\n" + "\n".join(lineas_com)
    if bloques and desde >= len(bloques):
        return "\n".join(cabeza) + f"\nNo hay más bloques: el documento tiene {len(bloques)} (desde=0 a {len(bloques) - 1})."
    if desde:
        cabeza.append(f"(sigue desde el bloque {desde} de {len(bloques)})")
    presupuesto = TOPE_ESTRUCTURA - len("\n".join(cabeza)) - len(pie) - 80
    elegidas, usado, siguiente = [], 0, None
    for k in range(desde, len(lineas_bloques)):
        linea = lineas_bloques[k]
        if elegidas and usado + len(linea) + 1 > presupuesto:
            siguiente = k
            break
        elegidas.append(linea)
        usado += len(linea) + 1
    salida = "\n".join(cabeza) + "\n" + ("\n".join(elegidas) if elegidas else "(el cuerpo está vacío)") + "\n" + pie
    if siguiente is not None:
        salida += f"\n… (sigue: abrir_documento con desde={siguiente})"
    return salida


def _escribir_t(t, texto: str) -> None:
    t.text = texto
    t.set(_XML_ESPACIO, "preserve")


def _run_vacio(run) -> bool:
    return all(_local(h) in ("rPr", "lastRenderedPageBreak") for h in run)


def _poner_texto(p, texto: str) -> None:
    """Texto de un párrafo, con el formato del primer trozo.
    `\\n` y `\\t` son salto y tabulador; saltos de página, imágenes y campos se quedan.
    """
    # Las ecuaciones forman parte del párrafo: se quitan con el texto viejo.
    # Si el texto nuevo trae «$…$», se escriben como ecuaciones.
    for viejo in [h for h in p if _local(h) in ("oMath", "oMathPara")]:
        p.remove(viejo)
    resto = []
    if "$" in (texto or ""):
        piezas = _partir_formulas(texto)
        if any(f for _, f, _ in piezas):
            texto = "" if piezas[0][1] else piezas[0][0]
            resto = piezas if piezas[0][1] else piezas[1:]
    nodos = _trozos_de(p)
    textos = [n for n in nodos if _local(n) == "t"]
    for n in nodos:
        nombre = _local(n)
        if nombre in ("tab", "cr", "noBreakHyphen") or (nombre == "br" and n.get(qn("w:type")) in (None, "textWrapping")):
            n.getparent().remove(n)
    if textos:
        primero = textos[0]
        for t in textos[1:]:
            run = t.getparent()
            run.remove(t)
            if _run_vacio(run) and run.getparent() is not None:
                padre = run.getparent()
                padre.remove(run)
                if _local(padre) == "hyperlink" and not len(padre):
                    padre.getparent().remove(padre)
    else:
        run = OxmlElement("w:r")
        rpr_marca = _x(p, "./w:pPr/w:rPr")  # formato de la marca de párrafo
        if rpr_marca:
            run.append(copy.deepcopy(rpr_marca[0]))
        primero = OxmlElement("w:t")
        run.append(primero)
        p.append(run)
    ancla = primero
    for i, linea in enumerate(texto.split("\n")):
        if i:
            br = OxmlElement("w:br")
            ancla.addnext(br)
            ancla = br
        for j, pieza in enumerate(linea.split("\t")):
            if j:
                tab = OxmlElement("w:tab")
                ancla.addnext(tab)
                ancla = tab
            if i == 0 and j == 0:
                _escribir_t(primero, pieza)
                continue
            t = OxmlElement("w:t")
            _escribir_t(t, pieza)
            ancla.addnext(t)
            ancla = t
    if resto:
        run_base = primero.getparent()
        ancla_run = run_base
        for trozo, es_formula, _aparte in resto:
            if es_formula:
                nuevo = omml_de_latex(trozo)
            else:
                nuevo = OxmlElement("w:r")
                rpr = run_base.find(qn("w:rPr"))
                if rpr is not None:
                    nuevo.append(copy.deepcopy(rpr))
                t = OxmlElement("w:t")
                _escribir_t(t, trozo)
                nuevo.append(t)
            ancla_run.addnext(nuevo)
            ancla_run = nuevo


def _limpiar_copia(el, doc) -> None:
    """Quita de un trozo copiado lo que no puede repetirse (ids, marcadores, revisiones,
    comentarios).
    """
    _sin_revisiones(el)
    for b in _x(el, ".//w:bookmarkStart | .//w:bookmarkEnd"):
        b.getparent().remove(b)
    w14 = "{%s}" % _NS["w14"]
    for nodo in el.iter():
        for atributo in (w14 + "paraId", w14 + "textId"):
            if atributo in nodo.attrib:
                del nodo.attrib[atributo]
    dibujos = _x(el, ".//wp:docPr")
    if dibujos:
        usados = [int(v) for v in _x(doc.element, ".//wp:docPr/@id") if str(v).isdigit()]
        for s in doc.sections:
            for nombre in ("header", "footer", "first_page_header", "first_page_footer",
                           "even_page_header", "even_page_footer"):
                try:
                    parte = getattr(s, nombre)
                    if not parte.is_linked_to_previous:
                        usados += [int(v) for v in _x(parte._element, ".//wp:docPr/@id") if str(v).isdigit()]
                except Exception:
                    pass
        siguiente = max(usados + [0]) + 1
        for d in dibujos:
            d.set("id", str(siguiente))
            siguiente += 1


class _Edicion:
    def __init__(self, doc):
        self.doc = doc
        self.est = _Estilos(doc)
        self.bloques = _bloques_del_cuerpo(doc)
        self.por_id = dict(self.bloques)
        self.id_de = {id(el): bid for bid, el in self.bloques}
        self.ultimo = {}      # el último párrafo/fila insertado junto a cada referencia
        # Guarda hasta el final las filas que son clave de `ultimo`. El proxy de lxml
        # de una fila puede morir y CPython reutilizar su id() para otra.
        self.vivas = []
        self.borrados = set()
        # Si el archivo trae el control de cambios activado, lo que se cambie sale
        # como revisión, como en Word. `control_de_cambios` lo enciende o apaga.
        self._siguiente_id = None
        self._para_ids = None
        self._notas = None
        self._fecha = None
        self.rev = _Revisor(self) if _control_activado(doc) else None

    def fecha(self) -> str:
        if self._fecha is None:
            self._fecha = _fecha_de_revision()
        return self._fecha

    def nuevo_id(self) -> int:
        """Un `w:id` que no usa nadie en el paquete: ni revisiones, ni comentarios, ni marcadores."""
        if self._siguiente_id is None:
            self._siguiente_id = _mayor_id(self.doc) + 1
        n = self._siguiente_id
        self._siguiente_id += 1
        return n

    def nuevo_para_id(self) -> str:
        """Un `w14:paraId` libre (8 cifras hex, por debajo de 0x80000000)."""
        if self._para_ids is None:
            self._para_ids = set()
            for raiz in _raices_xml(self.doc):
                self._para_ids |= {str(v).upper() for v in _x(raiz, "//@w14:paraId")}
            numeros = [int(v, 16) for v in self._para_ids if re.fullmatch(r"[0-9A-F]{1,8}", v)]
            self._siguiente_para = max([n for n in numeros if n < 0x7FFFFFF0] + [0x10000000]) + 1
        while True:
            if self._siguiente_para >= 0x7FFFFFFF:
                self._siguiente_para = 1
            valor = f"{self._siguiente_para:08X}"
            self._siguiente_para += 1
            if valor not in self._para_ids:
                self._para_ids.add(valor)
                return valor

    @property
    def notas(self) -> "_Comentarios":
        if self._notas is None:
            self._notas = _Comentarios(e=self)
        return self._notas

    def sufijo(self) -> str:
        return " (como revisión)" if self.rev is not None else ""

    def olvidar_quitados(self) -> None:
        """Los bloques que una revisión aceptada o rechazada sacó del documento ya no se piden."""
        for _bid, el in self.bloques:
            if el.getparent() is None:
                self.borrados.add(id(el))

    def bloque(self, ref, campo: str = "id", tipos: str = "ptc"):
        clave = str(ref if ref is not None else "").strip().lower()
        if clave.isdigit() and tipos == "t":
            clave = "t" + clave
        el = self.por_id.get(clave)
        if el is None or clave[:1] not in tipos:
            nombres = {"p": "párrafo", "t": "tabla", "c": "control de contenido"}
            hay = ", ".join(f"{nombres[k]}s {k}1 a {k}{n}" for k in tipos
                            for n in [sum(1 for b, _ in self.bloques if b[0] == k)] if n)
            raise _CambioInvalido(f"No existe «{ref}» ({campo}). Hay {hay or 'ningún bloque de ese tipo'}.")
        if id(el) in self.borrados:
            raise _CambioInvalido(f"«{ref}» ya se borró en este mismo pedido.")
        return el

    def parrafo(self, ref, campo: str = "id"):
        return self.bloque(ref, campo, "p")

    def tabla(self, ref, campo: str = "tabla"):
        return self.bloque(ref, campo, "t")

    def raices(self) -> list:
        """Dónde hay texto: el cuerpo y cada encabezado y pie con contenido propio."""
        raices, vistos = [self.doc.element.body], {id(self.doc.element.body)}
        for _n, _etiqueta, parte, _ve in _partes_de_pagina(self.doc):
            try:
                el = parte._element
            except Exception:
                continue
            if id(el) not in vistos:
                vistos.add(id(el))
                raices.append(el)
        return raices

    def cuerpo_cercano(self, ancla):
        """Párrafo de cuerpo más cercano a `ancla`: después y, si no, antes.
        Cuerpo = con texto, sin ser título, sin imagen y, si se puede, sin ser lista.
        """
        orden = [el for _b, el in self.bloques if _local(el) == "p" and id(el) not in self.borrados]
        hijos = list(self.doc.element.body.iterchildren())
        pos = hijos.index(ancla) if ancla in hijos else 0
        def bueno(p, con_listas):
            return (_texto_de(p).strip() and not self.est.es_titulo(p) and not _x(p, ".//w:drawing | .//w:pict")
                    and (con_listas or not _x(p, "./w:pPr/w:numPr")))
        despues = [p for p in orden if p in hijos and hijos.index(p) > pos]
        antes = [p for p in orden if p in hijos and hijos.index(p) < pos][::-1]
        for con_listas in (False, True):
            for p in despues + antes:
                if bueno(p, con_listas):
                    return p
        return None

    def parrafo_como(self, ref, texto: str):
        """Párrafo nuevo con el formato de `ref`, sin salto de sección ni de página.
        Sin `ref`, un párrafo Normal.
        """
        p = OxmlElement("w:p")
        if ref is not None:
            ppr = ref.find(qn("w:pPr"))
            if ppr is not None:
                ppr = copy.deepcopy(ppr)
                for hijo in [h for h in ppr if _local(h) in ("sectPr", "pageBreakBefore", "pPrChange")]:
                    ppr.remove(hijo)
                _sin_revisiones(ppr)  # Si no, el párrafo nuevo sale como revisión ajena.
                p.append(ppr)
        run = OxmlElement("w:r")
        primero = next((t for t in _trozos_de(ref) if _local(t) == "t" and (t.text or "").strip()), None) if ref is not None else None
        if primero is not None and _local(primero.getparent()) == "r":
            rpr = primero.getparent().find(qn("w:rPr"))
            if rpr is not None:
                rpr = copy.deepcopy(rpr)
                _sin_revisiones(rpr)
                run.append(rpr)
        run.append(OxmlElement("w:t"))
        p.append(run)
        _poner_texto(p, texto)
        return p


def _reemplazar(e: _Edicion, c: dict) -> str:
    buscar = _campo_texto(c, "buscar", maximo=1000)
    por = _campo_texto(c, "por", vacio=True)
    if buscar == por:
        # Un cambio que no altera el texto se rechaza: aceptarlo crearía una versión
        # idéntica que contaría como avance.
        raise _CambioInvalido(f"{_cita(buscar)} → {_cita(por)} no cambia nada: «por» es igual que «buscar».")
    en = c.get("en")
    doc_mod = _documentos()
    if en:
        raiz = e.bloque(en, "en")
        parrafos = [raiz] if _local(raiz) == "p" else _x(raiz, ".//w:p")
        alcance = f" en {en}"
    else:
        parrafos = [p for raiz in e.raices() for p in _x(raiz, ".//w:p")]
        alcance = " en el documento (cuerpo, tablas, cuadros de texto, encabezados y pies)"
    veces = copias = 0
    for p in parrafos:
        n = (_reemplazar_marcado(e, p, buscar, por) if e.rev is not None
             else doc_mod.reemplazar_en_trozos(_trozos_de(p), buscar, por))
        if n:
            # Un cuadro de texto de dibujo aparece dos veces (versión nueva y de reserva
            # para Word antiguo): se cambian ambas y se cuenta una sola.
            if _x(p, "ancestor::mc:Fallback"):
                copias += n
            else:
                veces += n
    if not veces and not copias:
        pista = ""
        aguja = buscar.lower()
        for p in parrafos:
            texto = _texto_de(p)
            i = texto.lower().find(aguja)
            if i >= 0:
                pista = (f" Está escrito {_cita(texto[i:i + len(buscar)])}: cópialo tal cual (distingue mayúsculas"
                         f" y tildes).")
                break
        if not pista and len(buscar) > 25:
            pista = " Si la frase cruza un tabulador, un salto o dos párrafos, busca solo la parte que cambia."
        raise _CambioInvalido(f"No encontré {_cita(buscar)}{alcance}.{pista}")
    veces = veces or copias
    return f"{_cita(buscar)} → {_cita(por)} ({veces} {'vez' if veces == 1 else 'veces'})" + e.sufijo()


def _cambiar_parrafo(e: _Edicion, c: dict) -> str:
    p = e.parrafo(c.get("id"))
    texto = _campo_texto(c, "texto", vacio=True)
    if e.rev is not None:
        # Como revisión, solo se marca lo que cambia, palabra a palabra.
        # Tachar el párrafo entero es ilegible y pierde la negrita de la etiqueta.
        _cambiar_texto_marcado(e, p, texto)
    else:
        _poner_texto(p, texto)
    return f"{c.get('id')}: {_cita(texto)}" + e.sufijo()


def _insertar_parrafo(e: _Edicion, c: dict) -> str:
    despues, antes = c.get("despues_de"), c.get("antes_de")
    if not despues and not antes:
        raise _CambioInvalido("Falta «despues_de» o «antes_de» (un id p.. o t..).")
    ancla = e.bloque(despues or antes, "despues_de" if despues else "antes_de", "pt")
    texto = _campo_texto(c, "texto")
    if c.get("estilo_de"):
        ref = e.parrafo(c["estilo_de"], "estilo_de")
        como = f"con el formato de {c['estilo_de']}"
    elif _local(ancla) == "p" and _texto_de(ancla).strip() and not e.est.es_titulo(ancla) \
            and not _x(ancla, ".//w:drawing | .//w:pict"):
        ref = ancla
        como = f"con el formato de {despues or antes}"
    else:
        # Tras un título, una tabla, una imagen o un párrafo vacío no se copia el ancla
        # (saldría otro título): se copia el párrafo de cuerpo más cercano.
        ref = e.cuerpo_cercano(ancla)
        como = (f"con el formato del párrafo de cuerpo {e.id_de.get(id(ref), '?')}" if ref is not None
                else "como párrafo Normal")
    nuevo = e.parrafo_como(ref, texto)
    if e.rev is not None:
        _marcar_insertado(e, nuevo)
    if despues:
        e.ultimo.get(id(ancla), ancla).addnext(nuevo)
        e.ultimo[id(ancla)] = nuevo
    else:
        ancla.addprevious(nuevo)
    return (f"párrafo nuevo {'después de ' + str(despues) if despues else 'antes de ' + str(antes)} {como}: "
            f"{_cita(texto)}" + e.sufijo())


def _borrar_parrafo(e: _Edicion, c: dict) -> str:
    p = e.parrafo(c.get("id"))
    if _x(p, "./w:pPr/w:sectPr"):
        raise _CambioInvalido(f"{c.get('id')} lleva un salto de sección: quitarlo cambiaría el diseño de las páginas "
                              f"(orientación, encabezados). Déjalo vacío con cambiar_parrafo y texto \"\".")
    siguiente = p.getnext()
    anterior = p.getprevious()
    if _local(anterior) == "tbl" and (siguiente is None or _local(siguiente) in ("sectPr", "tbl")):
        raise _CambioInvalido(f"{c.get('id')} separa una tabla del final o de otra tabla: Word necesita ese párrafo. "
                              f"Déjalo vacío con cambiar_parrafo y texto \"\".")
    imagen = bool(_x(p, ".//w:drawing | .//w:pict"))
    texto = _texto_de(p)
    if e.rev is not None:
        _marcar_parrafo_borrado(e, p)  # Tachado: se va al aceptar.
    else:
        p.getparent().remove(p)
    e.borrados.add(id(p))
    return (f"{c.get('id')} borrado" + (f": {_cita(texto)}" if texto.strip() else "")
            + (" (llevaba una imagen)" if imagen else "") + e.sufijo())


def _cambiar_celda(e: _Edicion, c: dict) -> str:
    tbl = e.tabla(c.get("tabla"))
    rejilla = _rejilla(tbl)
    f = _campo_entero(c, "fila", 1, max(len(rejilla), 1))
    col = _campo_entero(c, "columna", 1, max((len(x) for x in rejilla), default=1))
    texto = _campo_texto(c, "texto", vacio=True)
    tc = _celda_de_rejilla(rejilla, f - 1, col - 1)
    if tc is None:
        raise _CambioInvalido(f"En {c.get('tabla')} la fila {f} no tiene celda en la columna {col} (la fila es más corta).")
    if e.rev is not None:
        _texto_en_celda_marcado(e, tc, texto)
    else:
        _texto_en_celda(tc, texto)
    combinada = rejilla[f - 1][col - 1][0] != "tc"
    return f"{c.get('tabla')} f{f} c{col}: {_cita(texto)}" + (" (celda combinada)" if combinada else "") + e.sufijo()


def _texto_en_celda(tc, texto: str) -> None:
    parrafos = tc.findall(qn("w:p"))
    for p in parrafos[1:]:
        tc.remove(p)
    if parrafos:
        _poner_texto(parrafos[0], texto)
    else:
        p = OxmlElement("w:p")
        tc.append(p)
        _poner_texto(p, texto)


def _quitar_resalte(tr) -> None:
    """Una fila copiada del encabezado o del total, sin negrita, color ni fondo."""
    for rpr in _x(tr, ".//w:rPr"):
        for h in [h for h in rpr if _local(h) in ("b", "bCs", "color", "caps")]:
            rpr.remove(h)
    for shd in _x(tr, "./w:tc/w:tcPr/w:shd"):
        shd.getparent().remove(shd)


def _fondo_de_fila(tr):
    """El fondo que comparten todas las celdas de una fila (None = sin fondo), o «mixto»."""
    fondos = set()
    for tc in tr.findall(qn("w:tc")):
        shd = tc.find(f"{{{W_NS}}}tcPr/{{{W_NS}}}shd")
        fill = "" if shd is None or shd.get(qn("w:val")) == "nil" else (shd.get(qn("w:fill")) or "").upper()
        fondos.add(None if fill in ("", "AUTO") else fill)
    return fondos.pop() if len(fondos) == 1 else "mixto"


def _tabla_raya_sola(doc, tbl) -> bool:
    """Si el estilo de la tabla (o uno de su base) pinta bandas horizontales y `tblLook` no las apaga."""
    look = tbl.find(f"{{{W_NS}}}tblPr/{{{W_NS}}}tblLook")
    if look is not None:
        apagadas = look.get(qn("w:noHBand"))
        if apagadas is None:
            try:
                apagadas = "1" if int(look.get(qn("w:val")) or "0", 16) & 0x0200 else "0"
            except ValueError:
                apagadas = "0"
        if apagadas.lower() in ("1", "true", "on"):
            return False
    estilos = {s.get(qn("w:styleId")): s for s in doc.styles.element.findall(qn("w:style"))}
    sid, vistos = _x(tbl, "string(./w:tblPr/w:tblStyle/@w:val)"), set()
    while sid in estilos and sid not in vistos:
        vistos.add(sid)
        bandas = _x(estilos[sid], "./w:tblStylePr[@w:type='band1Horz' or @w:type='band2Horz']/w:tcPr/w:shd/@w:fill")
        if any(str(f).upper() not in ("", "AUTO") for f in bandas):
            return True
        sid = _x(estilos[sid], "string(./w:basedOn/@w:val)")
    return False


def _cabeceras_de(filas) -> set:
    """ids de las filas de encabezado: las marcadas para repetirse y, si no hay ninguna, la primera."""
    marcadas = {id(tr) for tr in filas if _x(tr, "./w:trPr/w:tblHeader")}
    return marcadas or ({id(filas[0])} if len(filas) > 1 else set())


def _datos_rayados(e: _Edicion, tbl, cabeceras: set, sin=None):
    """Devuelve (filas, fondos, sombras) si la tabla está rayada a mano; si no, None.

    Hacen falta 3 filas o más que alternen dos fondos. Las filas con borrado pendiente no
    cuentan.
    """
    datos = []
    for tr in tbl.findall(qn("w:tr")):
        if _x(tr, "./w:trPr/w:del"):
            continue
        if id(tr) in cabeceras:
            if datos:
                break
            continue
        if _es_total(tr):
            break
        datos.append(tr)
    viejas = [tr for tr in datos if tr is not sin]
    fondos = [_fondo_de_fila(tr) for tr in viejas]
    if (len(fondos) < 3 or "mixto" in fondos or fondos[0] == fondos[1]
            or any(f != fondos[i % 2] for i, f in enumerate(fondos))):
        return None
    if _tabla_raya_sola(e.doc, tbl) and any(_x(tr, "./w:tc[not(w:tcPr/w:shd)]") for tr in viejas):
        return None
    sombras = [viejas[p].find(f"{{{W_NS}}}tc/{{{W_NS}}}tcPr/{{{W_NS}}}shd") for p in (0, 1)]
    return datos, fondos, [None if s is None else copy.deepcopy(s) for s in sombras]


def _repintar_desde(datos, k: int, sombras, rev=None, nueva=None) -> None:
    """Pone a las filas de datos desde la `k` el fondo de su paridad; solo toca `tcPr/shd`.

    Con control de cambios, cada celda guarda `w:tcPrChange` para que el rayado vuelva al
    rechazar.
    """
    for i in range(k, len(datos)):
        for tc in datos[i].findall(qn("w:tc")):
            tcpr = tc.find(qn("w:tcPr"))
            if tcpr is None:
                tcpr = OxmlElement("w:tcPr")
                tc.insert(0, tcpr)
            antes = copy.deepcopy(tcpr) if rev is not None and datos[i] is not nueva else None
            for viejo in tcpr.findall(qn("w:shd")):
                tcpr.remove(viejo)
            if sombras[i % 2] is not None:
                _poner_hijo(tcpr, copy.deepcopy(sombras[i % 2]), _ORDEN_TCPR)
            if antes is not None and etree.tostring(antes) != etree.tostring(tcpr):
                _formato_de_celda_marcado(rev, tcpr, antes)


def _seguir_rayado(e: _Edicion, tbl, nueva, cabeceras: set) -> str:
    """Una fila nueva en una tabla rayada a mano toma el fondo de su paridad.

    Copiar la vecina repetiría su fondo; si entra en medio, las de debajo se repintan. Sin patrón
    claro no se toca nada.
    """
    rayada = _datos_rayados(e, tbl, cabeceras, sin=nueva)
    if rayada is None:
        return ""
    datos, fondos, sombras = rayada
    k = next((i for i, tr in enumerate(datos) if tr is nueva), None)
    if k is None:
        return ""
    _repintar_desde(datos, k, sombras, e.rev, nueva)
    nota = "sin fondo" if fondos[k % 2] is None else f"fondo {fondos[k % 2]}"
    debajo = len(datos) - k - 1
    return f" (sigue el rayado: {nota}" + (f"; {debajo} fila(s) de debajo repintadas" if debajo else "") + ")"


def _agregar_fila(e: _Edicion, c: dict) -> str:
    tid = c.get("tabla")
    tbl = e.tabla(tid)
    filas = tbl.findall(qn("w:tr"))
    if not filas:
        raise _CambioInvalido(f"La tabla {tid} no tiene filas que copiar.")
    valores = c.get("valores")
    if isinstance(valores, str):
        valores = [v.strip() for v in valores.split("|")]
    if not isinstance(valores, list) or not valores:
        raise _CambioInvalido("«valores» debe ser una lista con el texto de cada columna.")
    resalte = False
    cabeceras = _cabeceras_de(filas)
    if c.get("despues_de_fila") not in (None, ""):
        ref = filas[_campo_entero(c, "despues_de_fila", 1, len(filas)) - 1]
        modelo, donde = ref, f"después de la fila {c.get('despues_de_fila')}"
    else:
        # Se copia la última fila de datos, no la última de la tabla (casi siempre un total).
        fin = len(filas)
        while fin > 0 and _es_total(filas[fin - 1]):
            fin -= 1
        datos = [tr for tr in filas[:fin] if id(tr) not in cabeceras]
        if datos:
            ref = modelo = datos[-1]
            donde = "tras la última fila de datos" + (" (antes del total)" if fin < len(filas) else "")
        else:
            # Con solo encabezado y total, se copia uno sin su resalte.
            modelo = filas[fin] if fin < len(filas) else filas[-1]
            ref = filas[fin - 1] if fin > 0 else None
            resalte = True
            donde = "antes del total" if fin < len(filas) else "al final"
    nueva = copy.deepcopy(modelo)
    for vm in _x(nueva, "./w:tc/w:tcPr/w:vMerge"):
        vm.getparent().remove(vm)
    for marca in _x(nueva, "./w:trPr/w:tblHeader"):
        marca.getparent().remove(marca)
    if resalte:
        _quitar_resalte(nueva)
    _limpiar_copia(nueva, e.doc)
    columnas = sum(int(_x(tc, "string(./w:tcPr/w:gridSpan/@w:val)") or 1) for tc in nueva.findall(qn("w:tc")))
    antes = _x(nueva, "string(./w:trPr/w:gridBefore/@w:val)")
    columna = int(antes) if antes.isdigit() else 0
    if len(valores) > columnas + columna:
        raise _CambioInvalido(f"La fila de {tid} tiene {columnas} columnas y llegaron {len(valores)} valores.")
    for tc in nueva.findall(qn("w:tc")):
        valor = valores[columna] if columna < len(valores) and valores[columna] is not None else ""
        _texto_en_celda(tc, _de_vista(str(valor)))
        span = _x(tc, "string(./w:tcPr/w:gridSpan/@w:val)")
        columna += int(span) if span.isdigit() else 1
    if e.rev is not None:
        _marcar_insertado(e, nueva)
    if ref is None:
        filas[0].addprevious(nueva)
    else:
        e.vivas.append(ref)
        e.ultimo.get(id(ref), ref).addnext(nueva)
        e.ultimo[id(ref)] = nueva
    rayado = "" if resalte or id(modelo) in cabeceras or _es_total(modelo) else _seguir_rayado(e, tbl, nueva, cabeceras)
    return (f"fila nueva en {tid} {donde}: {_cita(' | '.join('' if v is None else str(v) for v in valores))}"
            + rayado + e.sufijo())


def _heredar_combinacion(tbl, tr) -> None:
    """Antes de quitar `tr`: si una celda suya abre una combinación vertical, la de abajo pasa a
    abrirla.
    """
    filas = tbl.findall(qn("w:tr"))
    f = next((i for i, x in enumerate(filas) if x is tr), None)
    if f is None or f + 1 >= len(filas):
        return
    rejilla = _rejilla(tbl)
    for k, entrada in enumerate(rejilla[f]):
        if entrada and entrada[0] == "tc" and k < len(rejilla[f + 1]) and rejilla[f + 1][k] \
                and rejilla[f + 1][k][0] == "cont":
            vm = rejilla[f + 1][k][1].find(f"{{{W_NS}}}tcPr/{{{W_NS}}}vMerge")
            if vm is not None:
                vm.set(qn("w:val"), "restart")


def _borrar_fila(e: _Edicion, c: dict) -> str:
    tid = c.get("tabla")
    tbl = e.tabla(tid)
    filas = tbl.findall(qn("w:tr"))
    if len(filas) <= 1:
        raise _CambioInvalido(f"La tabla {tid} tiene una sola fila: no se puede quitar (borra la tabla entera en Word).")
    f = _campo_entero(c, "fila", 1, len(filas))
    if e.rev is not None and _x(filas[f - 1], "./w:trPr/w:del"):
        raise _CambioInvalido(f"La fila {f} de {tid} ya está borrada con control de cambios (pendiente de aceptar).")
    # Con control de cambios no se toca la combinación: `_quitar_fila` la arregla al aceptar.
    if e.rev is None:
        _heredar_combinacion(tbl, filas[f - 1])
    texto = " | ".join(_texto_de_celda(tc) for tc in filas[f - 1].findall(qn("w:tc")))
    # En una tabla rayada a mano, al quitar una fila se corren las de debajo.
    # El patrón se mira antes, para no dejar dos seguidas del mismo color.
    sale = filas[f - 1]
    rayada = _datos_rayados(e, tbl, _cabeceras_de(filas))
    if e.rev is not None:
        _marcar_fila_borrada(e, sale)
    else:
        tbl.remove(sale)
    nota = ""
    if rayada is not None and any(tr is sale for tr in rayada[0]):
        datos, _fondos, sombras = rayada
        k = next(i for i, tr in enumerate(datos) if tr is sale)
        datos = datos[:k] + datos[k + 1:]
        if len(datos) - k > 0:
            _repintar_desde(datos, k, sombras, e.rev)
            nota = f" (el rayado sigue: {len(datos) - k} fila(s) de debajo repintadas)"
    return f"{tid}: fila {f} borrada ({_cita(texto)})" + nota + e.sufijo()


def _fila_con(modelo, valores, ncols, anchos_twips, doc):
    """Una fila nueva copiando el formato de `modelo` (sus celdas, repetidas o recortadas a `ncols`)."""
    tr = copy.deepcopy(modelo)
    for vm in _x(tr, ".//w:tcPr/w:vMerge | .//w:tcPr/w:gridSpan | ./w:trPr/w:gridBefore | ./w:trPr/w:gridAfter"):
        vm.getparent().remove(vm)
    _limpiar_copia(tr, doc)
    celdas = tr.findall(qn("w:tc"))
    for tc in celdas[ncols:]:
        tr.remove(tc)
    while len(tr.findall(qn("w:tc"))) < ncols:
        tr.findall(qn("w:tc"))[-1].addnext(copy.deepcopy(tr.findall(qn("w:tc"))[-1]))
    for i, tc in enumerate(tr.findall(qn("w:tc"))):
        tcpr = tc.find(qn("w:tcPr"))
        if tcpr is None:
            tcpr = OxmlElement("w:tcPr")
            tc.insert(0, tcpr)
        _poner_hijo(tcpr, _w("tcW", w=anchos_twips[i], type="dxa"), _ORDEN_TCPR)
        valor = valores[i] if i < len(valores) and valores[i] is not None else ""
        _texto_en_celda(tc, _de_vista(str(valor)))
    return tr


def _insertar_tabla(e: _Edicion, c: dict) -> str:
    filas = c.get("filas")
    if not isinstance(filas, list) or not filas or not all(isinstance(f, list) for f in filas):
        raise _CambioInvalido("«filas» debe ser una lista de filas, cada una una lista de textos (la primera es el encabezado).")
    despues, antes = c.get("despues_de"), c.get("antes_de")
    if not despues and not antes:
        raise _CambioInvalido("Falta «despues_de» o «antes_de» (un id p.. o t..).")
    ancla = e.bloque(despues or antes, "despues_de" if despues else "antes_de", "pt")
    ncols = max(len(f) for f in filas)
    con_cabecera = c.get("encabezado", True) is not False
    ref = e.tabla(c["estilo_de"], "estilo_de") if c.get("estilo_de") else next(
        (el for b, el in e.bloques if b[0] == "t" and id(el) not in e.borrados), None)
    if ref is not None:
        tabla = OxmlElement("w:tbl")
        tblpr = copy.deepcopy(ref.find(qn("w:tblPr"))) if ref.find(qn("w:tblPr")) is not None else OxmlElement("w:tblPr")
        for h in [h for h in tblpr if _local(h) in ("tblpPr", "tblOverlap", "tblCaption", "tblDescription")]:
            tblpr.remove(h)
        _sin_revisiones(tblpr)
        tabla.append(tblpr)
        total = sum(int(v) for v in _x(ref, "./w:tblGrid/w:gridCol/@w:w") if str(v).isdigit()) or 9000
        anchos = [total // ncols] * ncols
        grid = OxmlElement("w:tblGrid")
        for a in anchos:
            grid.append(_w("gridCol", w=a))
        tabla.append(grid)
        filas_ref = ref.findall(qn("w:tr"))
        datos_ref = [tr for tr in filas_ref[1:] if not _es_total(tr)] or filas_ref
        for i, valores in enumerate(filas):
            if i == 0 and con_cabecera:
                modelo = filas_ref[0]
            else:
                k = (i - (1 if con_cabecera else 0)) % min(len(datos_ref), 2)
                modelo = datos_ref[k]
            tr = _fila_con(modelo, valores, ncols, anchos, e.doc)
            if not (i == 0 and con_cabecera):
                for marca in _x(tr, "./w:trPr/w:tblHeader"):
                    marca.getparent().remove(marca)
            tabla.append(tr)
        como = f"con el formato de {e.id_de.get(id(ref), 'la primera tabla')}"
    else:
        t = e.doc.add_table(rows=len(filas), cols=ncols)
        try:
            t.style = e.doc.styles["Table Grid"]
        except KeyError:
            pass
        for i, valores in enumerate(filas):
            for j in range(ncols):
                celda = t.rows[i].cells[j]
                celda.text = str(valores[j]) if j < len(valores) and valores[j] is not None else ""
                if i == 0 and con_cabecera and celda.paragraphs[0].runs:
                    celda.paragraphs[0].runs[0].bold = True
        if con_cabecera:
            _fila_entera(t.rows[0], encabezado=True)
        tabla = t._tbl
        tabla.getparent().remove(tabla)
        como = "con bordes sencillos (el documento no tenía tablas que copiar)"
    if e.rev is not None:
        _marcar_insertado(e, tabla)

    def separador():
        # Con control de cambios, el separador se marca insertado: rechazar la tabla no deja línea
        # vacía.
        p = OxmlElement("w:p")
        if e.rev is not None:
            _marcar_insertado(e, p)
        return p

    if despues:
        punto = e.ultimo.get(id(ancla), ancla)
        if _local(punto) == "tbl":  # dos tablas pegadas Word las funde en una
            hueco = separador()
            punto.addnext(hueco)
            punto = hueco
        punto.addnext(tabla)
        e.ultimo[id(ancla)] = tabla
        if tabla.getnext() is not None and _local(tabla.getnext()) in ("tbl", "sectPr"):
            tabla.addnext(separador())
    else:
        ancla.addprevious(tabla)
        if _local(ancla) == "tbl":
            ancla.addprevious(separador())
        # Sin párrafo separador, la tabla queda pegada a la otra y Word las funde.
        previa = tabla.getprevious()
        if previa is not None and _local(previa) == "tbl":
            tabla.addprevious(separador())
    return (f"tabla nueva de {len(filas)}x{ncols} {'después de ' + str(despues) if despues else 'antes de ' + str(antes)} "
            f"{como}" + e.sufijo())


def _propiedades(e: _Edicion, c: dict) -> str:
    cp = e.doc.core_properties
    hechos = []
    for campo, atributo in (("titulo", "title"), ("autor", "author"), ("asunto", "subject")):
        if c.get(campo) is not None:
            setattr(cp, atributo, _campo_texto(c, campo, vacio=True, maximo=250))
            hechos.append(f"{campo} {_cita(str(c[campo]))}")
    if not hechos:
        raise _CambioInvalido("Indica «titulo», «autor» o «asunto».")
    return "propiedades: " + ", ".join(hechos)


# `w:date` va con la hora local y una «Z». No se escribe `w16du:dateUtc`: Word anterior a 365 no lo
# reconoce.

AUTOR_DE_REVISIONES = "Atlas"
_CONTENEDORES_DE_REVISION = ("ins", "del", "moveFrom", "moveTo")
_CAMBIOS_DE_FORMATO = ("rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "trPrChange", "tcPrChange",
                       "tblGridChange", "tblPrExChange", "numberingChange")
_CAMBIOS_DE_CELDA = ("cellIns", "cellDel", "cellMerge")
_XP_REVISIONES = " | ".join(".//w:" + n for n in _CONTENEDORES_DE_REVISION + _CAMBIOS_DE_FORMATO + _CAMBIOS_DE_CELDA)
_XP_MARCAS_DE_REVISION = (".//w:rPr/w:ins | .//w:rPr/w:del | .//w:rPr/w:moveFrom | .//w:rPr/w:moveTo"
                          " | .//w:trPr/w:ins | .//w:trPr/w:del | .//w:numPr/w:ins | "
                          + " | ".join(".//w:" + n for n in _CAMBIOS_DE_FORMATO + _CAMBIOS_DE_CELDA)
                          + " | .//w:moveFromRangeStart | .//w:moveFromRangeEnd | .//w:moveToRangeStart"
                            " | .//w:moveToRangeEnd")
_A_BORRADO = {"t": "delText", "instrText": "delInstrText"}
_DE_BORRADO = {"delText": "t", "delInstrText": "instrText"}


def _desenvolver(el) -> None:
    """Saca los hijos de `el` a su sitio y quita `el` (lo que hace aceptar una inserción)."""
    for h in list(el):
        el.addprevious(h)
    el.getparent().remove(el)


def _sin_revisiones(el) -> None:
    """Devuelve una copia aceptada y sin anclajes de comentarios: lo borrado se descarta y lo
    insertado queda como texto normal.
    """
    for d in _x(el, ".//w:del[not(parent::w:rPr or parent::w:trPr)] | .//w:moveFrom[not(parent::w:rPr)]"):
        if d.getparent() is not None:
            d.getparent().remove(d)
    for i in reversed(_x(el, ".//w:ins[not(parent::w:rPr or parent::w:trPr or parent::w:numPr)]"
                             " | .//w:moveTo[not(parent::w:rPr)]")):
        if i.getparent() is not None:
            _desenvolver(i)
    for m in _x(el, _XP_MARCAS_DE_REVISION + " | .//w:commentRangeStart | .//w:commentRangeEnd"):
        if m.getparent() is not None:
            m.getparent().remove(m)
    for ref in _x(el, ".//w:commentReference"):
        run = ref.getparent()
        run.remove(ref)
        if _local(run) == "r" and _run_vacio(run) and run.getparent() is not None:
            run.getparent().remove(run)


def _control_activado(doc) -> bool:
    """Indica si el control de cambios está activado (`w:settings/w:trackRevisions`).

    Lee el XML directamente: `doc.settings` crearía settings.xml si no existe.
    """
    try:
        parte = _parte_de(doc, RT.SETTINGS)
        raiz = getattr(parte, "_element", None) if parte is not None else None
        marca = raiz.find(qn("w:trackRevisions")) if raiz is not None else None
    except Exception:
        return False
    return marca is not None and str(marca.get(qn("w:val"), "true")).lower() not in ("0", "false", "off")


def _poner_control(doc, activar: bool) -> None:
    """Enciende o apaga el botón «Control de cambios» del archivo, como en Word."""
    if not activar and _parte_de(doc, RT.SETTINGS) is None:
        return
    ajustes = doc.settings.element
    for viejo in ajustes.findall(qn("w:trackRevisions")):
        ajustes.remove(viejo)
    if not activar:
        return
    previos = [h for h in ajustes if isinstance(h.tag, str) and h.tag.startswith("{%s}" % W_NS)
               and _local(h) in _ANTES_DE_TRACKREVISIONS]
    if previos:
        previos[-1].addnext(_w("trackRevisions"))
    else:
        ajustes.insert(0, _w("trackRevisions"))


def _fecha_de_revision() -> str:
    """Fecha de una revisión: la hora local con una «Z», como la escribe Word.

    Sin la zona del usuario se usa UTC, nunca la hora del servidor.
    """
    try:
        _documentos()  # deja la raíz del proyecto en sys.path
        from core.entorno import ahora_del_usuario
        ahora = ahora_del_usuario()
    except Exception:
        ahora = datetime.now(timezone.utc)
    return ahora.strftime("%Y-%m-%dT%H:%M:%SZ")


def _raices_xml(doc) -> list:
    """Raíz XML de cada parte de Word del paquete (cuerpo, encabezados, pies, notas, comentarios…),
    también las que python-docx no abre como XML.
    """
    raices = []
    try:
        partes = list(doc.part.package.iter_parts())
    except Exception:
        partes = [doc.part]
    for parte in partes:
        nombre = str(getattr(parte, "partname", ""))
        if not (nombre.startswith("/word/") and nombre.endswith(".xml")):
            continue
        raiz = getattr(parte, "_element", None)
        if raiz is None:
            try:
                raiz = etree.fromstring(parte.blob)
            except Exception:
                continue
        raices.append(raiz)
    return raices


def _mayor_id(doc) -> int:
    """El mayor `w:id` del paquete: los nuevos van detrás y no chocan con ninguno."""
    mayor = -1
    for raiz in _raices_xml(doc):
        for v in _x(raiz, "//@w:id"):
            v = str(v).strip()
            if v.isdigit():
                mayor = max(mayor, int(v))
    return mayor


class _Revisor:
    """Autor, fecha y numeración de las revisiones que escribe una edición."""

    def __init__(self, e, autor: str = AUTOR_DE_REVISIONES):
        self.e = e
        self.autor = autor
        self.fecha = e.fecha()
        # Ids de las inserciones de esta petición. Borrar lo insertado en la misma
        # petición lo quita sin tachar, como hace Word con los cambios propios.
        self.propias = set()

    def marca(self, etiqueta: str):
        return _w(etiqueta, id=self.e.nuevo_id(), author=self.autor, date=self.fecha)

    def insercion(self):
        ins = self.marca("ins")
        self.propias.add(ins.get(qn("w:id")))
        return ins

    def es_propia(self, el) -> bool:
        return el is not None and _local(el) == "ins" and el.get(qn("w:id")) in self.propias


def _autor_de(c: dict) -> str:
    return str(c.get("autor") or "").strip()[:60] or AUTOR_DE_REVISIONES


def _mapa(p) -> list:
    """[(trozo, desde, hasta)] del texto visible del párrafo: el mismo de `_texto_de`."""
    salida, pos = [], 0
    for n in _trozos_de(p):
        largo = len(n.text or "") if _local(n) == "t" else 1
        salida.append((n, pos, pos + largo))
        pos += largo
    return salida


def _partir_run(run, hijo):
    """Parte `run` justo antes de `hijo`; `hijo` y lo que le sigue pasan a un run nuevo, con el
    mismo formato. Devuelve ese run.
    """
    contenido = [h for h in run if _local(h) != "rPr"]
    if not contenido or contenido[0] is hijo:
        return run
    nuevo = OxmlElement("w:r")
    rpr = run.find(qn("w:rPr"))
    if rpr is not None:
        nuevo.append(copy.deepcopy(rpr))
    mover, h = [], hijo
    while h is not None:
        mover.append(h)
        h = h.getnext()
    for h in mover:
        nuevo.append(h)
    run.addnext(nuevo)
    return nuevo


def _corte(p, x: int) -> None:
    """Deja un límite de run en la posición visible `x` del párrafo (sin cambiar el texto)."""
    for n, a, b in _mapa(p):
        if b <= a:
            continue
        if a < x < b:
            texto = n.text or ""
            resto = OxmlElement("w:t")
            _escribir_t(resto, texto[x - a:])
            _escribir_t(n, texto[:x - a])
            n.addnext(resto)
            _partir_run(n.getparent(), resto)
            return
        if b == x and n.getnext() is not None:
            _partir_run(n.getparent(), n.getnext())
        elif a == x:
            _partir_run(n.getparent(), n)
            return


def _atomizar(run) -> list:
    """Un run por cada pieza de `run` (texto, tabulador, dibujo…), todos con su formato."""
    runs, contenido = [run], [h for h in run if _local(h) != "rPr"]
    for h in contenido[1:]:
        runs.append(_partir_run(runs[-1], h))
    return runs


def _marcar_runs_borrados(e, runs) -> list:
    """Envuelve cada run en un `w:del` (los seguidos comparten uno) con su texto como `w:delText`.

    Lo insertado en la misma petición se quita sin tachar. Devuelve los `w:del`, en orden.
    """
    dels, ultimo = [], None
    for r in runs:
        padre = r.getparent()
        if padre is None:
            continue
        if e.rev.es_propia(padre):
            padre.remove(r)
            if not len(padre) and padre.getparent() is not None:
                padre.getparent().remove(padre)
            continue
        for h in r:  # solo hijos directos: el texto de un cuadro es otro párrafo
            if _local(h) in _A_BORRADO:
                h.tag = qn("w:" + _A_BORRADO[_local(h)])
        if ultimo is not None and r.getprevious() is ultimo:
            ultimo.append(r)
            continue
        ultimo = e.rev.marca("del")
        r.addprevious(ultimo)
        ultimo.append(r)
        dels.append(ultimo)
    return dels


def _borrar_tramo(e, p, a: int, b: int):
    """Tacha el texto visible [a, b) del párrafo; lo que no es texto (un dibujo, un campo) se queda.

    Devuelve (formato del primer trozo, `w:del` tras el que va lo nuevo).
    """
    _corte(p, b)
    _corte(p, a)
    runs = []
    for n, x, y in _mapa(p):
        if y <= x or x < a or y > b:
            continue
        r = n.getparent()
        if sum(1 for h in r if _local(h) != "rPr") > 1:
            _atomizar(r)
            r = n.getparent()
        if not runs or runs[-1] is not r:
            runs.append(r)
    formato = runs[0].find(qn("w:rPr")) if runs else None
    formato = copy.deepcopy(formato) if formato is not None else None
    dels = _marcar_runs_borrados(e, runs)
    ancla = [d for d in dels if d.getparent() is dels[0].getparent()][-1] if dels else None
    return formato, ancla


def _run_de_texto(rpr, texto: str):
    """Un run con `texto` (\\t = tabulador, \\n = salto de línea) y una copia del formato `rpr`."""
    run = OxmlElement("w:r")
    if rpr is not None:
        rpr = copy.deepcopy(rpr)
        # El rPr de la marca de párrafo no vale en un run (CT_ParaRPr ≠ CT_RPr): se copia
        # sin sus marcas de revisión.
        for h in [h for h in rpr if _local(h) in _CONTENEDORES_DE_REVISION + ("rPrChange",)]:
            rpr.remove(h)
        if len(rpr):
            run.append(rpr)
    for i, linea in enumerate(texto.split("\n")):
        if i:
            run.append(OxmlElement("w:br"))
        for j, pieza in enumerate(linea.split("\t")):
            if j:
                run.append(OxmlElement("w:tab"))
            if pieza:
                t = OxmlElement("w:t")
                _escribir_t(t, pieza)
                run.append(t)
    return run


def _fuera_de_revision(e, el, despues: bool):
    """Devuelve (ancla, detrás) para meter algo junto a `el` sin quedar dentro de una revisión
    ajena.

    Si `el` vive en un `w:ins`/`w:del` ajeno, ese contenedor se parte en dos.
    """
    ancla, tras = el, despues
    padre = ancla.getparent()
    while padre is not None and _local(padre) in _CONTENEDORES_DE_REVISION:
        hermanos = list(padre)
        k = padre.index(ancla)
        resto = hermanos[k + 1:] if tras else hermanos[k:]
        copia = None
        if resto:
            copia = padre.makeelement(padre.tag, dict(padre.attrib))
            copia.set(qn("w:id"), str(e.nuevo_id()))
            if e.rev.es_propia(padre):
                e.rev.propias.add(copia.get(qn("w:id")))
            for h in resto:
                copia.append(h)
            padre.addnext(copia)
        if len(padre):
            ancla, tras = padre, True
        else:
            abuelo = padre.getparent()
            abuelo.remove(padre)
            ancla, tras = copia, False
        padre = ancla.getparent()
    return ancla, tras


def _insertar_tramo(e, p, a: int, texto: str, formato=None, ancla=None) -> None:
    """Mete `texto` como inserción en la posición visible `a`.

    El formato es el del texto de justo antes (como al teclear) o, tras un tramo tachado, el de
    ese tramo.
    """
    if ancla is not None:
        sitio, tras = _fuera_de_revision(e, ancla, True)
    else:
        _corte(p, a)
        visibles = [(n, x, y) for n, x, y in _mapa(p) if y > x]
        antes = [n for n, x, y in visibles if y == a]
        despues = [n for n, x, y in visibles if x == a]
        ref = antes[-1].getparent() if antes else (despues[0].getparent() if despues else None)
        if ref is not None:
            sitio, tras = _fuera_de_revision(e, ref, bool(antes))
            if formato is None:
                formato = ref.find(qn("w:rPr"))
        else:
            sitio, tras = None, True
            if formato is None:
                formato = p.find(qn("w:pPr") + "/" + qn("w:rPr"))  # En un párrafo vacío, el formato sale de su marca.
    ins = e.rev.insercion()
    ins.append(_run_de_texto(formato, texto))
    if sitio is None:
        p.append(ins)
    elif tras:
        sitio.addnext(ins)
    else:
        sitio.addprevious(ins)


def _cambio_marcado(e, p, a: int, b: int, pieza: str) -> None:
    formato = ancla = None
    if b > a:
        formato, ancla = _borrar_tramo(e, p, a, b)
    if pieza:
        _insertar_tramo(e, p, a, pieza, formato, ancla)


def _reemplazar_marcado(e, p, buscar: str, nuevo: str) -> int:
    """Como `reemplazar_en_trozos`, con control de cambios.

    Se busca igual que sin control. De cada coincidencia solo se tacha e inserta lo que difiere.
    """
    dm = _documentos()
    texto = _texto_de(p)
    donde, aguja = texto.translate(dm._IGUALES_AL_BUSCAR), buscar.translate(dm._IGUALES_AL_BUSCAR)
    coincidencias, i = [], donde.find(aguja) if aguja else -1
    while i >= 0:
        coincidencias.append(i)
        i = donde.find(aguja, i + len(aguja))
    # De la última a la primera: lo que se toca queda detrás de lo que falta por tocar.
    for inicio in reversed(coincidencias):
        for a, b, pieza in dm._tramos_que_cambian(texto[inicio:inicio + len(buscar)], nuevo):
            _cambio_marcado(e, p, inicio + a, inicio + b, pieza)
    return len(coincidencias)


def _cambiar_texto_marcado(e, p, nuevo: str) -> None:
    for a, b, pieza in _documentos()._tramos_que_cambian(_texto_de(p), nuevo):
        _cambio_marcado(e, p, a, b, pieza)


def _marca_de_parrafo(e, p, etiqueta: str) -> None:
    """La marca de párrafo de `p` como insertada (`ins`) o borrada (`del`)."""
    ppr = p.find(qn("w:pPr"))
    if ppr is None:
        ppr = OxmlElement("w:pPr")
        p.insert(0, ppr)
    rpr = ppr.find(qn("w:rPr"))
    if rpr is None:
        rpr = _poner_hijo(ppr, OxmlElement("w:rPr"), _ORDEN_PPR)
    _poner_hijo(rpr, e.rev.marca(etiqueta), _ORDEN_RPR_MARCA)


def _runs_del_parrafo(p) -> list:
    """Los runs de `p` que no están ya tachados (no los de un cuadro de texto que lleve dentro)."""
    salida = []
    for r in p.iter(qn("w:r")):
        q, vale = r.getparent(), True
        while q is not None and q is not p:
            if _local(q) in ("del", "moveFrom", "p", "r"):
                vale = False
                break
            q = q.getparent()
        if vale and q is p:
            salida.append(r)
    return salida


def _marcar_parrafo_borrado(e, p, marca: bool = True) -> None:
    _marcar_runs_borrados(e, _runs_del_parrafo(p))
    if marca:
        _marca_de_parrafo(e, p, "del")


def _trpr(tr):
    trpr = tr.find(qn("w:trPr"))
    if trpr is None:
        trpr = OxmlElement("w:trPr")
        previo = tr.find(qn("w:tblPrEx"))
        if previo is not None:
            previo.addnext(trpr)
        else:
            tr.insert(0, trpr)
    return trpr


_XP_PARRAFOS_DE_BLOQUE = ".//w:p[not(ancestor::w:txbxContent) and not(ancestor::mc:Fallback)]"


def _marcar_insertado(e, el) -> None:
    """Marca un párrafo, fila o tabla nueva como inserción: la fila entera (`w:trPr/w:ins`), cada
    marca de párrafo y su texto (`w:ins`).
    """
    for tr in ([el] if _local(el) == "tr" else _x(el, ".//w:tr")):
        _poner_hijo(_trpr(tr), e.rev.marca("ins"), _ORDEN_TRPR)
    for p in ([el] if _local(el) == "p" else _x(el, _XP_PARRAFOS_DE_BLOQUE)):
        _marca_de_parrafo(e, p, "ins")
        for caja in [p] + _x(p, "./w:hyperlink | ./w:smartTag | ./w:fldSimple | ./w:sdt/w:sdtContent"):
            grupo = []
            for h in list(caja) + [None]:
                if h is not None and _local(h) == "r":
                    grupo.append(h)
                    continue
                if grupo:
                    ins = e.rev.insercion()
                    grupo[0].addprevious(ins)
                    for r in grupo:
                        ins.append(r)
                    grupo = []


def _marcar_fila_borrada(e, tr) -> None:
    _poner_hijo(_trpr(tr), e.rev.marca("del"), _ORDEN_TRPR)
    for p in _x(tr, _XP_PARRAFOS_DE_BLOQUE):
        _marcar_parrafo_borrado(e, p)


def _texto_en_celda_marcado(e, tc, texto: str) -> None:
    """`_texto_en_celda` con control de cambios: el primer párrafo se corrige palabra a palabra y
    los demás se tachan.

    La última marca no se tacha: al aceptar, la celda queda en un párrafo.
    """
    parrafos = tc.findall(qn("w:p"))
    if not parrafos:
        p = OxmlElement("w:p")
        tc.append(p)
        parrafos = [p]
    _cambiar_texto_marcado(e, parrafos[0], texto)
    for q in parrafos[1:]:
        _marcar_parrafo_borrado(e, q, marca=False)
    for q in parrafos[:-1]:
        _marca_de_parrafo(e, q, "del")
    if len(parrafos) > 1:
        _formato_del_primero(e, parrafos[0], parrafos[-1])


def _formato_del_primero(e, primero, ultimo) -> None:
    """La marca que sobrevive (la del último párrafo) toma el formato del primero; el suyo queda en
    `w:pPrChange`.

    Así, al aceptar, la celda conserva el formato del primero.
    """
    fuera = ("rPr", "sectPr", "pPrChange")  # lo que no es CT_PPrBase: la marca es del último
    suyo, ppr = primero.find(qn("w:pPr")), ultimo.find(qn("w:pPr"))
    nuevo = [copy.deepcopy(h) for h in (suyo if suyo is not None else []) if _local(h) not in fuera]
    viejo = [h for h in (ppr if ppr is not None else []) if _local(h) not in fuera]
    if [etree.tostring(copy.deepcopy(h)) for h in viejo] == [etree.tostring(h) for h in nuevo]:
        return
    if ppr is None:
        ppr = OxmlElement("w:pPr")
        ultimo.insert(0, ppr)
    if ppr.find(qn("w:pPrChange")) is None:  # si ya guardaba uno, el original es ese
        guardado = OxmlElement("w:pPr")
        for h in viejo:
            guardado.append(copy.deepcopy(h))
        cambio = e.rev.marca("pPrChange")
        cambio.append(guardado)
        _poner_hijo(ppr, cambio, _ORDEN_PPR)
    for h in viejo:
        ppr.remove(h)
    for h in reversed(nuevo):
        ppr.insert(0, h)


def _formato_de_celda_marcado(rev, tcpr, antes) -> None:
    """Guarda en `tcPr` su formato de antes (`w:tcPrChange`): rechazar lo devuelve."""
    if tcpr.find(qn("w:tcPrChange")) is not None:  # ya guardaba uno: el original es ese
        return
    viejo = copy.deepcopy(antes)
    for h in [h for h in viejo if _local(h) in ("tcPrChange",) + _CAMBIOS_DE_CELDA]:
        viejo.remove(h)
    cambio = rev.marca("tcPrChange")
    cambio.append(viejo)
    _poner_hijo(tcpr, cambio, _ORDEN_TCPR)


def _control_de_cambios(e: _Edicion, c: dict) -> str:
    activar = c.get("activar", c.get("activo", True))
    if isinstance(activar, str):
        activar = activar.strip().lower() not in ("false", "no", "0", "off", "")
    activar = bool(activar)
    _poner_control(e.doc, activar)
    if not activar:
        e.rev = None
        return "control de cambios apagado: lo que sigue se cambia en limpio (las revisiones que ya hay siguen pendientes)"
    autor = _autor_de(c)
    previo = e.rev
    e.rev = _Revisor(e, autor)
    if previo is not None:
        e.rev.propias = previo.propias
    return (f"control de cambios activado: lo que sigue sale como revisiones de {autor}, y el archivo queda con el "
            f"control de cambios encendido (Word marcará también lo que cambie quien lo abra)")


# Aceptar o rechazar

def _clase_de_revision(el) -> str:
    nombre = _local(el)
    if nombre in _CAMBIOS_DE_FORMATO:
        return "formato"
    if nombre in _CAMBIOS_DE_CELDA:
        return "celda"
    padre = el.getparent()
    if _local(padre) == "rPr":
        return "marca" if _local(padre.getparent()) == "pPr" else "suelta"
    return {"trPr": "fila", "numPr": "numeracion"}.get(_local(padre), "texto")


def _restaurar_formato(cambio) -> None:
    """Rechazar un cambio de formato: vuelven las propiedades que guardaba."""
    padre = cambio.getparent()
    viejo = cambio[0] if len(cambio) else None
    nombre = _local(padre)
    delante = {"rPr": _CONTENEDORES_DE_REVISION, "sectPr": ("headerReference", "footerReference")}.get(nombre, ())
    detras = {"pPr": ("rPr", "sectPr"), "trPr": ("ins", "del"), "tcPr": _CAMBIOS_DE_CELDA}.get(nombre, ())
    primeros = [h for h in padre if _local(h) in delante]
    ultimos = [h for h in padre if _local(h) in detras]
    for h in list(padre):
        padre.remove(h)
    for h in primeros + (list(viejo) if viejo is not None else []) + ultimos:
        padre.append(h)


def _tiene_contenido(p) -> bool:
    return bool(_x(p, ".//w:t[string-length(.) > 0] | .//w:delText | .//w:tab[parent::w:r] | .//w:br | .//w:cr"
                      " | .//w:drawing | .//w:pict | .//w:object | .//w:sym | .//w:fldChar"
                      " | .//w:footnoteReference | .//w:endnoteReference"))


def _unir_parrafo(p) -> None:
    """Quita la marca de `p`: su contenido pasa al párrafo siguiente, con su formato.

    Sin párrafo detrás, uno vacío se quita salvo que haga falta (el último de una celda o el que
    separa una tabla del final).
    """
    padre = p.getparent()
    if padre is None:
        return
    ppr = p.find(qn("w:pPr"))
    if ppr is not None and ppr.find(qn("w:sectPr")) is not None:
        return  # un salto de sección no se une: pierde el diseño de páginas
    siguiente = p.getnext()
    if siguiente is not None and _local(siguiente) == "p":
        suyo = siguiente.find(qn("w:pPr"))
        pos = 0 if suyo is None else siguiente.index(suyo) + 1
        for h in [h for h in p if _local(h) != "pPr"]:
            siguiente.insert(pos, h)
            pos += 1
        padre.remove(p)
        return
    if _tiene_contenido(p) or (_local(padre) == "tc" and siguiente is None):
        return
    anterior = p.getprevious()
    if (anterior is not None and _local(anterior) == "tbl"
            and (siguiente is None or _local(siguiente) in ("sectPr", "tbl"))):
        return
    padre.remove(p)


def _quitar_fila(tr) -> None:
    tabla = tr.getparent()
    if tabla is None:
        return
    # Si la fila abría una combinación vertical, la de abajo pasa a abrirla; si no, Word la
    # fundiría con la de encima.
    if _local(tabla) == "tbl":
        _heredar_combinacion(tabla, tr)
    tabla.remove(tr)
    if _local(tabla) == "tbl" and tabla.find(qn("w:tr")) is None and tabla.getparent() is not None:
        tabla.getparent().remove(tabla)


def _dentro(el, raiz) -> bool:
    while el is not None:
        if el is raiz:
            return True
        el = el.getparent()
    return False


def _resolver_revisiones(e: _Edicion, c: dict, aceptar: bool) -> str:
    autor = str(c.get("autor") or "").strip()
    ids = c.get("ids", c.get("id"))
    if isinstance(ids, (str, int)):
        ids = [ids]
    if ids is not None and not isinstance(ids, list):
        raise _CambioInvalido("«ids» debe ser una lista de revisiones (revN, como las enseña abrir_documento).")
    quiero = ({re.sub(r"\D", "", str(i)) for i in ids} - {""}) if ids else None
    if ids and not quiero:
        raise _CambioInvalido("«ids» no trae ningún revN (los enseña abrir_documento).")
    if quiero:
        # La vista enseña un id por revisión, que puede ser varias marcas (un cambio, un
        # párrafo, una fila): pedir un id pide la revisión entera.
        for g in _revisiones_agrupadas(e.doc, e.bloques):
            if quiero & set(g[0]):
                quiero |= set(g[0])

    def vale(el) -> bool:
        if autor and (el.get(qn("w:author")) or "").strip().casefold() != autor.casefold():
            return False
        return quiero is None or (el.get(qn("w:id")) or "") in quiero

    hechas, autores, celdas, hay = 0, Counter(), 0, Counter()
    for raiz in e.raices():
        todas = _x(raiz, _XP_REVISIONES)
        hay.update(el.get(qn("w:author")) or "sin autor" for el in todas)
        marcas = []
        # De la última a la primera: lo de dentro (un borrado dentro de una inserción) se
        # resuelve antes que lo que lo contiene.
        for el in reversed([el for el in todas if vale(el)]):
            if not _dentro(el, raiz):
                continue
            clase, nombre, padre = _clase_de_revision(el), _local(el), el.getparent()
            if clase == "celda":
                celdas += 1
                continue
            hechas += 1
            autores[el.get(qn("w:author")) or "sin autor"] += 1
            queda = (nombre in ("ins", "moveTo")) == aceptar  # se acepta lo nuevo o se rechaza el borrado
            if clase == "formato":
                if aceptar or nombre == "numberingChange":
                    padre.remove(el)
                else:
                    _restaurar_formato(el)
            elif clase == "texto":
                if queda:
                    # Solo vuelven a texto los `w:delText` del `w:del` o `w:moveFrom` más cercano;
                    # `<w:del><w:r><w:t>` es corrupto para Word.
                    if nombre in ("del", "moveFrom"):
                        for h in list(el.iter(qn("w:delText"), qn("w:delInstrText"))):
                            q = h.getparent()
                            while q is not None and q is not el and _local(q) not in ("del", "moveFrom"):
                                q = q.getparent()
                            if q is el:
                                h.tag = qn("w:" + _DE_BORRADO[_local(h)])
                    _desenvolver(el)
                else:
                    padre.remove(el)
            elif clase == "fila":
                if queda:
                    padre.remove(el)
                else:
                    _quitar_fila(padre.getparent())
            elif clase == "numeracion":
                (padre.remove(el) if queda else padre.getparent().remove(padre))
            elif clase == "marca":
                padre.remove(el)
                if not queda:
                    marcas.append(padre.getparent().getparent())  # rPr → pPr → p
            else:
                padre.remove(el)
        for p in reversed(marcas):
            if _dentro(p, raiz):
                _unir_parrafo(p)
        for vacio in _x(raiz, ".//w:ins[not(*)][not(parent::w:rPr or parent::w:trPr or parent::w:numPr)]"
                              " | .//w:del[not(*)][not(parent::w:rPr or parent::w:trPr)]"):
            vacio.getparent().remove(vacio)
        if not _x(raiz, ".//w:moveFrom | .//w:moveTo"):
            for m in _x(raiz, ".//w:moveFromRangeStart | .//w:moveFromRangeEnd | .//w:moveToRangeStart"
                              " | .//w:moveToRangeEnd"):
                m.getparent().remove(m)
    e.olvidar_quitados()
    if not hechas and not celdas:
        if not hay:
            raise _CambioInvalido("El documento no tiene revisiones pendientes.")
        filtro = (f"de {_cita(autor)}" if autor else "") + (" con esos ids" if quiero else "")
        por_autor = Counter(g[1] for g in _revisiones_agrupadas(e.doc, e.bloques)) or hay  # como las cuenta la vista
        raise _CambioInvalido(f"Ninguna revisión {filtro.strip()}. Hay de: "
                              + ", ".join(f"{a} ({n})" for a, n in por_autor.most_common()) + ".")
    verbo = "aceptadas" if aceptar else "rechazadas"
    return (f"{hechas} marca(s) de revisión {verbo} (" + ", ".join(f"{a} {n}" for a, n in autores.most_common()) + ")"
            + (f"; {celdas} de celdas insertadas, borradas o combinadas quedan para hacerlas en Word" if celdas else ""))


def _aceptar_revisiones(e: _Edicion, c: dict) -> str:
    return _resolver_revisiones(e, c, True)


def _rechazar_revisiones(e: _Edicion, c: dict) -> str:
    return _resolver_revisiones(e, c, False)


# Revisiones que ya trae el documento, para la vista

def _donde(n, cuerpo, ids_bloque: dict) -> str:
    """El bloque del cuerpo donde está `n` (p6, t2 f3, c1); "" si no está en el cuerpo."""
    previo, actual = None, n
    while actual is not None and actual.getparent() is not cuerpo:
        previo, actual = actual, actual.getparent()
    if actual is None:
        return ""
    bid = ids_bloque.get(id(actual), "")
    if bid.startswith("t") and previo is not None and _local(previo) == "tr":
        filas = actual.findall(qn("w:tr"))
        return f"{bid} f{next(i for i, tr in enumerate(filas, 1) if tr is previo)}"
    return bid


def _texto_de_revision(el, borrado: bool) -> str:
    partes = []
    for n in el.iter(qn("w:delText") if borrado else qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")):
        nombre = _local(n)
        if nombre in ("t", "delText"):
            partes.append(n.text or "")
        elif _local(n.getparent()) == "r":
            partes.append("⇥" if nombre == "tab" else "↵")
    return "".join(partes)


_VISIBLE_EN_RUN = ("t", "tab", "br", "cr", "drawing", "pict", "object", "sym", "ptab", "noBreakHyphen",
                   "footnoteReference", "endnoteReference")


class _Tramos:
    """Posiciones de las revisiones en una parte, para saber si dos van seguidas.

    Un corte es texto visible sin revisión; dos revisiones van seguidas si no hay ningún corte
    entre ellas.
    """

    def __init__(self, raiz):
        self.nodos = list(raiz.iter())  # mantiene vivos los nodos para que sus id() no se reciclen
        self.orden = {n: i for i, n in enumerate(self.nodos)}
        cortes = []
        for n in self.nodos:
            nombre = _local(n)
            if nombre not in ("r", "p") or not self._a_la_vista(n, nombre == "r"):
                continue
            if nombre == "r":
                if any(_local(h) in _VISIBLE_EN_RUN and (_local(h) != "t" or h.text) for h in n):
                    cortes.append(self.orden[n])
            elif not _x(n, "./w:pPr/w:rPr/w:ins | ./w:pPr/w:rPr/w:del | ./w:pPr/w:rPr/w:moveFrom"
                           " | ./w:pPr/w:rPr/w:moveTo"):
                cortes.append(self.fin(n) + 0.5)
        self.cortes = sorted(cortes)

    @staticmethod
    def _a_la_vista(n, fuera_de_revision: bool) -> bool:
        q = n.getparent()
        while q is not None:
            nombre = _local(q)
            if nombre == "Fallback" or (fuera_de_revision and nombre in _CONTENEDORES_DE_REVISION):
                return False
            q = q.getparent()
        return True

    def fin(self, n) -> int:
        while len(n):
            n = n[-1]
        return self.orden[n]

    def tramo(self, el) -> tuple:
        """(desde, hasta) de una revisión: `w:ins`/`w:del` ocupan lo suyo; una marca de párrafo o su
        formato, el final del párrafo; un run, el run; una celda, fila o tabla, la entera.
        """
        if _clase_de_revision(el) == "texto":
            return self.orden[el], self.fin(el)
        q = el.getparent()
        while q is not None and _local(q) not in ("r", "p", "tc", "tr", "tbl"):
            q = q.getparent()
        if q is None:
            return self.orden[el], self.fin(el)
        if _local(q) == "p":
            return self.fin(q) + 0.5, self.fin(q) + 0.5
        return self.orden[q], self.fin(q) + (0 if _local(q) == "r" else 0.5)

    def seguidas(self, a: tuple, b: tuple) -> bool:
        if a[1] < b[0]:
            desde, hasta = a[1], b[0]
        elif b[1] < a[0]:
            desde, hasta = b[1], a[0]
        else:
            return True  # se tocan o una va dentro de la otra
        i = bisect.bisect_right(self.cortes, desde)
        return i >= len(self.cortes) or self.cortes[i] >= hasta


def _revisiones_agrupadas(doc, bloques) -> list:
    """Revisiones pendientes como las cuenta una persona: una por cambio, párrafo o fila, con sus
    `w:id`.

    Cada una es [ids, autor, tipo, dónde, texto, con marca, vista].
    """
    cuerpo = doc.element.body
    ids_bloque = {id(el): bid for bid, el in bloques}
    raices = [(cuerpo, "")]
    for n, etiqueta, parte, _ve in _partes_de_pagina(doc):
        try:
            raices.append((parte._element, f"{etiqueta} de la sección {n}"))
        except Exception:
            pass
    grupos, vistas = [], []
    for raiz, etiqueta in raices:
        if any(raiz is v for v in vistas):
            continue
        vistas.append(raiz)
        tramos = None
        for el in _x(raiz, _XP_REVISIONES):
            if _x(el, "ancestor::mc:Fallback"):
                continue
            clase, nombre = _clase_de_revision(el), _local(el)
            entra, marca, texto = nombre in ("ins", "moveTo"), clase == "marca", ""
            if clase in ("texto", "marca"):
                tipo = "inserción" if entra else "borrado"
                if clase == "texto":
                    texto = _texto_de_revision(el, not entra)
                    if nombre.startswith("move"):
                        tipo = "movido aquí" if entra else "movido desde aquí"
            elif clase == "fila":
                tr = el.getparent().getparent()
                tipo = "fila nueva" if entra else "fila borrada"
                texto = " | ".join(_texto_de_revision(tc, not entra) for tc in tr.findall(qn("w:tc")))
            else:
                tipo = "celdas" if clase == "celda" else "formato"
            autor = el.get(qn("w:author")) or "sin autor"
            donde = etiqueta or _donde(el, cuerpo, ids_bloque)
            rid = el.get(qn("w:id")) or "?"
            tramos = tramos or _Tramos(raiz)
            tramo = tramos.tramo(el)
            g = grupos[-1] if grupos else None
            # Cambios seguidos del mismo autor, sin texto visible entre medias, son una revisión,
            # como en Word. Lo de una fila nueva o borrada va con ella.
            if g is not None and g[1] == autor and g[3] == donde and g[6] is tramos:
                if (g[2], tipo) in (("fila nueva", "inserción"), ("fila borrada", "borrado")):
                    g[0].append(rid)
                    continue
                if g[2] == tipo and tramos.seguidas(g[7], tramo):
                    g[0].append(rid)
                    g[4] += texto
                    g[5] = g[5] or marca
                    g[7] = (min(g[7][0], tramo[0]), max(g[7][1], tramo[1]))
                    continue
            grupos.append([[rid], autor, tipo, donde, texto, marca, tramos, tramo])
    # Un borrado seguido de una inserción del mismo autor en el mismo sitio, pegados,
    # forman un cambio.
    juntos, sitio = [], None
    for rids, autor, tipo, donde, texto, marca, tramos, tramo in grupos:
        previo = juntos[-1] if juntos else None
        if (previo is not None and tipo == "inserción" and not marca and previo[2] == "borrado" and not previo[5]
                and previo[1] == autor and previo[3] == donde and sitio[0] is tramos
                and tramos.seguidas(sitio[1], tramo)):
            juntos[-1] = [previo[0] + rids, autor, "cambio", donde, texto, False,
                          f"{_cita(previo[4], 60)} → {_cita(texto, 60)}"]
            sitio = (tramos, (min(sitio[1][0], tramo[0]), max(sitio[1][1], tramo[1])))
            continue
        sitio = (tramos, tramo)
        visto = tipo
        if marca:  # Marca de párrafo: entra o sale un párrafo entero.
            visto = ({"inserción": "párrafo nuevo", "borrado": "párrafo borrado"} if texto.strip() else
                     {"inserción": "párrafo nuevo vacío", "borrado": "salto de párrafo borrado (se une al "
                                                                     "siguiente)"}).get(tipo, tipo)
        juntos.append([rids, autor, tipo, donde, texto, marca, (visto, _cita(texto, 100) if texto.strip() else "")])
    return juntos


def _lineas_de_revisiones(doc, bloques, tope: int = 25) -> tuple:
    """Líneas de las revisiones pendientes: quién, qué, dónde y su id.

    Pedir un id resuelve la revisión entera (`_resolver_revisiones`).
    """
    juntos = _revisiones_agrupadas(doc, bloques)
    if not juntos:
        return "", []
    autores = Counter(g[1] for g in juntos)
    resumen = (f"Revisiones pendientes: {len(juntos)} (" + ", ".join(f"{a} {n}" for a, n in autores.most_common())
               + "); el texto de los bloques se ve como quedaría al aceptarlas.")
    lineas = []
    for k, (rids, autor, tipo, donde, _crudo, _marca, mostrado) in enumerate(juntos):
        tipo, texto = mostrado if isinstance(mostrado, tuple) else (tipo, mostrado)
        if k >= tope:
            lineas.append(f"  … y {len(juntos) - tope} más (aceptar_revisiones o rechazar_revisiones las resuelven "
                          f"todas o por autor)")
            break
        lineas.append(f"  rev{rids[0]} {autor} · {tipo}" + (f" en {donde}" if donde else "")
                      + (f": {texto}" if texto else ""))
    return resumen, lineas


# «Resuelto» y las respuestas van en `commentsExtended.xml`, con el `w14:paraId` del último
# párrafo; las respuestas llevan `paraIdParent`.

_RT_COMENTARIOS_EXT = "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"
_RT_COMENTARIOS_IDS = "http://schemas.microsoft.com/office/2016/09/relationships/commentsIds"
_RT_COMENTARIOS_EXTENSIBLE = "http://schemas.microsoft.com/office/2018/08/relationships/commentsExtensible"
_CT_COMENTARIOS = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
_CT_COMENTARIOS_EXT = "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtended+xml"
_XML_COMENTARIOS = ('<w:comments xmlns:w="%s" xmlns:w14="%s" xmlns:mc="%s" mc:Ignorable="w14"/>'
                    % (W_NS, _NS["w14"], _NS["mc"]))
_XML_COMENTARIOS_EXT = '<w15:commentsEx xmlns:w15="%s" xmlns:mc="%s" mc:Ignorable="w15"/>' % (_NS["w15"], _NS["mc"])
_W14_PARAID = "{%s}paraId" % _NS["w14"]


def _q15(nombre: str) -> str:
    return "{%s}%s" % (_NS["w15"], nombre)


class _ParteXml:
    """Parte XML del paquete para leerla y cambiarla.

    Con python-docx 1.2 es un XmlPart (se guarda sola); con la 1.1, bytes.
    """

    def __init__(self, parte):
        self.parte = parte
        self.raiz = getattr(parte, "_element", None)
        self.cruda = self.raiz is None
        if self.cruda:
            self.raiz = etree.fromstring(parte.blob)

    def guardar(self) -> None:
        if self.cruda:
            self.parte._blob = etree.tostring(self.raiz, xml_declaration=True, encoding="UTF-8", standalone=True)


def _parte_de(doc, reltype: str):
    for rel in doc.part.rels.values():
        if rel.reltype == reltype and not rel.is_external:
            return rel.target_part
    return None


def _crear_parte(doc, nombre: str, tipo: str, xml: str, reltype: str):
    """Crea una parte XML nueva (`/word/<nombre>.xml`) con su relación desde el documento.

    El tipo entra solo en [Content_Types].xml al guardar.
    """
    from docx.opc.packuri import PackURI
    from docx.opc.part import XmlPart
    usados = {str(p.partname).lower() for p in doc.part.package.iter_parts()}
    ruta, k = f"/word/{nombre}.xml", 1
    while ruta.lower() in usados:
        k += 1
        ruta = f"/word/{nombre}{k}.xml"
    parte = XmlPart(PackURI(ruta), tipo, parse_xml(xml), doc.part.package)
    doc.part.relate_to(parte, reltype)
    return parte


class _Comentarios:
    """Los comentarios del documento: los lee para la vista y los cambia al editar."""

    def __init__(self, e=None, doc=None):
        self.e = e
        self.doc = doc if doc is not None else e.doc
        self._partes = {}
        self._estilos = None

    def _parte(self, reltype: str, nueva=None):
        if reltype not in self._partes:
            parte = _parte_de(self.doc, reltype)
            if parte is None:
                if nueva is None:
                    return None
                parte = _crear_parte(self.doc, *nueva, reltype=reltype)
            self._partes[reltype] = _ParteXml(parte)
        return self._partes[reltype].raiz

    def raiz(self, crear: bool = False):
        return self._parte(RT.COMMENTS, ("comments", _CT_COMENTARIOS, _XML_COMENTARIOS) if crear else None)

    def ext(self, crear: bool = False):
        return self._parte(_RT_COMENTARIOS_EXT,
                           ("commentsExtended", _CT_COMENTARIOS_EXT, _XML_COMENTARIOS_EXT) if crear else None)

    def guardar(self) -> None:
        for px in self._partes.values():
            px.guardar()

    def estilos(self) -> tuple:
        """Estilos del texto y de la marca: (texto, marca), o None si no los hay.

        Word los llama «annotation text» y «annotation reference» en cualquier idioma.
        """
        if self._estilos is None:
            texto = ref = None
            for st in self.doc.styles.element.findall(qn("w:style")):
                nombre = (_x(st, "string(./w:name/@w:val)") or "").strip().lower()
                if nombre == "annotation text":
                    texto = st.get(qn("w:styleId"))
                elif nombre == "annotation reference":
                    ref = st.get(qn("w:styleId"))
            self._estilos = (texto, ref)
        return self._estilos

    def comentario(self, cid: str):
        raiz = self.raiz()
        if raiz is None:
            return None
        return next((c for c in raiz.findall(qn("w:comment")) if c.get(qn("w:id")) == cid), None)

    def para_de(self, com, crear: bool = False) -> str:
        """El paraId del último párrafo del comentario (con el que lo nombra commentsExtended)."""
        parrafos = com.findall(qn("w:p"))
        if not parrafos:
            return ""
        valor = parrafos[-1].get(_W14_PARAID) or ""
        if not valor and crear and self.e is not None:
            valor = self.e.nuevo_para_id()
            parrafos[-1].set(_W14_PARAID, valor)
        return valor.upper()

    def entrada(self, para: str, crear: bool = False):
        ext = self.ext(crear=crear)
        if ext is None or not para:
            return None
        for ce in ext.findall(_q15("commentEx")):
            if (ce.get(_q15("paraId")) or "").upper() == para:
                return ce
        if not crear:
            return None
        ce = etree.SubElement(ext, _q15("commentEx"))
        ce.set(_q15("paraId"), para)
        ce.set(_q15("done"), "0")
        return ce

    def lista(self) -> list:
        raiz = self.raiz()
        if raiz is None:
            return []
        estado, ext = {}, self.ext()
        if ext is not None:
            for ce in ext.findall(_q15("commentEx")):
                estado[(ce.get(_q15("paraId")) or "").upper()] = (
                    ce.get(_q15("done")) in ("1", "true"), (ce.get(_q15("paraIdParent")) or "").upper())
        salida, por_para = [], {}
        for com in raiz.findall(qn("w:comment")):
            para = self.para_de(com)
            hecho, padre = estado.get(para, (False, ""))
            d = {"id": com.get(qn("w:id")) or "", "autor": com.get(qn("w:author")) or "sin autor",
                 "texto": " / ".join(t for t in (_texto_de(p).strip() for p in com.findall(qn("w:p"))) if t),
                 "hecho": hecho, "para": para, "padre_para": padre, "el": com}
            salida.append(d)
            if para:
                por_para[para] = d
        for d in salida:
            arriba = por_para.get(d["padre_para"])
            d["padre"] = arriba["id"] if arriba is not None and arriba is not d else ""
        return salida


def _anclas_de_comentarios(doc, bloques) -> dict:
    """{id: (bloque, texto que señala)} en una sola pasada por el cuerpo."""
    cuerpo = doc.element.body
    ids_bloque = {id(el): bid for bid, el in bloques}
    abiertos, salida = {}, {}
    for n in _x(cuerpo, ".//w:commentRangeStart | .//w:commentRangeEnd | .//w:commentReference"
                        " | .//w:t[not(ancestor::mc:Fallback)] | .//w:p[not(ancestor::mc:Fallback)]"):
        nombre = _local(n)
        if nombre in ("t", "p"):
            for k in abiertos:  # un párrafo nuevo (otra celda) se separa con « / »
                if nombre == "p" and abiertos[k] and not abiertos[k].endswith(" / "):
                    abiertos[k] += " / "
                elif nombre == "t" and len(abiertos[k]) < 200:
                    abiertos[k] += n.text or ""
            continue
        cid = n.get(qn("w:id")) or ""
        if nombre == "commentRangeStart":
            abiertos[cid] = ""
            salida.setdefault(cid, [_donde(n, cuerpo, ids_bloque), ""])
        elif nombre == "commentRangeEnd":
            if cid in abiertos:
                salida[cid][1] = abiertos.pop(cid)
        else:
            salida.setdefault(cid, [_donde(n, cuerpo, ids_bloque), ""])
    for cid, texto in abiertos.items():
        salida[cid][1] = texto
    return salida


def _lineas_de_comentarios(doc, bloques, tope: int = 15) -> tuple:
    """Resumen y líneas de los comentarios: quién, dónde, sobre qué, qué dice y su id."""
    lista = _Comentarios(doc=doc).lista()
    if not lista:
        return "", []
    anclas = _anclas_de_comentarios(doc, bloques)
    autores = Counter(d["autor"] for d in lista)
    resueltos = sum(1 for d in lista if d["hecho"])
    resumen = (f"Comentarios: {len(lista)} (" + ", ".join(f"{a} {n}" for a, n in autores.most_common()) + ")"
               + (f", {resueltos} resuelto(s)" if resueltos else "") + ".")
    ids = {d["id"] for d in lista}
    respuestas = {}
    for d in lista:
        if d["padre"] in ids:
            respuestas.setdefault(d["padre"], []).append(d)
    lineas, contados = [], 0
    for d in [d for d in lista if d["padre"] not in ids]:
        if contados >= tope:
            lineas.append(f"  … y {len(lista) - contados} más")
            break
        donde, sobre = anclas.get(d["id"], ("", ""))
        lineas.append(f"  com{d['id']} {d['autor']}" + (f" en {donde}" if donde else "")
                      + (f", sobre {_cita(sobre, 60)}" if sobre.strip() else "") + f": {_cita(d['texto'], 160)}"
                      + (" (resuelto)" if d["hecho"] else ""))
        contados += 1
        for r in respuestas.get(d["id"], []):
            lineas.append(f"    ↳ com{r['id']} {r['autor']}: {_cita(r['texto'], 120)}")
            contados += 1
    return resumen, lineas


def _run_de_referencia(e: _Edicion, cid: str):
    run = OxmlElement("w:r")
    estilo = e.notas.estilos()[1]
    if estilo:
        rpr = OxmlElement("w:rPr")
        rpr.append(_w("rStyle", val=estilo))
        run.append(rpr)
    run.append(_w("commentReference", id=cid))
    return run


def _nuevo_comentario(e: _Edicion, cid: str, texto: str, autor: str) -> str:
    """El comentario en comments.xml; devuelve el paraId de su último párrafo."""
    raiz = e.notas.raiz(crear=True)
    estilo_texto, estilo_ref = e.notas.estilos()
    com = etree.SubElement(raiz, qn("w:comment"))
    com.set(qn("w:id"), cid)
    com.set(qn("w:author"), autor)
    com.set(qn("w:date"), e.fecha())
    com.set(qn("w:initials"), "".join(t[0] for t in autor.split()[:3]).upper() or "A")
    para = ""
    for i, linea in enumerate(texto.split("\n")):
        p = etree.SubElement(com, qn("w:p"))
        para = e.nuevo_para_id()
        p.set(_W14_PARAID, para)
        if estilo_texto:
            etree.SubElement(p, qn("w:pPr")).append(_w("pStyle", val=estilo_texto))
        if i == 0:
            r = etree.SubElement(p, qn("w:r"))
            if estilo_ref:
                etree.SubElement(r, qn("w:rPr")).append(_w("rStyle", val=estilo_ref))
            r.append(OxmlElement("w:annotationRef"))
        if linea:
            p.append(_run_de_texto(None, linea))
    if e.notas.ext() is not None:  # Si hay commentsExtended, el comentario va también en él.
        e.notas.entrada(para, crear=True)
    return para


def _comentar(e: _Edicion, c: dict) -> str:
    texto = _campo_texto(c, "texto", maximo=4000)
    en, buscar = c.get("en"), c.get("buscar")
    if not en and not (isinstance(buscar, str) and buscar.strip()):
        raise _CambioInvalido("Falta «buscar» (el texto que señala el comentario) o «en» (p.., t.. o c..).")
    if en:
        bloque = e.bloque(en, "en")
        parrafos = [bloque] if _local(bloque) == "p" else _x(bloque, _XP_PARRAFOS_DE_BLOQUE)
        alcance = f" en {en}"
    else:
        hijos = [el for _b, el in e.bloques if id(el) not in e.borrados]
        parrafos = [p for el in hijos for p in ([el] if _local(el) == "p" else _x(el, _XP_PARRAFOS_DE_BLOQUE))]
        alcance = ""
    if not parrafos:
        raise _CambioInvalido(f"{en} no tiene párrafos donde anclar el comentario.")
    cid = str(e.nuevo_id())
    veces = 0
    if isinstance(buscar, str) and buscar.strip():
        buscar = _campo_texto(c, "buscar", maximo=1000)
        iguales = _documentos()._IGUALES_AL_BUSCAR
        aguja, sitio = buscar.translate(iguales), None
        for p in parrafos:
            hay = _texto_de(p).translate(iguales)
            if aguja in hay:
                veces += hay.count(aguja)
                sitio = sitio or (p, hay.find(aguja))
        if sitio is None:
            raise _CambioInvalido(f"No encontré {_cita(buscar)}{alcance} para anclar el comentario: cópialo tal como "
                                  f"lo enseña abrir_documento (distingue mayúsculas y tildes).")
        p, a = sitio
        _corte(p, a + len(buscar))
        _corte(p, a)
        dentro = [n for n, x, y in _mapa(p) if y > x and x >= a and y <= a + len(buscar)]
        dentro[0].getparent().addprevious(_w("commentRangeStart", id=cid))
        fin = _w("commentRangeEnd", id=cid)
        dentro[-1].getparent().addnext(fin)
        sobre = buscar
    else:
        inicio = _w("commentRangeStart", id=cid)
        ppr = parrafos[0].find(qn("w:pPr"))
        if ppr is not None:
            ppr.addnext(inicio)
        else:
            parrafos[0].insert(0, inicio)
        fin = _w("commentRangeEnd", id=cid)
        parrafos[-1].append(fin)
        sobre = " / ".join(t for t in (_texto_de(q).strip() for q in parrafos) if t)
    fin.addnext(_run_de_referencia(e, cid))
    _nuevo_comentario(e, cid, texto, _autor_de(c))
    return (f"comentario com{cid} sobre {_cita(sobre)}: {_cita(texto)}"
            + (f" (el texto aparece {veces} veces: comenté la primera; pon «en» para otra)" if veces > 1 else ""))


def _comentario_pedido(e: _Edicion, c: dict) -> tuple:
    cid = re.sub(r"\D", "", str(c.get("id") or ""))
    if not cid:
        raise _CambioInvalido("Falta «id»: el comN del comentario (lo enseña abrir_documento).")
    com = e.notas.comentario(cid)
    if com is None:
        hay = ", ".join("com" + d["id"] for d in e.notas.lista()) or "ninguno"
        raise _CambioInvalido(f"No existe el comentario com{cid}. Hay: {hay}.")
    return cid, com


def _responder_comentario(e: _Edicion, c: dict) -> str:
    cid, com = _comentario_pedido(e, c)
    texto = _campo_texto(c, "texto", maximo=4000)
    cuerpo = e.doc.element.body
    refs = _x(cuerpo, f".//w:commentReference[@w:id='{cid}']")
    if not refs:
        raise _CambioInvalido(f"com{cid} no está anclado en el cuerpo del documento: no lo puedo responder aquí.")
    padre_para = e.notas.para_de(com, crear=True)
    e.notas.entrada(padre_para, crear=True)  # Registra el padre antes que sus respuestas.
    nuevo = str(e.nuevo_id())
    # El anclaje de la respuesta abre tras el del comentario y cierra tras su referencia.
    ancla = refs[0].getparent()
    inicio = _x(cuerpo, f".//w:commentRangeStart[@w:id='{cid}']")
    if inicio:
        inicio[0].addnext(_w("commentRangeStart", id=nuevo))
        fin = _w("commentRangeEnd", id=nuevo)
        ancla.addnext(fin)
        ancla = fin
    ancla.addnext(_run_de_referencia(e, nuevo))
    para = _nuevo_comentario(e, nuevo, texto, _autor_de(c))
    e.notas.entrada(para, crear=True).set(_q15("paraIdParent"), padre_para)
    return f"respuesta com{nuevo} a com{cid}: {_cita(texto)}"


def _resolver_comentario(e: _Edicion, c: dict) -> str:
    cid, _com = _comentario_pedido(e, c)
    lista = e.notas.lista()
    d = next(x for x in lista if x["id"] == cid)
    raiz = d["padre"] or cid  # Resolver afecta al hilo entero, desde su raíz.
    hilo = [x for x in lista if x["id"] == raiz or x["padre"] == raiz]
    for x in hilo:
        e.notas.entrada(e.notas.para_de(x["el"], crear=True), crear=True).set(_q15("done"), "1")
    return f"com{raiz} resuelto" + (f" con sus {len(hilo) - 1} respuesta(s)" if len(hilo) > 1 else "")


def _borrar_comentario(e: _Edicion, c: dict) -> str:
    cid, com = _comentario_pedido(e, c)
    lista = e.notas.lista()
    quitar = {cid} | {x["id"] for x in lista if x["padre"] == cid}
    paras = {x["para"] for x in lista if x["id"] in quitar and x["para"]}
    texto = next((x["texto"] for x in lista if x["id"] == cid), "")
    raiz = e.notas.raiz()
    for x in lista:
        if x["id"] in quitar:
            raiz.remove(x["el"])
    for r in e.raices():
        for n in _x(r, ".//w:commentRangeStart | .//w:commentRangeEnd | .//w:commentReference"):
            if n.get(qn("w:id")) in quitar:
                padre = n.getparent()
                padre.remove(n)
                if _local(n) == "commentReference" and _local(padre) == "r" and _run_vacio(padre) \
                        and padre.getparent() is not None:
                    padre.getparent().remove(padre)
    # Entradas de commentsExtended de cada comentario (resuelto, ids duraderos), si las hay.
    ext = e.notas.ext()
    if ext is not None:
        for ce in list(ext):
            if (ce.get(_q15("paraId")) or "").upper() in paras:
                ext.remove(ce)
    duraderos = set()
    for reltype in (_RT_COMENTARIOS_IDS, _RT_COMENTARIOS_EXTENSIBLE):
        otra = e.notas._parte(reltype)
        if otra is None:
            continue
        for h in list(otra):
            if not isinstance(h.tag, str):
                continue
            datos = {k.rsplit("}", 1)[-1]: (v or "").upper() for k, v in h.attrib.items()}
            if datos.get("paraId") in paras or (reltype == _RT_COMENTARIOS_EXTENSIBLE
                                                and datos.get("durableId") in duraderos):
                duraderos.add(datos.get("durableId", ""))
                otra.remove(h)
    return (f"com{cid} borrado" + (f" con {len(quitar) - 1} respuesta(s)" if len(quitar) > 1 else "")
            + (f": {_cita(texto)}" if texto else ""))


# Se quita el formato a mano del cuerpo (letra, tamaño igual al del estilo; colores con tono, a la
# paleta del otro) para no tapar los estilos.

_V = "urn:schemas-microsoft-com:vml"
_NS_MARCA = dict(_NS, v=_V, o="urn:schemas-microsoft-com:office:office",
                 wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape")
_ORDEN_SECTPR = ("headerReference", "footerReference", "footnotePr", "endnotePr", "type", "pgSz", "pgMar",
                 "paperSrc", "pgBorders", "lnNumType", "pgNumType", "cols", "formProt", "vAlign", "noEndnote",
                 "titlePg", "textDirection", "bidi", "rtlGutter", "docGrid", "printerSettings", "sectPrChange")
_ORDEN_AJUSTES = _ANTES_DE_TRACKREVISIONS + (
    "trackRevisions", "doNotTrackMoves", "doNotTrackFormatting", "documentProtection", "autoFormatOverride",
    "styleLockTheme", "styleLockQFSet", "defaultTabStop", "autoHyphenation", "consecutiveHyphenLimit",
    "hyphenationZone", "doNotHyphenateCaps", "showEnvelope", "summaryLength", "clickAndTypeStyle",
    "defaultTableStyle", "evenAndOddHeaders", "bookFoldRevPrinting", "bookFoldPrinting", "bookFoldPrintingSheets",
    "drawingGridHorizontalSpacing", "drawingGridVerticalSpacing", "displayHorizontalDrawingGridEvery",
    "displayVerticalDrawingGridEvery", "doNotUseMarginsForDrawingGridOrigin", "drawingGridHorizontalOrigin",
    "drawingGridVerticalOrigin", "doNotShadeFormData", "noPunctuationKerning", "characterSpacingControl",
    "printTwoOnOne", "strictFirstAndLastChars", "noLineBreaksAfter", "noLineBreaksBefore", "savePreviewPicture",
    "doNotValidateAgainstSchema", "saveInvalidXml", "ignoreMixedContent", "alwaysShowPlaceholderText",
    "doNotDemarcateInvalidXml", "saveXmlDataOnly", "useXSLTWhenSaving", "saveThroughXslt", "showXMLTags",
    "alwaysMergeEmptyNamespace", "updateFields") + _TRAS_UPDATEFIELDS
# Partes del documento entero: no viajan con un encabezado o pie aunque cuelguen de él.
_PARTES_DEL_DOCUMENTO = {"officeDocument", "styles", "settings", "numbering", "theme", "fontTable", "webSettings",
                         "header", "footer", "footnotes", "endnotes", "comments", "glossaryDocument"}


def _generador_pptx():
    """Carga `herramientas.generador_pptx`; color, ruta de diseño y letras son los de una
    presentación.

    Funciona también si se ejecuta este fichero suelto.
    """
    try:
        from herramientas import generador_pptx
    except ImportError:
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if raiz not in sys.path:
            sys.path.insert(0, raiz)
        from herramientas import generador_pptx
    return generador_pptx


def _marcas_de_agua(raiz) -> list:
    """Marcas de agua de un encabezado: lista de (w:r o control que la envuelve, «texto «X»» /
    «imagen»).

    Pueden ser formas VML (`v:textpath`, `v:imagedata`) o un dibujo moderno.
    """
    fuera = []
    for nodo in etree.XPath(".//w:pict | .//w:drawing", namespaces=_NS_MARCA)(raiz):
        descripcion = ""
        if _local(nodo) == "pict":
            texto = etree.XPath("string(.//v:textpath/@string)", namespaces=_NS_MARCA)(nodo)
            ids = " ".join(etree.XPath(".//v:shape/@id", namespaces=_NS_MARCA)(nodo)).lower()
            if texto:
                descripcion = f"texto «{texto}»"
            elif etree.XPath(".//v:imagedata", namespaces=_NS_MARCA)(nodo) and (
                    "watermark" in ids or etree.XPath(".//v:imagedata/@gain", namespaces=_NS_MARCA)(nodo)):
                descripcion = "imagen"
        elif etree.XPath("./wp:anchor[@behindDoc='1']", namespaces=_NS_MARCA)(nodo):
            texto = "".join(etree.XPath(".//w:t/text()", namespaces=_NS_MARCA)(nodo)).strip()
            descripcion = f"texto «{texto}»" if texto else "imagen detrás del texto"
        if not descripcion:
            continue
        contenedor = next((a for a in nodo.iterancestors() if _local(a) == "r"), nodo)
        galeria = next((a for a in contenedor.iterancestors() if _local(a) == "sdt"
                        and "Watermark" in "".join(etree.XPath(".//w:docPartGallery/@w:val",
                                                               namespaces=_NS_MARCA)(a))), None)
        fuera.append((galeria if galeria is not None else contenedor, descripcion))
    return fuera


def _clonar_relacion_docx(padre, rId, rel, memo) -> None:
    """Pone en `padre` la relación `rel` de otro documento, con el mismo rId.

    La parte de destino se copia una vez; las del documento entero no viajan.
    """
    from docx.opc.part import PartFactory
    if rel.is_external:
        padre.rels.add_relationship(rel.reltype, rel.target_ref, rId, is_external=True)
        return
    original = rel.target_part
    if original in memo:
        padre.rels.add_relationship(rel.reltype, memo[original], rId)
        return
    paquete = padre.package
    plantilla = re.sub(r"(\d*)(\.[^./]+)$", r"%d\2", str(original.partname))
    if "%d" not in plantilla:
        plantilla += "%d"
    clon = PartFactory(paquete.next_partname(plantilla), original.content_type, rel.reltype, original.blob, paquete)
    memo[original] = clon
    padre.rels.add_relationship(rel.reltype, clon, rId)  # antes de bajar: next_partname solo ve lo alcanzable
    for sub_rId, sub in list(original.rels.items()):
        if sub.is_external or sub.reltype.rsplit("/", 1)[-1] not in _PARTES_DEL_DOCUMENTO:
            _clonar_relacion_docx(clon, sub_rId, sub, memo)


def _copiar_parte_de_pagina(doc_b, parte_a, reltype, memo):
    """Un encabezado o pie de A, copiado en B con sus imágenes. Devuelve el rId desde el documento de B."""
    from docx.opc.part import PartFactory
    paquete = doc_b.part.package
    nombre = "/word/header%d.xml" if reltype.endswith("/header") else "/word/footer%d.xml"
    nueva = PartFactory(paquete.next_partname(nombre), parte_a.content_type, reltype, parte_a.blob, paquete)
    rid = doc_b.part.relate_to(nueva, reltype)
    for sub_rId, sub in list(parte_a.rels.items()):
        if sub.is_external or sub.reltype.rsplit("/", 1)[-1] not in _PARTES_DEL_DOCUMENTO:
            _clonar_relacion_docx(nueva, sub_rId, sub, memo)
    return rid, nueva


def _rels_a_otra_parte(origen_parte, el, destino_parte, memo) -> None:
    """Las r:id/r:embed de un trozo copiado de `origen_parte`, relacionadas desde `destino_parte`."""
    for c in el.iter():
        if not isinstance(c.tag, str):
            continue
        for k, v in list(c.attrib.items()):
            if k.startswith("{%s}" % _NS["r"]) and v in origen_parte.rels:
                rel = origen_parte.rels[v]
                nuevo = f"rIdAtlas{len(destino_parte.rels) + 1}"
                while nuevo in destino_parte.rels:
                    nuevo += "x"
                _clonar_relacion_docx(destino_parte, nuevo, rel, memo)
                c.set(k, nuevo)


def _colores_docx(raices, factor=1.0, pesos=None):
    """Cuánto se usa cada color con tono: rellenos (sombreado de celda o párrafo) pesan 3 y el texto 1."""
    pesos = pesos if pesos is not None else Counter()
    for raiz in raices:
        for c in _x(raiz, ".//w:color/@w:val"):
            if re.fullmatch(r"[0-9A-Fa-f]{6}", c or ""):
                pesos[c.upper()] += 1 * factor
        for c in _x(raiz, ".//w:shd/@w:fill"):
            if re.fullmatch(r"[0-9A-Fa-f]{6}", c or ""):
                pesos[c.upper()] += 3 * factor
    return pesos


def _colores_de_estilos_usados(doc, pesos, factor) -> None:
    """Cuenta los colores de los estilos en uso, una vez por párrafo.

    Los estilos sin uso no cuentan: las plantillas traen colores de fábrica que nadie ve.
    """
    tema = _tema_de(doc)
    cuenta = Counter(_x(doc.element.body, ".//w:pPr/w:pStyle/@w:val"))
    for sid, veces in cuenta.items():
        try:
            color = _letra_de_estilo(doc, sid, tema)["color"]
        except Exception:
            color = None
        if color and re.fullmatch(r"[0-9A-Fa-f]{6}", color):
            pesos[color.upper()] += factor * veces


def _acentos_del_tema(doc) -> list:
    try:
        raiz = etree.fromstring(doc.part.part_related_by(RT.THEME).blob)
        return [_x(raiz, f"string(.//a:clrScheme/a:accent{i}/*/@val)") or None for i in range(1, 7)]
    except Exception:
        return []


def _limpiar_letras(rpr) -> bool:
    """Quita la letra escrita a mano de un w:rPr (no las de código ni símbolos). True si quitó algo."""
    rf = rpr.find(qn("w:rFonts")) if rpr is not None else None
    if rf is None or _generador_pptx()._letra_fija(rf.get(qn("w:ascii")) or rf.get(qn("w:hAnsi"))):
        return False
    quito = False
    for atributo in ("ascii", "hAnsi", "cs", "eastAsia", "asciiTheme", "hAnsiTheme", "cstheme", "eastAsiaTheme"):
        if rf.get(qn("w:" + atributo)) is not None:
            del rf.attrib[qn("w:" + atributo)]
            quito = True
    if not [k for k in rf.attrib if k != qn("w:hint")]:
        rpr.remove(rf)
    return quito


def _fusionar_estilos(doc_a, doc_b, partes_b, mapa) -> tuple:
    """Los estilos de B pasan a los de A, emparejados por nombre. Los que solo usa B se conservan,
    traducidos.

    Devuelve (nombres conservados, {id de B: id de A}, {ids conservados de B}).
    """
    raiz_a = copy.deepcopy(doc_a.styles.element)
    raiz_b = doc_b.styles.element
    def nombre(st):
        return (st.get(qn("w:type")), (_x(st, "string(./w:name/@w:val)") or "").strip().lower())
    por_id_a = {st.get(qn("w:styleId")): st for st in raiz_a.findall(qn("w:style"))}
    por_nombre_a = {nombre(st): st.get(qn("w:styleId")) for st in raiz_a.findall(qn("w:style"))}
    por_id_b = {st.get(qn("w:styleId")): st for st in raiz_b.findall(qn("w:style"))}
    pendientes = set()
    for raiz in partes_b:
        pendientes |= set(_x(raiz, ".//w:pStyle/@w:val | .//w:rStyle/@w:val | .//w:tblStyle/@w:val"))
    renombre, conservados, vistos, ids_b = {}, [], set(), set()
    while pendientes:
        sid = pendientes.pop()
        if sid in vistos:
            continue
        vistos.add(sid)
        st = por_id_b.get(sid)
        if st is None:
            continue
        clave = nombre(st)
        if clave in por_nombre_a:
            if por_nombre_a[clave] != sid:
                renombre[sid] = por_nombre_a[clave]
            continue
        if sid in por_id_a:
            continue
        copia = copy.deepcopy(st)
        for rpr in copia.iter(qn("w:rPr")):
            _limpiar_letras(rpr)
        for c in copia.iter(qn("w:color")):
            v = (c.get(qn("w:val")) or "").upper()
            if v in mapa:
                c.set(qn("w:val"), mapa[v])
        raiz_a.append(copia)
        conservados.append(_x(st, "string(./w:name/@w:val)") or sid)
        ids_b.add(sid)
        pendientes |= set(_x(st, "./w:basedOn/@w:val | ./w:next/@w:val | ./w:link/@w:val"))
    for st in raiz_a.findall(qn("w:style")):
        for ref in _x(st, "./w:basedOn | ./w:next | ./w:link"):
            if ref.get(qn("w:val")) in renombre:
                ref.set(qn("w:val"), renombre[ref.get(qn("w:val"))])
    doc_b.part._styles_part._element = raiz_a
    for raiz in partes_b:
        for el in _x(raiz, ".//w:pStyle | .//w:rStyle | .//w:tblStyle"):
            if el.get(qn("w:val")) in renombre:
                el.set(qn("w:val"), renombre[el.get(qn("w:val"))])
    return conservados, renombre, ids_b


def _numeracion_de_los_estilos(doc_a, doc_b, ids_b=frozenset()) -> None:
    """Copia a B la numeración de los estilos de A con número nuevo.

    Los estilos de `ids_b` conservan la numeración de B: reapuntarlos puede hacer desaparecer una
    lista de B.
    """
    estilos = doc_b.styles.element
    de_a = [st for st in estilos.findall(qn("w:style")) if st.get(qn("w:styleId")) not in ids_b]
    usados = sorted({v for st in de_a for v in _x(st, "./w:pPr/w:numPr/w:numId/@w:val")} - {"0"})
    if not usados:
        return
    try:
        num_a = doc_a.part.numbering_part.element
    except Exception:
        return
    num_b = doc_b.part.numbering_part.element
    abstractos = [int(v) for v in _x(num_b, "./w:abstractNum/@w:abstractNumId") if v.isdigit()]
    numeros = [int(v) for v in _x(num_b, "./w:num/@w:numId") if v.isdigit()]
    siguiente_abs, siguiente_num = max(abstractos or [0]) + 1, max(numeros or [0]) + 1
    nuevo = {}
    for viejo in usados:
        num = next(iter(_x(num_a, f"./w:num[@w:numId='{viejo}']")), None)
        if num is None:
            continue
        abs_id = _x(num, "string(./w:abstractNumId/@w:val)")
        abstracto = next(iter(_x(num_a, f"./w:abstractNum[@w:abstractNumId='{abs_id}']")), None)
        if abstracto is None:
            continue
        copia_abs = copy.deepcopy(abstracto)
        copia_abs.set(qn("w:abstractNumId"), str(siguiente_abs))
        primero_num = num_b.find(qn("w:num"))
        (primero_num.addprevious(copia_abs) if primero_num is not None else num_b.append(copia_abs))
        copia_num = copy.deepcopy(num)
        copia_num.set(qn("w:numId"), str(siguiente_num))
        copia_num.find(qn("w:abstractNumId")).set(qn("w:val"), str(siguiente_abs))
        limpieza = num_b.find(qn("w:numIdMacAtCleanup"))
        (limpieza.addprevious(copia_num) if limpieza is not None else num_b.append(copia_num))
        nuevo[viejo] = str(siguiente_num)
        siguiente_abs += 1
        siguiente_num += 1
    for n in [n for st in de_a for n in _x(st, "./w:pPr/w:numPr/w:numId")]:
        if n.get(qn("w:val")) in nuevo:
            n.set(qn("w:val"), nuevo[n.get(qn("w:val"))])


def _tamanos_de_b(doc_b, tema_b) -> tuple:
    """Devuelve ({styleId: pt con que escribe B}, id del cuerpo); llamar antes de cambiar los
    estilos.

    Un tamaño escrito a mano en casi todo el cuerpo de B cuenta como el del estilo.
    """
    cuerpo = _ids_de_cuerpo_y_titulos(doc_b).get("cuerpo") or "Normal"
    tamanos = {}
    for sid in set(_x(doc_b.element.body, ".//w:pStyle/@w:val")) | {cuerpo}:
        try:
            tamanos[sid] = _letra_de_estilo(doc_b, sid, tema_b)["tam"]
        except Exception:
            tamanos[sid] = None
    escritos = Counter()
    for p in _x(doc_b.element.body, ".//w:p[not(w:pPr/w:pStyle) or w:pPr/w:pStyle/@w:val='%s']" % cuerpo):
        for r in _x(p, "./w:r[w:t]"):
            escritos[_x(r, "string(./w:rPr/w:sz/@w:val)")] += 1
    if escritos:
        comun, veces = escritos.most_common(1)[0]
        if comun.isdigit() and veces >= 0.6 * sum(escritos.values()):
            tamanos[cuerpo] = int(comun) / 2
    return tamanos, cuerpo


def _asegurar_parrafo(raiz) -> None:
    """Un encabezado o pie necesita al menos un párrafo: quitar la marca de la galería (un w:sdt con
    su párrafo) podría dejarlo sin ninguno.
    """
    if not any(isinstance(h.tag, str) and _local(h) in ("p", "tbl", "sdt") for h in raiz):
        raiz.append(OxmlElement("w:p"))


def _poner_marca(raiz, marca) -> None:
    """Pone la marca de A en un encabezado de B, como Word: un control de bloque o un párrafo, al
    principio (dentro de un w:p sería XML inválido). Un w:r suelto va al final del primer párrafo
    (se crea si no hay).
    """
    contenido = marca.find(qn("w:sdtContent")) if _local(marca) == "sdt" else None
    if _local(marca) in ("p", "tbl") or (contenido is not None and contenido.find(qn("w:p")) is not None):
        raiz.insert(0, marca)
        return
    p = raiz.find(qn("w:p"))
    if p is None:
        p = OxmlElement("w:p")
        raiz.append(p)
    p.append(marca)


def _poner_marca_de_a(doc_a, doc_b, refs_a, memo):
    """Pone en los encabezados de B la marca de agua de A, quitando antes la de B.

    Devuelve (encabezados con la marca, si se quitó alguna de B), o None si A solo la lleva en un
    pie.
    """
    fuente = None
    for r in sorted((r for r in refs_a if _local(r) == "headerReference"),
                    key=lambda r: r.get(qn("w:type")) != "default"):
        parte_a = doc_a.part.related_parts[r.get(qn("r:id"))]
        if _marcas_de_agua(parte_a.element):
            fuente = parte_a
            break
    if fuente is None:
        return None
    quito = False
    for _n, _etiqueta, parte, _ve in _partes_de_pagina(doc_b):
        for el, _d in _marcas_de_agua(parte._element):
            if el.getparent() is not None:
                el.getparent().remove(el)
                quito = True
        _asegurar_parrafo(parte._element)
    # Crea los encabezados que Word muestra aunque B no los tenga:
    # sin ellos esas páginas no llevarían marca.
    seccion = doc_b.sections[0]
    seccion.header.is_linked_to_previous = False
    if seccion.different_first_page_header_footer:
        seccion.first_page_header.is_linked_to_previous = False
    if doc_b.settings.element.find(qn("w:evenAndOddHeaders")) is not None:
        seccion.even_page_header.is_linked_to_previous = False
    puestas, vistas = 0, []
    for _n, etiqueta, parte, _ve in _partes_de_pagina(doc_b):
        if not etiqueta.startswith("encabezado") or any(parte.part is v for v in vistas):
            continue
        vistas.append(parte.part)
        for el, _d in _marcas_de_agua(fuente.element):
            copia = copy.deepcopy(el)
            _rels_a_otra_parte(fuente, copia, parte.part, memo)
            _poner_marca(parte._element, copia)
        puestas += 1
    return puestas, quito


def _medidas_enteras(el) -> None:
    """Los atributos de medida con decimales de un w:pgSz / w:pgMar, redondeados a twips enteros."""
    if el is None:
        return
    for clave, valor in list(el.attrib.items()):
        if re.fullmatch(r"-?\d+\.\d*", valor or ""):
            el.set(clave, str(int(round(float(valor)))))


def _foto_del_paquete(doc) -> list:
    """Guarda lo que `aplicar_diseno_de` puede cambiar de cada parte (XML, bytes y relaciones).
    Sirve para restaurarlo si falla a medias.
    """
    foto = []
    for parte in list(doc.part.package.iter_parts()):
        raiz = getattr(parte, "_element", None)
        rels = parte.rels
        foto.append((parte, raiz, copy.deepcopy(raiz) if raiz is not None else getattr(parte, "_blob", None),
                     dict(rels), dict(getattr(rels, "_target_parts_by_rId", {}) or {})))
    return foto


def _igualar(vivo, foto) -> None:
    """Vuelve `vivo` al estado de `foto` sin reemplazar nodos que no cambiaron.
    Así `_Edicion` sigue apuntando a los nodos del documento.

    El texto va por el descriptor de lxml: `CT_P.text` no tiene setter.
    """
    if not isinstance(vivo.tag, str):  # Comentarios e instrucciones: sí admiten asignar `text`.
        vivo.text, vivo.tail = foto.text, foto.tail
        return
    for propiedad in (etree._Element.text, etree._Element.tail):
        if propiedad.__get__(vivo) != propiedad.__get__(foto):
            propiedad.__set__(vivo, propiedad.__get__(foto))
    if dict(vivo.attrib) != dict(foto.attrib):
        vivo.attrib.clear()
        vivo.attrib.update(foto.attrib)
    hijos, de_foto = list(vivo), list(foto)
    if len(hijos) == len(de_foto) and all(h.tag == f.tag for h, f in zip(hijos, de_foto)):
        for h, f in zip(hijos, de_foto):
            _igualar(h, f)
    else:
        vivo[:] = de_foto


def _volver_a_la_foto(foto) -> None:
    for parte, raiz, copia, rels, destinos in foto:
        if raiz is not None:
            parte._element = raiz  # vuelve a `raiz`: los estilos se sustituyen enteros
            _igualar(raiz, copia)
        elif copia is not None:
            parte._blob = copia
        parte.rels.clear()
        parte.rels.update(rels)
        if hasattr(parte.rels, "_target_parts_by_rId"):
            parte.rels._target_parts_by_rId.clear()
            parte.rels._target_parts_by_rId.update(destinos)


def _aplicar_diseno(e: _Edicion, c: dict) -> str:
    """Todo o nada: si el diseño falla a medias, se deshace entero, aunque otro cambio de la llamada
    haya salido bien.
    """
    foto = _foto_del_paquete(e.doc)
    try:
        return _vestir_con_diseno(e, c)
    except BaseException:
        try:
            _volver_a_la_foto(foto)
        except Exception as ex:  # Sin vuelta atrás completa, no se guarda nada a medias.
            e.sin_guardar = f"aplicar_diseno_de falló y no pude dejar el documento como estaba ({ex})"
        raise


def _vestir_con_diseno(e: _Edicion, c: dict) -> str:
    valor = next((c.get(k) for k in ("plantilla", "de", "desde", "ruta", "base", "archivo", "diseno")
                  if isinstance(c.get(k), str) and c.get(k).strip()), None)
    if not valor:
        raise _CambioInvalido("Falta «plantilla»: el Word (.docx o .dotx) cuyo diseño se aplica.")
    gp = _generador_pptx()
    try:
        ruta = gp._ruta_junto_a(getattr(e, "origen", ""), valor)
    except ValueError as ex:
        raise _CambioInvalido(f"{str(ex)[:1].upper()}{str(ex)[1:]}.") from None
    ext = os.path.splitext(ruta)[1].lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".pdf"):
        raise _CambioInvalido(f"«{valor}» es una imagen o un PDF: su diseño no se copia tal cual. Míralo y "
                              f"trasládalo a settings (theme_color, font_name…) o a un .docx base.")
    if ext not in (".docx", ".dotx"):
        raise _CambioInvalido(f"«{valor}» no es un Word (.docx o .dotx).")
    try:
        if ext == ".dotx":
            import shutil
            import tempfile
            carpeta = tempfile.mkdtemp(prefix="atlas_diseno_")
            try:
                doc_a = Document(_documentos().plantilla_a_documento(ruta, os.path.join(carpeta, "diseno.docx")))
            finally:
                shutil.rmtree(carpeta, ignore_errors=True)
        else:
            doc_a = Document(ruta)
    except Exception as ex:
        raise _CambioInvalido(f"No pude abrir «{valor}» como Word: {ex}") from None
    doc_b = e.doc
    encabezados = c.get("encabezados", True) not in (False, "false", "no", 0)
    con_marca = c.get("marca_de_agua", True) not in (False, "false", "no", 0)
    partes = []
    # Lee de B sus colores y los tamaños de sus estilos antes de tocar nada.
    tema_b = _tema_de(doc_b)
    tamanos_b, cuerpo_b = _tamanos_de_b(doc_b, tema_b)
    pesos_b = _colores_docx([doc_b.element.body])
    pesos_a = _colores_docx([doc_a.element.body])
    _colores_de_estilos_usados(doc_b, pesos_b, 1)
    _colores_de_estilos_usados(doc_a, pesos_a, 3)
    mapa = {k: v for k, v in gp._mapa_de_colores(pesos_b, pesos_a, _acentos_del_tema(doc_a)).items() if k != v}
    # Busca también en notas y encabezados los estilos que usa B.
    # Las notas son bytes en python-docx: van por `_ParteXml`, reescritas al final.
    raices_b, crudas = [doc_b.element], []
    de_b = ("numbering", "comments", "footnotes", "endnotes") + (() if encabezados else ("header", "footer"))
    for rel in list(doc_b.part.rels.values()):
        if not rel.is_external and rel.reltype.rsplit("/", 1)[-1] in de_b:
            # Los comentarios ya abiertos (por `comentar`) se cambian en su propio árbol,
            # que es el que se guarda.
            px = (e._notas._partes.get(rel.reltype) if e._notas is not None else None) or _ParteXml(rel.target_part)
            raices_b.append(px.raiz)
            if px.cruda:
                crudas.append(px)
    # Tema (letras y colores) de A.
    try:
        tema_a = doc_a.part.part_related_by(RT.THEME)
        try:
            doc_b.part.part_related_by(RT.THEME)._blob = tema_a.blob
        except KeyError:
            from docx.opc.part import Part
            from docx.opc.packuri import PackURI
            doc_b.part.relate_to(Part(PackURI("/word/theme/theme1.xml"), tema_a.content_type, tema_a.blob,
                                      doc_b.part.package), RT.THEME)
        partes.append(f"tema «{etree.fromstring(tema_a.blob).get('name') or '?'}»")
    except KeyError:
        pass
    # Estilos y la numeración que cuelga de ellos.
    conservados, _renombre, ids_b = _fusionar_estilos(doc_a, doc_b, raices_b, mapa)
    for px in crudas:
        px.guardar()
    _numeracion_de_los_estilos(doc_a, doc_b, ids_b)
    partes.append("estilos de A" + (f" (de B se conservan los que A no tiene: {', '.join(conservados[:5])})"
                                    if conservados else ""))
    # Ajustes que tocan la página.
    aj_a, aj_b = doc_a.settings.element, doc_b.settings.element
    # `evenAndOddHeaders` va con los encabezados: si no, se queda la de B (sin ella no se ven los
    # pares). Los márgenes simétricos sí se copian de A.
    for etiqueta in ("evenAndOddHeaders", "mirrorMargins", "gutterAtTop", "displayBackgroundShape"):
        if etiqueta == "evenAndOddHeaders" and not encabezados:
            continue
        de_a, de_b = aj_a.find(qn("w:" + etiqueta)), aj_b.find(qn("w:" + etiqueta))
        if de_a is None and de_b is not None:
            aj_b.remove(de_b)
        elif de_a is not None:
            _poner_hijo(aj_b, copy.deepcopy(de_a), _ORDEN_AJUSTES)
    fondo_a = doc_a.element.find(qn("w:background"))
    fondo_b = doc_b.element.find(qn("w:background"))
    if fondo_b is not None:
        doc_b.element.remove(fondo_b)
    if fondo_a is not None:
        doc_b.element.insert(0, copy.deepcopy(fondo_a))
        partes.append("color de página de A")
    # Los márgenes se copian en enteros: python-docx no lee decimales, como los de las plantillas
    # de Word.
    sect_a = copy.deepcopy(doc_a.sections[0]._sectPr)
    pgsz_a, pgmar_a = sect_a.find(qn("w:pgSz")), sect_a.find(qn("w:pgMar"))
    secciones_b = [s._sectPr for s in doc_b.sections]
    for medida in [pgsz_a, pgmar_a] + [x for s in secciones_b for x in (s.find(qn("w:pgSz")), s.find(qn("w:pgMar")))]:
        _medidas_enteras(medida)
    papel_antes = _describir_seccion(doc_b.sections[0])
    for sect in secciones_b:
        sz_b = sect.find(qn("w:pgSz"))
        apaisada_b = sz_b is not None and int(sz_b.get(qn("w:w"), 0) or 0) > int(sz_b.get(qn("w:h"), 0) or 0)
        if pgsz_a is not None:
            nuevo = copy.deepcopy(pgsz_a)
            w, h = sorted((int(nuevo.get(qn("w:w"), 0) or 0), int(nuevo.get(qn("w:h"), 0) or 0)))
            nuevo.set(qn("w:w"), str(h if apaisada_b else w))
            nuevo.set(qn("w:h"), str(w if apaisada_b else h))
            if apaisada_b:
                nuevo.set(qn("w:orient"), "landscape")
            elif nuevo.get(qn("w:orient")):
                del nuevo.attrib[qn("w:orient")]
            _poner_hijo(sect, nuevo, _ORDEN_SECTPR)
        if pgmar_a is not None:
            nuevo = copy.deepcopy(pgmar_a)
            apaisada_a = pgsz_a is not None and int(pgsz_a.get(qn("w:w"), 0) or 0) > int(pgsz_a.get(qn("w:h"), 0) or 0)
            if apaisada_b != apaisada_a:
                lados = {k: pgmar_a.get(qn("w:" + k)) for k in ("top", "right", "bottom", "left")}
                for destino, origen in (("top", "left"), ("right", "top"), ("bottom", "right"), ("left", "bottom")):
                    if lados[origen] is not None:
                        nuevo.set(qn("w:" + destino), lados[origen])
            _poner_hijo(sect, nuevo, _ORDEN_SECTPR)
        for viejo in sect.findall(qn("w:pgBorders")):
            sect.remove(viejo)
        if sect_a.find(qn("w:pgBorders")) is not None:
            _poner_hijo(sect, copy.deepcopy(sect_a.find(qn("w:pgBorders"))), _ORDEN_SECTPR)
    s0 = doc_b.sections[0]
    margenes = "/".join(f"{int(getattr(s0, m)) / 360000:.1f}".replace(".", ",")
                        for m in ("top_margin", "bottom_margin", "left_margin", "right_margin"))
    papel = _describir_seccion(s0)
    partes.append(f"página {papel}" + (f" (era {papel_antes})" if papel != papel_antes else "")
                  + f", márgenes {margenes} cm")
    memo = {}
    marcas_a = []
    refs_a = [r for r in sect_a if _local(r) in ("headerReference", "footerReference")]
    for r in refs_a:
        marcas_a += _marcas_de_agua(doc_a.part.related_parts[r.get(qn("r:id"))].element)
    quitados = []
    textos_viejos = []
    for _n, etiqueta, parte, _ve in _partes_de_pagina(doc_b):
        texto = " / ".join(t for t in (_texto_de(p).strip() for p in _x(parte._element, ".//w:p")) if t)
        if texto:
            textos_viejos.append(f"{etiqueta} «{_corto(texto, 50)}»")
        quitados += [d for _el, d in _marcas_de_agua(parte._element)]
    if encabezados:
        for sect in secciones_b:
            for r in [r for r in sect if _local(r) in ("headerReference", "footerReference")]:
                sect.remove(r)
            titulo = sect.find(qn("w:titlePg"))
            if titulo is not None:
                sect.remove(titulo)
        nuevas = []
        for r in refs_a:
            parte_a = doc_a.part.related_parts[r.get(qn("r:id"))]
            reltype = RT.HEADER if _local(r) == "headerReference" else RT.FOOTER
            rid, parte_nueva = _copiar_parte_de_pagina(doc_b, parte_a, reltype, memo)
            if not con_marca:
                for el, _d in _marcas_de_agua(parte_nueva.element):
                    if el.getparent() is not None:
                        el.getparent().remove(el)
                _asegurar_parrafo(parte_nueva.element)
            ref = copy.deepcopy(r)
            ref.set(qn("r:id"), rid)
            nuevas.append(ref)
        for ref in reversed(nuevas):
            secciones_b[0].insert(0, ref)
        if sect_a.find(qn("w:titlePg")) is not None:
            _poner_hijo(secciones_b[0], _w("titlePg"), _ORDEN_SECTPR)
        usados = set(_x(doc_b.element, ".//w:headerReference/@r:id | .//w:footerReference/@r:id"))
        for rid, rel in list(doc_b.part.rels.items()):
            if rel.reltype in (RT.HEADER, RT.FOOTER) and rid not in usados:
                doc_b.part.drop_rel(rid)
        textos_a = []
        for _n, etiqueta, parte, _ve in _partes_de_pagina(doc_b):
            texto = " / ".join(t for t in (_texto_de(p).strip() for p in _x(parte._element, ".//w:p")) if t)
            extra = [m for m, hay in (("logo o imagen", _x(parte._element, ".//w:drawing | .//w:pict")),
                                      ("número de página", _tiene_campo_pagina(parte._element))) if hay]
            textos_a.append(f"{etiqueta} «{_corto(texto, 50)}»" + (f" ({', '.join(extra)})" if extra else ""))
        partes.append("encabezados y pies de A: " + ("; ".join(textos_a) if textos_a else "A no tiene"))
        if textos_viejos:
            partes.append("los de B se fueron: " + "; ".join(textos_viejos[:3]))
        if marcas_a and con_marca:
            partes.append("marca de agua de A: " + ", ".join(sorted({d for _el, d in marcas_a})))
        quito_b = bool(quitados)
    elif con_marca and marcas_a:
        # Quita la de B y pone la de A en los encabezados normal, primera y pares.
        # Se busca en todos los headerReference de A, no solo en el primero.
        quito_b = _poner_marca_de_a(doc_a, doc_b, refs_a, memo)
        if quito_b is None:
            partes.append("la marca de agua de A va en un pie suyo y con «encabezados»: false no la copié")
            quito_b = False
        else:
            puestas, quito_b = quito_b
            partes.append(f"marca de agua de A ({', '.join(sorted({d for _el, d in marcas_a}))}) puesta en "
                          f"{puestas} encabezado(s) de B")
    else:
        quito_b = False
    if not marcas_a:
        partes.append("A no tiene marca de agua")
    if quitados and quito_b:
        partes.append("marca de agua de B quitada: " + ", ".join(sorted(set(quitados))))
    # Quita el formato a mano del cuerpo de B, que taparía los estilos de A.
    letras = colores = 0
    cuerpo = doc_b.element.body
    color_titulo_a = None
    try:
        ids_a = _ids_de_cuerpo_y_titulos(doc_a)
        color_titulo_a = _letra_de_estilo(doc_a, ids_a.get("título 1") or "Heading1", _tema_de(doc_a))["color"]
    except Exception:
        pass
    tam_cuerpo_b = tamanos_b.get(cuerpo_b) or 11.0
    for p in _x(cuerpo, ".//w:p"):
        sid = _x(p, "string(./w:pPr/w:pStyle/@w:val)") or None
        tam_estilo = tamanos_b.get(sid or cuerpo_b)
        trozos = [r for r in _x(p, "./w:r | ./w:hyperlink/w:r | ./w:ins/w:r") if _x(r, "string(.)").strip()]
        # Título a mano (todo en negrita y más grande que el cuerpo): usa la letra de títulos de A.
        a_mano = bool(trozos) and not (sid and re.search(r"(?i)heading|t[ií]tulo|title", sid)) and all(
            _x(r, "./w:rPr/w:b[not(@w:val='0' or @w:val='false')]") and
            int(_x(r, "string(./w:rPr/w:sz/@w:val)") or 0) / 2 >= tam_cuerpo_b * 1.2 for r in trozos)
        for r in _x(p, ".//w:r"):
            rpr = r.find(qn("w:rPr"))
            if rpr is None:
                continue
            if _limpiar_letras(rpr):
                letras += 1
            if a_mano and r in trozos:
                _poner_hijo(rpr, _w("rFonts", asciiTheme="majorHAnsi", hAnsiTheme="majorHAnsi"), _ORDEN_RPR)
            sz = rpr.find(qn("w:sz"))
            if sz is not None and tam_estilo and str(sz.get(qn("w:val"))) == str(int(round(tam_estilo * 2))):
                rpr.remove(sz)
                szcs = rpr.find(qn("w:szCs"))
                if szcs is not None:
                    rpr.remove(szcs)
            col = rpr.find(qn("w:color"))
            if col is not None and col.get(qn("w:themeColor")) is None:
                v = (col.get(qn("w:val")) or "").upper()
                if a_mano and color_titulo_a and r in trozos:
                    col.set(qn("w:val"), color_titulo_a)
                    colores += 1
                elif v in mapa:
                    col.set(qn("w:val"), mapa[v])
                    colores += 1
    for shd in _x(cuerpo, ".//w:shd"):
        v = (shd.get(qn("w:fill")) or "").upper()
        if v in mapa:
            shd.set(qn("w:fill"), mapa[v])
            colores += 1
    for borde in _x(cuerpo, ".//w:pBdr/* | .//w:tcBorders/* | .//w:tblBorders/*"):
        v = (borde.get(qn("w:color")) or "").upper()
        if v in mapa:
            borde.set(qn("w:color"), mapa[v])
    cab_a = _cabecera_de_la_base(doc_a.element.body)
    tablas = 0
    if cab_a:
        for tbl in _x(cuerpo, ".//w:tbl[not(ancestor::w:tbl)]"):
            filas = _x(tbl, "./w:tr")
            if len(filas) < 2:
                continue
            celdas = _x(filas[0], "./w:tc")
            if not [f for f in _x(filas[0], "./w:tc/w:tcPr/w:shd/@w:fill") if re.fullmatch(r"[0-9A-Fa-f]{6}", f)
                    and f.upper() != "FFFFFF"]:
                continue
            for tc in celdas:
                _poner_hijo(tc.get_or_add_tcPr(), _w("shd", val="clear", color="auto", fill=cab_a["fondo"]),
                            _ORDEN_TCPR)
                for r in _x(tc, ".//w:r"):
                    rpr = r.find(qn("w:rPr"))
                    if rpr is None:
                        rpr = OxmlElement("w:rPr")
                        r.insert(0, rpr)
                    _poner_hijo(rpr, _w("color", val=cab_a["letra"]), _ORDEN_RPR)
            tablas += 1
    if letras or colores or tablas:
        partes.append(f"formato a mano del texto de B: {letras} trozo(s) sin su letra propia (manda el estilo de A)"
                      + (f", {colores} color(es) a la paleta de A" if colores else "")
                      + (f", {tablas} cabecera(s) de tabla como la de A" if tablas else "")
                      + (": " + ", ".join(f"{k}→{v}" for k, v in list(mapa.items())[:4]) if mapa else ""))
    try:
        _declarar_letras(doc_b)
    except Exception:
        pass
    e.est = _Estilos(doc_b)
    diseno = _linea_de_diseno(doc_b)
    return (f"diseño de «{gp._nombre_de_plantilla(getattr(e, 'origen', ''), ruta)}» aplicado; el texto, las tablas y "
            f"las imágenes de este documento no cambiaron: " + "; ".join(partes) + (f". {diseno}" if diseno else ""))


# Word existente: gráficos, imágenes, encabezados, letra y bloques.

_TIPOS_DE_GRAFICO_DOCX = {
    "barras": "BAR_CLUSTERED", "barra": "BAR_CLUSTERED", "bar": "BAR_CLUSTERED",
    "columnas": "COLUMN_CLUSTERED", "columna": "COLUMN_CLUSTERED", "column": "COLUMN_CLUSTERED",
    "lineas": "LINE_MARKERS", "línea": "LINE_MARKERS", "líneas": "LINE_MARKERS", "linea": "LINE_MARKERS", "line": "LINE_MARKERS",
    "area": "AREA", "área": "AREA", "areas": "AREA",
    "circular": "PIE", "tarta": "PIE", "pastel": "PIE", "pie": "PIE", "torta": "PIE",
    "anillo": "DOUGHNUT", "dona": "DOUGHNUT", "doughnut": "DOUGHNUT",
}
_NS_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_NS_R_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _c(nombre):
    return "{%s}%s" % (_NS_C, nombre)


def _xml_y_libro_de_grafico(spec: dict):
    """Devuelve (raíz lxml del chartSpace, bytes del libro .xlsx, es_circular) para un gráfico de
    categorías. Lo escribe python-pptx; la leyenda va abajo solo si hace falta.
    """
    from pptx.chart.data import CategoryChartData
    from pptx.chart.xmlwriter import ChartXmlWriter
    from pptx.enum.chart import XL_CHART_TYPE
    tipo = str(spec.get("tipo") or spec.get("type") or "columnas").strip().lower()
    nombre = _TIPOS_DE_GRAFICO_DOCX.get(tipo)
    if nombre is None:
        raise _CambioInvalido("tipo de gráfico «%s»: barras, columnas, lineas, area, circular o anillo" % tipo)
    categorias = spec.get("categorias") or spec.get("categorías") or spec.get("categories")
    series = spec.get("series")
    if not isinstance(categorias, list) or not categorias:
        raise _CambioInvalido("un gráfico lleva «categorias» (lista) y «series» ([{\"nombre\", \"valores\"}])")
    if isinstance(series, dict):
        series = [series]
    if not isinstance(series, list) or not series:
        raise _CambioInvalido("«series» va como [{\"nombre\": \"2026\", \"valores\": [1, 2, 3]}]")
    datos = CategoryChartData()
    datos.categories = [str(c) for c in categorias]
    for k, serie in enumerate(series, 1):
        if not isinstance(serie, dict):
            raise _CambioInvalido("cada serie es {\"nombre\", \"valores\"}")
        valores = serie.get("valores") or serie.get("values") or []
        if len(valores) != len(categorias):
            raise _CambioInvalido("la serie «%s» trae %d valores y hay %d categorías" % (
                serie.get("nombre", k), len(valores), len(categorias)))
        limpios = []
        for v in valores:
            try:
                limpios.append(None if v in (None, "") else float(str(v).replace(",", ".")))
            except ValueError:
                raise _CambioInvalido("el valor «%s» de la serie «%s» no es un número" % (v, serie.get("nombre", k)))
        datos.add_series(str(serie.get("nombre") or serie.get("name") or "Serie %d" % k), limpios)
    raiz = etree.fromstring(ChartXmlWriter(getattr(XL_CHART_TYPE, nombre), datos).xml.encode("utf-8"))
    circular = nombre in ("PIE", "DOUGHNUT")
    area_trazado = raiz.find(".//" + _c("plotArea"))
    tipo_el = next((h for h in area_trazado if etree.QName(h).localname.endswith("Chart")), None)
    if tipo_el is not None:
        # Etiquetas de datos: el valor en cada barra o punto; el porcentaje en cada porción.
        dl = etree.Element(_c("dLbls"))
        if nombre == "PIE":
            # Solo el gráfico circular admite `dLblPos`: en un anillo, Word rechaza
            # el documento entero.
            etree.SubElement(dl, _c("dLblPos")).set("val", "bestFit")
        for campo, valor in (("showLegendKey", "0"), ("showVal", "0" if circular else "1"), ("showCatName", "0"),
                             ("showSerName", "0"), ("showPercent", "1" if circular else "0"), ("showBubbleSize", "0")):
            etree.SubElement(dl, _c(campo)).set("val", valor)
        ultima_serie = None
        for h in tipo_el:
            if etree.QName(h).localname == "ser":
                ultima_serie = h
        if ultima_serie is not None:
            ultima_serie.addnext(dl)
        viejo = [h for h in tipo_el if etree.QName(h).localname == "dLbls" and h is not dl]
        for h in viejo:
            tipo_el.remove(h)
        if not circular:
            for gap in tipo_el.findall(_c("gapWidth")):
                gap.set("val", "60")
    for eje in area_trazado.findall(_c("valAx")):
        for rejilla in eje.findall(_c("majorGridlines")):
            eje.remove(rejilla)
        if not circular and nombre in ("BAR_CLUSTERED", "COLUMN_CLUSTERED"):
            borrar = eje.find(_c("delete"))
            if borrar is not None:
                borrar.set("val", "1")        # el valor ya va en cada barra
    grafico_el = raiz.find(_c("chart"))
    if grafico_el is not None:
        # Sin título automático: Word pondría el nombre de la serie.
        # El título va en la leyenda del documento.
        auto = grafico_el.find(_c("autoTitleDeleted"))
        if auto is None:
            auto = etree.Element(_c("autoTitleDeleted"))
            grafico_el.insert(0, auto)
        auto.set("val", "1")
    leyenda = grafico_el.find(_c("legend")) if grafico_el is not None else None
    if leyenda is not None:
        if circular or len(series) > 1:
            pos = leyenda.find(_c("legendPos"))
            if pos is None:
                pos = etree.SubElement(leyenda, _c("legendPos"))
                leyenda.insert(0, pos)
            pos.set("val", "b")
        else:
            grafico_el.remove(leyenda)
    return raiz, datos.xlsx_blob, circular


def _poner_grafico_en(doc, parrafo, spec: dict, ancho: int, alto: int) -> str:
    """Un gráfico nativo de Word dentro de `parrafo` (python-docx), de `ancho`×`alto` EMU."""
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    raiz, libro, _circular = _xml_y_libro_de_grafico(spec)
    paquete = doc.part.package
    usados = {str(p.partname) for p in paquete.iter_parts()}
    n = 1
    while "/word/charts/chart%d.xml" % n in usados or "/word/embeddings/Microsoft_Excel_Sheet%d.xlsx" % n in usados:
        n += 1
    parte_libro = Part(PackURI("/word/embeddings/Microsoft_Excel_Sheet%d.xlsx" % n),
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", libro, paquete)
    parte_grafico = Part(PackURI("/word/charts/chart%d.xml" % n),
                         "application/vnd.openxmlformats-officedocument.drawingml.chart+xml", b"", paquete)
    rid_libro = parte_grafico.relate_to(parte_libro, RT.PACKAGE)
    externo = etree.SubElement(raiz, _c("externalData"))
    externo.set("{%s}id" % _NS_R_REL, rid_libro)
    etree.SubElement(externo, _c("autoUpdate")).set("val", "0")
    for tarde in ("printSettings", "userShapes"):
        for h in raiz.findall(_c(tarde)):
            raiz.remove(h)
            raiz.append(h)
    parte_grafico._blob = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", standalone=True)
    rid = doc.part.relate_to(parte_grafico, RT.CHART)
    ids = [int(v) for v in doc.element.xpath("//wp:docPr/@id") if str(v).isdigit()]
    doc_id = max(ids or [0]) + 1
    run = parrafo.add_run()
    run._r.append(parse_xml(
        '<w:drawing %s><wp:inline distT="0" distB="0" distL="0" distR="0">'
        '<wp:extent cx="%d" cy="%d"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
        '<wp:docPr id="%d" name="Gráfico %d"/><wp:cNvGraphicFramePr/>'
        '<a:graphic xmlns:a="%s"><a:graphicData uri="%s"><c:chart xmlns:c="%s" xmlns:r="%s" r:id="%s"/>'
        '</a:graphicData></a:graphic></wp:inline></w:drawing>'
        % (nsdecls("w", "wp"), ancho, alto, doc_id, n, _NS_A, _NS_C, _NS_C, _NS_R_REL, rid)))
    return "d%d" % n


def _bloque_grafico(lz: _Lienzo, el: dict) -> None:
    """Dibuja el bloque `chart` (alias `grafico`).
    Campos: tipo, categorias, series, titulo/caption, width_cm, height_cm.
    Con APA, «Figura N» va arriba.
    """
    util = lz.ancho_util()
    ancho = int(Cm(float(el["width_cm"]))) if el.get("width_cm") else min(int(Cm(15)), util)
    ancho = min(ancho, util)
    alto = int(Cm(float(el["height_cm"]))) if el.get("height_cm") else int(ancho * 0.56)
    titulo = el.get("caption") or el.get("titulo") or el.get("título") or el.get("title")
    if titulo and lz.preset["numerar_leyendas"]:
        lz.n_figuras += 1
        _leyenda_numerada(lz, "Figura", lz.n_figuras, titulo)
        titulo = None
    p = _parrafo(lz)
    _alinear(p, el.get("align", "center"))
    p.paragraph_format.space_before = Pt(6)
    try:
        _poner_grafico_en(lz.doc, p, el, ancho, alto)
    except _CambioInvalido as e:
        raise ValueError("Bloque «chart»: %s" % e) from None
    if titulo:
        p.paragraph_format.keep_with_next = True
        cap = _parrafo(lz, lz.estilo("Caption"))
        _alinear(cap, el.get("align", "center"))
        _escribir(lz, cap, {"text": str(titulo)})
    lz.tras_tabla = True


def _donde_del_cambio(c: dict) -> str:
    return ("después de %s" % c["despues_de"] if c.get("despues_de") else
            "antes de %s" % c["antes_de"] if c.get("antes_de") else
            "al %s" % str(c.get("donde") or "final").lower())


def _insertar_grafico(e: _Edicion, c: dict) -> str:
    """Atajo de `insertar_bloque` para `chart`."""
    bloque = dict(c, type="chart")
    for suyo, del_bloque in (("leyenda", "caption"), ("titulo", "caption"), ("ancho_cm", "width_cm"), ("alto_cm", "height_cm")):
        if c.get(suyo) is not None and bloque.get(del_bloque) is None:
            bloque[del_bloque] = c[suyo]
    return _insertar_bloque(e, dict(c, bloque=bloque)).replace("bloque «chart»", "gráfico de %s" % str(c.get("tipo") or "columnas"))


def _insertar_imagen(e: _Edicion, c: dict) -> str:
    """Atajo de `insertar_bloque` para `image`."""
    ruta = _ruta_junto_al_documento(e, c.get("ruta") or c.get("path") or c.get("imagen"))
    bloque = {"type": "image", "path": ruta, "align": c.get("alinear") or c.get("align") or "center"}
    for suyo, del_bloque in (("ancho_cm", "width_cm"), ("leyenda", "caption"), ("redonda", "round"), ("circular", "round")):
        if c.get(suyo) is not None:
            bloque[del_bloque] = c[suyo]
    return _insertar_bloque(e, dict(c, bloque=bloque)).replace("bloque «image»", "imagen «%s»" % os.path.basename(ruta))


def _ruta_junto_al_documento(e: _Edicion, ruta) -> str:
    ruta = os.path.expanduser(str(ruta or "").strip().strip('"'))
    if not ruta:
        raise _CambioInvalido("falta «ruta»: la imagen (junto al documento o con su ruta)")
    if not os.path.isabs(ruta):
        base = os.path.dirname(os.path.abspath(getattr(e, "origen", "") or "."))
        candidata = os.path.join(base, ruta)
        ruta = candidata if os.path.exists(candidata) or not os.path.exists(ruta) else os.path.abspath(ruta)
    if not os.path.isfile(ruta):
        raise _CambioInvalido("la imagen «%s» no existe" % ruta)
    return ruta


def _cambiar_imagen(e: _Edicion, c: dict) -> str:
    """Otra imagen en el sitio de la que hay en el párrafo `id` (su logo, su foto), con su mismo ancho."""
    ruta = _ruta_junto_al_documento(e, c.get("ruta") or c.get("path") or c.get("imagen"))
    p = e.parrafo(c.get("id"))
    blips = _x(p, ".//a:blip")
    if not blips:
        raise _CambioInvalido("%s no lleva ninguna imagen (busca un párrafo marcado «(imagen)»)" % c.get("id"))
    from PIL import Image
    rid, _imagen = e.doc.part.get_or_add_image(ruta)
    cambiadas = 0
    for blip in blips:
        blip.set(qn("r:embed"), rid)
        cambiadas += 1
    extent = _x(p, ".//wp:extent")
    if extent and not c.get("mantener_tamano"):
        with Image.open(ruta) as im:
            iw, ih = im.size
        for ext in extent:
            cx = int(ext.get("cx") or 0)
            if cx and iw:
                ext.set("cy", str(int(cx * ih / iw)))
        for ext in _x(p, ".//a:ext[@cx]"):
            cx = int(ext.get("cx") or 0)
            if cx and iw:
                ext.set("cy", str(int(cx * ih / iw)))
    return "imagen de %s sustituida por «%s» (%d)%s" % (c.get("id"), os.path.basename(ruta), cambiadas, e.sufijo())


def _encabezado_pie(e: _Edicion, c: dict) -> str:
    """Encabezado, pie y logo de un Word existente. Campos: encabezado ("" lo vacía), pie,
    numeracion ("x_de_y", "numero" o false), logo con ancho_cm y lado, primera_pagina_distinta,
    seccion (sin él, todas).
    """
    doc = e.doc
    secciones = list(doc.sections)
    if c.get("seccion") is not None:
        n = _campo_entero(c, "seccion", 1, len(secciones))
        secciones = [secciones[n - 1]]
    hechos = []
    for s in secciones:
        if c.get("primera_pagina_distinta") is not None:
            s.different_first_page_header_footer = bool(c["primera_pagina_distinta"])
            hechos.append("primera página %s" % ("distinta" if c["primera_pagina_distinta"] else "igual"))
        if c.get("encabezado") is not None or c.get("logo"):
            cab = s.header
            cab.is_linked_to_previous = False
            p = cab.paragraphs[0] if cab.paragraphs else cab.add_paragraph()
            if c.get("encabezado") is not None:
                for r in list(p.runs):
                    r._r.getparent().remove(r._r)
                for h in list(p._p):
                    if _local(h) in ("fldSimple", "hyperlink"):
                        p._p.remove(h)
                texto = _sin_markdown(str(c["encabezado"]))
                if texto:
                    p.add_run(texto)
                hechos.append("encabezado «%s»" % texto if texto else "encabezado vacío")
            if c.get("logo"):
                ruta = _ruta_junto_al_documento(e, c["logo"])
                ancho = int(Cm(float(c.get("ancho_cm") or 3.0)))
                lado = str(c.get("lado") or "izquierda").lower()
                destino = p
                if lado.startswith("der"):
                    destino = cab.add_paragraph()
                    destino.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                r = destino.add_run()
                if destino is p and p.runs and p.runs[0] is not r:
                    r._r.getparent().insert(list(p._p).index(p.runs[0]._r), r._r)
                r.add_picture(ruta, width=Emu(ancho))
                hechos.append("logo «%s» a la %s" % (os.path.basename(ruta), "derecha" if lado.startswith("der") else "izquierda"))
        if c.get("pie") is not None or c.get("numeracion") is not None:
            pie = s.footer
            pie.is_linked_to_previous = False
            p = pie.paragraphs[0] if pie.paragraphs else pie.add_paragraph()
            if c.get("pie") is not None or c.get("numeracion") is not None:
                for r in list(p.runs):
                    r._r.getparent().remove(r._r)
                for h in list(p._p):
                    if _local(h) in ("fldSimple", "hyperlink"):
                        p._p.remove(h)
            texto = _sin_markdown(str(c["pie"])) if c.get("pie") is not None else ""
            numeracion = c.get("numeracion", c.get("numeros_de_pagina"))
            if texto:
                p.add_run(texto)
                hechos.append("pie «%s»" % texto)
            if numeracion not in (None, False, "no", "false"):
                if texto:
                    p.add_run("\t")
                else:
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                if str(numeracion).lower() in ("x_de_y", "pagina x de y", "de"):
                    p.add_run("Página ")
                    _campo_simple(p, "PAGE")
                    p.add_run(" de ")
                    _campo_simple(p, "NUMPAGES")
                    hechos.append("«Página X de Y»")
                else:
                    _campo_simple(p, "PAGE")
                    hechos.append("número de página")
            elif numeracion is False or str(numeracion).lower() in ("no", "false"):
                hechos.append("sin numeración")
    if not hechos:
        raise _CambioInvalido("di qué cambiar: encabezado, pie, numeracion, logo o primera_pagina_distinta")
    return ", ".join(dict.fromkeys(hechos)) + (" (sección %s)" % c["seccion"] if c.get("seccion") is not None else "") + e.sufijo()


_ALINEAR_DOCX = {"izquierda": WD_ALIGN_PARAGRAPH.LEFT, "left": WD_ALIGN_PARAGRAPH.LEFT, "centro": WD_ALIGN_PARAGRAPH.CENTER,
                 "center": WD_ALIGN_PARAGRAPH.CENTER, "derecha": WD_ALIGN_PARAGRAPH.RIGHT, "right": WD_ALIGN_PARAGRAPH.RIGHT,
                 "justificado": WD_ALIGN_PARAGRAPH.JUSTIFY, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}


def _estilo_texto(e: _Edicion, c: dict) -> str:
    """Letra o estilo de uno o varios párrafos, o de una celda. Campos: estilo (de Word), letra,
    tamano, negrita, cursiva, subrayado, color (hex), alinear, interlineado, antes, despues,
    sangria_cm.
    """
    from docx.text.paragraph import Paragraph
    ids = c.get("ids") or ([c["id"]] if c.get("id") else [])
    parrafos = []
    if c.get("tabla"):
        tbl = e.tabla(c.get("tabla"))
        rejilla = _rejilla(tbl)
        f = _campo_entero(c, "fila", 1, max(len(rejilla), 1))
        col = _campo_entero(c, "columna", 1, max((len(x) for x in rejilla), default=1))
        tc = _celda_de_rejilla(rejilla, f - 1, col - 1)
        if tc is None:
            raise _CambioInvalido("esa celda no existe")
        parrafos = [Paragraph(p, e.doc._body) for p in tc.findall(qn("w:p"))]
    for i in ids:
        parrafos.append(Paragraph(e.parrafo(i), e.doc._body))
    if not parrafos:
        raise _CambioInvalido("di «id» (p5), «ids» ([p5, p6]) o tabla/fila/columna")
    cambios = []
    estilo = c.get("estilo")
    if estilo:
        st = e.est.estilo(estilo) if hasattr(e.est, "estilo") else None
        if st is None:
            try:
                st = e.doc.styles[str(estilo)]
            except KeyError:
                raise _CambioInvalido("el documento no tiene el estilo «%s» (abrir_documento los lista)" % estilo)
        for p in parrafos:
            p.style = st
        cambios.append("estilo «%s»" % estilo)
    alinear = c.get("alinear") or c.get("alineacion")
    if alinear is not None:
        if str(alinear).lower() not in _ALINEAR_DOCX:
            raise _CambioInvalido("«alinear» es izquierda, centro, derecha o justificado")
        for p in parrafos:
            p.alignment = _ALINEAR_DOCX[str(alinear).lower()]
        cambios.append("alineado a %s" % str(alinear).lower())
    for campo, nombre in (("interlineado", "line_spacing"), ("antes", "space_before"), ("despues", "space_after")):
        if c.get(campo) is not None:
            valor = float(c[campo])
            for p in parrafos:
                setattr(p.paragraph_format, nombre, valor if campo == "interlineado" else Pt(valor))
            cambios.append("%s %g" % (campo, valor))
    if c.get("sangria_cm") is not None:
        for p in parrafos:
            p.paragraph_format.left_indent = Cm(float(c["sangria_cm"]))
        cambios.append("sangría %g cm" % float(c["sangria_cm"]))
    letra, tam = c.get("letra") or c.get("fuente"), c.get("tamano", c.get("tamaño", c.get("pt")))
    color = str(c.get("color") or "").strip().lstrip("#").upper()
    if color and not re.fullmatch(r"[0-9A-F]{6}", color):
        raise _CambioInvalido("«color» va en hex de seis cifras, como 1F3A5F")
    for p in parrafos:
        runs = p.runs
        for r in runs:
            if letra:
                r.font.name = str(letra)
                rpr = r._r.get_or_add_rPr()
                fuentes = rpr.find(qn("w:rFonts"))
                if fuentes is None:
                    fuentes = OxmlElement("w:rFonts")
                    rpr.insert(0, fuentes)
                for atributo in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
                    fuentes.set(qn(atributo), str(letra))
            if tam is not None:
                r.font.size = Pt(float(tam))
            for campo, atributo in (("negrita", "bold"), ("cursiva", "italic"), ("subrayado", "underline")):
                if c.get(campo) is not None:
                    setattr(r.font, atributo, bool(c[campo]) if not isinstance(c[campo], str)
                            else c[campo].strip().lower() not in ("false", "no", "0"))
            if color:
                r.font.color.rgb = RGBColor.from_string(color)
    for campo, texto in (("letra", "letra «%s»" % letra), ("tamano", "%s pt" % tam), ("negrita", "negrita"),
                         ("cursiva", "cursiva"), ("subrayado", "subrayado"), ("color", "color %s" % color)):
        if (c.get(campo) is not None) or (campo == "tamano" and tam is not None) or (campo == "letra" and letra):
            cambios.append(texto)
    if not cambios:
        raise _CambioInvalido("di qué cambiar: estilo, letra, tamano, negrita, cursiva, subrayado, color, alinear, "
                              "interlineado, antes, despues o sangria_cm")
    return "%s: %s" % (", ".join(ids) if ids else "la celda", ", ".join(dict.fromkeys(cambios))) + e.sufijo()


def _insertar_bloque(e: _Edicion, c: dict) -> str:
    """Inserta un bloque del compilador en un Word existente, con sus estilos y su color.
    Campos: bloque ({"type": ...}), despues_de / antes_de, donde ("inicio", "final").
    """
    bloque = c.get("bloque") or c.get("block")
    if not isinstance(bloque, dict) or not bloque.get("type"):
        raise _CambioInvalido("«bloque» es un objeto con «type» y sus campos, como en compile_json_to_docx")
    tipo = _ALIAS_DE_BLOQUE.get(bloque["type"], bloque["type"])
    if tipo in ("toc", "page_break", "section_break"):
        raise _CambioInvalido("el bloque «%s» solo va al crear el documento" % bloque["type"])
    funcion = _BLOQUES.get(tipo)
    if funcion is None:
        raise _CambioInvalido("bloque «%s» desconocido; valen: %s" % (bloque["type"], ", ".join(sorted(_BLOQUES))))
    base_dir = os.path.dirname(os.path.abspath(getattr(e, "origen", "") or "."))
    lz = _Lienzo(e.doc, {}, base_dir, True)
    lz.preset = _ESTILO_BASE
    try:
        lz.paleta = _paleta({}, e.doc, _ESTILO_BASE)
    except Exception:
        lz.paleta = _paleta({}, None, _ESTILO_BASE)
    try:
        lz.letra_base = _letra_del_cuerpo(e.doc, None)
    except Exception:
        lz.letra_base = None
    cuerpo = e.doc.element.body
    antes = len(cuerpo)
    try:
        funcion(lz, bloque)
    except ValueError as exc:
        raise _CambioInvalido(str(exc)) from None
    final = cuerpo.find(qn("w:sectPr"))
    nuevos = [h for h in list(cuerpo)[antes - (1 if final is not None else 0):] if h is not final]
    if not nuevos:
        raise _CambioInvalido("el bloque no produjo nada")
    sitio = str(c.get("despues_de") or c.get("antes_de") or c.get("donde") or "final").strip().lower()
    if sitio in ("inicio", "principio", "arriba"):
        for k, h in enumerate(nuevos):
            cuerpo.insert(k, h)
    elif sitio not in ("final", "fin", "abajo"):
        ancla = e.bloque(c.get("despues_de") or c.get("antes_de"), "despues_de" if c.get("despues_de") else "antes_de", "pt")
        if c.get("despues_de"):
            ref = e.ultimo.get(id(ancla), ancla)
            for h in nuevos:
                ref.addnext(h)
                ref = h
            e.ultimo[id(ancla)] = ref
        else:
            for h in nuevos:
                ancla.addprevious(h)
    if tipo == "cover_page":
        try:
            s0 = e.doc.sections[0]
            s0.different_first_page_header_footer = True
        except Exception:
            pass
        siguiente = nuevos[-1].getnext()
        if siguiente is not None and _local(siguiente) == "p":
            from docx.text.paragraph import Paragraph
            Paragraph(siguiente, e.doc._body).paragraph_format.page_break_before = True
    return "bloque «%s» (%d elemento%s) %s" % (bloque["type"], len(nuevos), "" if len(nuevos) == 1 else "s",
                                               _donde_del_cambio(c)) + e.sufijo()


_ACCIONES = {
    "reemplazar": _reemplazar,
    "cambiar_parrafo": _cambiar_parrafo,
    "insertar_parrafo": _insertar_parrafo,
    "borrar_parrafo": _borrar_parrafo,
    "cambiar_celda": _cambiar_celda,
    "agregar_fila": _agregar_fila,
    "borrar_fila": _borrar_fila,
    "insertar_tabla": _insertar_tabla,
    "propiedades": _propiedades,
    "control_de_cambios": _control_de_cambios,
    "comentar": _comentar,
    "responder_comentario": _responder_comentario,
    "resolver_comentario": _resolver_comentario,
    "borrar_comentario": _borrar_comentario,
    "aceptar_revisiones": _aceptar_revisiones,
    "rechazar_revisiones": _rechazar_revisiones,
    "aplicar_diseno_de": _aplicar_diseno,
    "insertar_grafico": _insertar_grafico,
    "insertar_imagen": _insertar_imagen,
    "cambiar_imagen": _cambiar_imagen,
    "encabezado_pie": _encabezado_pie,
    "estilo_texto": _estilo_texto,
    "insertar_bloque": _insertar_bloque,
}
def _accion_deducida_docx(c: dict) -> str:
    """Deduce la acción de un cambio que no la trae; devuelve "" si es ambiguo."""
    claves = set(c)
    if "buscar" in claves and "por" in claves:
        return "reemplazar"
    if {"tabla", "fila", "columna", "texto"} <= claves:
        return "cambiar_celda"
    if "texto" in claves and claves & {"despues_de", "antes_de"}:
        return "insertar_parrafo"
    if "id" in claves and "texto" in claves:
        return "cambiar_parrafo"
    return ""


# Acepta también los sinónimos de acción que el modelo suele usar.
_SINONIMOS = {"eliminar_parrafo": "borrar_parrafo", "eliminar_fila": "borrar_fila", "reemplazar_texto": "reemplazar",
              "control_cambios": "control_de_cambios", "track_changes": "control_de_cambios",
              "comentario": "comentar", "agregar_comentario": "comentar", "eliminar_comentario": "borrar_comentario",
              "aceptar_cambios": "aceptar_revisiones", "rechazar_cambios": "rechazar_revisiones",
              "aplicar_diseño_de": "aplicar_diseno_de", "aplicar_diseno": "aplicar_diseno_de",
              "aplicar_plantilla": "aplicar_diseno_de", "cambiar_diseno": "aplicar_diseno_de",
              "poner_imagen": "insertar_imagen", "añadir_imagen": "insertar_imagen", "anadir_imagen": "insertar_imagen",
              "reemplazar_imagen": "cambiar_imagen", "poner_grafico": "insertar_grafico", "grafico": "insertar_grafico",
              "añadir_grafico": "insertar_grafico", "encabezado": "encabezado_pie", "pie_de_pagina": "encabezado_pie",
              "pie": "encabezado_pie", "numerar_paginas": "encabezado_pie", "formato_texto": "estilo_texto",
              "cambiar_letra": "estilo_texto", "estilo_parrafo": "estilo_texto", "poner_bloque": "insertar_bloque",
              "portada": "insertar_bloque"}

# Acciones de `editar_docx`: una línea por acción, con su efecto y campos.
ACCIONES_DOCX = {
    "reemplazar": "Cambia un texto donde aparezca (cuerpo, tablas, cuadros de texto, controles, encabezados y pies) "
                  "conservando el formato de cada palabra. Campos: buscar, por, en (opcional: p5, t2 o c1).",
    "cambiar_parrafo": "Reescribe un párrafo entero con el formato de su primer trozo (\\n = salto de línea). "
                       "Campos: id, texto.",
    "insertar_parrafo": "Agrega un párrafo junto a un bloque. Campos: despues_de o antes_de (p.. o t..), texto, "
                        "estilo_de (opcional: el p.. cuyo formato copia; sin él, tras un título copia el párrafo de "
                        "cuerpo más cercano, nunca otro título).",
    "borrar_parrafo": "Quita un párrafo (no uno con salto de sección). Campos: id.",
    "cambiar_celda": "Cambia el texto de una celda conservando su formato; fila y columna de la cuadrícula, desde 1. "
                     "Campos: tabla, fila, columna, texto.",
    "agregar_fila": "Copia una fila con su formato y la llena. Sin despues_de_fila va tras la última fila de datos "
                    "(antes del Total). Campos: tabla, valores (lista), despues_de_fila (opcional).",
    "borrar_fila": "Quita una fila (las de abajo suben: borra de abajo arriba). Campos: tabla, fila.",
    "insertar_tabla": "Crea una tabla copiando el formato de otra del documento. Campos: despues_de o antes_de, "
                      "filas (lista de listas; la primera es el encabezado), estilo_de (opcional: t..), "
                      "encabezado (false si no hay fila de títulos).",
    "propiedades": "Cambia título, autor o asunto del archivo (Archivo > Información). Campos: titulo, autor, asunto.",
    "control_de_cambios": "Ponlo el PRIMERO si piden que se vean los cambios: lo que le sigue (texto, párrafos, "
                          "celdas, filas, tablas) sale como revisión de Word que la persona acepta o rechaza, y el "
                          "archivo queda con el control de cambios encendido. Campos: activar (true/false), autor "
                          "(opcional; Atlas).",
    "comentar": "Deja un comentario de Word en el margen. Campos: texto, buscar (el texto que señala) y/o en (p.., "
                "t.. o c..; sin buscar, el bloque entero), autor (opcional).",
    "responder_comentario": "Responde a un comentario. Campos: id (comN), texto.",
    "resolver_comentario": "Marca como resuelto un comentario y sus respuestas. Campos: id (comN).",
    "borrar_comentario": "Quita un comentario con sus respuestas. Campos: id (comN).",
    "aceptar_revisiones": "Acepta las revisiones pendientes: todas, las de un autor o unas concretas. Campos "
                          "(opcionales): autor, ids (lista de revN).",
    "rechazar_revisiones": "Rechaza las revisiones pendientes (vuelve lo de antes). Campos (opcionales): autor, ids.",
    "insertar_grafico": "Un gráfico nativo de Word (editable). Campos: despues_de o antes_de (o donde: inicio/final), "
                        "tipo (barras, columnas, lineas, area, circular, anillo), categorias [..], series "
                        "[{nombre, valores}], leyenda (opcional, el texto debajo), ancho_cm, alto_cm.",
    "insertar_imagen": "Una foto o un logo. Campos: despues_de o antes_de (o donde), ruta (junto al documento o con "
                       "su ruta), ancho_cm (15 por defecto), alinear, leyenda, redonda (true: recorte en círculo).",
    "cambiar_imagen": "Otra imagen en el sitio de la que hay en un párrafo «(imagen)», con su mismo ancho. Campos: id, "
                      "ruta, mantener_tamano (opcional).",
    "encabezado_pie": "Encabezado, pie, numeración y logo. Campos: encabezado (texto, \"\" lo vacía), pie, numeracion "
                      "(\"x_de_y\", \"numero\" o false), logo (ruta) con ancho_cm y lado, primera_pagina_distinta, "
                      "seccion (opcional).",
    "estilo_texto": "La letra o el estilo de párrafos que ya existen. Campos: id o ids (o tabla, fila, columna) y lo "
                    "que cambie: estilo (uno de Word: Heading 1, Normal…), letra, tamano, negrita, cursiva, subrayado, "
                    "color (hex), alinear, interlineado, antes, despues, sangria_cm. Lo que pida la persona vale.",
    "insertar_bloque": "Cualquier bloque del compilador dentro de este documento, con sus estilos: cover_page (una "
                       "portada), kpis, callout, signature_block, references, columns, table, image, chart, list, "
                       "heading, paragraph. Campos: bloque ({\"type\": ..., ...}) y despues_de / antes_de / donde "
                       "(\"inicio\", \"final\").",
    "aplicar_diseno_de": "Viste ESTE documento con el diseño de otro Word (.docx/.dotx): sus estilos, tema, papel y "
                         "márgenes, encabezados y pies (con logo) y su marca de agua; el texto, las tablas y las "
                         "imágenes no cambian, y la letra y los colores escritos a mano pasan a los de la otra. "
                         "Campos: plantilla (su ruta), encabezados (false = conserva los de este y solo cambia la "
                         "marca de agua), marca_de_agua (false = sin la de la otra).",
}


def editar_docx(origen: str, destino: str, cambios: list) -> dict:
    """Aplica `cambios` a una copia de `origen` y la escribe en `destino`.
    Nunca toca `origen`. Escribe `destino` solo si se aplicó al menos un cambio.
    Un fallo se describe y no para los demás.
    """
    informe = {"aplicados": [], "fallidos": [], "guardado": False}
    try:
        if os.path.normcase(os.path.abspath(origen)) == os.path.normcase(os.path.abspath(destino)):
            informe["fallidos"].append("El destino no puede ser el mismo fichero que el original: escribe una copia.")
            return informe
    except Exception:
        pass
    if isinstance(cambios, str):
        try:
            cambios = json.loads(cambios)
        except ValueError as e:
            informe["fallidos"].append(f"«cambios» no es una lista JSON válida ({e}).")
            return informe
    if isinstance(cambios, dict):
        cambios = [cambios]
    if not isinstance(cambios, list) or not cambios:
        informe["fallidos"].append("No llegó ningún cambio: «cambios» debe ser una lista de acciones.")
        return informe
    if len(cambios) > MAX_CAMBIOS:
        informe["fallidos"].append(f"Llegaron {len(cambios)} cambios y el tope son {MAX_CAMBIOS}: se aplicaron los "
                                   f"{MAX_CAMBIOS} primeros; manda el resto en otra llamada sobre el resultado.")
        cambios = cambios[:MAX_CAMBIOS]
    try:
        doc = _abrir_docx(origen)
    except _CambioInvalido as e:
        informe["fallidos"].append(str(e))
        return informe
    e = _Edicion(doc)
    e.origen = origen  # aplicar_diseno_de busca el otro Word junto a este
    for i, c in enumerate(cambios, 1):
        c = c if isinstance(c, dict) else {}
        accion = str(c.get("accion") or c.get("action") or c.get("tipo") or c.get("type") or c.get("operacion")
                     or c.get("op") or "").strip().lower() or _accion_deducida_docx(c)
        accion = _SINONIMOS.get(accion, accion)
        funcion = _ACCIONES.get(accion)
        try:
            if funcion is None:
                raise _CambioInvalido(f"Acción desconocida «{accion}». En Word valen: {', '.join(ACCIONES_DOCX)}.")
            informe["aplicados"].append(f"Cambio {i} ({accion}): {funcion(e, c)}")
        except _CambioInvalido as exc:
            informe["fallidos"].append(f"Cambio {i} ({accion or 'sin acción'}): {exc}")
        except Exception as exc:  # un fallo raro de un cambio no tumba los demás
            informe["fallidos"].append(f"Cambio {i} ({accion or 'sin acción'}): no se pudo aplicar ({exc}).")
    if informe["aplicados"] and getattr(e, "sin_guardar", None):
        informe["fallidos"].append(f"No guardé nada: {e.sin_guardar}.")
    elif informe["aplicados"]:
        cp = doc.core_properties
        cp.last_modified_by = "Atlas"
        cp.modified = datetime.now(timezone.utc).replace(tzinfo=None)
        carpeta = os.path.dirname(os.path.abspath(destino))
        try:
            if e._notas is not None:
                e._notas.guardar()  # comments.xml y compañía, si no son XmlPart
            os.makedirs(carpeta, exist_ok=True)
            doc.save(destino)
            informe["guardado"] = True
        except Exception as exc:
            informe["fallidos"].append(f"No pude guardar «{destino}»: {exc} (¿está abierto en Word?).")
    return informe


# Creación de Word desde la especificación JSON.

# Tipos de bloque de `build_docx_from_json`. El validador lee esta lista: los alias van aquí, y los
# siete primeros no se quitan.
TIPOS_DE_BLOQUE = frozenset({
    "cover_page", "heading", "paragraph", "table", "image", "page_break", "signature_block",
    "list", "toc", "callout", "kpis", "section_break",
    # Los alias también van aquí: el validador del orquestador solo mira esta lista,
    # y un alias que el generador entiende pero no figura aquí no compilaría.
    "references", "referencias", "bibliography", "columns", "columnas",
    # Gráfico nativo de Word; el XML lo escribe python-pptx.
    "chart", "grafico", "gráfico", "grafica", "gráfica",
    # Ecuación nativa de Word desde LaTeX (también `$…$` dentro de un paragraph).
    "equation", "formula", "fórmula", "ecuacion", "ecuación", "math",
    # Organigrama dibujado a partir de la jerarquía.
    "organigrama", "organigram", "org_chart", "orgchart",
})

# Paleta sobria por defecto. `theme_color` cambia el principal; de él
# salen el fondo suave, los bordes y la cebra.
PALETA_SOBRIA = {"principal": "1F3A5F", "acento": "1F8571", "texto": "262626", "suave": "595959"}

# Estilo de documento (`settings.estilo`): valores por defecto; lo explícito en la especificación
# manda. Con `plantilla` no se aplica ninguno.
_ESTILO_BASE = {
    # Estilo «corporativo» (sin `estilo`). Viñetas claras (`accent_color`): se oscurecen hasta
    # 4,5:1. Justificado: `doNotExpandShiftReturn`.
    "fuente": "Calibri", "fuente_titulos": None, "tam": 11, "interlineado": 1.15, "despues": 6,
    "margen_cm": 2.5, "justificar": False, "sangria_cm": 0, "norma": False,
    "principal": PALETA_SOBRIA["principal"], "acento": None, "texto": PALETA_SOBRIA["texto"],
    "suave": PALETA_SOBRIA["suave"],
    "titulo": {"tam": 26, "color": "principal", "despues": 6},
    "subtitulo": {"tam": 13, "color": "suave", "despues": 14},
    "titulos": ({"tam": 5, "color": "principal", "antes": 20, "despues": 6},
                {"tam": 2, "color": "principal", "antes": 14, "despues": 4},
                {"tam": 0.5, "color": "h3", "antes": 10, "despues": 3}),
    "h4": {"color": "suave", "antes": 8, "despues": 2},
    "leyenda": {"tam": 9, "color": "suave", "antes": 4, "despues": 10},
    "marginal": {"tam": 8.5, "color": "suave"},
    "cita": {"cursiva": True},
    "portada": "banda", "tabla": "banda", "tabla_tam": -1, "cabecera_negrita": True, "cabecera_centrada": False,
    "cajas": "fondo",
    "encabezado": "linea", "encabezado_auto": True, "linea_encabezado": "linea", "pie": "x_de_y",
    "numerar_leyendas": False, "referencias_aparte": False,
}

ESTILOS = {
    "corporativo": _ESTILO_BASE,
    "moderno": {
        **_ESTILO_BASE,
        "fuente": "Segoe UI", "fuente_titulos": "Segoe UI Semibold", "tam": 10, "interlineado": 1.2,
        "margen_cm": 2.3, "principal": "0F766E", "texto": "334155", "suave": "64748B",
        "titulo": {"tam": 28, "color": "texto", "negrita": False, "despues": 6},
        "subtitulo": {"tam": 13, "color": "suave", "despues": 14},
        "titulos": ({"tam": 6, "color": "texto", "antes": 22, "despues": 8, "negrita": False, "adorno": "barra"},
                    {"tam": 2.5, "color": "principal", "antes": 14, "despues": 4, "negrita": False},
                    {"tam": 1, "color": "texto", "antes": 10, "despues": 3, "negrita": False}),
        "leyenda": {"tam": 8.5, "color": "suave", "antes": 4, "despues": 10},
        "portada": "lateral", "tabla": "suave",
    },
    "elegante": {
        **_ESTILO_BASE,
        "fuente": "Georgia", "fuente_titulos": "Georgia", "tam": 10.5, "interlineado": 1.25,
        "margen_cm": 2.8, "justificar": True, "principal": "2B2B2B", "acento": "8C6D3F", "texto": "262626",
        "suave": "6B6560",
        "titulo": {"tam": 28, "color": "principal", "negrita": False, "versalitas": True, "espaciado": 20,
                   "alinear": "center", "despues": 6},
        "subtitulo": {"tam": 13, "color": "suave", "cursiva": True, "alinear": "center", "despues": 14},
        "titulos": ({"tam": 4.5, "color": "principal", "antes": 24, "despues": 12, "negrita": False,
                     "versalitas": True, "espaciado": 30, "alinear": "center", "adorno": "filete"},
                    {"tam": 1.5, "color": "acento", "antes": 16, "despues": 4, "negrita": False,
                     "versalitas": True, "espaciado": 16},
                    {"tam": 0.5, "color": "principal", "antes": 10, "despues": 3, "negrita": False,
                     "cursiva": True}),
        "leyenda": {"tam": 9, "color": "suave", "cursiva": True, "antes": 4, "despues": 10},
        "portada": "clasica", "tabla": "filetes", "cajas": "linea", "encabezado": "centrado", "pie": "centro",
    },
    # Notas técnicas, actas, cartas sobrias: negro y grises, mucho aire, sin adornos.
    "minimalista": {
        **_ESTILO_BASE,
        "fuente": "Calibri", "fuente_titulos": "Calibri Light", "tam": 10.5, "interlineado": 1.3, "despues": 8,
        "margen_cm": 3.0, "principal": "1A1A1A", "texto": "262626", "suave": "6E6E6E",
        "titulo": {"tam": 32, "color": "texto", "negrita": False, "despues": 8},
        "subtitulo": {"tam": 13, "color": "suave", "despues": 18},
        "titulos": ({"tam": 9.5, "color": "texto", "antes": 30, "despues": 10, "negrita": False},
                    {"tam": 2.5, "color": "texto", "antes": 18, "despues": 4, "fuente": "cuerpo"},
                    {"tam": 0.5, "color": "texto", "antes": 12, "despues": 2, "fuente": "cuerpo"}),
        "leyenda": {"tam": 8.5, "color": "suave", "antes": 4, "despues": 10},
        "portada": "minima", "tabla": "finas", "cajas": "linea", "encabezado": "simple",
        "encabezado_auto": False, "pie": "discreto",
    },
    # Folletos, eventos, invitaciones: violeta y naranja, títulos en banda.
    "creativo": {
        **_ESTILO_BASE,
        "fuente": "Trebuchet MS", "fuente_titulos": "Century Gothic", "tam": 10.5, "interlineado": 1.2,
        "margen_cm": 2.3, "principal": "5B21B6", "acento": "F97316", "texto": "2A2438", "suave": "6B6380",
        "titulo": {"tam": 30, "color": "principal", "despues": 6},
        "subtitulo": {"tam": 13, "color": "acento_texto", "despues": 14},
        "titulos": ({"tam": 4, "color": "FFFFFF", "antes": 22, "despues": 10, "adorno": "banda"},
                    {"tam": 2, "color": "principal", "antes": 14, "despues": 4},
                    {"tam": 0.5, "color": "acento_texto", "antes": 10, "despues": 3}),
        "portada": "bloque", "tabla": "color", "linea_encabezado": "acento",
    },
    # Estilo APA 7.ª: Times 12, doble espacio, márgenes 2,54 cm, sangría 1,27 cm, todo en negro.
    # Títulos de nivel 1 a 3 del mismo tamaño.
    "apa": {
        **_ESTILO_BASE,
        "fuente": "Times New Roman", "tam": 12, "interlineado": 2.0, "despues": 0, "margen_cm": 2.54,
        "sangria_cm": 1.27, "norma": True, "principal": "000000", "acento": "000000", "texto": "000000",
        "suave": "000000",
        "titulo": {"tam": None, "color": "texto", "alinear": "center", "despues": 0},
        "subtitulo": {"tam": None, "color": "texto", "alinear": "center", "despues": 0},
        "titulos": ({"tam": 0, "color": "texto", "antes": 0, "despues": 0, "alinear": "center"},
                    {"tam": 0, "color": "texto", "antes": 0, "despues": 0},
                    {"tam": 0, "color": "texto", "antes": 0, "despues": 0, "cursiva": True}),
        "h4": {"color": "texto", "antes": 0, "despues": 0},
        "leyenda": {"tam": None, "color": "texto", "antes": 0, "despues": 0},
        "marginal": {"tam": None, "color": "texto"},
        "cita": {"cursiva": False, "sangria_cm": 1.27},
        "portada": "apa", "tabla": "apa", "tabla_tam": 0, "cabecera_negrita": False, "cabecera_centrada": True,
        "cajas": "linea",
        "encabezado": "apa", "encabezado_auto": False, "pie": None,
        "numerar_leyendas": True, "referencias_aparte": True,
    },
}

# Otros nombres con los que el modelo (o la persona) pide un estilo.
_ALIAS_DE_ESTILO = {
    "academico": "apa", "academic": "apa", "apa7": "apa", "normas apa": "apa", "corporate": "corporativo",
    "empresarial": "corporativo", "modern": "moderno", "elegant": "elegante", "clasico": "elegante",
    "minimal": "minimalista", "minimalist": "minimalista", "minimo": "minimalista", "creative": "creativo",
}

# Diseños de portada (`cover_page.layout`), aparte del que trae el estilo.
_ALIAS_DE_PORTADA = {"band": "banda", "side": "lateral", "sidebar": "lateral", "classic": "clasica",
                     "minimal": "minima", "block": "bloque"}

# Lo que cabe en una columna de `columns`: lo que fluye en un ancho.
# Una portada, un índice o un salto de página no tienen sentido en una celda.
_EN_COLUMNAS = ("heading", "paragraph", "list", "table", "image", "callout", "kpis", "references", "equation")
_ALIAS_DE_BLOQUE = {"referencias": "references", "bibliography": "references", "columnas": "columns",
                    "grafico": "chart", "gráfico": "chart", "grafica": "chart", "gráfica": "chart",
                    "formula": "equation", "fórmula": "equation", "ecuacion": "equation", "ecuación": "equation", "math": "equation"}

_PAPELES = {"carta": (21.59, 27.94), "letter": (21.59, 27.94), "a4": (21.0, 29.7),
            "oficio": (21.59, 33.02), "legal": (21.59, 35.56)}

_VINETAS = ("•", "–", "▪")
_NUMEROS = (("decimal", "%1."), ("lowerLetter", "%2)"), ("lowerRoman", "%3."))
_ES_VINETA = {"bullet", "bullets", "list_bullet", "vineta", "viñeta", "viñetas"}
_ES_NUMERO = {"number", "numbered", "list_number", "ordered", "numerada", "numero"}
_NUMERICO = re.compile(r"^[\s(]*[-+−]?\s*(?:[$€£]|COP|USD|US\$)?\s*[-+−]?[\d][\d.,\s]*(?:%|\s?(?:COP|USD|MM|M|K|mil|millones))?\)?\s*$",
                       re.IGNORECASE)
_MARKDOWN = re.compile(r"\*\*(?P<b>.+?)\*\*"
                       r"|(?<![\w*])\*(?P<i>[^\s*](?:[^*]*?[^\s*])?)\*(?![\w*])"
                       r"|\[(?P<lt>[^\]]+)\]\((?P<lu>(?:https?://|mailto:)[^)\s]+)\)")


class _Lienzo:
    """El documento a medio escribir y lo que hace falta recordar entre bloques."""

    def __init__(self, doc, ajustes: dict, base_dir: str, plantilla: bool):
        self.doc = doc
        self.ajustes = ajustes
        self.base_dir = base_dir
        self.plantilla = plantilla
        self.salto_pendiente = False
        self.tras_tabla = False  # el próximo párrafo necesita aire arriba
        self.lista = None              # (tipo, numId) de la lista de párrafos sueltos abierta
        self.abstractos = {}
        self.paleta = {}
        self.fuente = None
        self.tam = 11.0
        self.estilo_tabla_base = None
        self.cabecera_base = None  # con plantilla: cabecera pintada a mano de su primera tabla
        self.escritos = []  # pasaron por `_escribir`: sus «$» son dinero o «\$»
        self.letra_base = None  # con plantilla: letra y tamaño del cuerpo o de la tabla
        self.portada = False
        self.usa_indice = False
        self._indice = None
        self.preset = _ESTILO_BASE     # el de `settings.estilo` (con plantilla, el de siempre)
        self.n_tablas = self.n_figuras = 0
        # Dónde se escribe: el cuerpo (None) o una celda de `columns`.
        # Los bloques piden `nuevo_parrafo`, `nueva_tabla` y el ancho en `ancho_util`.
        self.celda = None
        self._ancho_celda = 0
        self._celda_estrenada = False
        self.color_texto = None        # texto forzado (blanco en una barra lateral oscura)
        self.fondo_celda = None        # el relleno de la columna en curso (la barra lateral) o None
        self.justificado = False       # el cuerpo va justificado (en una columna estrecha, no)

    def nuevo_parrafo(self, estilo=None):
        if self.celda is None:
            return self.doc.add_paragraph(style=estilo)
        if not self._celda_estrenada:
            # La celda nace con un párrafo vacío: el primer bloque lo aprovecha, y
            # sin aire arriba (el «antes» de un título separaría la columna del borde).
            self._celda_estrenada = True
            p = self.celda.paragraphs[0]
            if estilo is not None:
                p.style = estilo
            p.paragraph_format.space_before = Pt(0)
            return p
        return self.celda.add_paragraph(style=estilo)

    def nueva_tabla(self, filas: int, columnas: int):
        if self.celda is None:
            return self.doc.add_table(rows=filas, cols=columnas)
        from docx.blkcntnr import BlockItemContainer
        if not self._celda_estrenada:
            # Una tabla primera en la celda: fuera el párrafo vacío de arriba (el
            # que Word exige al final lo pone `_cerrar_celda`).
            self._celda_estrenada = True
            vacio = self.celda.paragraphs[0]._p
            vacio.getparent().remove(vacio)
        # `_Cell.add_table` añade un párrafo vacío detrás de cada tabla: aire que no se pidió.
        return BlockItemContainer.add_table(self.celda, filas, columnas, Emu(self._ancho_celda))

    def contenedor(self):
        """El elemento XML donde se escribe (`w:body` o `w:tc`)."""
        return self.doc.element.body if self.celda is None else self.celda._tc

    def estilo(self, *nombres):
        """El primer estilo que exista entre `nombres` (por nombre visible, interno o id)."""
        if self._indice is None:
            self._indice = {}
            for s in self.doc.styles:
                for clave in (s.name, s.style_id, getattr(s.element, "name_val", None)):
                    if clave:
                        self._indice.setdefault(str(clave).lower(), s)
        for n in nombres:
            s = self._indice.get(str(n).lower())
            if s is not None:
                return s
        return None

    def olvidar_estilos(self):
        self._indice = None

    def ancho_util(self):
        if self.celda is not None:
            return self._ancho_celda
        s = self.doc.sections[-1]
        return int(s.page_width) - int(s.left_margin) - int(s.right_margin)


def _ruta(lz: _Lienzo, ruta: str) -> str:
    ruta = os.path.expanduser(str(ruta))
    if os.path.isabs(ruta):
        return ruta
    candidata = os.path.join(lz.base_dir, ruta)
    if os.path.exists(candidata) or not os.path.exists(ruta):
        return candidata
    return os.path.abspath(ruta)


# Plantilla, página e idioma.

def _abrir_plantilla(ruta: str, base_dir: str):
    """Abre `Document(plantilla)` con el cuerpo vacío: conserva estilos, página, encabezado, pie y
    logo. Devuelve (doc, id del estilo de su primera tabla o None, cabecera a mano de esa tabla o
    None).
    """
    completa = ruta if os.path.isabs(ruta) else os.path.join(base_dir, ruta)
    if not os.path.isfile(completa) and os.path.isfile(ruta):
        completa = os.path.abspath(ruta)
    if not os.path.isfile(completa):
        raise ValueError(f"La plantilla «{ruta}» no existe (la busqué en {completa}).")
    ext = os.path.splitext(completa)[1].lower()
    if ext not in (".docx", ".dotx"):
        raise ValueError(f"La plantilla «{ruta}» debe ser un .docx o un .dotx (es {ext or 'sin extensión'}).")
    if ext == ".dotx":
        import shutil
        import tempfile
        carpeta = tempfile.mkdtemp(prefix="atlas_plantilla_")
        try:
            doc = Document(_documentos().plantilla_a_documento(completa, os.path.join(carpeta, "plantilla.docx")))
        finally:
            shutil.rmtree(carpeta, ignore_errors=True)
    else:
        try:
            doc = Document(completa)
        except Exception as e:
            raise ValueError(f"No pude abrir la plantilla «{ruta}»: {e}") from None
    cuerpo = doc.element.body
    estilo_tabla = _x(cuerpo, "string(.//w:tbl[1]/w:tblPr/w:tblStyle/@w:val)") or None
    cabecera = _cabecera_de_la_base(cuerpo)
    final = cuerpo.find(qn("w:sectPr"))
    for hijo in list(cuerpo):
        if hijo is not final:
            cuerpo.remove(hijo)
    if final is None:
        cuerpo.get_or_add_sectPr()
    return doc, estilo_tabla, cabecera


def _sin_tildes(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto)) if not unicodedata.combining(c))


def _estilo_pedido(ajustes: dict) -> tuple:
    """Devuelve (nombre, preset) de `settings.estilo` (o `style`); sin él, «corporativo».
    Un nombre que no existe lanza error, en vez de caer en «corporativo» en silencio.
    """
    pedido = ajustes.get("estilo") or ajustes.get("style")
    if not isinstance(pedido, str) or not pedido.strip():
        return "corporativo", ESTILOS["corporativo"]
    clave = re.sub(r"\s+", " ", _sin_tildes(pedido).strip().lower())
    # Reconoce «apa», «apa7» o «APA 7.ª edición», pero no «apaisado» ni «apartado»:
    # un `startswith` tomaría esas dos por APA.
    if re.match(r"apa(?![a-z])", clave):
        clave = "apa"
    clave = _ALIAS_DE_ESTILO.get(clave, clave)
    if clave not in ESTILOS:
        raise ValueError(f"El estilo «{pedido}» no existe. Valen: {', '.join(ESTILOS)} "
                         f"(«academico» es «apa»).")
    return clave, ESTILOS[clave]


def _color(lz: _Lienzo, clave) -> str:
    """Un color del estilo: una clave de la paleta (`principal`, `texto`, `h3`…) o un hex."""
    return lz.paleta.get(clave) or _hex(clave, lz.paleta["texto"])


def _alineacion(valor):
    return {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT,
            "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}.get(str(valor or "left"), WD_ALIGN_PARAGRAPH.LEFT)


def _paleta(ajustes: dict, doc_plantilla=None, preset: dict | None = None) -> dict:
    preset = preset or _ESTILO_BASE
    # Con un estilo de norma (APA) el color no se elige: `theme_color` y `color` se ignoran.
    norma = preset.get("norma")
    principal = None if norma else (ajustes.get("theme_color") or ajustes.get("color"))
    if not principal and doc_plantilla is not None:
        # Con plantilla, el color de sus títulos manda (portada, tablas nuevas).
        try:
            principal = _x(doc_plantilla.styles.element,
                           "string(./w:style[w:name/@w:val='heading 1']/w:rPr/w:color/@w:val)") or None
            if principal and principal.lower() == "auto":
                principal = None
        except Exception:
            principal = None
    principal = _apto_para_blanco(_hex(principal, preset["principal"]))
    # El acento (barra de los recuadros, raya de las cifras, viñetas) es el principal,
    # salvo que se pida otro o que el estilo traiga el suyo.
    acento = _hex(None if norma else (ajustes.get("accent_color") or ajustes.get("acento")),
                  _hex(preset.get("acento"), principal))
    return {
        "principal": principal,
        "acento": acento,
        "texto": preset["texto"],
        "suave": preset["suave"],
        "fondo": _mezclar(principal, "FFFFFF", 0.91),
        "cebra": _mezclar(principal, "FFFFFF", 0.935),
        "borde": _mezclar(principal, "FFFFFF", 0.72),
        "linea": _mezclar(principal, "FFFFFF", 0.84),
        "claro": _mezclar(principal, "FFFFFF", 0.62),
        "h3": _mezclar(principal, "FFFFFF", 0.18),
        # Un acento claro no se lee como texto sobre blanco: para letras se oscurece
        # hasta un contraste de 4,5:1, igual que el principal.
        "acento_texto": _apto_para_blanco(acento),
        "acento_fondo": _mezclar(acento, "FFFFFF", 0.9),
    }


def _preparar_documento(lz: _Lienzo) -> None:
    """Idioma es-CO, separadores de Colombia y, si el documento es nuestro, modo Word actual."""
    idioma = str(lz.ajustes.get("idioma") or lz.ajustes.get("language") or "es-CO")
    ajustes_xml = lz.doc.settings.element
    estilos_xml = lz.doc.styles.element
    dd = estilos_xml.find(qn("w:docDefaults"))
    if dd is None:
        dd = OxmlElement("w:docDefaults")
        estilos_xml.insert(0, dd)
    rprd = dd.find(qn("w:rPrDefault"))
    if rprd is None:
        rprd = OxmlElement("w:rPrDefault")
        dd.insert(0, rprd)
    rpr = rprd.find(qn("w:rPr"))
    if rpr is None:
        rpr = OxmlElement("w:rPr")
        rprd.append(rpr)
    lang = rpr.find(qn("w:lang"))
    actual = str(lang.get(qn("w:val"), "")) if lang is not None else ""
    # Se pone el idioma es-CO salvo que la plantilla ya venga en español:
    # una en otro idioma subrayaría todo en rojo.
    if not lz.plantilla or not actual.lower().startswith("es"):
        if lang is None:
            lang = _poner_hijo(rpr, OxmlElement("w:lang"), _ORDEN_RPR)
        lang.set(qn("w:val"), idioma)
    tfl = ajustes_xml.find(qn("w:themeFontLang"))
    if tfl is not None:
        tfl.set(qn("w:val"), idioma)
    if idioma.lower().startswith("es"):
        for etiqueta, valor in (("decimalSymbol", ","), ("listSeparator", ";")):
            nodo = ajustes_xml.find(qn("w:" + etiqueta))
            if nodo is not None:
                nodo.set(qn("w:val"), valor)
    if not lz.plantilla:
        # La plantilla de python-docx abre en modo de compatibilidad (Word 2010): se pasa a modo
        # 15.
        modo = _x(ajustes_xml, "./w:compat/w:compatSetting[@w:name='compatibilityMode']")
        if modo:
            modo[0].set(qn("w:val"), "15")


def _medidas(lz: _Lienzo, s, orientacion: str | None, papel: str | None, forzar: bool) -> None:
    if forzar or papel:
        ancho, alto = _PAPELES.get(str(papel or "carta").strip().lower(), _PAPELES["carta"])
        s.page_width, s.page_height = Cm(ancho), Cm(alto)
    if forzar or orientacion:
        apaisada = str(orientacion or "").lower() in ("landscape", "apaisada", "horizontal", "apaisado")
        a, b = sorted((int(s.page_width), int(s.page_height)))
        s.orientation = WD_ORIENT.LANDSCAPE if apaisada else WD_ORIENT.PORTRAIT
        s.page_width, s.page_height = (Emu(b), Emu(a)) if apaisada else (Emu(a), Emu(b))


def _preparar_pagina(lz: _Lienzo) -> None:
    aj = lz.ajustes
    s = lz.doc.sections[-1]
    papel = aj.get("papel") or aj.get("paper") or aj.get("page_size")
    _medidas(lz, s, aj.get("orientation") or aj.get("orientacion"), papel, forzar=not lz.plantilla)
    margen = None
    if aj.get("margen_cm") or aj.get("margin_cm"):
        margen = Cm(float(aj.get("margen_cm") or aj.get("margin_cm")))
    elif aj.get("margin_inch"):
        margen = Inches(float(aj["margin_inch"]))
    elif not lz.plantilla:
        margen = Cm(lz.preset["margen_cm"])
    if margen is not None:
        s.top_margin = s.bottom_margin = s.left_margin = s.right_margin = margen
    if not lz.plantilla:
        # Distancia de encabezado y pie: 1,25 cm con margen de 2 cm o más; si no, 0,75 cm del
        # texto, nunca menos de 0,5 cm del borde.
        s.header_distance = Emu(max(int(Cm(0.5)), min(int(Cm(1.25)), int(s.top_margin) - int(Cm(0.75)))))
        s.footer_distance = Emu(max(int(Cm(0.5)), min(int(Cm(1.25)), int(s.bottom_margin) - int(Cm(0.75)))))


# Estilos.

def _fuente_en(rpr, fuente: str | None) -> None:
    """Quita la letra del tema (manda sobre `font.name`) y pone `fuente` si se da."""
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        if not fuente:
            return
        rfonts = _poner_hijo(rpr, OxmlElement("w:rFonts"), _ORDEN_RPR)
    for atributo in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        rfonts.attrib.pop(qn(atributo), None)
    if fuente:
        for atributo in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rfonts.set(qn(atributo), fuente)


def _formato_de_estilo(estilo, *, tam=None, color=None, negrita=None, cursiva=None, antes=None, despues=None,
                       alinear=None, fuente=None, quitar_borde=False, mayusculas=None) -> None:
    rpr = estilo.element.get_or_add_rPr()
    _fuente_en(rpr, fuente)
    if tam is not None:
        estilo.font.size = Pt(tam)
    if color is not None:
        estilo.font.color.rgb = hex_to_rgb(color)
    if negrita is not None:
        estilo.font.bold = negrita
    if cursiva is not None:
        estilo.font.italic = cursiva
    if mayusculas is not None:
        estilo.font.all_caps = mayusculas
    pf = estilo.paragraph_format
    if antes is not None:
        pf.space_before = Pt(antes)
    if despues is not None:
        pf.space_after = Pt(despues)
    if alinear is not None:
        pf.alignment = alinear
    if quitar_borde:
        ppr = estilo.element.get_or_add_pPr()
        for b in ppr.findall(qn("w:pBdr")):
            ppr.remove(b)


def _crear_estilo_parrafo(lz: _Lienzo, nombre: str, nivel_contorno: int | None = None):
    """Un estilo de párrafo de los de Word que la plantilla no trae guardado."""
    try:
        st = lz.doc.styles.add_style(nombre, WD_STYLE_TYPE.PARAGRAPH, builtin=True)
    except ValueError:
        lz.olvidar_estilos()
        return lz.estilo(nombre)
    normal = lz.estilo("Normal")
    if normal is not None:
        st.base_style = normal
        st.next_paragraph_style = normal
    st.quick_style = True
    if nivel_contorno is not None:
        _poner_hijo(st.element.get_or_add_pPr(), _w("outlineLvl", val=nivel_contorno), _ORDEN_PPR)
        st.paragraph_format.keep_with_next = True
    lz.olvidar_estilos()
    return st


def _estilo_de_xml(lz: _Lienzo, xml: str):
    lz.doc.styles.element.append(parse_xml(xml))
    lz.olvidar_estilos()


def _adornar_estilo(lz: _Lienzo, estilo, spec: dict) -> None:
    """Lo que un estilo de documento pone de más a un título: versalitas, espaciado y adorno."""
    if estilo is None:
        return
    if spec.get("versalitas"):
        estilo.font.small_caps = True
    if spec.get("mayusculas"):
        estilo.font.all_caps = True
    if spec.get("espaciado"):
        _poner_hijo(estilo.element.get_or_add_rPr(), _w("spacing", val=int(spec["espaciado"])), _ORDEN_RPR)
    adorno = spec.get("adorno")
    if not adorno:
        return
    ppr = estilo.element.get_or_add_pPr()
    pal = lz.paleta
    bordes = OxmlElement("w:pBdr")
    if adorno == "barra":
        # Barra a la izquierda, a `space` pt. Bordes superior e inferior en `nil`:
        # sin ellos la raya cubre también el aire de antes y después.
        bordes.append(_w("top", val="nil"))
        bordes.append(_w("left", val="single", sz=36, space=8, color=pal["acento"]))
        bordes.append(_w("bottom", val="nil"))
        _poner_hijo(ppr, bordes, _ORDEN_PPR)
        _poner_hijo(ppr, _w("ind", left=250), _ORDEN_PPR)
    elif adorno == "filete":
        bordes.append(_w("bottom", val="single", sz=6, space=6, color=pal["acento"]))
        _poner_hijo(ppr, bordes, _ORDEN_PPR)
    elif adorno == "banda":
        # Fondo de color a todo el ancho: el sombreado del párrafo llega hasta sus
        # bordes, y unos bordes del mismo color dan el relleno de la banda.
        for lado, aire in (("top", 4), ("left", 6), ("bottom", 4), ("right", 6)):
            bordes.append(_w(lado, val="single", sz=4, space=aire, color=pal["principal"]))
        _poner_hijo(ppr, bordes, _ORDEN_PPR)
        _poner_hijo(ppr, _w("shd", val="clear", color="auto", fill=pal["principal"]), _ORDEN_PPR)
        _poner_hijo(ppr, _w("ind", left=130, right=130), _ORDEN_PPR)


def _preparar_estilos(lz: _Lienzo) -> None:
    pal, aj, pr = lz.paleta, lz.ajustes, lz.preset
    lz.tam = float(aj.get("font_size") or pr["tam"])
    lz.fuente = aj.get("font_name") or aj.get("fuente") or (None if lz.plantilla else pr["fuente"])
    fuente_titulos = aj.get("heading_font") or pr.get("fuente_titulos") or None
    tam = lz.tam

    # Con plantilla se usan SUS estilos: solo se crean los que falten.
    faltan = {"Title": None, "Subtitle": None, "Heading 1": 0, "Heading 2": 1, "Heading 3": 2, "Caption": None}
    creados = set()
    for nombre, nivel in faltan.items():
        if lz.estilo(nombre) is None:
            _crear_estilo_parrafo(lz, nombre, nivel)
            creados.add(nombre)

    if not lz.plantilla:
        # Cuerpo en los valores por defecto, no en Normal, para que `Tabla Atlas` pueda fijar letra
        # y espaciado.
        dd = lz.doc.styles.element.find(qn("w:docDefaults"))
        rpr = _x(dd, "./w:rPrDefault/w:rPr")[0]
        _fuente_en(rpr, lz.fuente)
        for viejo in rpr.findall(qn("w:color")):
            rpr.remove(viejo)
        _poner_hijo(rpr, _w("color", val=pal["texto"]), _ORDEN_RPR)
        _poner_hijo(rpr, _w("sz", val=int(round(tam * 2))), _ORDEN_RPR)
        _poner_hijo(rpr, _w("szCs", val=int(round(tam * 2))), _ORDEN_RPR)
        ppr = _x(dd, "./w:pPrDefault/w:pPr")[0]
        interlineado = float(aj.get("line_spacing") or pr["interlineado"])
        _poner_hijo(ppr, _w("spacing", after=int(round(pr["despues"] * 20)), line=int(round(240 * interlineado)),
                            lineRule="auto"), _ORDEN_PPR)
        normal = lz.estilo("Normal")
        justificar = aj.get("justify", aj.get("justificar"))
        if justificar is None:
            justificar = str(aj.get("align", "")).lower() == "justify" or pr["justificar"]
        if justificar:
            normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            lz.justificado = True
            # Con texto justificado, Word estira hasta el margen un renglón que acaba en salto de
            # línea. La opción `doNotExpandShiftReturn` lo evita.
            compat = lz.doc.settings.element.find(qn("w:compat"))
            if compat is not None and compat.find(qn("w:doNotExpandShiftReturn")) is None:
                compat.insert(0, _w("doNotExpandShiftReturn"))
        izquierda = WD_ALIGN_PARAGRAPH.LEFT
        t = pr["titulo"]
        _formato_de_estilo(lz.estilo("Title"), tam=t["tam"] or tam, color=_color(lz, t["color"]),
                           negrita=t.get("negrita", True), cursiva=t.get("cursiva"), antes=0, despues=t["despues"],
                           fuente=fuente_titulos, quitar_borde=True, alinear=_alineacion(t.get("alinear")))
        _adornar_estilo(lz, lz.estilo("Title"), t)
        t = pr["subtitulo"]
        _formato_de_estilo(lz.estilo("Subtitle"), tam=t["tam"] or tam, color=_color(lz, t["color"]),
                           negrita=t.get("negrita"), cursiva=t.get("cursiva", False), antes=0, despues=t["despues"],
                           fuente=fuente_titulos, alinear=_alineacion(t.get("alinear")))
        if pr["norma"]:
            # «Title» y «Subtitle» traen interlineado sencillo en la plantilla: se fija el
            # interlineado del cuerpo.
            for nombre in ("Title", "Subtitle"):
                lz.estilo(nombre).paragraph_format.line_spacing = interlineado
        for nivel, t in enumerate(pr["titulos"], start=1):
            st = lz.estilo(f"Heading {nivel}")
            _formato_de_estilo(st, tam=tam + t["tam"], color=_color(lz, t["color"]), negrita=t.get("negrita", True),
                               cursiva=t.get("cursiva", False), antes=t["antes"], despues=t["despues"],
                               fuente=lz.fuente if t.get("fuente") == "cuerpo" else fuente_titulos,
                               alinear=_alineacion(t.get("alinear")))
            st.paragraph_format.keep_with_next = True
            st.paragraph_format.keep_together = True
            _adornar_estilo(lz, st, t)
        h4 = lz.estilo("Heading 4")
        if h4 is not None:
            t = pr["h4"]
            _formato_de_estilo(h4, tam=tam, color=_color(lz, t["color"]), negrita=True, cursiva=False,
                               antes=t["antes"], despues=t["despues"], fuente=fuente_titulos, alinear=izquierda)
        t = pr["leyenda"]
        _formato_de_estilo(lz.estilo("Caption"), tam=t["tam"] or tam, color=_color(lz, t["color"]), negrita=False,
                           cursiva=t.get("cursiva", False), antes=t["antes"], despues=t["despues"])
        if pr["norma"]:
            # El estilo «Caption» trae interlineado sencillo en la plantilla: se fija el mismo
            # interlineado del cuerpo.
            lz.estilo("Caption").paragraph_format.line_spacing = interlineado
        t = pr["marginal"]
        for nombre in ("Header", "Footer"):
            st = lz.estilo(nombre)
            if st is not None:
                _formato_de_estilo(st, tam=t["tam"] or tam, color=_color(lz, t["color"]))
                ppr_hf = st.element.get_or_add_pPr()
                tabs = OxmlElement("w:tabs")
                tabs.append(_w("tab", val="right", pos=_twips(lz.ancho_util())))
                _poner_hijo(ppr_hf, tabs, _ORDEN_PPR)
                if interlineado > 1.5:
                    # El encabezado va con interlineado sencillo aunque el documento sea a doble
                    # espacio (APA).
                    _poner_hijo(ppr_hf, _w("spacing", after=0, line=240, lineRule="auto"), _ORDEN_PPR)
        cita = lz.estilo("Quote")
        if cita is not None:
            t = pr["cita"]
            _formato_de_estilo(cita, tam=tam, color=pal["suave"], cursiva=t["cursiva"], antes=6, despues=10)
            if t.get("sangria_cm"):
                # La cita en bloque de APA: toda sangrada, sin cursiva ni comillas.
                cita.paragraph_format.left_indent = Cm(t["sangria_cm"])
                cita.paragraph_format.right_indent = Cm(0)
        if pr["norma"]:
            # APA en negro: el enlace (un DOI, una URL) como el resto del texto.
            enlace = _estilo_enlace(lz)
            enlace.font.color.rgb = hex_to_rgb(pal["texto"])
            enlace.font.underline = False
    else:
        # Lo creado en una plantilla toma su letra (hereda de su Normal) y nuestros tamaños.
        for nombre, t, color in (("Title", 24, pal["principal"]), ("Subtitle", 13, pal["suave"]),
                                 ("Heading 1", tam + 5, pal["principal"]), ("Heading 2", tam + 2, pal["principal"]),
                                 ("Heading 3", tam + 0.5, pal["h3"]), ("Caption", 9, pal["suave"])):
            if nombre in creados:
                _formato_de_estilo(lz.estilo(nombre), tam=t, color=color,
                                   negrita=nombre.startswith(("Title", "Heading")), antes=12 if "Heading" in nombre else 0,
                                   despues=4)
    _estilo_enlace(lz)


def _estilo_enlace(lz: _Lienzo):
    st = lz.estilo("Hyperlink")
    if st is None:
        _estilo_de_xml(lz, f'<w:style {nsdecls("w")} w:type="character" w:styleId="Hyperlink">'
                           f'<w:name w:val="Hyperlink"/><w:uiPriority w:val="99"/><w:unhideWhenUsed/>'
                           f'<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>')
        st = lz.estilo("Hyperlink")
    return st


def _estilo_de_tabla(lz: _Lienzo, pedido: str | None = None):
    """El estilo de una tabla de datos: el pedido, el de la plantilla o «Tabla Atlas»."""
    for nombre in (pedido, lz.ajustes.get("table_style")):
        if nombre:
            st = lz.estilo(nombre)
            if st is not None and st.type == WD_STYLE_TYPE.TABLE:
                return st
    if lz.plantilla and lz.estilo_tabla_base:
        st = lz.estilo(lz.estilo_tabla_base)
        if st is not None:
            return st
    st = lz.estilo("Tabla Atlas")
    if st is not None:
        return st
    pal = lz.paleta
    base = '<w:basedOn w:val="TableNormal"/>' if lz.estilo("TableNormal") is not None else ""
    sz = int(round((lz.tam + lz.preset["tabla_tam"]) * 2))
    bordes, partes = _XML_DE_TABLA[lz.preset["tabla"]](pal)
    _estilo_de_xml(lz, f'''<w:style {nsdecls("w")} w:type="table" w:customStyle="1" w:styleId="TablaAtlas">
  <w:name w:val="Tabla Atlas"/>{base}<w:uiPriority w:val="40"/>
  <w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>
  <w:rPr><w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/></w:rPr>
  <w:tblPr>
    <w:tblStyleRowBandSize w:val="1"/>
    <w:tblBorders>
{bordes}
    </w:tblBorders>
    <w:tblCellMar><w:top w:w="72" w:type="dxa"/><w:left w:w="115" w:type="dxa"/><w:bottom w:w="72" w:type="dxa"/><w:right w:w="115" w:type="dxa"/></w:tblCellMar>
  </w:tblPr>
{partes}
</w:style>''')
    return lz.estilo("Tabla Atlas")


def _bordes_xml(**lados) -> str:
    """`top=(sz, color)` o None (sin raya) para cada lado de `w:tblBorders`, en su orden."""
    salida = []
    for lado in ("top", "left", "bottom", "right", "insideH", "insideV"):
        valor = lados.get(lado)
        if valor is None:
            salida.append(f'      <w:{lado} w:val="nil"/>')
        else:
            salida.append(f'      <w:{lado} w:val="single" w:sz="{valor[0]}" w:space="0" w:color="{valor[1]}"/>')
    return "\n".join(salida)


def _tabla_banda(pal):
    return _bordes_xml(top=(4, pal['borde']), bottom=(8, pal['principal']), insideH=(4, pal['linea'])), f'''  <w:tblStylePr w:type="firstRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="FFFFFF"/></w:rPr>
    <w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="{pal['principal']}"/></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="lastRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="{pal['principal']}"/></w:rPr>
    <w:tcPr><w:tcBorders><w:top w:val="single" w:sz="8" w:space="0" w:color="{pal['principal']}"/></w:tcBorders>
      <w:shd w:val="clear" w:color="auto" w:fill="{pal['fondo']}"/></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="band1Horz"><w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="{pal['cebra']}"/></w:tcPr></w:tblStylePr>'''


def _tabla_suave(pal):
    return _bordes_xml(top=(4, pal['linea']), bottom=(6, pal['borde']), insideH=(4, pal['linea'])), f'''  <w:tblStylePr w:type="firstRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="{pal['principal']}"/></w:rPr>
    <w:tcPr><w:tcBorders><w:bottom w:val="single" w:sz="8" w:space="0" w:color="{pal['principal']}"/></w:tcBorders>
      <w:shd w:val="clear" w:color="auto" w:fill="{pal['fondo']}"/></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="lastRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="{pal['principal']}"/></w:rPr>
    <w:tcPr><w:tcBorders><w:top w:val="single" w:sz="8" w:space="0" w:color="{pal['principal']}"/></w:tcBorders></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="band1Horz"><w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="{pal['cebra']}"/></w:tcPr></w:tblStylePr>'''


def _tabla_filetes(pal, fino=False):
    # «elegante» (raya gruesa arriba y abajo, sin fondos) y «minimalista» (lo mismo en grises
    # finos, con rayas entre filas).
    tinta = pal["texto"]
    gris = _mezclar(tinta, "FFFFFF", 0.82)
    if fino:
        bordes = _bordes_xml(top=(4, _mezclar(tinta, "FFFFFF", 0.4)), bottom=(4, _mezclar(tinta, "FFFFFF", 0.4)),
                             insideH=(2, gris))
    else:
        bordes = _bordes_xml(top=(12, tinta), bottom=(12, tinta))
    return bordes, f'''  <w:tblStylePr w:type="firstRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="{tinta}"/></w:rPr>
    <w:tcPr><w:tcBorders><w:bottom w:val="single" w:sz="{4 if fino else 6}" w:space="0" w:color="{tinta}"/></w:tcBorders></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="lastRow">
    <w:rPr><w:b/><w:bCs/></w:rPr>
    <w:tcPr><w:tcBorders><w:top w:val="single" w:sz="{4 if fino else 6}" w:space="0" w:color="{tinta}"/></w:tcBorders></w:tcPr>
  </w:tblStylePr>'''


def _tabla_color(pal):
    return _bordes_xml(bottom=(12, pal['acento']), insideH=(4, pal['linea'])), f'''  <w:tblStylePr w:type="firstRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="FFFFFF"/></w:rPr>
    <w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="{pal['principal']}"/></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="lastRow">
    <w:rPr><w:b/><w:bCs/><w:color w:val="{pal['principal']}"/></w:rPr>
    <w:tcPr><w:tcBorders><w:top w:val="single" w:sz="8" w:space="0" w:color="{pal['acento']}"/></w:tcBorders></w:tcPr>
  </w:tblStylePr>
  <w:tblStylePr w:type="band1Horz"><w:tcPr><w:shd w:val="clear" w:color="auto" w:fill="{pal['acento_fondo']}"/></w:tcPr></w:tblStylePr>'''


def _tabla_apa(pal):
    # APA 7: sin fondos ni negritas. La cabecera centrada la pone `_bloque_tabla`.
    return _bordes_xml(top=(8, "000000"), bottom=(8, "000000")), '''  <w:tblStylePr w:type="firstRow">
    <w:tcPr><w:tcBorders><w:bottom w:val="single" w:sz="6" w:space="0" w:color="000000"/></w:tcBorders></w:tcPr>
  </w:tblStylePr>'''


# Tablas de datos de cada estilo (`preset["tabla"]`): (bordes, partes) del XML de «Tabla Atlas».
_XML_DE_TABLA = {"banda": _tabla_banda, "suave": _tabla_suave, "filetes": _tabla_filetes,
                 "finas": lambda pal: _tabla_filetes(pal, fino=True), "color": _tabla_color, "apa": _tabla_apa}


def _estilos_de_indice(lz: _Lienzo, niveles: int) -> None:
    if lz.estilo("TOC Heading") is None:
        h1 = lz.estilo("Heading 1")
        base = f'<w:basedOn w:val="{h1.style_id}"/>' if h1 is not None else ""
        _estilo_de_xml(lz, f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="TOCHeading"><w:name w:val="TOC Heading"/>'
                           f'{base}<w:next w:val="Normal"/><w:uiPriority w:val="39"/><w:unhideWhenUsed/><w:qFormat/>'
                           f'<w:pPr><w:outlineLvl w:val="9"/></w:pPr></w:style>')
    else:
        # La plantilla de python-docx trae un Heading 1 azul sin contorno:
        # se redefine con nuestros colores.
        st = lz.estilo("TOC Heading")
        if not lz.plantilla:
            # Toma el H1 del preset, del que hereda el adorno.
            # Sobre el color principal, el blanco de la banda «creativo» quedaría invisible.
            h1 = lz.preset["titulos"][0]
            _formato_de_estilo(st, tam=lz.tam + h1["tam"], color=_color(lz, h1["color"]),
                               negrita=h1.get("negrita", True), antes=0, despues=10)
    tab = _twips(lz.ancho_util())
    for n in range(1, niveles + 1):
        if lz.estilo(f"toc {n}", f"TOC {n}", f"TOC{n}") is None:
            negrita = "<w:b/>" if n == 1 else ""
            _estilo_de_xml(lz, f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="TOC{n}"><w:name w:val="toc {n}"/>'
                               f'<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:uiPriority w:val="39"/><w:unhideWhenUsed/>'
                               f'<w:pPr><w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{tab}"/></w:tabs>'
                               f'<w:spacing w:before="{60 if n == 1 else 0}" w:after="{60 if n == 1 else 30}"/>'
                               f'<w:ind w:left="{(n - 1) * 284}"/></w:pPr><w:rPr>{negrita}</w:rPr></w:style>')


# Numeración de listas

def _parte_numeracion(doc):
    try:
        return doc.part.part_related_by(RT.NUMBERING)
    except KeyError:
        # python-docx no sabe crearla (`NumberingPart.new` no está hecho): se crea a mano.
        from docx.opc.constants import CONTENT_TYPE as CT
        from docx.opc.packuri import PackURI
        from docx.parts.numbering import NumberingPart
        parte = NumberingPart(PackURI("/word/numbering.xml"), CT.WML_NUMBERING,
                              parse_xml(f'<w:numbering {nsdecls("w")}/>'), doc.part.package)
        doc.part.relate_to(parte, RT.NUMBERING)
        return parte


def _nueva_lista(lz: _Lienzo, tipo: str) -> int:
    """Un `numId` nuevo: cada lista numerada empieza en 1."""
    numeracion = _parte_numeracion(lz.doc).element
    # En una barra lateral oscura las viñetas toman el color del texto (blanco).
    # Es otra definición, con su propia clave.
    clave = f"{tipo}:{lz.color_texto}" if lz.color_texto else tipo
    if clave not in lz.abstractos:
        ids = [int(v) for v in _x(numeracion, "./w:abstractNum/@w:abstractNumId") if str(v).isdigit()]
        aid = max(ids + [-1]) + 1
        niveles = []
        color = lz.color_texto or lz.paleta["acento_texto"]  # Un acento claro (naranja) no se lee en el «–».
        # Con plantilla, el número o la viñeta toman la letra del párrafo (la de la plantilla).
        letra = f'<w:rFonts w:ascii="{lz.fuente}" w:hAnsi="{lz.fuente}" w:hint="default"/>' if lz.fuente else ""
        for n in range(9):
            izquierda, colgante = 567 * (n + 1), 284 if tipo == "bullet" else 340
            if tipo == "bullet":
                formato, texto = "bullet", _VINETAS[n % 3]
            else:
                formato, modelo = _NUMEROS[n % 3]
                texto = re.sub(r"%\d", f"%{n + 1}", modelo)
            niveles.append(f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{formato}"/>'
                           f'<w:lvlText w:val="{texto}"/><w:lvlJc w:val="left"/>'
                           f'<w:pPr><w:ind w:left="{izquierda}" w:hanging="{colgante}"/></w:pPr>'
                           f'<w:rPr>{letra}<w:color w:val="{color}"/></w:rPr></w:lvl>')
        abstracto = parse_xml(f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{aid}">'
                              f'<w:multiLevelType w:val="hybridMultilevel"/>{"".join(niveles)}</w:abstractNum>')
        primero = numeracion.find(qn("w:num"))
        if primero is not None:
            primero.addprevious(abstracto)
        else:
            numeracion.append(abstracto)
        lz.abstractos[clave] = aid
    ids = [int(v) for v in _x(numeracion, "./w:num/@w:numId") if str(v).isdigit()]
    nid = max(ids + [0]) + 1
    reinicio = ('<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>' if tipo == "number" else "")
    num = parse_xml(f'<w:num {nsdecls("w")} w:numId="{nid}"><w:abstractNumId w:val="{lz.abstractos[clave]}"/>{reinicio}</w:num>')
    limpieza = numeracion.find(qn("w:numIdMacAtCleanup"))
    if limpieza is not None:
        limpieza.addprevious(num)
    else:
        numeracion.append(num)
    return nid


# Párrafos y texto con formato

def _parrafo(lz: _Lienzo, estilo=None, titulo: bool = False):
    p = lz.nuevo_parrafo(estilo)
    if lz.celda is not None and lz.justificado and not titulo:
        # Justificado en una columna de 6 cm abre ríos entre las palabras: a la izquierda
        # (un `align` pedido lo cambia después).
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    if lz.salto_pendiente:
        p.paragraph_format.page_break_before = True
        lz.salto_pendiente = False
    elif lz.tras_tabla and (not titulo or lz.preset["norma"]):
        # Tras una tabla o un recuadro, el párrafo lleva 10 pt de aire antes.
        # Un título solo lo lleva en APA, donde su estilo no trae aire.
        p.paragraph_format.space_before = Pt(10)
    lz.tras_tabla = False
    return p


def _parrafo_minimo(lz: _Lienzo):
    """Un párrafo de 1 pt: lo que Word necesita tras una tabla, o el salto antes de una tabla."""
    p = lz.nuevo_parrafo()
    pf = p.paragraph_format
    pf.space_before = pf.space_after = Pt(0)
    pf.line_spacing = Pt(1)
    ppr = p._p.get_or_add_pPr()
    rpr = OxmlElement("w:rPr")
    rpr.append(_w("sz", val=2))
    rpr.append(_w("szCs", val=2))
    _poner_hijo(ppr, rpr, _ORDEN_PPR)
    if lz.salto_pendiente:
        pf.page_break_before = True
        lz.salto_pendiente = False
    lz.tras_tabla = False
    return p


def _antes_de_tabla(lz: _Lienzo, aire: float = 8):
    """Antes de una tabla: el salto pendiente, o un párrafo que la separe de la tabla anterior.
    Sin esa separación, Word funde en una dos tablas pegadas. Devuelve ese párrafo o None.
    """
    hijos = [h for h in lz.contenedor() if _local(h) not in ("sectPr", "tcPr")]
    pegada = bool(hijos) and _local(hijos[-1]) == "tbl"
    if not (lz.salto_pendiente or pegada):
        return None
    p = _parrafo_minimo(lz)
    if pegada and not p.paragraph_format.page_break_before:
        p.paragraph_format.space_before = Pt(aire)
    return p


def _sin_markdown(texto) -> str:
    return re.sub(r"\*\*(.+?)\*\*|(?<![\w*])\*([^\s*](?:[^*]*?[^\s*])?)\*(?![\w*])",
                  lambda m: m.group(1) or m.group(2), str(texto or ""))


def _partir_markdown(texto: str) -> list:
    """`**negrita**`, `*cursiva*` y `[texto](https://…)` a trozos con formato; nada de asteriscos en Word."""
    piezas, pos = [], 0
    for m in _MARKDOWN.finditer(texto):
        if m.start() > pos:
            piezas.append((texto[pos:m.start()], {}))
        if m.group("b") is not None:
            piezas.append((m.group("b"), {"bold": True}))
        elif m.group("i") is not None:
            piezas.append((m.group("i"), {"italic": True}))
        else:
            piezas.append((m.group("lt"), {"link": m.group("lu")}))
        pos = m.end()
    if pos < len(texto):
        piezas.append((texto[pos:], {}))
    return piezas


def _formato_de_run(run, f: dict) -> None:
    for clave, atributo in (("bold", "bold"), ("italic", "italic"), ("underline", "underline"),
                            ("strike", "strike"), ("superscript", "superscript"), ("subscript", "subscript")):
        if f.get(clave) is not None:
            setattr(run.font, atributo, bool(f[clave]))
    if f.get("color"):
        run.font.color.rgb = hex_to_rgb(f["color"])
    if f.get("size") or f.get("font_size"):
        try:
            run.font.size = Pt(float(f.get("size") or f.get("font_size")))
        except (TypeError, ValueError):
            pass
    if f.get("font"):
        run.font.name = str(f["font"])
    if f.get("code"):
        run.font.name = "Consolas"


def _enlace(lz: _Lienzo, p, texto: str, f: dict) -> None:
    url = str(f.get("link") or "")
    if not re.match(r"(https?://|mailto:)", url):
        run = p.add_run(texto)
        _formato_de_run(run, {k: v for k, v in f.items() if k != "link"})
        return
    rid = p.part.relate_to(url, RT.HYPERLINK, is_external=True)
    enlace = OxmlElement("w:hyperlink")
    enlace.set(qn("r:id"), rid)
    enlace.set(qn("w:history"), "1")
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    estilo = _estilo_enlace(lz)
    rpr.append(_w("rStyle", val=estilo.style_id if estilo is not None else "Hyperlink"))
    if lz.color_texto:
        rpr.append(_w("color", val=lz.color_texto))  # el azul del enlace no se lee en una barra oscura
    run.append(rpr)
    t = OxmlElement("w:t")
    _escribir_t(t, texto)
    run.append(t)
    enlace.append(run)
    p._p.append(enlace)


def _escribir(lz: _Lienzo, p, el: dict, base: dict | None = None) -> None:
    """Escribe el texto de un bloque: `runs` [{text, bold, italic, underline, color, link}] o
    `text`. Con markdown: **negrita**, *cursiva*, [enlace](url). `base` da el formato del bloque
    entero.
    """
    base = {k: v for k, v in (base or {}).items() if v not in (None, False, "")}
    runs = el.get("runs")
    if isinstance(runs, list) and runs:
        piezas = [(r, {}) if isinstance(r, str) else (str(r.get("text", "") if isinstance(r, dict) else r),
                                                       r if isinstance(r, dict) else {}) for r in runs]
    else:
        valor = "" if el.get("text") is None else str(el.get("text", ""))
        valor = _limpiar_formulas(valor)  # Quita `$` del LaTeX y el «\\n» literal.
        piezas = []
        if "$" in valor:
            # `$…$` y `$$…$$`: ecuaciones nativas de Word, en línea y aparte.
            # Se apartan antes del markdown: si no, una negrita con fórmula se partiría.
            formulas, protegido = [], []
            for trozo, es_formula, aparte in _partir_formulas(valor):
                if es_formula:
                    protegido.append("\ue000%d\ue001" % len(formulas))
                    formulas.append((trozo, aparte))
                else:
                    protegido.append(trozo)
            for texto_md, fmt in _partir_markdown("".join(protegido)):
                for k, parte in enumerate(_RE_MARCA_FORMULA.split(texto_md)):
                    if k % 2:
                        latex, aparte = formulas[int(parte)]
                        piezas.append((latex, {**fmt, "math": True, "aparte": aparte}))
                    elif parte:
                        piezas.append((parte, fmt))
        else:
            piezas = _partir_markdown(valor)
    try:
        lz.escritos.append(p._p)           # la pasada final de fórmulas no vuelve a tocar este párrafo
    except Exception:
        pass
    for texto, f in piezas:
        if not texto and not f.get("latex"):
            continue
        if f.get("math") or f.get("latex"):
            # Word solo muestra «aparte» una ecuación que está sola en su párrafo.
            # Con texto al lado la pinta en línea, aunque sea un oMathPara.
            p._p.append(omml_de_latex(f.get("latex") or texto, aparte=bool(f.get("aparte")) and len(piezas) == 1))
            continue
        formato = {**base, **{k: v for k, v in f.items() if k != "text"}}
        if lz.color_texto and not formato.get("color"):
            formato["color"] = lz.color_texto
        if formato.get("link"):
            _enlace(lz, p, texto, formato)
        else:
            _formato_de_run(p.add_run(texto), formato)


def _alinear(p, valor) -> None:
    alineaciones = {"center": WD_ALIGN_PARAGRAPH.CENTER, "centro": WD_ALIGN_PARAGRAPH.CENTER,
                    "right": WD_ALIGN_PARAGRAPH.RIGHT, "derecha": WD_ALIGN_PARAGRAPH.RIGHT,
                    "left": WD_ALIGN_PARAGRAPH.LEFT, "izquierda": WD_ALIGN_PARAGRAPH.LEFT,
                    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY, "justificado": WD_ALIGN_PARAGRAPH.JUSTIFY}
    if valor and str(valor).lower() in alineaciones:
        p.alignment = alineaciones[str(valor).lower()]


def _es_item_suelto(el: dict) -> bool:
    return el.get("type") == "paragraph" and str(el.get("style") or "").strip().lower() in (_ES_VINETA | _ES_NUMERO)


def _item(lz: _Lienzo, contenido: dict, num_id: int, nivel: int):
    estilo = lz.estilo("List Paragraph")
    p = _parrafo(lz, estilo)
    numpr = p._p.get_or_add_pPr().get_or_add_numPr()
    numpr.get_or_add_ilvl().val = max(0, min(8, nivel))
    numpr.get_or_add_numId().val = num_id
    if estilo is None:
        p.paragraph_format.space_after = Pt(2)
    if lz.celda is not None:
        # En una columna estrecha, una sangría grande se come el ancho útil:
        # la sangría de cada nivel es de 0,5 cm.
        p.paragraph_format.left_indent = Cm(0.5 * (nivel + 1))
        p.paragraph_format.first_line_indent = Cm(-0.45)
    _escribir(lz, p, contenido, base={"bold": contenido.get("bold"), "italic": contenido.get("italic"),
                                      "color": contenido.get("color")})
    return p


# Bloques

def _bloque_titulo(lz: _Lienzo, el: dict) -> None:
    try:
        nivel = int(el.get("level", 1))
    except (TypeError, ValueError):
        nivel = 1
    nivel = max(0, min(4, nivel))
    estilo = lz.estilo("Title") if nivel == 0 else (lz.estilo(f"Heading {nivel}") or lz.estilo("Heading 3"))
    p = _parrafo(lz, estilo, titulo=True)
    run = p.add_run(_sin_markdown(el.get("text", "")))
    if estilo is None:
        run.bold = True
        run.font.size = Pt(lz.tam + max(0, 6 - nivel * 2))
    if lz.color_texto:
        run.font.color.rgb = hex_to_rgb(lz.color_texto)
    if nivel == 0 and lz.celda is not None:
        # El nombre de una hoja de vida va a la izquierda, con su columna: centrado
        # (el «Title» del elegante) quedaría suelto.
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    _alinear(p, el.get("align"))
    if el.get("border") in ("top", "bottom"):
        add_paragraph_border(p, color_hex=lz.paleta["borde"], size=6, border_type=el["border"], space=4)


def _bloque_parrafo(lz: _Lienzo, el: dict) -> None:
    valor = el.get("text")
    if isinstance(valor, str) and "$$" in valor and not el.get("runs"):
        piezas = _partir_formulas(valor)
        if len(piezas) > 1 and any(aparte for _, _, aparte in piezas):
            for trozo, es_formula, aparte in piezas:
                if es_formula and aparte:
                    _bloque_ecuacion(lz, {"latex": trozo})
                elif trozo.strip():
                    _bloque_parrafo(lz, {**el, "text": ("$%s$" % trozo) if es_formula else trozo})
            return
    estilo_pedido = str(el.get("style") or "").strip()
    clave = estilo_pedido.lower()
    if clave in _ES_VINETA or clave in _ES_NUMERO:
        tipo = "number" if clave in _ES_NUMERO else "bullet"
        if lz.lista is None or lz.lista[0] != tipo:
            lz.lista = (tipo, _nueva_lista(lz, tipo))
        try:
            nivel = int(el.get("level", 1)) - 1
        except (TypeError, ValueError):
            nivel = 0
        _item(lz, el, lz.lista[1], nivel)
        return
    estilo = None
    if clave in ("quote", "cita"):
        estilo = lz.estilo("Quote")
    elif clave in ("caption", "leyenda", "nota"):
        estilo = lz.estilo("Caption")
    elif estilo_pedido and clave != "normal":
        estilo = lz.estilo(estilo_pedido)  # un estilo propio de la plantilla, por su nombre
    p = _parrafo(lz, estilo)
    _alinear(p, el.get("align"))
    sangria = lz.preset["sangria_cm"]
    if (sangria and estilo is None and lz.celda is None
            and str(el.get("align") or "left").lower() in ("left", "izquierda", "justify", "justificado")):
        # APA: sangría solo en el cuerpo, no en listas, tablas, leyendas ni referencias.
        # En el párrafo, no en Normal, que la heredarían celdas y recuadros.
        p.paragraph_format.first_line_indent = Cm(sangria)
    _escribir(lz, p, el, base={"bold": el.get("bold"), "italic": el.get("italic"), "color": el.get("color"),
                               "size": el.get("font_size")})
    if el.get("border") in ("top", "bottom"):
        add_paragraph_border(p, color_hex=lz.paleta["borde"], size=6, border_type=el["border"])
    if el.get("keep_with_next"):
        p.paragraph_format.keep_with_next = True
    for clave, atributo in (("space_before", "space_before"), ("antes", "space_before"),
                            ("space_after", "space_after"), ("despues", "space_after")):
        if _numero_en(el.get(clave)) is not None:
            setattr(p.paragraph_format, atributo, Pt(max(0.0, min(200.0, _numero_en(el.get(clave))))))


# Convierte LaTeX en ecuaciones nativas de Word (OMML), sin dependencias.
# Lo que no conoce se escribe tal cual: nunca tumba el documento.

_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_RE_TOKEN_LATEX = re.compile(r"\\[A-Za-z]+|\\\\|\\.|[{}^_&]|\s+|.", re.S)
_RE_MARCA_FORMULA = re.compile("\ue000(\\d+)\ue001")
_RE_MATES_EN_LINEA = re.compile(r"(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<!\\)\$([^$\n]+?)(?<!\\)\$", re.S)

_SIMBOLOS_LATEX = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ", "eta": "η",
    "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π",
    "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "ϕ",
    "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ",
    "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "infty": "∞", "partial": "∂", "nabla": "∇", "cdot": "·", "times": "×", "div": "÷", "pm": "±", "mp": "∓",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈", "equiv": "≡", "sim": "∼",
    "simeq": "≃", "cong": "≅", "propto": "∝", "ll": "≪", "gg": "≫",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "Rightarrow": "⇒", "Leftarrow": "⇐", "leftrightarrow": "↔",
    "Leftrightarrow": "⇔", "mapsto": "↦", "uparrow": "↑", "downarrow": "↓", "implies": "⇒", "iff": "⇔",
    "cdots": "⋯", "ldots": "…", "dots": "…", "vdots": "⋮", "ddots": "⋱", "circ": "∘", "degree": "°", "prime": "′",
    "langle": "⟨", "rangle": "⟩", "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆", "supset": "⊃",
    "supseteq": "⊇", "cup": "∪", "cap": "∩", "setminus": "∖", "forall": "∀", "exists": "∃", "nexists": "∄",
    "emptyset": "∅", "varnothing": "∅", "hbar": "ℏ", "ell": "ℓ", "angle": "∠", "perp": "⊥", "parallel": "∥",
    "wedge": "∧", "vee": "∨", "neg": "¬", "lnot": "¬", "land": "∧", "lor": "∨", "oplus": "⊕", "otimes": "⊗",
    "star": "⋆", "ast": "∗", "bullet": "•", "aleph": "ℵ", "Re": "ℜ", "Im": "ℑ", "wp": "℘", "surd": "√",
    "top": "⊤", "bot": "⊥", "mid": "∣", "nmid": "∤", "therefore": "∴", "because": "∵", "triangle": "△",
    "square": "□", "checkmark": "✓", "%": "%", "$": "$", "&": "&", "#": "#", "_": "_", "{": "{", "}": "}", "|": "‖",
    ",": " ", ";": " ", ":": " ", "!": "", "quad": "  ", "qquad": "    ", " ": " ", "lbrace": "{", "rbrace": "}",
    "lvert": "|", "rvert": "|", "lVert": "‖", "rVert": "‖", "backslash": "\\", "colon": ":", "vert": "|",
    "imath": "ı", "jmath": "ȷ", "ell": "ℓ", "dagger": "†", "ddagger": "‡", "S": "§", "P": "¶", "pounds": "£",
}
_FUNCIONES_LATEX = {"sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
                    "coth", "ln", "log", "lg", "exp", "det", "max", "min", "sup", "inf", "deg", "dim", "gcd", "hom",
                    "senh", "arcsen", "cosec", "csch", "sech", "arccot", "arcsec", "arccsc",
                    "ker", "arg", "sgn", "sen", "tg", "cotg", "Pr"}
_NARIOS_LATEX = {"int": ("∫", "subSup"), "iint": ("∬", "subSup"), "iiint": ("∭", "subSup"), "oint": ("∮", "subSup"),
                 "sum": ("∑", "undOvr"), "prod": ("∏", "undOvr"), "coprod": ("∐", "undOvr"),
                 "bigcup": ("⋃", "undOvr"), "bigcap": ("⋂", "undOvr")}
_ACENTOS_LATEX = {"vec": "\u20d7", "hat": "\u0302", "widehat": "\u0302", "bar": "\u0305", "dot": "\u0307",
                  "ddot": "\u0308", "tilde": "\u0303", "widetilde": "\u0303", "breve": "\u0306", "check": "\u030c",
                  "acute": "\u0301", "grave": "\u0300", "overrightarrow": "\u20d7", "overleftarrow": "\u20d6"}
_DELIMITADORES_LATEX = {"(": "(", ")": ")", "[": "[", "]": "]", "\\{": "{", "\\}": "}", "|": "|", "\\|": "‖",
                        "\\langle": "⟨", "\\rangle": "⟩", "\\lvert": "|", "\\rvert": "|", "\\lVert": "‖",
                        "\\rVert": "‖", "\\lfloor": "⌊", "\\rfloor": "⌋", "\\lceil": "⌈", "\\rceil": "⌉", ".": ""}
_ENTORNOS_MATRIZ = {"matrix": ("", ""), "pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "Bmatrix": ("{", "}"),
                    "vmatrix": ("|", "|"), "Vmatrix": ("‖", "‖"), "cases": ("{", ""), "array": ("", ""),
                    "smallmatrix": ("", "")}
_ENTORNOS_FILAS = {"aligned", "align", "align*", "gather", "gather*", "split", "eqnarray", "eqnarray*", "multline"}
_PARA_LA_E = {"=", "<", ">", ",", ";", "≤", "≥", "≠", "≈", "≡", "→", "⇒", "⇔", "∈", "∝"}
# Corta el cuerpo de un operador grande en relación, coma, cierre o «}» del grupo.
# Sin ese corte se come el denominador de \\frac{\\sum x_i}{n}.
_FIN_DEL_CUERPO = tuple(_PARA_LA_E) + ("&", "\\\\", "\\right", ")", "]", "}") + tuple(
    "\\" + k for k, v in _SIMBOLOS_LATEX.items() if v in _PARA_LA_E)
_ALFABETOS_LATEX = {"mathbb": "double-struck", "mathcal": "script", "mathscr": "script", "mathfrak": "fraktur"}
_OPERADORES_GRANDES = {"bigoplus": "⨁", "bigotimes": "⨂", "bigodot": "⨀", "bigvee": "⋁", "bigwedge": "⋀",
                       "bigsqcup": "⨆", "biguplus": "⨄"}


def _m(etiqueta: str, *hijos, **atributos):
    el = etree.Element("{%s}%s" % (_M_NS, etiqueta), nsmap={"m": _M_NS})
    for clave, valor in atributos.items():
        el.set("{%s}%s" % (_M_NS, clave), str(valor))
    for h in hijos:
        if h is None:
            continue
        if isinstance(h, (list, tuple)):
            for x in h:
                el.append(x)
        else:
            el.append(h)
    return el


def _m_run(texto: str, estilo: str | None = None, scr: str | None = None):
    """Un trozo de ecuación. `estilo`: None (variable), "p" (normal: funciones, unidades), "b"
    (vectores), "bi" o "texto". `scr`: alfabeto double-struck (\\mathbb), script (\\mathcal) o
    fraktur.
    """
    r = _m("r")
    if estilo == "texto":
        r.append(_m("rPr", _m("nor")))
    elif estilo or scr:
        rpr = _m("rPr")
        if scr:
            rpr.append(_m("scr", val=scr))
        if estilo:
            rpr.append(_m("sty", val=estilo))
        r.append(rpr)
    t = _m("t")
    t.text = texto
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    r.append(t)
    return r


def _m_e(fragmento, etiqueta: str = "e"):
    return _m(etiqueta, *list(fragmento or []))


class _Latex:
    """Lee LaTeX y devuelve el contenido de un `m:oMath` (lista de nodos OMML)."""

    def __init__(self, latex: str):
        self.tokens = _RE_TOKEN_LATEX.findall(latex or "")   # con sus espacios: \text y los entornos los necesitan
        self.pos = 0
        self.estilo = None
        self.scr = None
        self.sitio_forzado = None      # \limits / \nolimits delante de los límites de un operador

    # Tokens: la gramática no ve los espacios; `texto_literal` sí.
    def _saltar_espacios(self):
        while self.pos < len(self.tokens) and self.tokens[self.pos].isspace():
            self.pos += 1

    def mirar(self, k: int = 0):
        i, vistos = self.pos, -1
        while i < len(self.tokens):
            if not self.tokens[i].isspace():
                vistos += 1
                if vistos == k:
                    return self.tokens[i]
            i += 1
        return None

    def tomar(self):
        self._saltar_espacios()
        if self.pos >= len(self.tokens):
            return None
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    # Gramática
    def secuencia(self, cierre=None, parar=()):
        """Hasta `cierre` (que se consume) o un token de `parar` (que no); devuelve la lista de nodos."""
        salida = []
        while True:
            t = self.mirar()
            if t is None:
                return salida
            if cierre is not None and t == cierre:
                self.tomar()
                return salida
            if t in parar:
                return salida
            if cierre is None and t == "}":
                self.tomar()              # una llave de más: se ignora
                continue
            if t in ("^", "_"):
                base = [salida.pop()] if salida else []
                salida.append(self.indices(base))
                continue
            atomo = self.atomo()
            if atomo:
                salida.extend(atomo)

    def grupo(self):
        """El argumento de un comando: `{…}`, o el siguiente átomo."""
        t = self.mirar()
        if t is None:
            return []
        if t == "{":
            self.tomar()
            return self.secuencia(cierre="}")
        if t in ("^", "_"):
            return []
        return self.atomo() or []

    def indices(self, base):
        sub = sup = None
        while self.mirar() in ("^", "_"):
            cual = self.tomar()
            arg = self.grupo()
            if cual == "^":
                sup = arg
            else:
                sub = arg
        if sub is not None and sup is not None:
            return _m("sSubSup", _m_e(base), _m_e(sub, "sub"), _m_e(sup, "sup"))
        if sup is not None:
            return _m("sSup", _m_e(base), _m_e(sup, "sup"))
        return _m("sSub", _m_e(base), _m_e(sub, "sub"))

    def limites(self):
        """`_{…}` y `^{…}` tras un operador grande o un límite: (sub, sup) o None cada uno."""
        sub = sup = None
        self.sitio_forzado = None
        while self.mirar() in ("\\limits", "\\nolimits"):
            self.sitio_forzado = "undOvr" if self.tomar() == "\\limits" else "subSup"
        while self.mirar() in ("^", "_"):
            cual = self.tomar()
            arg = self.grupo()
            if cual == "^":
                sup = arg
            else:
                sub = arg
        return sub, sup

    def atomo(self):
        t = self.tomar()
        if t is None:
            return []
        if t == "{":
            return self.secuencia(cierre="}")
        if t == "}":
            return []
        if t == "&":
            return [_m_run("&")]
        if t in ("\\\\", "~"):
            return []
        if t in ("(", "["):
            cierre = ")" if t == "(" else "]"
            marca = self.pos
            dentro = self.secuencia(parar=(cierre, "&", "\\\\"))
            if self.mirar() == cierre:
                self.tomar()
                d = _m("d")
                if t != "(":
                    d.append(_m("dPr", _m("begChr", val=t), _m("endChr", val=cierre)))
                d.append(_m_e(dentro))
                return [d]
            self.pos = marca                       # sin pareja: el carácter tal cual
            return [_m_run(t, self.estilo, self.scr)]
        if t.startswith("\\"):
            return self.comando(t[1:])
        if t == "'":
            return [_m_run("′", self.estilo, self.scr)]
        if t == "*":
            return [_m_run("∗", self.estilo, self.scr)]
        if t == "-":
            return [_m_run("−", self.estilo, self.scr)]
        return [_m_run(t, self.estilo, self.scr)]

    def comando(self, nombre: str):
        if nombre in ("frac", "dfrac", "tfrac", "cfrac"):
            num, den = self.grupo(), self.grupo()
            return [_m("f", _m_e(num, "num"), _m_e(den, "den"))]
        if nombre == "sqrt":
            grado = None
            if self.mirar() == "[":
                self.tomar()
                grado = self.secuencia(cierre="]")
            rad = _m("rad")
            if grado:
                rad.append(_m("deg", *grado))
            else:
                rad.append(_m("radPr", _m("degHide", val="1")))
                rad.append(_m("deg"))
            rad.append(_m_e(self.grupo()))
            return [rad]
        if nombre in _ACENTOS_LATEX:
            return [_m("acc", _m("accPr", _m("chr", val=_ACENTOS_LATEX[nombre])), _m_e(self.grupo()))]
        if nombre in ("overline", "underline"):
            return [_m("bar", _m("barPr", _m("pos", val="top" if nombre == "overline" else "bot")), _m_e(self.grupo()))]
        if nombre in ("mathbf", "boldsymbol", "bm", "textbf", "pmb"):
            return self.con_estilo("b")
        if nombre in ("operatorname", "operatorname*"):
            # Función con nombre propio (\\operatorname{sen} t): se trata como \\sin, para que Word
            # ponga el espacio.
            nombre_m = [_m_run(self.texto_literal().strip() or "f", "p")]
            if self.mirar() in ("^", "_"):
                nombre_m = [self.indices(nombre_m)]
            argumento = self.grupo()
            return [_m("func", _m_e(nombre_m, "fName"), _m_e(argumento))]
        if nombre in ("mathrm", "textrm", "mathsf", "mathtt", "textnormal", "mathnormal"):
            return self.con_estilo("p")
        if nombre in ("mathit", "textit", "emph"):
            return self.con_estilo(None)
        if nombre in _ALFABETOS_LATEX:
            antes, self.scr = self.scr, _ALFABETOS_LATEX[nombre]
            try:
                return self.grupo()
            finally:
                self.scr = antes
        if nombre in ("binom", "dbinom", "tbinom"):
            num, den = self.grupo(), self.grupo()
            return [_m("d", _m_e([_m("f", _m("fPr", _m("type", val="noBar")), _m_e(num, "num"), _m_e(den, "den"))]))]
        if nombre in ("text", "mbox", "textup"):
            return [_m_run(self.texto_literal(), "texto")]
        if nombre in ("left",):
            abre = self.tomar() or ""
            dentro = self.secuencia(parar=("\\right",))
            cierra = ""
            if self.mirar() == "\\right":
                self.tomar()
                cierra = self.tomar() or ""
            d = _m("d")
            a, c = _DELIMITADORES_LATEX.get(abre, abre), _DELIMITADORES_LATEX.get(cierra, cierra)
            if (a, c) != ("(", ")"):
                d.append(_m("dPr", _m("begChr", val=a), _m("endChr", val=c)))
            d.append(_m_e(dentro))
            return [d]
        if nombre == "right":
            cierra = self.tomar() or ""          # sin \left: el delimitador tal cual, no se pierde
            simbolo = _DELIMITADORES_LATEX.get(cierra, cierra)
            return [_m_run(simbolo, self.estilo, self.scr)] if simbolo else []
        if nombre in _NARIOS_LATEX:
            simbolo, sitio = _NARIOS_LATEX[nombre]
            sub, sup = self.limites()
            if self.sitio_forzado:
                sitio = self.sitio_forzado
            cuerpo = self.secuencia(parar=_FIN_DEL_CUERPO)
            pr = _m("naryPr", _m("chr", val=simbolo), _m("limLoc", val=sitio))
            if sub is None:
                pr.append(_m("subHide", val="1"))
            if sup is None:
                pr.append(_m("supHide", val="1"))
            return [_m("nary", pr, _m_e(sub or [], "sub"), _m_e(sup or [], "sup"), _m_e(cuerpo))]
        if nombre in ("lim", "limsup", "liminf", "max", "min", "sup", "inf", "argmax", "argmin") and self.mirar() == "_":
            sub, sup = self.limites()
            return [_m("limLow", _m_e([_m_run(nombre.replace("arg", "arg "), "p")]), _m_e(sub or [], "lim"))]
        if nombre in _FUNCIONES_LATEX:
            nombre_m = [_m_run(nombre, "p")]
            if self.mirar() in ("^", "_"):
                nombre_m = [self.indices(nombre_m)]
            argumento = self.grupo()
            return [_m("func", _m_e(nombre_m, "fName"), _m_e(argumento))]
        if nombre == "begin":
            entorno = self.texto_literal()
            return self.entorno(entorno)
        if nombre == "end":
            self.texto_literal()
            return []
        if nombre in _OPERADORES_GRANDES:
            sub, sup = self.limites()
            cuerpo = self.secuencia(parar=_FIN_DEL_CUERPO)
            pr = _m("naryPr", _m("chr", val=_OPERADORES_GRANDES[nombre]), _m("limLoc", val=self.sitio_forzado or "undOvr"))
            if sub is None:
                pr.append(_m("subHide", val="1"))
            if sup is None:
                pr.append(_m("supHide", val="1"))
            return [_m("nary", pr, _m_e(sub or [], "sub"), _m_e(sup or [], "sup"), _m_e(cuerpo))]
        if nombre in ("displaystyle", "textstyle", "limits", "nolimits", "scriptstyle", "small", "large", "Large",
                      "nonumber", "notag") or nombre.lower().lstrip("b") in ("ig", "igg", "igl", "igr", "iggl", "iggr", "igm", "iggm"):
            return []
        if nombre in ("boxed",):
            return [_m("borderBox", _m_e(self.grupo()))]
        if nombre in _SIMBOLOS_LATEX:
            simbolo = _SIMBOLOS_LATEX[nombre]
            return [_m_run(simbolo, self.estilo, self.scr)] if simbolo else []
        if nombre.endswith("arrow"):
            return [_m_run("→", self.estilo, self.scr)]
        return [_m_run(nombre, "p")]     # desconocido: su nombre, en letra normal

    def con_estilo(self, estilo):
        antes, self.estilo = self.estilo, estilo
        try:
            return self.grupo()
        finally:
            self.estilo = antes

    def texto_literal(self) -> str:
        """El contenido de `{…}` tal cual, con sus espacios (para \\text y los nombres de entorno)."""
        if self.mirar() != "{":
            return self.tomar() or ""
        self.tomar()
        trozos, nivel = [], 1
        while self.pos < len(self.tokens):
            t = self.tokens[self.pos]          # crudo, con espacios
            self.pos += 1
            if t == "{":
                nivel += 1
            elif t == "}":
                nivel -= 1
                if nivel == 0:
                    break
            trozos.append(t)
        return "".join(trozos)

    def entorno(self, nombre: str):
        if nombre.rstrip("*") in ("array", "tabular"):
            self.texto_literal()               # {ll}: la alineación de las columnas, no contenido
        filas, fila = [], []
        celda = []
        while True:
            t = self.mirar()
            if t is None or t == "\\end":
                if t == "\\end":
                    self.tomar()
                    self.texto_literal()
                break
            if t == "&":
                self.tomar()
                fila.append(celda)
                celda = []
                continue
            if t == "\\\\":
                self.tomar()
                fila.append(celda)
                filas.append(fila)
                fila, celda = [], []
                continue
            if t in ("^", "_"):
                base = [celda.pop()] if celda else []
                celda.append(self.indices(base))
                continue
            celda.extend(self.atomo() or [])
        if celda or fila:
            fila.append(celda)
            filas.append(fila)
        filas = [f for f in filas if any(c for c in f)]
        if not filas:
            return []
        if nombre in _ENTORNOS_FILAS:
            # Varias líneas alineadas: cada fila es una línea; el «&» de LaTeX no hace falta.
            return [_m("eqArr", *[_m_e([n for c in f for n in c]) for f in filas])]
        columnas = max(len(f) for f in filas)
        matriz = _m("m", _m("mPr", _m("mcs", _m("mc", _m("mcPr", _m("count", val=columnas), _m("mcJc", val="center"))))))
        for f in filas:
            f = f + [[] for _ in range(columnas - len(f))]
            matriz.append(_m("mr", *[_m_e(c) for c in f]))
        abre, cierra = _ENTORNOS_MATRIZ.get(nombre.rstrip("*"), ("", ""))
        if abre or cierra:
            return [_m("d", _m("dPr", _m("begChr", val=abre), _m("endChr", val=cierra)), _m_e([matriz]))]
        return [matriz]


def omml_de_latex(latex: str, aparte: bool = False):
    """`m:oMath` de la ecuación del LaTeX (`m:oMathPara` si `aparte`).

    Nunca lanza: lo que no entiende va como texto.
    """
    try:
        nodos = _Latex(str(latex or "")).secuencia()
    except Exception:
        nodos = [_m_run(str(latex or ""), "texto")]
    omath = _m("oMath", *nodos)
    return _m("oMathPara", omath) if aparte else omath


def _es_formula(texto: str) -> bool:
    """`$…$` es una fórmula si no es dinero: sin espacio en los bordes y con algo de matemática."""
    t = texto or ""
    if not t or t != t.strip():
        return False
    if re.fullmatch(r"[\d.,]+", t):
        return False
    return bool(re.search(r"[A-Za-z\\^_=+/()\[\]{}]", t)) or any(c in t for c in "∫∑√π≤≥≠")


def _tramos_de_formulas(texto: str) -> list:
    """[(inicio, fin, contenido, aparte)] de cada `$…$` / `$$…$$` que es fórmula (no dinero)."""
    tramos, desde = [], 0
    while True:
        m = _RE_MATES_EN_LINEA.search(texto, desde)
        if m is None:
            break
        contenido, aparte = (m.group(1), True) if m.group(1) is not None else (m.group(2), False)
        # Dinero: «US$3 … US$4» (letra pegada delante), «$5/$10» (cifra pegada detrás del cierre).
        letra_delante = m.start() > 0 and texto[m.start() - 1].isalpha()
        cifra_detras = m.end() < len(texto) and texto[m.end()].isdigit()
        if not _es_formula(contenido) or letra_delante or cifra_detras:
            desde = m.start() + 1          # el «$» de cierre puede abrir la fórmula de verdad
            continue
        tramos.append((m.start(), m.end(), contenido, aparte))
        desde = m.end()
    return tramos


def _partir_formulas(texto: str) -> list:
    """[(trozo, es_formula, aparte)] separando `$…$` y `$$…$$`; `\\$` es un dólar literal."""
    piezas, pos = [], 0
    for inicio, fin, contenido, aparte in _tramos_de_formulas(texto):
        if inicio > pos:
            piezas.append((texto[pos:inicio], False, False))
        piezas.append((contenido, True, aparte))
        pos = fin
    if pos < len(texto):
        piezas.append((texto[pos:], False, False))
    return [(t.replace("\\$", "$"), f, a) for t, f, a in piezas]


def _formulas_en_parrafo(p) -> None:
    """Convierte los «$…$» de un párrafo escrito a mano en ecuaciones en línea."""
    for r in list(p.iter(qn("w:r"))):
        ts = r.findall(qn("w:t"))
        if len(ts) != 1 or "$" not in (ts[0].text or ""):
            continue
        piezas = _partir_formulas(ts[0].text)
        if not any(f for _, f, _ in piezas):
            continue
        ancla = r
        for trozo, es_formula, _aparte in piezas:
            if es_formula:
                nuevo = omml_de_latex(trozo)
            else:
                nuevo = copy.deepcopy(r)
                for t in nuevo.findall(qn("w:t")):
                    nuevo.remove(t)
                t = OxmlElement("w:t")
                _escribir_t(t, trozo)
                nuevo.append(t)
            ancla.addnext(nuevo)
            ancla = nuevo
        r.getparent().remove(r)


def _formulas_pendientes(lz: _Lienzo) -> None:
    """Pasada final: convierte los «$…$» de los párrafos que no escribió `_escribir`."""
    vistos = {id(e) for e in lz.escritos}
    raices = [lz.doc.element.body]
    for s_ in lz.doc.sections:
        for nombre in ("header", "footer", "first_page_header", "first_page_footer"):
            try:
                raices.append(getattr(s_, nombre)._element)
            except Exception:
                pass
    for raiz in raices:
        for p in list(raiz.iter(qn("w:p"))):
            if id(p) in vistos:
                continue
            if any("$" in (t.text or "") for t in p.iter(qn("w:t"))):
                try:
                    _formulas_en_parrafo(p)
                except Exception:
                    pass


# Comandos que delatan una fórmula escrita sin `$` (p. ej. «Componente \\hat{i}:», «\\vec{r}'(t) =
# …»).
_COMANDOS_MATEMATICOS = (set(_SIMBOLOS_LATEX) | _FUNCIONES_LATEX | set(_NARIOS_LATEX) | set(_ACENTOS_LATEX)
                         | set(_ALFABETOS_LATEX) | set(_OPERADORES_GRANDES)
                         | {"frac", "dfrac", "tfrac", "sqrt", "mathbf", "boldsymbol", "mathrm", "operatorname", "lim",
                            "overline", "underline", "binom", "left", "right", "begin"}) - {
    "S", "P", "%", "$", "&", "#", "_", "{", "}", "|", ",", ";", ":", "!", " "}
# Los que empiezan por «n»: con ellos «\\n» no es un salto de línea mal escapado.
_COMANDOS_CON_N = {c for c in _COMANDOS_MATEMATICOS if c.startswith("n")} | {"newline", "nonumber", "notag", "noindent"}
_RE_COMANDO_LATEX = re.compile(r"\\([A-Za-z]+)")
_RE_TOKEN_MATE = re.compile(r"\\[A-Za-z]+|\\[{}|,;! ]|[\^_]|\{|\d+(?:[.,]\d+)?[A-Za-z]?|[A-Za-z](?![A-Za-z])"
                            r"|[=+\-*/<>()\[\]'|!]|[.,:]|\s+")
_PALABRAS_DE_UNA_LETRA = {"y", "o", "a", "e", "u"}


def _cierre_de_llave(s: str, i: int):
    """El índice justo después de la «}» que cierra la «{» de `i`, o None."""
    nivel = 0
    for k in range(i, len(s)):
        if s[k] == "{":
            nivel += 1
        elif s[k] == "}":
            nivel -= 1
            if nivel == 0:
                return k + 1
    return None


def _saltos_literales(trozo: str) -> str:
    """«\\n» escrito tal cual es un salto de línea, salvo si lo sigue una letra que forma comando
    (\\nabla, \\neq, \\nu…) o va en una ruta de Windows (C:\\Users\\nuevo).
    """
    if "\\n" not in trozo:
        return trozo
    rutas = [(m.start(), m.end()) for m in re.finditer(r"(?:[A-Za-z]:)?(?:\\[\w.\-]+){2,}", trozo)]

    def cambio(m):
        if any(a <= m.start() < b for a, b in rutas):
            return m.group(0)
        if ("n" + m.group(1)) in _COMANDOS_CON_N:
            return m.group(0)
        return "\n" + m.group(1)

    return re.sub(r"\\n([a-z]*)", cambio, trozo)


def _formulas_sin_dolar(trozo: str) -> str:
    """El LaTeX sin `$` («Componente \\hat{i}:») va entre `$`, desde su primer comando hasta una
    palabra de dos letras o más (o «y», «o», «a»). La puntuación final queda fuera.
    """
    if "\\" not in trozo:
        return trozo
    salida, pos = [], 0
    while True:
        m = next((x for x in _RE_COMANDO_LATEX.finditer(trozo, pos) if x.group(1) in _COMANDOS_MATEMATICOS), None)
        if m is None:
            break
        inicio = m.start()
        # Lo pegado delante, sin espacio, si es matemática («-2e^{-2t}\\hat{i}»).
        k = inicio
        while k > pos and not trozo[k - 1].isspace():
            k -= 1
        pegado = trozo[k:inicio]
        if pegado and not re.search(r"[A-Za-zÁÉÍÓÚáéíóúñÑ]{2,}", pegado) and re.fullmatch(r"[0-9A-Za-z^_{}()\[\]+\-*/=']+", pegado):
            inicio = k
        i = fin = m.start()
        while i < len(trozo):
            t = _RE_TOKEN_MATE.match(trozo, i)
            if t is None:
                break
            tok = t.group(0)
            if tok.startswith("\\") and tok[1:].isalpha() and tok[1:] not in _COMANDOS_MATEMATICOS and tok[1:] not in ("text", "mathrm", "end"):
                break
            if tok == "{":
                cierre = _cierre_de_llave(trozo, i)
                if cierre is None:
                    break
                i = fin = cierre
                continue
            if tok.isspace():
                siguiente = _RE_TOKEN_MATE.match(trozo, t.end())
                if siguiente and siguiente.group(0).lower() in _PALABRAS_DE_UNA_LETRA and trozo[siguiente.end():siguiente.end() + 1].isspace():
                    break
                i = t.end()
                continue
            i = t.end()
            if tok not in (".", ",", ":"):
                fin = i
        if fin <= m.start():
            fin = m.end()
        salida.append(trozo[pos:inicio])
        salida.append("$" + trozo[inicio:fin] + "$")
        pos = fin
    salida.append(trozo[pos:])
    return "".join(salida)


def _limpiar_formulas(valor: str) -> str:
    """Fuera de las fórmulas ya marcadas: «\\n» literal → salto de línea; LaTeX sin `$` → entre `$`."""
    if "\\" not in valor:
        return valor
    salida, pos = [], 0
    for inicio, fin, _contenido, _aparte in _tramos_de_formulas(valor):
        salida.append(_formulas_sin_dolar(_saltos_literales(valor[pos:inicio])))
        salida.append(valor[inicio:fin])
        pos = fin
    salida.append(_formulas_sin_dolar(_saltos_literales(valor[pos:])))
    return "".join(salida)


def _bloque_ecuacion(lz: _Lienzo, el: dict) -> None:
    """Ecuación aparte, centrada y editable: `latex` (o `text`); `align`, `number` («(1)») y
    `caption` son opcionales.
    """
    latex = str(el.get("latex") or el.get("formula") or el.get("text") or "").strip()
    if latex.startswith("$$") and latex.endswith("$$"):
        latex = latex[2:-2]
    elif latex.startswith("$") and latex.endswith("$"):
        latex = latex[1:-1]
    if not latex:
        return
    numero = el.get("number") or el.get("numero")
    if numero and lz.celda is None:
        # Tabla sin bordes 10/80/10 con la ecuación sola en la celda del medio:
        # un run al lado la pasaría a modo de línea. El «(n)» va a la derecha.
        _antes_de_tabla(lz, aire=4)
        tabla = lz.nueva_tabla(1, 3)
        _sin_bordes(tabla)
        tabla.autofit = False
        util = lz.ancho_util()
        anchos = [int(util * 0.1), int(util * 0.8), util - 2 * int(util * 0.1)]
        _ancho_de_tabla(tabla, sum(anchos))
        _fila_entera(tabla.rows[0])
        for k, a in enumerate(anchos):
            tabla.columns[k].width = Emu(a)
            celda = tabla.rows[0].cells[k]
            celda.width = Emu(a)
            _margenes_celda(celda, 0, 0, 0, 0)
            _poner_hijo(celda._tc.get_or_add_tcPr(), _w("vAlign", val="center"), _ORDEN_TCPR)
        centro = tabla.rows[0].cells[1].paragraphs[0]
        centro.paragraph_format.space_before = centro.paragraph_format.space_after = Pt(6)
        _alinear(centro, el.get("align") or "center")
        centro._p.append(omml_de_latex(latex, aparte=True))
        der = tabla.rows[0].cells[2].paragraphs[0]
        der.paragraph_format.space_before = der.paragraph_format.space_after = Pt(6)
        _alinear(der, "right")
        _formato_de_run(der.add_run(str(numero) if str(numero).startswith("(") else f"({numero})"), {"color": lz.paleta["suave"]})
        lz.tras_tabla = True
    else:
        p = _parrafo(lz)
        pf = p.paragraph_format
        pf.space_before, pf.space_after = Pt(6), Pt(6)
        _alinear(p, el.get("align") or "center")
        p._p.append(omml_de_latex(latex, aparte=True))
    if el.get("caption"):
        cap = _parrafo(lz, lz.estilo("Caption"))
        _alinear(cap, "center")
        _tinta_forzada(lz, cap.add_run(_sin_markdown(el["caption"])))


def _bloque_lista(lz: _Lienzo, el: dict) -> None:
    clave = str(el.get("style") or "").lower()
    tipo = "number" if (clave in _ES_NUMERO or el.get("ordered") or el.get("numbered")) else "bullet"
    num_id = _nueva_lista(lz, tipo)

    def recorrer(items, nivel):
        for it in items or []:
            if isinstance(it, dict):
                hijos = it.get("items") or it.get("children") or []
                contenido = it
            else:
                hijos, contenido = [], {"text": "" if it is None else str(it)}
            _item(lz, contenido, num_id, nivel)
            if hijos:
                recorrer(hijos, min(nivel + 1, 8))

    recorrer(el.get("items"), 0)


def _dato_de_celda(dato):
    if isinstance(dato, dict):
        valor = dato.get("value", dato.get("text", ""))
        return ("" if valor is None else str(valor)), dato
    return ("" if dato is None else str(dato)), {}


def _alineaciones(el: dict, filas_datos: list, ncols: int) -> list:
    pedidas = el.get("columns_align") or el.get("align_columns") or []
    salida = []
    for c in range(ncols):
        if c < len(pedidas) and str(pedidas[c]).lower() in ("left", "center", "right"):
            salida.append(str(pedidas[c]).lower())
            continue
        votos = Counter(str(f[c].get("align")).lower() for f in filas_datos
                        if c < len(f) and isinstance(f[c], dict) and f[c].get("align"))
        if votos:
            salida.append(votos.most_common(1)[0][0])
            continue
        textos = [_dato_de_celda(f[c])[0].strip() for f in filas_datos if c < len(f)]
        textos = [t for t in textos if t and t not in ("-", "—", "N/A", "n/a")]
        if textos and all(re.fullmatch(r"\d{1,3}", t) for t in textos):
            salida.append("center")  # números de fila, fases, cantidades cortas
        else:
            salida.append("right" if textos and all(_NUMERICO.match(t) for t in textos) else "left")
    return salida


# Factor de ancho por letra (normal, negrita), medido con fontTools.
# Letras de Linux: el de su original. Las no listadas: el por defecto.
_FACTOR_DE_LETRA = {
    "calibri": (1.0, 1.03), "calibri light": (1.0, 1.03), "carlito": (1.0, 1.03),
    "arial": (1.08, 1.15), "liberation sans": (1.08, 1.15), "arimo": (1.08, 1.15), "helvetica": (1.08, 1.15),
    "times new roman": (1.03, 1.09), "liberation serif": (1.03, 1.09), "tinos": (1.03, 1.09),
    "georgia": (1.08, 1.27), "cambria": (1.07, 1.14), "caladea": (1.07, 1.14),
    "segoe ui": (1.07, 1.15), "segoe ui semibold": (1.10, 1.15), "trebuchet ms": (1.07, 1.12),
    "century gothic": (1.22, 1.21), "verdana": (1.22, 1.39), "dejavu sans": (1.22, 1.39),
    "tahoma": (1.05, 1.23), "garamond": (1.05, 1.14), "book antiqua": (1.13, 1.14),
    "palatino linotype": (1.13, 1.14), "franklin gothic book": (1.11, 1.14),
}
_FACTOR_DESCONOCIDA = (1.15, 1.25)


def _ancho_de_palabra_pt(palabra: str, tam: float, negrita: bool, letra: str | None = None) -> float:
    """Lo que ocupa una palabra en puntos: estimada letra a letra y corregida por su letra."""
    total = 0.0
    for ch in palabra:
        if ch in "iljtfrI.,:;'|!()[]/-":
            total += 0.30
        elif ch.isupper() or ch in "mwMW%@&":
            total += 0.70
        elif ch.isdigit():
            total += 0.56
        else:
            total += 0.53
    factor = _FACTOR_DE_LETRA.get(str(letra or "calibri").strip().lower(), _FACTOR_DESCONOCIDA)
    return total * tam * factor[1 if negrita else 0]


def _tam_de(valor, defecto: float) -> float:
    """Un tamaño en puntos que el modelo puede escribir como 9.5, "9,5" o "9pt"; si no se entiende, `defecto`."""
    try:
        tam = float(str(valor).lower().replace(",", ".").replace("pt", "").strip())
        return tam if 4 <= tam <= 72 else defecto
    except (TypeError, ValueError):
        return defecto


_ES_TOTAL = re.compile(r"\s*(sub)?total(es)?\b|\s*gran total", re.IGNORECASE)


def _minimos_sin_partir(lz: _Lienzo, el: dict, filas: list, ncols: int) -> list:
    """Ancho mínimo por debajo del cual Word parte por la mitad una palabra de la columna.

    Se mide con la letra de la tabla y su negrita; correos, enlaces y palabras de más de 24
    letras cuentan hasta 3 cm.
    """
    if lz.plantilla and lz.letra_base:
        letra, tam_base = lz.letra_base
    else:
        letra, tam_base = lz.fuente, lz.tam + lz.preset["tabla_tam"]
    tam_tabla = _tam_de(el.get("font_size"), tam_base) if el.get("font_size") else tam_base
    con_cabecera = bool(el.get("headers"))
    hay_total = el.get("total")
    margen = 230 * 635 + int(Pt(2))  # márgenes de la celda (115 + 115 dxa) y un respiro
    minimos = [0] * ncols
    for k, fila in enumerate(filas):
        primero = _dato_de_celda(fila[0])[0] if fila else ""
        es_total = k == len(filas) - 1 and k > 0 and (hay_total or (hay_total is None and _ES_TOTAL.match(primero)))
        col = 0
        for dato in fila:
            span = max(1, int(dato.get("colspan", 1) or 1)) if isinstance(dato, dict) else 1
            if span == 1 and col < ncols:
                texto, f = _dato_de_celda(dato)
                negrita_celda = (con_cabecera and k == 0) or bool(es_total) or bool(f.get("bold"))
                tam = _tam_de(f.get("font_size"), tam_tabla) if f.get("font_size") else tam_tabla
                trozos = ([(str(r.get("text", "")), negrita_celda or bool(r.get("bold")),
                            _tam_de(r.get("size") or r.get("font_size"), tam) if (r.get("size") or r.get("font_size"))
                            else tam) for r in f.get("runs") if isinstance(r, dict)]
                          if isinstance(f.get("runs"), list) else [(texto, negrita_celda, tam)])
                for texto_trozo, negrita, tam_trozo in trozos:
                    for palabra in _sin_markdown(texto_trozo).split():
                        ancho = int(Pt(_ancho_de_palabra_pt(palabra, tam_trozo, negrita, letra))) + margen
                        if len(palabra) > 24 or "@" in palabra or "://" in palabra:
                            # Se parten igual, pero la columna no puede quedarse en nada (ver el
                            # suelo de `_sin_partir_palabras`).
                            ancho = min(ancho, int(Cm(3)))
                        minimos[col] = max(minimos[col], ancho)
            col += span
    return minimos


def _sin_partir_palabras(anchos: list, minimos: list, util: int) -> list:
    """Sube las columnas bajo su mínimo y lo quita de las que sobran.

    Ninguna baja del suelo (0,8 cm, o lo que toque con muchas columnas). Si los mínimos no caben,
    las cortas quedan enteras y recortan las largas.
    """
    n = len(anchos)
    if not n:
        return anchos
    suelo = min(int(Cm(0.8)), util // n)
    minimos = [max(m, suelo) for m in minimos]
    if all(a >= m for a, m in zip(anchos, minimos)):
        return anchos
    if sum(minimos) >= util:
        # Deja enteras las columnas que quepan, de la más corta a la más larga, reservando el suelo
        # de las demás. Recortar por igual partiría las cortas.
        orden = sorted(range(n), key=lambda i: minimos[i])
        salida, resto = [0] * n, util
        for k, i in enumerate(orden):
            if minimos[i] + (n - k - 1) * suelo <= resto:
                salida[i] = minimos[i]
                resto -= minimos[i]
                continue
            for j in orden[k:]:
                salida[j] = resto // (n - k)
            break
        return salida
    nuevos = [max(a, m) for a, m in zip(anchos, minimos)]
    exceso = sum(nuevos) - max(sum(anchos), min(util, sum(nuevos)))
    if exceso > 0:
        holgura = [max(0, n - m) for n, m in zip(nuevos, minimos)]
        total = sum(holgura)
        nuevos = [n - int(exceso * h / total) for n, h in zip(nuevos, holgura)]
    return nuevos


def _anchos(lz: _Lienzo, el: dict, filas: list, ncols: int) -> list:
    util = lz.ancho_util()
    minimos = _minimos_sin_partir(lz, el, filas, ncols)
    dados = el.get("widths_cm") or el.get("widths_inches")
    unidad = Cm if el.get("widths_cm") else Inches
    if isinstance(dados, list) and dados:
        try:
            anchos = [int(unidad(float(v))) for v in dados[:ncols]]
        except (TypeError, ValueError):
            anchos = []
        if anchos:
            if len(anchos) < ncols:
                resto = max(util - sum(anchos), Cm(1.5) * (ncols - len(anchos)))
                anchos += [int(resto / (ncols - len(anchos)))] * (ncols - len(anchos))
            if sum(anchos) > util:
                anchos = [int(a * util / sum(anchos)) for a in anchos]
            return _sin_partir_palabras(anchos, minimos, util)
    # Peso de cada columna según su contenido: el encabezado cuenta más (va en negrita y
    # partido en dos se lee mal) y todas llevan un margen fijo.
    pesos = []
    con_cabecera = bool(el.get("headers"))
    for c in range(ncols):
        largos = [len(_dato_de_celda(f[c])[0]) for k, f in enumerate(filas) if c < len(f)
                  and not (con_cabecera and k == 0)]
        cabecera = len(_dato_de_celda(filas[0][c])[0]) if con_cabecera and c < len(filas[0]) else 0
        pesos.append(min(42, max([4, cabecera * 1.3] + largos)) + 2)
    total = sum(pesos) or 1
    anchos = [max(int(Cm(1.6)), int(util * p / total)) for p in pesos]
    if sum(anchos) > util:
        anchos = [int(a * util / sum(anchos)) for a in anchos]
    return _sin_partir_palabras(anchos, minimos, util)


def _llenar_celda(lz: _Lienzo, celda, dato, alinear: str, cabecera: bool, tam_tabla=None) -> None:
    texto, f = _dato_de_celda(dato)
    p = celda.paragraphs[0]
    pf = p.paragraph_format
    pf.space_before = pf.space_after = Pt(0)
    pf.line_spacing = 1.0
    _alinear(p, f.get("align") or ("center" if cabecera and lz.preset["cabecera_centrada"] else alinear))
    negrita = True if cabecera and lz.preset["cabecera_negrita"] else f.get("bold")
    base = {"bold": negrita, "italic": f.get("italic"), "color": f.get("color"),
            "size": f.get("font_size") or tam_tabla}
    _escribir(lz, p, {"text": texto, "runs": f.get("runs")}, base=base)
    if f.get("fill"):
        _sombrear(celda, f["fill"])
    tcpr = celda._tc.get_or_add_tcPr()
    _poner_hijo(tcpr, _w("vAlign", val="center"), _ORDEN_TCPR)


def _leyenda_numerada(lz: _Lienzo, rotulo: str, n: int, titulo) -> None:
    """Rótulo APA: «Tabla 1» o «Figura 1» en negrita y el título en cursiva, arriba y pegados a lo
    que titulan. Si `caption` trae ya «Tabla 1.», se quita: el número lo pone la numeración.
    """
    p = _parrafo(lz, lz.estilo("Caption"))
    run = p.add_run(f"{rotulo} {n}")
    run.bold = True
    _tinta_forzada(lz, run)
    p.paragraph_format.keep_with_next = True
    limpio = re.sub(rf"^\s*(?:{rotulo}|table|figure|gr[aá]fico|ilustraci[oó]n)\s*\d+\s*[.:\-–—]?\s*", "",
                    _sin_markdown(titulo or ""), flags=re.IGNORECASE).strip()
    if limpio:
        p = _parrafo(lz, lz.estilo("Caption"))
        run = p.add_run(limpio)
        run.italic = True
        _tinta_forzada(lz, run)
        p.paragraph_format.keep_with_next = True


def _tinta_forzada(lz: _Lienzo, run) -> None:
    """Aplica el color de texto forzado a un run escrito a mano, sin pasar por `_escribir`."""
    if lz.color_texto:
        run.font.color.rgb = hex_to_rgb(lz.color_texto)


def _raya_visible(lz: _Lienzo, color: str) -> str:
    """`color` si se ve sobre el fondo de la columna; si no, el texto forzado.
    El negro de APA o el casi negro del minimalista no se ven en una barra oscura.
    """
    if lz.color_texto and lz.fondo_celda and _contraste(color, lz.fondo_celda) < 2:
        return lz.color_texto
    return color


def _caja_en_barra(lz: _Lienzo, color: str) -> str:
    """Relleno de una caja dentro de una barra lateral clara: blanco.
    Con el `fondo` del estilo, la caja se confundiría con la barra.
    """
    return "FFFFFF" if lz.fondo_celda and not lz.color_texto else color


def _cabecera_como_la_base(fila, cab: dict) -> None:
    """Con plantilla, la cabecera imita la de la primera tabla de la base.

    Celdas con `fill` o trozos con color se conservan. Los de enlace (fuera de `p.runs`) toman la
    letra de la cabecera.
    """
    for celda in fila.cells:
        tcpr = celda._tc.tcPr
        if cab.get("fondo") and (tcpr is None or tcpr.find(qn("w:shd")) is None):
            _sombrear(celda, cab["fondo"])
        for r in celda._tc.iter(qn("w:r")):
            rpr = r.get_or_add_rPr()
            enlace = _x(r, "string(./w:rPr/w:rStyle/@w:val)").lower().startswith("hyperlink")
            if cab.get("letra") and (rpr.find(qn("w:color")) is None or enlace):
                for viejo in rpr.findall(qn("w:color")):
                    rpr.remove(viejo)
                _poner_hijo(rpr, _w("color", val=cab["letra"]), _ORDEN_RPR)
            if cab.get("negrita") is not None:
                for viejo in rpr.findall(qn("w:b")):
                    rpr.remove(viejo)
                _poner_hijo(rpr, _w("b", val="1" if cab["negrita"] else "0"), _ORDEN_RPR)


def _tarjeta_blanca(tabla, cabecera: bool, total: bool, cebra: bool, fondo: str) -> None:
    """Tabla en barra lateral: tarjeta blanca con los colores de su estilo.

    Celda a celda: Word no pinta `tblPr/shd`. Cada una lleva su fondo de estilo o blanco, aunque
    iguale a la barra. Las de `fill`, no.
    """
    estilo = tabla.style.element if tabla.style is not None else None

    def del_estilo(tipo):
        if estilo is None:
            return None
        ruta = f"./w:tblStylePr[@w:type='{tipo}']/w:tcPr/w:shd/@w:fill" if tipo else "./w:tcPr/w:shd/@w:fill"
        color = _x(estilo, f"string({ruta})")
        return color if color and color.lower() != "auto" else None

    base = del_estilo(None) or "FFFFFF"
    filas = list(tabla.rows)
    for r, fila in enumerate(filas):
        dato = r - (1 if cabecera else 0)  # la cebra empieza tras la cabecera
        color = ((cabecera and r == 0 and del_estilo("firstRow"))
                 or (total and r == len(filas) - 1 and del_estilo("lastRow"))
                 or (cebra and dato >= 0 and del_estilo("band1Horz" if dato % 2 == 0 else "band2Horz"))
                 or base)
        if color.upper() == fondo.upper():
            color = "FFFFFF"
        for celda in fila.cells:
            tcpr = celda._tc.tcPr
            if tcpr is None or tcpr.find(qn("w:shd")) is None:
                _sombrear(celda, color)


def _bloque_tabla(lz: _Lienzo, el: dict) -> None:
    cabeceras = list(el.get("headers") or [])
    filas = [list(r) if isinstance(r, (list, tuple)) else [r] for r in (el.get("rows") or [])]
    todas = ([cabeceras] if cabeceras else []) + filas
    if not todas:
        return

    def ancho_de(fila):
        return sum(max(1, int(c.get("colspan", 1) or 1)) if isinstance(c, dict) else 1 for c in fila)

    ncols = max(ancho_de(f) for f in todas)
    if ncols == 0:
        return
    if lz.preset["numerar_leyendas"]:
        lz.n_tablas += 1
        _leyenda_numerada(lz, "Tabla", lz.n_tablas, el.get("caption") or el.get("title"))
    elif el.get("caption") or el.get("title"):
        cap = _parrafo(lz, lz.estilo("Caption"))
        _tinta_forzada(lz, cap.add_run(_sin_markdown(el.get("caption") or el.get("title"))))
        cap.paragraph_format.keep_with_next = True
        cap.paragraph_format.space_before = Pt(6)
        cap.paragraph_format.space_after = Pt(4)
    _antes_de_tabla(lz)
    forzado, lz.color_texto = lz.color_texto, None  # las celdas tienen sus fondos: su color es el de la tabla
    tabla = lz.nueva_tabla(len(todas), ncols)
    tabla.style = _estilo_de_tabla(lz, el.get("style"))
    tabla.alignment = WD_TABLE_ALIGNMENT.LEFT if str(el.get("align", "")).lower() == "left" else WD_TABLE_ALIGNMENT.CENTER
    tabla.autofit = False
    anchos = _anchos(lz, el, todas, ncols)
    _ancho_de_tabla(tabla, sum(anchos))
    for i, a in enumerate(anchos):
        tabla.columns[i].width = Emu(a)
    alineaciones = _alineaciones(el, filas, ncols)
    tam_tabla = el.get("font_size")
    for r, fila in enumerate(todas):
        es_cabecera = bool(cabeceras) and r == 0
        _fila_entera(tabla.rows[r], encabezado=es_cabecera)
        for c, celda in enumerate(tabla.rows[r].cells):
            celda.width = Emu(anchos[c])
        col = 0
        for dato in fila:
            if col >= ncols:
                break
            span = max(1, min(ncols - col, int(dato.get("colspan", 1) or 1))) if isinstance(dato, dict) else 1
            celda = tabla.cell(r, col)
            if span > 1:
                celda = celda.merge(tabla.cell(r, col + span - 1))
                for sobra in celda.paragraphs[1:]:
                    sobra._p.getparent().remove(sobra._p)
            _llenar_celda(lz, celda, dato, alineaciones[col], es_cabecera, tam_tabla)
            col += span
        for c in range(col, ncols):  # celdas que la fila no trae: vacías pero con el mismo aire
            pf = tabla.cell(r, c).paragraphs[0].paragraph_format
            pf.space_before = pf.space_after = Pt(0)
            pf.line_spacing = 1.0
    total = el.get("total")
    if total is None and filas:
        primero = _dato_de_celda(filas[-1][0])[0] if filas[-1] else ""
        total = bool(re.match(r"\s*(sub)?total(es)?\b|\s*gran total", primero, re.IGNORECASE))
    _vista_de_tabla(tabla, primera=bool(cabeceras), ultima=bool(total), bandas=bool(el.get("zebra")))
    # La cabecera de la base va con su estilo de tabla (o con «Tabla Atlas» si la base no trae
    # ninguno). Un `style` distinto que exista pinta lo suyo.
    otro_estilo = (tabla.style is not None and el.get("style") and lz.estilo(el["style"]) is not None
                   and tabla.style.style_id != lz.estilo_tabla_base)
    # Lo pedido tapa solo lo que trae de la cabecera de la base.
    # Con `header_bold: false` y plantilla se conserva su fondo y su letra.
    cab = dict(lz.cabecera_base) if (lz.cabecera_base and cabeceras and not otro_estilo) else {}
    cab.update({k: v for k, v in ((_cabecera_pedida(lz, el) if cabeceras else None) or {}).items() if v is not None})
    if cab:
        _cabecera_como_la_base(tabla.rows[0], cab)
    if lz.fondo_celda:
        _tarjeta_blanca(tabla, bool(cabeceras), bool(total), bool(el.get("zebra")), lz.fondo_celda)
    modo = _modo_de_borde(el.get("borders", el.get("bordes")))
    if modo:
        _bordes_de_tabla(tabla, modo, el.get("border_color", el.get("color_borde")) or "000000",
                         int(_numero_en(el.get("border_size", el.get("grosor_borde")), 4)))
    # Una tabla corta no se parte: cada fila se queda con la siguiente (y el título
    # que la precede ya va con ella). Una larga repite su encabezado.
    filas_tabla = tabla.rows
    juntar = len(filas_tabla) - 1 if len(filas_tabla) <= 15 else (1 if cabeceras else 0)
    for fila in list(filas_tabla)[:juntar]:
        for celda in fila.cells:
            for p in celda.paragraphs:
                p.paragraph_format.keep_with_next = True
    lz.color_texto = forzado
    nota = el.get("note") or el.get("source")
    if nota:
        p = _parrafo(lz, lz.estilo("Caption"))
        if lz.preset["numerar_leyendas"]:
            # APA: la nota empieza por «Nota.» en cursiva; no se repite si ya viene.
            nota = re.sub(r"^\s*nota\s*[.:]\s*", "", str(nota), flags=re.IGNORECASE)
            p.add_run("Nota.").italic = True
            p.add_run(" ")
        else:
            p.paragraph_format.space_before = Pt(4)
        _escribir(lz, p, {"text": str(nota)})
    else:
        lz.tras_tabla = True


def _recorte_redondo(ruta: str):
    """Foto recortada en círculo (cuadrada desde el centro, fuera transparente) para `"round":
    true`. Si Pillow falla, devuelve la original.
    """
    try:
        from PIL import Image, ImageDraw
        img = Image.open(ruta).convert("RGBA")
        lado = min(img.size)
        x, y = (img.width - lado) // 2, (img.height - lado) // 2
        img = img.crop((x, y, x + lado, y + lado))
        escala = 4  # dibujado a 4x y reducido: borde sin dientes de sierra
        mascara = Image.new("L", (lado * escala, lado * escala), 0)
        ImageDraw.Draw(mascara).ellipse((0, 0, lado * escala - 1, lado * escala - 1), fill=255)
        img.putalpha(mascara.resize((lado, lado), Image.LANCZOS))
        datos = io.BytesIO()
        img.save(datos, format="PNG")
        datos.seek(0)
        return datos
    except Exception:
        return ruta


def _bloque_imagen(lz: _Lienzo, el: dict) -> None:
    ruta = el.get("path") or el.get("ruta")
    if not ruta:
        raise ValueError("Un bloque «image» sin «path»: di la ruta de la imagen o quita el bloque.")
    completa = _ruta(lz, ruta)
    if not os.path.isfile(completa):
        raise ValueError(f"La imagen «{ruta}» no existe (la busqué en {completa}). Corrige la ruta en el JSON "
                         f"o quita el bloque.")
    util = lz.ancho_util()
    if el.get("width_cm"):
        ancho = int(Cm(float(el["width_cm"])))
    elif el.get("width_inches"):
        ancho = int(Inches(float(el["width_inches"])))
    else:
        ancho = min(int(Cm(15)), util)
    ancho = min(ancho, util)
    caption = el.get("caption")
    if caption and lz.preset["numerar_leyendas"]:
        lz.n_figuras += 1
        _leyenda_numerada(lz, "Figura", lz.n_figuras, caption)
        caption = None  # en APA va arriba, ya puesta
    p = _parrafo(lz)
    _alinear(p, el.get("align", "center"))
    p.paragraph_format.space_before = Pt(6)
    if el.get("round") or el.get("circle") or el.get("redonda"):
        completa = _recorte_redondo(completa)
    try:
        p.add_run().add_picture(completa, width=Emu(ancho))
    except Exception as e:
        try:  # webp, gif raro…: se pasa a PNG
            from PIL import Image
            datos = io.BytesIO()
            Image.open(completa).convert("RGB").save(datos, format="PNG")
            datos.seek(0)
            p.add_run().add_picture(datos, width=Emu(ancho))
        except Exception:
            raise ValueError(f"No pude poner la imagen «{ruta}»: {e}. Usa PNG o JPG.") from None
    if caption:
        p.paragraph_format.keep_with_next = True
        cap = _parrafo(lz, lz.estilo("Caption"))
        _alinear(cap, el.get("align", "center"))
        _escribir(lz, cap, {"text": str(caption)})


def _bloque_salto(lz: _Lienzo, el: dict) -> None:
    # Un párrafo con un salto dentro deja una línea vacía arriba de la página
    # siguiente: el salto lo lleva el primer párrafo del bloque que sigue.
    lz.salto_pendiente = True


def _texto_en(lz: _Lienzo, celda, texto: str, tam: float, color: str, negrita=False, antes=0, despues=0,
              mayusculas=False, alinear=None, espaciado=None, nuevo=True, fuente=None, cursiva=False,
              versalitas=False):
    """Renglón con formato propio en `celda`; con `celda=None`, un párrafo del cuerpo o de la
    columna.

    Las portadas sin tabla usan el mismo renglón.
    """
    if celda is None:
        p = _parrafo(lz)
    else:
        p = celda.paragraphs[0] if not nuevo or (len(celda.paragraphs) == 1 and not celda.paragraphs[0].runs
                                                 and not getattr(celda, "_usada", False)) else celda.add_paragraph()
        celda._usada = True
    pf = p.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(antes), Pt(despues), 1.0
    if alinear is not None:
        p.alignment = alinear
    elif celda is not None:
        # En una celda el texto va a la izquierda: heredar el justificado del cuerpo estiraba
        # las palabras.
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    run = p.add_run(texto.upper() if mayusculas else texto)
    run.font.size = Pt(tam)
    run.font.color.rgb = hex_to_rgb(color)
    run.bold = negrita
    if cursiva:
        run.italic = True
    if versalitas:
        run.font.small_caps = True
    if fuente:
        _fuente_en(run._r.get_or_add_rPr(), fuente)
    if espaciado:
        _poner_hijo(run._r.get_or_add_rPr(), _w("spacing", val=espaciado), _ORDEN_RPR)
    return p


def _bloque_kpis(lz: _Lienzo, el: dict, espacio_antes: float | None = None) -> None:
    items = [i for i in (el.get("items") or []) if isinstance(i, dict)]
    if not items:
        return
    pal = lz.paleta
    util = lz.ancho_util()
    # Hasta 4 por fila en el cuerpo; en una columna estrecha, las que quepan.
    por_fila = max(1, min(4, int(util / Cm(3.2))))
    # Con fondo (corporativo, moderno, creativo) o sobrias, solo raya arriba; un recuadro de color
    # no tiene sitio en APA, elegante ni minimalista.
    sobrias = lz.preset["cajas"] != "fondo"
    norma = lz.preset["norma"]
    # Las sobrias no llevan caja: en una barra oscura, valor, etiqueta y raya van en blanco
    # (la etiqueta, algo apagada). Las de fondo llevan su caja clara.
    tinta = lz.color_texto if sobrias else None
    rotulo = _mezclar(tinta, lz.fondo_celda or tinta, 0.3) if tinta else None
    for inicio in range(0, len(items), por_fila):
        grupo = items[inicio:inicio + por_fila]
        n = len(grupo)
        hueco = int(Cm(0.35))
        caja = int((util - hueco * (n - 1)) / n)
        separador = _antes_de_tabla(lz)
        if espacio_antes:
            separador = separador or _parrafo_minimo(lz)
            if not separador.paragraph_format.page_break_before:
                separador.paragraph_format.space_before = Pt(espacio_antes)
        tabla = lz.nueva_tabla(1, 2 * n - 1)
        _sin_bordes(tabla)
        tabla.alignment = WD_TABLE_ALIGNMENT.CENTER
        tabla.autofit = False
        anchos = [caja if k % 2 == 0 else hueco for k in range(2 * n - 1)]
        _ancho_de_tabla(tabla, sum(anchos))
        for k, a in enumerate(anchos):
            tabla.columns[k].width = Emu(a)
            tabla.rows[0].cells[k].width = Emu(a)
        _fila_entera(tabla.rows[0])
        for k, item in enumerate(grupo):
            celda = tabla.rows[0].cells[2 * k]
            etiqueta = _sin_markdown(item.get("label", ""))
            valor = _sin_markdown(item.get("value", ""))
            if not sobrias:
                _sombrear(celda, _caja_en_barra(lz, pal["fondo"]))
                _margenes_celda(celda, 150, 150, 170, 170)
                _bordes_celda(celda, top=(18, pal["acento"]))
                _texto_en(lz, celda, etiqueta, 8, pal["suave"], negrita=True, despues=3, mayusculas=True, espaciado=10)
                _texto_en(lz, celda, valor, 18 if n < 4 else 16, pal["principal"], negrita=True, despues=2)
            elif norma:
                raya = _raya_visible(lz, pal["texto"])
                _margenes_celda(celda, 100, 100, 0, 0)
                _bordes_celda(celda, top=(6, raya), bottom=(6, raya))
                _texto_en(lz, celda, etiqueta, lz.tam - 1, rotulo or pal["texto"], despues=2)
                _texto_en(lz, celda, valor, lz.tam + 2, tinta or pal["texto"], negrita=True, despues=2)
            else:
                _margenes_celda(celda, 110, 60, 0, 60)
                _bordes_celda(celda, top=(8, _raya_visible(lz, pal["acento"])))
                _texto_en(lz, celda, etiqueta, 8, rotulo or pal["suave"], negrita=True, despues=3, mayusculas=True,
                          espaciado=12)
                _texto_en(lz, celda, valor, 18 if n < 4 else 16, tinta or pal["principal"], despues=2,
                          fuente=_fuente_de_titulos(lz))
            if item.get("detail"):
                _texto_en(lz, celda, _sin_markdown(item["detail"]), lz.tam - 1 if norma else 8.5,
                          rotulo or pal["suave"])
        espacio_antes = None
    lz.tras_tabla = True


def _fuente_de_titulos(lz: _Lienzo):
    return lz.ajustes.get("heading_font") or lz.preset.get("fuente_titulos")


def _bloque_destacado(lz: _Lienzo, el: dict) -> None:
    pal = lz.paleta
    _antes_de_tabla(lz)
    tabla = lz.nueva_tabla(1, 1)
    _sin_bordes(tabla)
    tabla.alignment = WD_TABLE_ALIGNMENT.CENTER
    tabla.autofit = False
    util = lz.ancho_util()
    _ancho_de_tabla(tabla, util)
    tabla.columns[0].width = Emu(util)
    celda = tabla.rows[0].cells[0]
    celda.width = Emu(util)
    _fila_entera(tabla.rows[0])
    forzado = lz.color_texto
    if lz.preset["cajas"] == "fondo" or el.get("fill"):
        _sombrear(celda, _hex(el.get("fill"), _caja_en_barra(lz, pal["fondo"])))
        _margenes_celda(celda, 170, 170, 260, 220)
        _bordes_celda(celda, left=(24, _hex(el.get("color"), pal["acento"])))
        lz.color_texto = None  # el recuadro tiene fondo claro aunque la barra sea oscura
    else:
        # Estilo sobrio: sin fondo y con una raya fina a la izquierda, blanca en una barra oscura
        # si la del estilo no se ve.
        _margenes_celda(celda, 60, 60, 240, 120)
        _bordes_celda(celda, left=(8 if lz.preset["norma"] else 12,
                                   _hex(el.get("color"), _raya_visible(lz, pal["acento"]))))
    if el.get("title"):
        _texto_en(lz, celda, _sin_markdown(el["title"]), lz.tam - (0 if lz.preset["norma"] else 1),
                  lz.color_texto or pal["principal"], negrita=True, despues=3)
    p = celda.paragraphs[0] if not getattr(celda, "_usada", False) else celda.add_paragraph()
    celda._usada = True
    pf = p.paragraph_format
    pf.space_before = pf.space_after = Pt(0)
    _escribir(lz, p, el)
    lz.color_texto = forzado
    lz.tras_tabla = True


def _bloque_firmas(lz: _Lienzo, el: dict) -> None:
    firmas = [f for f in (el.get("signatures") or []) if isinstance(f, dict)]
    if not firmas:
        return
    pal = lz.paleta
    n = min(len(firmas), 3)
    util = lz.ancho_util()
    largo = None
    for clave in ("line_cm", "ancho_linea_cm", "ancho_cm", "width_cm"):
        largo = _numero_en(el.get(clave), largo) or largo      # «7 cm» también vale
    lado = _sin_tildes(str(el.get("align") or el.get("alinear") or "")).strip().lower()
    sencilla = bool(el.get("plain") or el.get("sencilla") or el.get("sencillo"))
    negrita_nombre = not sencilla if el.get("name_bold", el.get("negrita")) is None else bool(el.get("name_bold", el.get("negrita")))
    for inicio in range(0, len(firmas), n):
        grupo = firmas[inicio:inicio + n]
        hueco = int(Cm(1.2))
        caja = int((util - hueco * (n - 1)) / n)
        if largo:
            caja = max(int(Cm(2)), min(caja, int(Cm(largo))))
        _antes_de_tabla(lz)
        tabla = lz.doc.add_table(rows=1, cols=2 * n - 1)
        _sin_bordes(tabla)
        tabla.alignment = (WD_TABLE_ALIGNMENT.LEFT if lado in ("left", "izquierda") else
                           WD_TABLE_ALIGNMENT.RIGHT if lado in ("right", "derecha") else WD_TABLE_ALIGNMENT.CENTER)
        tabla.autofit = False
        anchos = [caja if k % 2 == 0 else hueco for k in range(2 * n - 1)]
        _ancho_de_tabla(tabla, sum(anchos))
        for k, a in enumerate(anchos):
            tabla.columns[k].width = Emu(a)
            tabla.rows[0].cells[k].width = Emu(a)
        _fila_entera(tabla.rows[0])
        for k, firma in enumerate(grupo):
            celda = tabla.rows[0].cells[2 * k]
            _margenes_celda(celda, 0, 0, 0, 0)
            p = _texto_en(lz, celda, _sin_markdown(firma.get("name", "")), lz.tam, pal["texto"], negrita=negrita_nombre,
                          antes=44, despues=1)
            add_paragraph_border(p, color_hex=pal["texto"], size=6, border_type="top", space=6)
            tam_cargo, color_cargo = (lz.tam, pal["texto"]) if sencilla else (lz.tam - 1.5, pal["suave"])
            if firma.get("role"):
                _texto_en(lz, celda, _sin_markdown(firma["role"]), tam_cargo, color_cargo)
            if firma.get("id") or firma.get("document"):
                _texto_en(lz, celda, _sin_markdown(firma.get("id") or firma.get("document")), tam_cargo, color_cargo)
    lz.tras_tabla = True


def _bloque_portada(lz: _Lienzo, el: dict) -> None:
    """Escribe la portada; la forma la elige `layout` o, si falta, el estilo del documento.

    La página siguiente empieza sola. La portada no lleva número, salvo en APA.
    """
    pedida = _sin_tildes(el.get("layout") or el.get("diseno") or el.get("diseño") or "").strip().lower()
    forma = _ALIAS_DE_PORTADA.get(pedida, pedida) or lz.preset["portada"]
    if forma not in _PORTADAS:
        raise ValueError(f"La portada «{pedida}» no existe. Valen en «layout»: {', '.join(_PORTADAS)}.")
    _PORTADAS[forma](lz, el)
    lz.salto_pendiente = True
    lz.portada = True


def _contexto_de_portada(el: dict) -> tuple:
    organizacion = _sin_markdown(el.get("organization", ""))
    return organizacion, _sin_markdown(el.get("kicker") or el.get("category") or organizacion)


def _datos_de_portada(el: dict, organizacion: str, contexto: str) -> list:
    return [(r, _sin_markdown(v)) for r, v in (("Elaborado por", el.get("author")),
                                               ("Organización", organizacion if contexto != organizacion else ""),
                                               ("Dirigido a", el.get("recipient") or el.get("to")),
                                               ("Versión", el.get("version")),
                                               ("Fecha", el.get("date"))) if v]


def _forma_en_pagina(lz: _Lienzo, p, x: float, y: float, ancho: float, alto: float, color: str) -> None:
    """Rectángulo de color detrás del texto, en pt desde la esquina de la página.

    Sirve para lo que llega al borde del papel: una tabla no puede salirse del margen superior.
    Es una forma VML anclada a `p`.
    """
    n = len(_x(lz.doc.element.body, ".//w:pict")) + 1
    p._p.append(parse_xml(
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml" '
        f'xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w10="urn:schemas-microsoft-com:office:word">'
        f'<w:rPr><w:noProof/></w:rPr><w:pict><v:rect id="AtlasForma{n}" o:spid="_x0000_s{1100 + n}" '
        f'style="position:absolute;margin-left:{x:.1f}pt;margin-top:{y:.1f}pt;width:{ancho:.1f}pt;'
        f'height:{alto:.1f}pt;z-index:-{251660000 - n};mso-position-horizontal-relative:page;'
        f'mso-position-vertical-relative:page" o:allowincell="f" fillcolor="#{_hex(color)}" stroked="f">'
        f'<w10:wrap anchorx="page" anchory="page"/></v:rect></w:pict></w:r>'))


def _raya_corta(lz: _Lienzo, ancho_cm: float, color: str, grosor: int = 12, centrada: bool = False,
                antes: float = 0, despues: float = 0):
    """Raya corta de adorno: párrafo de 2 pt con borde inferior, acortado con sangrías.
    Sin párrafo vacío de texto.
    """
    p = _parrafo(lz)
    pf = p.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(antes), Pt(despues), Pt(2)
    resto = max(0, lz.ancho_util() - int(Cm(ancho_cm)))
    pf.left_indent = Emu(resto // 2) if centrada else Emu(0)
    pf.right_indent = Emu(resto - resto // 2) if centrada else Emu(resto)
    pf.first_line_indent = Emu(0)
    rpr = OxmlElement("w:rPr")
    rpr.append(_w("sz", val=4))
    _poner_hijo(p._p.get_or_add_pPr(), rpr, _ORDEN_PPR)
    add_paragraph_border(p, color_hex=color, size=grosor, border_type="bottom", space=1)
    return p


def _columnas_de_datos(lz: _Lienzo, datos: list, util: int) -> int:
    """Columnas del pie de portada: todos en una fila, 3 o 2; 0 = filas de etiqueta y valor.

    Una columna se usa si la palabra más larga entra en su ancho y el valor cabe en dos
    renglones.
    """
    n = len(datos)
    letra = lz.tam * 0.52  # pt por carácter, media de una letra.
    for columnas in sorted({n, min(n, 3), min(n, 2)}, reverse=True):
        ancho = util / 12700 / columnas - 9  # pt útiles: menos el margen derecho de la celda
        if all(max(len(w) for w in (valor.split() or [""])) * letra <= ancho and len(valor) * letra <= 2 * ancho
               and len(rotulo) * 5.3 <= ancho for rotulo, valor in datos):
            return columnas
    return 0


def _datos_al_pie(lz: _Lienzo, datos: list, raya: tuple, color_rotulo: str) -> None:
    """Escribe los datos de portada en una tabla flotante anclada al pie, sin párrafos vacíos que la
    empujen.
    """
    if not datos:
        return
    pal = lz.paleta
    util = lz.ancho_util()
    columnas = _columnas_de_datos(lz, datos, util)
    filas = -(-len(datos) // columnas) if columnas else len(datos)
    _antes_de_tabla(lz, 0)
    meta = lz.nueva_tabla(filas, columnas or 2)
    _sin_bordes(meta)
    meta.autofit = False
    tblpr = meta._tbl.tblPr
    _poner_hijo(tblpr, _w("tblpPr", leftFromText=0, rightFromText=0, vertAnchor="margin",
                            horzAnchor="margin", tblpXSpec="center", tblpYSpec="bottom"), _ORDEN_TBLPR)
    _poner_hijo(tblpr, _w("tblOverlap", val="never"), _ORDEN_TBLPR)
    _ancho_de_tabla(meta, util)
    anchos = [int(util / columnas)] * columnas if columnas else [int(util * 0.3), util - int(util * 0.3)]
    for k, a in enumerate(anchos):
        meta.columns[k].width = Emu(a)
    for fila in meta.rows:
        _fila_entera(fila)
    if columnas:
        for i, (rotulo, valor) in enumerate(datos):
            f, k = divmod(i, columnas)
            c = meta.rows[f].cells[k]
            c.width = Emu(anchos[k])
            _margenes_celda(c, 110, 0 if f == filas - 1 else 180, 0, 160)
            _bordes_celda(c, top=raya)
            _texto_en(lz, c, rotulo, 7.5, color_rotulo, negrita=True, despues=2, mayusculas=True, espaciado=10)
            _texto_en(lz, c, valor, lz.tam, pal["texto"])
        return
    for f, (rotulo, valor) in enumerate(datos):
        for k, celda in enumerate(meta.rows[f].cells):
            celda.width = Emu(anchos[k])
            _margenes_celda(celda, 80, 80, 0, 160 if k == 0 else 0)
            _bordes_celda(celda, top=(raya[0] if f == 0 else 4, raya[1] if f == 0 else pal["linea"]))
        _texto_en(lz, meta.rows[f].cells[0], rotulo, 7.5, color_rotulo, negrita=True, antes=2, mayusculas=True,
                  espaciado=10)
        _texto_en(lz, meta.rows[f].cells[1], valor, lz.tam, pal["texto"])


def _portada_banda(lz: _Lienzo, el: dict) -> None:
    """Portada con banda de color: contexto, título en blanco y subtítulo; cifras clave si las hay,
    y datos al pie.
    """
    pal = lz.paleta
    util = lz.ancho_util()
    _antes_de_tabla(lz)
    organizacion, contexto = _contexto_de_portada(el)
    banda = lz.nueva_tabla(1, 1)
    _sin_bordes(banda)
    banda.alignment = WD_TABLE_ALIGNMENT.CENTER
    banda.autofit = False
    _ancho_de_tabla(banda, util)
    banda.columns[0].width = Emu(util)
    celda = banda.rows[0].cells[0]
    celda.width = Emu(util)
    _fila_entera(banda.rows[0])
    _sombrear(celda, pal["principal"])
    _margenes_celda(celda, 480, 520, 520, 520)
    _texto_en(lz, celda, contexto or " ", 9, pal["claro"], negrita=True, despues=96, mayusculas=True, espaciado=20)
    _texto_en(lz, celda, _sin_markdown(el.get("title", "Título del documento")), 28, "FFFFFF", negrita=True, despues=8)
    if el.get("subtitle"):
        _texto_en(lz, celda, _sin_markdown(el["subtitle"]), 13, _mezclar(pal["principal"], "FFFFFF", 0.82))
    _resumen_y_cifras(lz, el, pal["suave"])
    _datos_al_pie(lz, _datos_de_portada(el, organizacion, contexto), (12, pal["principal"]), pal["suave"])
    _parrafo_minimo(lz)  # Ancla de la tabla flotante: queda en la portada.


def _resumen_y_cifras(lz: _Lienzo, el: dict, color: str, alinear=None, sangria=0) -> None:
    resumen = el.get("summary") or el.get("description")
    if resumen:
        p = lz.nuevo_parrafo()
        p.paragraph_format.space_before = Pt(26)
        p.paragraph_format.space_after = Pt(0)
        if alinear is not None:
            p.alignment = alinear
        if sangria:
            p.paragraph_format.left_indent = p.paragraph_format.right_indent = Emu(sangria)
        _escribir(lz, p, {"text": str(resumen)}, base={"color": color, "size": lz.tam + 1})
    if el.get("highlights"):
        _bloque_kpis(lz, {"items": el["highlights"]}, espacio_antes=22)


def _portada_lateral(lz: _Lienzo, el: dict) -> None:
    """«moderno»: franja de color en el borde izquierdo; kicker en mayúsculas espaciadas y título
    oscuro grande. Raya corta de acento; datos al pie.
    """
    pal = lz.paleta
    s = lz.doc.sections[-1]
    organizacion, contexto = _contexto_de_portada(el)
    titulos = _fuente_de_titulos(lz)
    izquierda = WD_ALIGN_PARAGRAPH.LEFT
    datos = _datos_de_portada(el, organizacion, contexto)
    p = _texto_en(lz, None, contexto or " ", 9, pal["principal"], negrita=True, antes=_aire_de_portada(lz, el, datos),
                  despues=16, mayusculas=True, espaciado=40, alinear=izquierda, fuente=titulos)
    alto = int(s.page_height) / 12700
    # Franja: margen izquierdo menos 13 pt, entre 10 y 45 pt. Empieza 3 pt fuera del papel: en el
    # borde, Word deja a veces un hilo blanco.
    franja = max(10.0, min(45.0, int(s.left_margin) / 12700 - 13))
    _forma_en_pagina(lz, p, -3, -3, franja - 2, alto + 6, pal["principal"])
    _forma_en_pagina(lz, p, franja - 5, -3, 5, alto + 6, pal["claro"])
    p = _texto_en(lz, None, _sin_markdown(el.get("title", "Título del documento")), 34, pal["texto"],
                  negrita=lz.preset["titulo"].get("negrita", True), despues=12, alinear=izquierda, fuente=titulos)
    p.paragraph_format.line_spacing = 1.0
    if el.get("subtitle"):
        _texto_en(lz, None, _sin_markdown(el["subtitle"]), 14, pal["suave"], despues=0, alinear=izquierda)
    _raya_corta(lz, 2.2, pal["acento"], grosor=24, antes=18)
    _resumen_y_cifras(lz, el, pal["suave"], alinear=izquierda)
    _datos_al_pie(lz, datos, (8, pal["principal"]), pal["principal"])
    _parrafo_minimo(lz)


def _aire_de_portada(lz: _Lienzo, el: dict, datos: list) -> float:
    """Aire (pt) sobre el kicker de la portada «lateral»: 130 si todo cabe; si no, lo que sobre
    (mínimo 24).

    Estimación con 0,5 em de ancho medio por letra y renglón de 1,35 veces el tamaño, algo por
    encima.
    """
    s = lz.doc.sections[-1]
    util = lz.ancho_util() / 12700
    disponible = (int(s.page_height) - int(s.top_margin) - int(s.bottom_margin)) / 12700

    def alto(texto, tam, ancho=util):
        renglones = max(1, -(-int(len(_sin_markdown(texto)) * tam * 0.5) // max(1, int(ancho))))
        return renglones * tam * 1.35

    ocupado = alto("x", 9) + 16 + alto(el.get("title", "Título del documento"), 34) + 12 + 18 + 4
    if el.get("subtitle"):
        ocupado += alto(el["subtitle"], 14)
    resumen = el.get("summary") or el.get("description")
    if resumen:
        ocupado += 26 + alto(resumen, lz.tam + 1) * float(lz.ajustes.get("line_spacing") or lz.preset["interlineado"])
    cifras = [i for i in (el.get("highlights") or []) if isinstance(i, dict)]
    if cifras:
        filas = -(-len(cifras) // max(1, min(4, int(lz.ancho_util() / Cm(3.2)))))
        ocupado += 22 + filas * (62 if any(i.get("detail") for i in cifras) else 52)
    if datos:
        columnas = _columnas_de_datos(lz, datos, lz.ancho_util())
        if columnas:
            ancho = util / columnas - 9
            for f in range(0, len(datos), columnas):
                fila = datos[f:f + columnas]
                ocupado += 5.5 + 12 + max(alto(v, lz.tam, ancho) for _, v in fila) + 9
        else:
            ocupado += sum(8 + alto(v, lz.tam, util * 0.7 - 9) for _, v in datos)
    return max(24.0, min(130.0, disponible - ocupado - 24))


def _portada_clasica(lz: _Lienzo, el: dict) -> None:
    """«elegante»: todo centrado, filetes finos, título serif en versalitas y subtítulo en cursiva.
    Autor, organización y fecha abajo, sin etiquetas.
    """
    pal = lz.paleta
    organizacion, contexto = _contexto_de_portada(el)
    titulos = _fuente_de_titulos(lz)
    centro = WD_ALIGN_PARAGRAPH.CENTER
    _texto_en(lz, None, contexto or " ", 10, pal["acento"], antes=90, despues=14, versalitas=True, espaciado=50,
              alinear=centro, fuente=titulos)
    _raya_corta(lz, 3.0, pal["acento"], grosor=6, centrada=True, despues=34)
    p = _texto_en(lz, None, _sin_markdown(el.get("title", "Título del documento")), 30, pal["principal"],
                  despues=0, alinear=centro, fuente=titulos, versalitas=True, espaciado=10)
    p.paragraph_format.line_spacing = 1.1
    if el.get("subtitle"):
        _texto_en(lz, None, _sin_markdown(el["subtitle"]), 14, pal["suave"], antes=16, alinear=centro, cursiva=True,
                  fuente=titulos)
    _raya_corta(lz, 3.0, pal["acento"], grosor=6, centrada=True, antes=30)
    _resumen_y_cifras(lz, el, pal["suave"], alinear=centro, sangria=int(Cm(1.5)))
    lineas = [(_sin_markdown(el.get("author") or ""), 12, pal["principal"], True, False),
              (organizacion if contexto != organizacion else "", lz.tam, pal["suave"], False, False),
              ("Para " + _sin_markdown(el.get("recipient") or el.get("to")) if el.get("recipient") or el.get("to")
               else "", lz.tam, pal["suave"], False, True),
              ("Versión " + _sin_markdown(el["version"]) if el.get("version") else "", lz.tam - 1, pal["suave"],
               False, False),
              (_sin_markdown(el.get("date") or ""), lz.tam, pal["suave"], False, True)]
    lineas = [x for x in lineas if x[0]]
    if lineas:
        util = lz.ancho_util()
        _antes_de_tabla(lz, 0)
        pie = lz.nueva_tabla(1, 1)
        _sin_bordes(pie)
        tblpr = pie._tbl.tblPr
        _poner_hijo(tblpr, _w("tblpPr", leftFromText=0, rightFromText=0, vertAnchor="margin",
                                horzAnchor="margin", tblpXSpec="center", tblpYSpec="bottom"), _ORDEN_TBLPR)
        _poner_hijo(tblpr, _w("tblOverlap", val="never"), _ORDEN_TBLPR)
        _ancho_de_tabla(pie, util)
        celda = pie.rows[0].cells[0]
        celda.width = Emu(util)
        _margenes_celda(celda, 0, 0, 0, 0)
        for texto, tam, color, versalitas, cursiva in lineas:
            _texto_en(lz, celda, texto, tam, color, despues=3, alinear=centro, versalitas=versalitas,
                      cursiva=cursiva, espaciado=20 if versalitas else None, fuente=titulos)
    _parrafo_minimo(lz)


def _portada_minima(lz: _Lienzo, el: dict) -> None:
    """«minimalista»: título grande arriba a la izquierda y subtítulo gris; solo tamaño, peso y
    aire. Datos abajo, sin color ni adornos.
    """
    pal = lz.paleta
    organizacion, contexto = _contexto_de_portada(el)
    titulos = _fuente_de_titulos(lz)
    izquierda = WD_ALIGN_PARAGRAPH.LEFT
    if contexto:
        _texto_en(lz, None, contexto, 9, pal["suave"], antes=24, despues=14, mayusculas=True, espaciado=30,
                  alinear=izquierda)
    p = _texto_en(lz, None, _sin_markdown(el.get("title", "Título del documento")), 36, pal["texto"],
                  antes=0 if contexto else 24, despues=12, alinear=izquierda, fuente=titulos)
    p.paragraph_format.line_spacing = 1.0
    if el.get("subtitle"):
        _texto_en(lz, None, _sin_markdown(el["subtitle"]), 15, pal["suave"], alinear=izquierda, fuente=titulos)
    _resumen_y_cifras(lz, el, pal["suave"], alinear=izquierda)
    _datos_al_pie(lz, _datos_de_portada(el, organizacion, contexto), (4, _mezclar(pal["texto"], "FFFFFF", 0.6)),
                  pal["suave"])
    _parrafo_minimo(lz)


def _portada_bloque(lz: _Lienzo, el: dict) -> None:
    """«creativo»: bloque de color de borde a borde en la parte alta, con título en blanco.
    Franja de acento debajo.
    """
    pal = lz.paleta
    s = lz.doc.sections[-1]
    organizacion, contexto = _contexto_de_portada(el)
    titulos = _fuente_de_titulos(lz)
    _antes_de_tabla(lz)
    ancho_papel = int(s.page_width)
    izquierdo, derecho = int(s.left_margin), int(s.right_margin)
    bloque = lz.nueva_tabla(1, 1)
    _sin_bordes(bloque)
    bloque.autofit = False
    # La tabla sale por los dos márgenes (sangría negativa y ancho del papel); lo que queda sobre
    # el margen superior lo tapa una forma del mismo color.
    _ancho_de_tabla(bloque, ancho_papel)
    _poner_hijo(bloque._tbl.tblPr, _w("tblInd", w=-_twips(izquierdo), type="dxa"), _ORDEN_TBLPR)
    bloque.columns[0].width = Emu(ancho_papel)
    celda = bloque.rows[0].cells[0]
    celda.width = Emu(ancho_papel)
    fila = bloque.rows[0]
    _fila_entera(fila)
    _poner_hijo(fila._tr.get_or_add_trPr(), _w("trHeight", val=_twips(Cm(10.5)), hRule="atLeast"), _ORDEN_TRPR)
    _sombrear(celda, pal["principal"])
    _bordes_celda(celda, bottom=(48, pal["acento"]))
    _margenes_celda(celda, 500, 560, _twips(izquierdo), _twips(derecho))
    _poner_hijo(celda._tc.get_or_add_tcPr(), _w("vAlign", val="bottom"), _ORDEN_TCPR)
    _texto_en(lz, celda, contexto or " ", 10, _mezclar(pal["acento"], "FFFFFF", 0.45), negrita=True,
              despues=18, mayusculas=True, espaciado=40, fuente=titulos)
    p = _texto_en(lz, celda, _sin_markdown(el.get("title", "Título del documento")), 34, "FFFFFF", negrita=True,
                  despues=10, fuente=titulos)
    p.paragraph_format.line_spacing = 1.0
    if el.get("subtitle"):
        _texto_en(lz, celda, _sin_markdown(el["subtitle"]), 14, _mezclar(pal["principal"], "FFFFFF", 0.82))
    _resumen_y_cifras(lz, el, pal["texto"])
    _datos_al_pie(lz, _datos_de_portada(el, organizacion, contexto), (12, pal["acento"]), pal["principal"])
    # La forma se ancla a un párrafo del cuerpo: dentro de una celda, Word la mediría desde
    # esa celda y quedaría bajo su propio fondo.
    ancla = _parrafo_minimo(lz)
    _forma_en_pagina(lz, ancla, -3, -3, ancho_papel / 12700 + 6, int(s.top_margin) / 12700 + 9, pal["principal"])


def _portada_apa(lz: _Lienzo, el: dict) -> None:
    """Portada APA 7 de estudiante: título en negrita, centrado, a 3-4 renglones dobles del margen.

    Luego autor, institución, curso, docente y fecha, centrados. `summary` y `highlights` no se
    escriben.
    """
    interlineado = float(lz.ajustes.get("line_spacing") or lz.preset["interlineado"])
    renglon = lz.tam * 1.15 * interlineado
    centro = WD_ALIGN_PARAGRAPH.CENTER
    p = _parrafo(lz)
    p.alignment = centro
    p.paragraph_format.space_before = Pt(renglon * 3.5)
    p.add_run(_sin_markdown(el.get("title", "Título del trabajo"))).bold = True
    if el.get("subtitle"):
        p = _parrafo(lz)
        p.alignment = centro
        p.add_run(_sin_markdown(el["subtitle"])).bold = True
    lineas = [el.get("author"), el.get("organization") or el.get("institution") or el.get("institucion"),
              el.get("course") or el.get("curso") or el.get("asignatura"),
              el.get("instructor") or el.get("docente") or el.get("profesor") or el.get("recipient"),
              el.get("date") or el.get("fecha")]
    for k, texto in enumerate(x for x in lineas if x):
        p = _parrafo(lz)
        p.alignment = centro
        if k == 0:
            p.paragraph_format.space_before = Pt(renglon)  # Renglón en blanco tras el título.
        p.add_run(_sin_markdown(texto))


# Diseños de portada (`cover_page.layout`, o el del estilo).
_PORTADAS = {"banda": _portada_banda, "lateral": _portada_lateral, "clasica": _portada_clasica,
             "minima": _portada_minima, "bloque": _portada_bloque, "apa": _portada_apa}


def _bloque_indice(lz: _Lienzo, el: dict, elementos: list, desde: int) -> None:
    try:
        niveles = max(1, min(4, int(el.get("levels", 3))))
    except (TypeError, ValueError):
        niveles = 3
    _estilos_de_indice(lz, niveles)
    titulo = _parrafo(lz, lz.estilo("TOC Heading"), titulo=True)
    titulo.add_run(_sin_markdown(el.get("title", "Contenido")))
    entradas = []
    for otro in elementos[desde + 1:]:
        if isinstance(otro, dict) and otro.get("type") == "heading":
            try:
                n = int(otro.get("level", 1))
            except (TypeError, ValueError):
                n = 1
            if 1 <= n <= niveles:
                entradas.append((n, _sin_markdown(otro.get("text", ""))))
        elif isinstance(otro, dict) and _ALIAS_DE_BLOQUE.get(otro.get("type"), otro.get("type")) == "references":
            titulo = otro.get("title", otro.get("titulo", "Referencias"))
            if titulo:
                entradas.append((1, _sin_markdown(titulo)))
    if not entradas:
        entradas = [(1, "El índice se completa al abrir el documento en Word (actualizar campos).")]
    # Campo TOC real. Su resultado trae los títulos sin páginas, para leerlo sin actualizar; Word
    # lo rehace al abrir (`updateFields`) con los números.
    for k, (n, texto) in enumerate(entradas):
        p = _parrafo(lz, lz.estilo(f"toc {n}", f"TOC {n}", f"TOC{n}"))
        if k == 0:
            for tipo, instr in (("begin", None), (None, f' TOC \\o "1-{niveles}" \\h \\z \\u '), ("separate", None)):
                run = OxmlElement("w:r")
                if tipo:
                    run.append(_w("fldChar", fldCharType=tipo))
                else:
                    it = OxmlElement("w:instrText")
                    it.set(_XML_ESPACIO, "preserve")
                    it.text = instr
                    run.append(it)
                p._p.append(run)
        p.add_run(texto)
        if k == len(entradas) - 1:
            run = OxmlElement("w:r")
            run.append(_w("fldChar", fldCharType="end"))
            p._p.append(run)
    lz.usa_indice = True


def _bloque_seccion(lz: _Lienzo, el: dict) -> None:
    seccion = lz.doc.add_section(WD_SECTION.NEW_PAGE)
    # La sección nueva hereda «primera página distinta» de la portada; hay que desactivarlo,
    # si no, su primera página sale sin encabezado ni número.
    seccion.different_first_page_header_footer = False
    _medidas(lz, seccion, el.get("orientation") or el.get("orientacion") or "portrait",
             el.get("papel") or el.get("paper"), forzar=False)
    lz.salto_pendiente = False
    lz.tras_tabla = False


def _estilo_de_referencias(lz: _Lienzo):
    """Estilo «Bibliography» de Word con sangría francesa de 1,27 cm, a la izquierda aunque el
    cuerpo esté justificado. Una referencia no se parte entre dos páginas.
    """
    st = lz.estilo("Bibliography")
    if st is None:
        st = _crear_estilo_parrafo(lz, "Bibliography")
        pf = st.paragraph_format
        pf.left_indent = Cm(1.27)
        pf.first_line_indent = Cm(-1.27)
        pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
        pf.keep_together = True
        if lz.preset["norma"]:
            pf.space_after = Pt(0)  # APA: a doble espacio, sin aire extra entre referencias
        else:
            pf.space_after = Pt(6)
    return st


def _clave_de_orden(texto: str) -> str:
    """Orden alfabético de una referencia: sin asteriscos de cursiva ni enlaces markdown, sin tildes
    y sin distinguir mayúsculas («Ávila» va con las A).
    """
    limpio = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", _sin_markdown(texto))
    return _sin_tildes(limpio).lower().strip(" \t\"'«“(")


def _acaba_en_titulo(lz: _Lienzo) -> bool:
    """Indica si el último párrafo con texto del cuerpo es un título."""
    try:
        for p in reversed(lz.doc.paragraphs[-6:]):
            if p.text.strip():
                nombre = (p.style.name if p.style is not None else "") or ""
                return nombre.startswith(("Heading", "Title", "Título"))
    except Exception:
        pass
    return False


def _bloque_referencias(lz: _Lienzo, el: dict) -> None:
    """Lista de referencias con sangría francesa, en todos los estilos.

    En APA va en página aparte, con el título como nivel 1 y orden alfabético salvo `"sort":
    false`.
    """
    items = el.get("items") or el.get("referencias") or el.get("references") or []
    if isinstance(items, str):
        # Un texto con una referencia por renglón se separa en líneas; si no, se recorría carácter
        # a carácter.
        items = items.splitlines()
    items = [i for i in (items if isinstance(items, list) else [])
             if (isinstance(i, str) and i.strip()) or (isinstance(i, dict) and (i.get("text") or i.get("runs")))]
    if not items:
        # Sin entradas, el bloque falla en vez de dejar el título solo; así el modelo se entera,
        # como con una imagen sin `path`.
        raise ValueError("«references» sin «items»: pon la lista de referencias o quita el bloque.")
    pr = lz.preset
    nueva = el.get("new_page", el.get("pagina_nueva"))
    if (pr["referencias_aparte"] if nueva is None else nueva) and lz.celda is None:
        lz.salto_pendiente = True
    titulo = el.get("title", el.get("titulo", "Referencias"))
    if titulo and lz.celda is None and _acaba_en_titulo(lz):
        # Si el título ya está justo antes, no se repite: quedaría como un título doble.
        titulo = ""
    if titulo:
        p = _parrafo(lz, lz.estilo("Heading 1"), titulo=True)
        run = p.add_run(_sin_markdown(titulo))
        if lz.color_texto:
            run.font.color.rgb = hex_to_rgb(lz.color_texto)
    orden = el.get("sort", el.get("ordenar"))
    if orden is None:
        orden = pr["numerar_leyendas"]  # APA ordena; los demás respetan el orden dado
    if orden:
        items = sorted(items, key=lambda i: _clave_de_orden(i.get("text", "") if isinstance(i, dict) else i))
    estilo = _estilo_de_referencias(lz)
    for item in items:
        p = _parrafo(lz, estilo)
        _escribir(lz, p, item if isinstance(item, dict) else {"text": str(item)})


def _pesos_de_columnas(el: dict, n: int, util: int) -> list:
    """Pesos proporcionales de las `n` columnas de `columns`; ninguna baja del 5 % del total.

    Lo que falte o no sea positivo se reparte con el resto. `widths_cm` y `widths_inches` son
    medidas.
    """
    for clave, unidad in (("widths", None), ("anchos", None), ("widths_cm", Cm), ("widths_inches", Inches)):
        crudos = el.get(clave)
        if isinstance(crudos, list) and crudos:
            break
    else:
        return [100.0 / n] * n
    dados = []
    for x in crudos[:n]:
        try:
            valor = float(x)
        except (TypeError, ValueError):
            valor = 0.0
        dados.append(valor if valor > 0 else None)
    dados += [None] * (n - len(dados))
    validos = [p for p in dados if p]
    if not validos:
        return [100.0 / n] * n
    total = sum(validos)
    # Contra qué se reparte lo que falta: el ancho útil si son medidas; 1 si son
    # fracciones (juntas no pasan de 1); 100 si son porcentajes.
    referencia = util / int(unidad(1)) if unidad is not None else (1.0 if total <= 1 else 100.0)
    faltan = dados.count(None)
    resto = (referencia - total) / faltan if faltan and total < referencia else total / len(validos)
    pesos = [p or resto for p in dados]
    return [max(sum(pesos) * 0.05, p) for p in pesos]


def _bloque_columnas(lz: _Lienzo, el: dict) -> None:
    """Bloques lado a lado en una tabla sin bordes; cada columna es una lista de bloques del cuerpo.

    Apunta el lienzo a la celda de cada columna.
    """
    if lz.celda is not None:
        raise ValueError("«columns» no se admite dentro de otra columna: pon un solo nivel de columnas.")
    columnas = el.get("columns") or el.get("columnas")
    if (not isinstance(columnas, list) or not 2 <= len(columnas) <= 3
            or not all(isinstance(c, list) for c in columnas)):
        raise ValueError("Un bloque «columns» lleva «columns»: una lista de 2 o 3 columnas, y cada columna una "
                         "lista de bloques, p. ej. {\"type\": \"columns\", \"widths\": [32, 68], \"columns\": "
                         "[[{\"type\": \"heading\", …}], [{\"type\": \"paragraph\", …}]]}.")
    for k, columna in enumerate(columnas, start=1):
        for j, bloque in enumerate(columna, start=1):
            tipo = bloque.get("type") if isinstance(bloque, dict) else None
            if _ALIAS_DE_BLOQUE.get(tipo, tipo) not in _EN_COLUMNAS:
                que = f"«{tipo}»" if tipo else "un bloque sin «type»"
                raise ValueError(f"«columns», columna {k}, bloque {j}: {que} no se admite dentro de una columna. "
                                 f"Dentro valen: {', '.join(_EN_COLUMNAS)}. Lo demás (cover_page, toc, page_break, "
                                 f"section_break, signature_block, otro columns) va fuera, antes o después.")
    n = len(columnas)
    pal = lz.paleta
    util = lz.ancho_util()
    pesos = _pesos_de_columnas(el, n, util)
    try:
        hueco = int(Cm(float(el.get("gap_cm", el.get("separacion_cm", 0.6)))))
    except (TypeError, ValueError):
        hueco = int(Cm(0.6))
    barra = el.get("sidebar", el.get("barra_lateral"))
    fondo = None
    if barra is True or str(barra).strip().lower() in ("true", "si", "sí", "yes"):
        fondo = pal["fondo"]
    elif isinstance(barra, str) and _hex(barra, ""):
        fondo = _hex(barra)
    # La separación va en los márgenes de cada celda (los cuatro lados):
    # media a cada lado entre columnas; la barra lleva su relleno por dentro.
    relleno = int(Cm(0.5))
    margenes = []
    for k in range(n):
        izquierda = 0 if k == 0 else hueco // 2
        derecha = 0 if k == n - 1 else hueco - hueco // 2
        arriba = abajo = 0
        if fondo and k == 0:
            izquierda = derecha = arriba = abajo = relleno
        elif fondo and k == 1:
            izquierda = hueco
        margenes.append((izquierda, derecha, arriba, abajo))
    # Los pesos reparten el ancho útil, ya descontados los márgenes de cada columna:
    # así la columna del medio no sale más estrecha.
    libre = util - sum(m[0] + m[1] for m in margenes)
    anchos = [int(libre * p / sum(pesos)) + m[0] + m[1] for p, m in zip(pesos, margenes)]
    # Un fondo oscuro pasa el texto de esa columna a blanco (y sus títulos y viñetas).
    oscuro = bool(fondo) and _contraste(fondo, "FFFFFF") > _contraste(fondo, pal["texto"])
    # Una barra lateral que abre la página llega hasta abajo; `"fill_page": false` lo desactiva.
    al_principio = lz.salto_pendiente or not [h for h in lz.contenedor() if _local(h) != "sectPr"]
    llenar = el.get("fill_page", el.get("pagina_entera"))
    llenar = bool(fondo) and al_principio if llenar is None else bool(llenar)

    _antes_de_tabla(lz)
    tabla = lz.nueva_tabla(1, n)
    _sin_bordes(tabla)
    tabla.alignment = WD_TABLE_ALIGNMENT.CENTER
    tabla.autofit = False
    _ancho_de_tabla(tabla, sum(anchos))
    if llenar:
        # Word suma a la altura de fila el relleno superior e inferior; se descuenta.
        # Sin eso, el párrafo tras la tabla abre una página en blanco.
        s = lz.doc.sections[-1]
        alto = (int(s.page_height) - int(s.top_margin) - int(s.bottom_margin) - 2 * relleno
                - int(Cm(0.8)))
        _poner_hijo(tabla.rows[0]._tr.get_or_add_trPr(), _w("trHeight", val=_twips(alto), hRule="atLeast"),
                    _ORDEN_TRPR)
    # Sin `cantSplit`: una columna larga (la experiencia de una hoja de vida) tiene que
    # poder seguir en la página siguiente.
    for k, celda in enumerate(tabla.rows[0].cells):
        tabla.columns[k].width = Emu(anchos[k])
        celda.width = Emu(anchos[k])
        izquierda, derecha, arriba, abajo = margenes[k]
        _margenes_celda(celda, _twips(arriba), _twips(abajo), _twips(izquierda), _twips(derecha))
        _poner_hijo(celda._tc.get_or_add_tcPr(), _w("vAlign", val="top"), _ORDEN_TCPR)
        if fondo and k == 0:
            _sombrear(celda, fondo)
    guardado = (lz.tras_tabla, lz.lista, lz.color_texto, lz.fondo_celda)
    try:
        for k, (celda, bloques) in enumerate(zip(tabla.rows[0].cells, columnas)):
            lz.celda, lz._celda_estrenada = celda, False
            lz._ancho_celda = anchos[k] - margenes[k][0] - margenes[k][1]
            lz.tras_tabla, lz.lista = False, None
            lz.color_texto = "FFFFFF" if (k == 0 and oscuro) else None
            lz.fondo_celda = fondo if k == 0 else None
            for bloque in bloques:
                if not _es_item_suelto(bloque):
                    lz.lista = None
                _BLOQUES[_ALIAS_DE_BLOQUE.get(bloque["type"], bloque["type"])](lz, bloque)
            # Word exige que una celda termine en un párrafo.
            hijos = [h for h in celda._tc if _local(h) != "tcPr"]
            if not hijos or _local(hijos[-1]) == "tbl":
                _parrafo_minimo(lz)
    finally:
        lz.celda, lz._celda_estrenada = None, False
        lz.tras_tabla, lz.lista, lz.color_texto, lz.fondo_celda = guardado
    lz.tras_tabla = True


# Encabezado, pie y marca de agua

def _campo_simple(p, instruccion: str) -> None:
    campo = OxmlElement("w:fldSimple")
    campo.set(qn("w:instr"), f" {instruccion} ")
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    rpr.append(_w("noProof"))
    run.append(rpr)
    t = OxmlElement("w:t")
    t.text = "1"
    run.append(t)
    campo.append(run)
    p._p.append(campo)


def _pie_numerado(lz: _Lienzo, pie, texto: str | None = None, nuevo: bool = False) -> None:
    p = pie.add_paragraph() if nuevo or pie.paragraphs[0].text.strip() else pie.paragraphs[0]
    estilo = lz.estilo("Footer")
    if estilo is not None and not nuevo:
        p.style = estilo
    if texto:
        p.add_run(_sin_markdown(texto))
        p.add_run("\t")
    else:
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.add_run("Página ")
    _campo_simple(p, "PAGE")
    p.add_run(" de ")
    _campo_simple(p, "NUMPAGES")


def _encabezado_y_pie(lz: _Lienzo, portada: dict | None) -> None:
    aj = lz.ajustes
    s = lz.doc.sections[0]
    numerar = aj.get("page_numbers", aj.get("numerar_paginas"))
    if lz.plantilla:
        # El encabezado y el pie son de la plantilla (logo, datos): solo se añade el
        # número si se pide y no lo tiene ya.
        if numerar is True:
            try:
                if not _tiene_campo_pagina(s.footer._element):
                    p = s.footer.add_paragraph()
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                    p.add_run("Página ")
                    _campo_simple(p, "PAGE")
                    p.add_run(" de ")
                    _campo_simple(p, "NUMPAGES")
            except Exception:
                pass
        return
    pr = lz.preset
    texto = aj.get("header_text")
    if pr["encabezado"] == "apa":
        # Norma APA: el número arriba a la derecha en todas las páginas, portada incluida,
        # y nada en el pie. Un `header_text` va a la izquierda.
        p = s.header.paragraphs[0]
        estilo = lz.estilo("Header")
        if estilo is not None:
            p.style = estilo
        if texto:
            p.add_run(_sin_markdown(texto))
            if numerar is not False:
                p.add_run("\t")
        elif numerar is not False:
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        if numerar is not False:
            _campo_simple(p, "PAGE")
        return
    if portada is not None:
        s.different_first_page_header_footer = True
        s.first_page_header.is_linked_to_previous = False
        s.first_page_footer.is_linked_to_previous = False
    if texto is None and portada is not None and pr["encabezado_auto"]:
        partes = [_sin_markdown(portada.get("organization", "")), _sin_markdown(portada.get("title", ""))]
        texto = "  ·  ".join(x for x in partes if x)
    if texto:
        texto = str(texto)
        texto = texto if len(texto) <= 95 else texto[:94].rstrip() + "…"
        p = s.header.paragraphs[0]
        estilo = lz.estilo("Header")
        if estilo is not None:
            p.style = estilo
        run = p.add_run(texto)
        if pr["encabezado"] == "linea":
            add_paragraph_border(p, color_hex=lz.paleta[pr["linea_encabezado"]], size=4, border_type="bottom", space=4)
        elif pr["encabezado"] == "centrado":
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run.font.small_caps = True
            _poner_hijo(run._r.get_or_add_rPr(), _w("spacing", val=20), _ORDEN_RPR)
    if numerar is not False:
        if pr["pie"] == "x_de_y":
            _pie_numerado(lz, s.footer, aj.get("footer_text"))
        else:
            # «centro» (elegante): el número solo, centrado; «discreto» (minimalista):
            # el número solo, a la derecha. Un `footer_text` pedido va a la izquierda.
            p = s.footer.paragraphs[0]
            estilo = lz.estilo("Footer")
            if estilo is not None:
                p.style = estilo
            if aj.get("footer_text"):
                p.add_run(_sin_markdown(aj["footer_text"]))
                p.add_run("\t")
            else:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER if pr["pie"] == "centro" else WD_ALIGN_PARAGRAPH.RIGHT
            _campo_simple(p, "PAGE")


_FORMA_DE_MARCA = (
    '<v:shapetype id="_x0000_t136" coordsize="21600,21600" o:spt="136" adj="10800" '
    'path="m@7,l@8,m@5,21600l@6,21600e"><v:formulas><v:f eqn="sum #0 0 10800"/><v:f eqn="prod #0 2 1"/>'
    '<v:f eqn="sum 21600 0 @1"/><v:f eqn="sum 0 0 @2"/><v:f eqn="sum 21600 0 @3"/><v:f eqn="if @0 @3 0"/>'
    '<v:f eqn="if @0 21600 @1"/><v:f eqn="if @0 0 @2"/><v:f eqn="if @0 @4 21600"/><v:f eqn="mid @5 @6"/>'
    '<v:f eqn="mid @8 @5"/><v:f eqn="mid @7 @8"/><v:f eqn="mid @6 @7"/><v:f eqn="sum @6 0 @5"/></v:formulas>'
    '<v:path textpathok="t" o:connecttype="custom" o:connectlocs="@9,0;@10,10800;@11,21600;@12,10800" '
    'o:connectangles="270,180,90,0"/><v:textpath on="t" fitshape="t"/><v:handles><v:h position="#0,bottomRight" '
    'xrange="6629,14971"/></v:handles><o:lock v:ext="edit" text="t" shapetype="t"/></v:shapetype>')


def add_watermark(doc, text="CONFIDENCIAL", n=1, fuente="Calibri", partes=None):
    """Marca de agua de texto: diagonal, gris claro y semitransparente, detrás del texto.

    Forma VML en el encabezado, centrada en la página, como la de Word.
    """
    seccion = doc.sections[0]
    ancho_pt = (int(seccion.page_width) - int(seccion.left_margin) - int(seccion.right_margin)) / 12700 * 0.92
    alto_pt = min(ancho_pt / max(len(text), 4) * 1.75, ancho_pt / 2.2)
    for k, parte in enumerate(partes or [seccion.header]):
        xml = (f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml" '
               f'xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w10="urn:schemas-microsoft-com:office:word">'
               f'<w:rPr><w:noProof/></w:rPr><w:pict>{_FORMA_DE_MARCA}'
               f'<v:shape id="AtlasMarcaDeAgua{n + k}" o:spid="_x0000_s{2049 + n + k}" type="#_x0000_t136" '
               f'style="position:absolute;margin-left:0;margin-top:0;width:{ancho_pt:.1f}pt;height:{alto_pt:.1f}pt;'
               f'rotation:315;z-index:-251654144;mso-wrap-edited:f;mso-position-horizontal:center;'
               f'mso-position-horizontal-relative:margin;mso-position-vertical:center;'
               f'mso-position-vertical-relative:margin" o:allowincell="f" fillcolor="#C8C8C8" stroked="f">'
               f'<v:fill opacity=".35"/><v:textpath style="font-family:&quot;{_escapar_xml(fuente)}&quot;;font-size:1pt;'
               f'font-weight:bold" string={_atributo(text)}/><w10:wrap anchorx="margin" anchory="margin"/>'
               f'</v:shape></w:pict></w:r>')
        parte.paragraphs[0]._p.append(parse_xml(xml))


def _atributo(texto: str) -> str:
    return '"' + _escapar_xml(str(texto), {'"': "&quot;"}) + '"'


# Compilación

def _cerrar(lz: _Lienzo) -> None:
    cuerpo = lz.doc.element.body
    hijos = [h for h in cuerpo if _local(h) != "sectPr"]
    if hijos and _local(hijos[-1]) == "tbl":
        _parrafo_minimo(lz)  # Word necesita un párrafo tras la última tabla
    if lz.usa_indice:
        ajustes = lz.doc.settings.element
        if ajustes.find(qn("w:updateFields")) is None:
            marca = _w("updateFields", val="true")
            siguiente = next((h for h in ajustes if _local(h) in _TRAS_UPDATEFIELDS), None)
            if siguiente is not None:
                siguiente.addprevious(marca)
            else:
                ajustes.append(marca)


# Familia de cada letra: `swiss` (palo seco), `roman` (serifa) o `modern` (ancho fijo).
_FAMILIA_DE_LETRA = {
    **dict.fromkeys(("calibri", "calibri light", "arial", "segoe ui", "segoe ui semibold", "segoe ui light",
                     "trebuchet ms", "century gothic", "verdana", "tahoma", "helvetica", "franklin gothic book",
                     "franklin gothic medium", "aptos", "open sans", "montserrat", "lato", "roboto", "gill sans mt",
                     "corbel", "candara", "arial narrow"), "swiss"),
    **dict.fromkeys(("times new roman", "georgia", "cambria", "garamond", "book antiqua", "palatino linotype",
                     "century schoolbook", "constantia", "merriweather", "baskerville old face"), "roman"),
    **dict.fromkeys(("consolas", "courier new", "courier", "lucida console"), "modern"),
}


def _declarar_letras(doc) -> None:
    """Declara en la tabla de letras del .docx la familia de cada letra usada que falte.

    LibreOffice elige la sustituta por esa familia; `swiss` da una de palo seco. Solo añade las
    que faltan.
    """
    parte = next((r.target_part for r in doc.part.rels.values() if r.reltype.endswith("/fontTable")), None)
    if parte is None:
        return
    usadas = set()
    for p in doc.part.package.iter_parts():
        el = getattr(p, "_element", None)
        if el is None:
            continue
        for rf in el.iter(qn("w:rFonts")):
            for atributo in ("w:ascii", "w:hAnsi"):
                if rf.get(qn(atributo)):
                    usadas.add(rf.get(qn(atributo)))
    raiz = etree.fromstring(parte.blob)
    declaradas = {f.get(qn("w:name")) for f in raiz.findall(qn("w:font"))}
    nuevas = [n for n in sorted(usadas) if n not in declaradas and n.lower() in _FAMILIA_DE_LETRA]
    if not nuevas:
        return
    for nombre in nuevas:
        familia = _FAMILIA_DE_LETRA[nombre.lower()]
        letra = etree.SubElement(raiz, qn("w:font"))
        letra.set(qn("w:name"), nombre)
        etree.SubElement(letra, qn("w:family")).set(qn("w:val"), familia)
        etree.SubElement(letra, qn("w:pitch")).set(qn("w:val"), "fixed" if familia == "modern" else "variable")
    parte._blob = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", standalone=True)


def _propiedades_nuevas(lz: _Lienzo, portada: dict | None, elementos: list) -> None:
    cp = lz.doc.core_properties
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    titulo = lz.ajustes.get("title") or (portada or {}).get("title") or next(
        (e.get("text") for e in elementos if isinstance(e, dict) and e.get("type") == "heading"), "")
    cp.title = _sin_markdown(titulo)[:250]
    cp.subject = _sin_markdown((portada or {}).get("subtitle") or lz.ajustes.get("subject") or "")[:250]
    cp.author = _sin_markdown((portada or {}).get("author") or lz.ajustes.get("author") or "Atlas")[:250]
    cp.last_modified_by = "Atlas"
    cp.created = cp.modified = ahora
    cp.revision = 1
    cp.language = str(lz.ajustes.get("idioma") or "es-CO")
    cp.comments = ""
    cp.keywords = str(lz.ajustes.get("keywords") or "")[:250]
    cp.category = ""


# Organigrama
# Lo dibuja el sistema a partir de la jerarquía: no se maquetan cajas a mano.

def _fuente_pil(tam: int, negrita: bool = False):
    from PIL import ImageFont
    nombres = (("arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf") if negrita
               else ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"))
    for nombre in nombres:
        try:
            return ImageFont.truetype(nombre, tam)
        except OSError:
            continue
    try:
        return ImageFont.load_default(tam)
    except TypeError:
        return ImageFont.load_default()


def _renglones_pil(dibujo, texto: str, fuente, ancho: float) -> list:
    lineas, actual = [], ""
    for palabra in str(texto).split():
        prueba = (actual + " " + palabra).strip()
        if not actual or dibujo.textlength(prueba, font=fuente) <= ancho:
            actual = prueba
        else:
            lineas.append(actual)
            actual = palabra
    if actual:
        lineas.append(actual)
    return lineas or [""]


def _nodo_org(nodo) -> tuple:
    """Devuelve (texto, hijos) de un nodo dado como texto o como {"text", "children"}."""
    if isinstance(nodo, dict):
        texto = next((nodo[k] for k in ("text", "texto", "name", "nombre", "title", "titulo", "cargo", "label")
                      if nodo.get(k)), "")
        hijos = nodo.get("children") or nodo.get("hijos") or nodo.get("items") or []
        hijos = [hijos] if isinstance(hijos, (str, dict)) else hijos
        return " ".join(_sin_markdown(str(texto)).split()), hijos if isinstance(hijos, list) else []
    return " ".join(_sin_markdown(str(nodo if nodo is not None else "")).split()), []


def _descendientes_org(nodos: list, nivel: int = 0) -> list:
    """Devuelve las dependencias de un área en una columna; cada nivel más abajo va con sangría («–
    »).
    """
    salida = []
    for n in nodos:
        texto, mas = _nodo_org(n)
        if texto:
            salida.append(("– " * nivel) + texto)
        salida.extend(_descendientes_org(mas, nivel + 1))
    return salida


def _dibujar_organigrama(raiz: str, apoyo: list, hijos: list, c: dict) -> bytes:
    """Dibuja el organigrama como PNG: raíz arriba, apoyo (staff) a los lados, hijos en una fila y
    dependencias en columna bajo cada hijo.
    """
    from PIL import Image, ImageDraw
    ancho_total, margen, hueco = 1800, 30, 24
    n = len(hijos)
    # Ancho de página: 1.800 px (unos 16 cm); 28 px son 7 pt.
    # Con más de 5 hijos van en dos filas: 4 arriba; el tronco baja por el hueco.
    filas = [hijos] if n <= 5 else [hijos[:4], hijos[4:]]
    por_fila = max(len(f) for f in filas) if hijos else 1
    tam_hijo = 36 if por_fila <= 3 else 32 if por_fila == 4 else 30
    f_raiz, f_hijo, f_sub = _fuente_pil(40, True), _fuente_pil(tam_hijo, True), _fuente_pil(28)
    lienzo = Image.new("RGB", (ancho_total, 6000), "white")
    d = ImageDraw.Draw(lienzo)

    def medir(texto, fuente, ancho, relleno=14):
        lineas = _renglones_pil(d, texto, fuente, ancho - 2 * relleno)
        return lineas, len(lineas) * int(fuente.size * 1.28) + 2 * relleno

    def caja(x, y, ancho, alto, lineas, fuente, fondo, borde, tinta):
        d.rounded_rectangle((x, y, x + ancho, y + alto), radius=10, fill=fondo, outline=borde, width=3)
        alto_linea = int(fuente.size * 1.28)
        y0 = y + (alto - len(lineas) * alto_linea) / 2
        for i, linea in enumerate(lineas):
            d.text((x + ancho / 2, y0 + i * alto_linea + alto_linea / 2), linea, font=fuente, fill=tinta, anchor="mm")

    centro = ancho_total // 2
    ancho_raiz = int(min(900, max(420, d.textlength(raiz, font=f_raiz) + 90)))
    lineas_raiz, alto_raiz = medir(raiz, f_raiz, ancho_raiz, 18)
    caja(centro - ancho_raiz // 2, margen, ancho_raiz, alto_raiz, lineas_raiz, f_raiz, c["raiz"], c["borde_raiz"],
         c["tinta_raiz"])
    y_tronco = margen + alto_raiz
    y = y_tronco + 26
    fin_tronco = y_tronco
    ancho_apoyo = 600
    for i in range(0, len(apoyo), 2):
        fila = [medir(t, f_sub, ancho_apoyo) for t in apoyo[i:i + 2]]
        alto_fila = max(alto for _, alto in fila)
        for j, (lineas, _) in enumerate(fila):
            x = centro - 60 - ancho_apoyo if j == 0 else centro + 60
            caja(x, y, ancho_apoyo, alto_fila, lineas, f_sub, c["sub"], c["borde_sub"], c["tinta"])
            d.line(((x + ancho_apoyo, y + alto_fila // 2, centro, y + alto_fila // 2) if j == 0
                    else (centro, y + alto_fila // 2, x, y + alto_fila // 2)), fill=c["linea"], width=3)
        fin_tronco = y + alto_fila // 2
        y += alto_fila + 18
    fondo = y
    ancho_hijo = min(620, (ancho_total - 2 * margen - (por_fila - 1) * hueco) // por_fila)
    for fila in filas if hijos else []:
        m = len(fila)
        y_barra = y + 8
        x0 = (ancho_total - (m * ancho_hijo + (m - 1) * hueco)) // 2
        datos = [(t, _descendientes_org(gs)) for t, gs in (_nodo_org(h) for h in fila)]
        medidas = [medir(t, f_hijo, ancho_hijo) for t, _ in datos]
        alto_hijo = max(alto for _, alto in medidas)
        centros = [x0 + i * (ancho_hijo + hueco) + ancho_hijo // 2 for i in range(m)]
        fin_tronco = y_barra
        if m > 1:
            d.line((centros[0], y_barra, centros[-1], y_barra), fill=c["linea"], width=4)
        y_hijos = y_barra + 26
        fondo = max(fondo, y_hijos + alto_hijo)
        for i, ((_, nietos), (lineas, _)) in enumerate(zip(datos, medidas)):
            x = x0 + i * (ancho_hijo + hueco)
            d.line((centros[i], y_barra, centros[i], y_hijos), fill=c["linea"], width=4)
            caja(x, y_hijos, ancho_hijo, alto_hijo, lineas, f_hijo, c["hijo"], c["borde"], c["tinta"])
            yy, medios = y_hijos + alto_hijo + 14, []
            for nieto in [g for g in nietos if g]:
                lineas_n, alto_n = medir(nieto, f_sub, ancho_hijo - 30, 10)
                caja(x + 30, yy, ancho_hijo - 30, alto_n, lineas_n, f_sub, c["sub"], c["borde_sub"], c["tinta"])
                medios.append(yy + alto_n // 2)
                d.line((x + 13, yy + alto_n // 2, x + 30, yy + alto_n // 2), fill=c["linea"], width=4)
                yy += alto_n + 10
            if medios:
                d.line((x + 13, y_hijos + alto_hijo, x + 13, medios[-1]), fill=c["linea"], width=4)
                fondo = max(fondo, yy)
        y = fondo + 22
    if fin_tronco > y_tronco:
        d.line((centro, y_tronco, centro, fin_tronco), fill=c["linea"], width=4)
    salida = io.BytesIO()
    lienzo.crop((0, 0, ancho_total, int(fondo) + margen)).save(salida, format="PNG")
    return salida.getvalue()


def _bloque_organigrama(lz: _Lienzo, el: dict) -> None:
    raiz, hijos_de_raiz = _nodo_org(el.get("root") or el.get("raiz") or el.get("top"))
    hijos = el.get("children") or el.get("hijos") or el.get("nodes") or hijos_de_raiz
    apoyo = el.get("staff") or el.get("apoyo") or []
    apoyo = [t for t in (_nodo_org(a)[0] for a in ([apoyo] if isinstance(apoyo, (str, dict)) else apoyo)) if t]
    if not raiz:
        raise ValueError("Un bloque «organigrama» necesita «root»: el cargo o el órgano que va arriba.")
    if not isinstance(hijos, list):
        raise ValueError("En «organigrama», «children» es la lista de lo que depende de la raíz.")
    hijos = [h for h in hijos if _nodo_org(h)[0]]
    if len(hijos) > 8:
        raise ValueError(f"El organigrama tiene {len(hijos)} cajas en el segundo nivel y caben 8: agrupa áreas "
                         "o repártelo en dos organigramas.")
    p = lz.paleta
    if lz.preset.get("norma"):      # APA: blanco y negro
        colores = dict.fromkeys(("raiz", "hijo", "sub"), "#FFFFFF")
        colores.update(dict.fromkeys(("borde_raiz", "borde", "borde_sub", "tinta_raiz", "tinta", "linea"), "#000000"))
    else:
        colores = {"raiz": "#" + p["principal"], "borde_raiz": "#" + p["principal"], "tinta_raiz": "#FFFFFF",
                   "hijo": "#" + p["fondo"], "borde": "#" + p["principal"], "sub": "#FFFFFF",
                   "borde_sub": "#" + p["claro"], "tinta": "#" + p["texto"], "linea": "#" + p["claro"]}
    datos = _dibujar_organigrama(raiz, apoyo, hijos, colores)
    from PIL import Image
    ancho_px, alto_px = Image.open(io.BytesIO(datos)).size
    util = lz.ancho_util()
    ancho = min(int(Cm(float(el["width_cm"]))) if el.get("width_cm") else util, util)
    seccion = lz.doc.sections[-1]
    alto_util = int(seccion.page_height) - int(seccion.top_margin) - int(seccion.bottom_margin) - int(Cm(3.5))
    ancho = min(ancho, int(alto_util * ancho_px / alto_px))
    if ancho < int(Cm(12)) and util >= int(Cm(12)) and not el.get("width_cm"):
        # A menos de 12 cm de ancho la letra baja de 5 pt: no se entrega algo que no se lee.
        raise ValueError("El organigrama es demasiado alto para una página y su letra no se leería: deja menos "
                         "dependencias por área o repártelo en dos organigramas.")
    caption = el.get("caption") or el.get("title")
    if caption and lz.preset["numerar_leyendas"]:
        lz.n_figuras += 1
        _leyenda_numerada(lz, "Figura", lz.n_figuras, caption)
        caption = None  # en APA va arriba, ya puesta
    par = _parrafo(lz)
    _alinear(par, "center")
    par.paragraph_format.space_before = Pt(6)
    par.add_run().add_picture(io.BytesIO(datos), width=Emu(ancho))
    nota = el.get("note") or el.get("source")
    if caption:
        par.paragraph_format.keep_with_next = True
        cap = _parrafo(lz, lz.estilo("Caption"))
        _alinear(cap, "center")
        _escribir(lz, cap, {"text": str(caption)})
    if nota:
        par.paragraph_format.keep_with_next = True
        pn = _parrafo(lz, lz.estilo("Caption"))
        _alinear(pn, "left")
        if lz.preset["numerar_leyendas"]:
            nota = re.sub(r"^\s*nota\s*[.:]\s*", "", str(nota), flags=re.IGNORECASE)
            pn.add_run("Nota.").italic = True
            pn.add_run(" ")
        _escribir(lz, pn, {"text": str(nota)})


_BLOQUES = {
    "organigrama": _bloque_organigrama,
    "cover_page": _bloque_portada,
    "heading": _bloque_titulo,
    "paragraph": _bloque_parrafo,
    "list": _bloque_lista,
    "table": _bloque_tabla,
    "image": _bloque_imagen,
    "page_break": _bloque_salto,
    "signature_block": _bloque_firmas,
    "callout": _bloque_destacado,
    "kpis": _bloque_kpis,
    "section_break": _bloque_seccion,
    "references": _bloque_referencias,
    "columns": _bloque_columnas,
    "chart": _bloque_grafico,
    "equation": _bloque_ecuacion,
}


_ALIAS_DE_BLOQUE.update({"organigram": "organigrama", "org_chart": "organigrama", "orgchart": "organigrama"})


def build_docx_from_json(json_data, base_dir=None):
    """Construye un documento de Word desde el JSON y lo devuelve.

    `base_dir`: carpeta de donde salen la plantilla y las imágenes relativas. Lanza `ValueError`
    si falta un fichero o un tipo es desconocido.
    """
    if not isinstance(json_data, dict):
        raise ValueError("La especificación debe ser un objeto JSON con «settings» y «elements».")
    ajustes = json_data.get("settings") if isinstance(json_data.get("settings"), dict) else {}
    elementos = json_data.get("elements") or []
    if not isinstance(elementos, list):
        raise ValueError("«elements» debe ser una lista de bloques.")
    base_dir = os.path.abspath(base_dir or os.getcwd())
    plantilla = ajustes.get("plantilla") or ajustes.get("template")
    # El estilo se resuelve siempre: un nombre mal escrito falla también con plantilla.
    # Con plantilla no se aplica: mandan los estilos de la base.
    _, preset = _estilo_pedido(ajustes)
    if plantilla:
        doc, estilo_tabla, cabecera = _abrir_plantilla(str(plantilla), base_dir)
        preset = _ESTILO_BASE
    else:
        doc, estilo_tabla, cabecera = Document(), None, None
    lz = _Lienzo(doc, ajustes, base_dir, bool(plantilla))
    lz.preset = preset
    lz.estilo_tabla_base = estilo_tabla
    lz.cabecera_base = cabecera
    if plantilla:
        try:
            lz.letra_base = _letra_del_cuerpo(doc, estilo_tabla)
        except Exception:
            lz.letra_base = None
    lz.paleta = _paleta(ajustes, doc if plantilla else None, preset)
    _preparar_documento(lz)
    _preparar_pagina(lz)
    _preparar_estilos(lz)
    portada = next((e for e in elementos if isinstance(e, dict) and e.get("type") == "cover_page"), None)
    _encabezado_y_pie(lz, portada)
    marca = ajustes.get("watermark")
    if marca and str(marca).strip().lower() not in ("null", "none", "no", "false"):
        s = doc.sections[0]
        partes = [s.header] + ([s.first_page_header] if s.different_first_page_header_footer else [])
        add_watermark(doc, str(marca).strip(), fuente=lz.fuente or "Calibri", partes=partes)
    for i, el in enumerate(elementos):
        if not isinstance(el, dict):
            raise ValueError(f"El bloque {i} de «elements» no es un objeto.")
        tipo = el.get("type")
        if not _es_item_suelto(el):
            lz.lista = None
        if tipo == "toc":
            _bloque_indice(lz, el, elementos, i)
            continue
        funcion = _BLOQUES.get(_ALIAS_DE_BLOQUE.get(tipo, tipo))
        if funcion is None:
            raise ValueError(f"El bloque {i} tiene un tipo desconocido «{tipo}». Valen: {', '.join(sorted(_BLOQUES))}, toc.")
        funcion(lz, el)
    _cerrar(lz)
    try:
        _formulas_pendientes(lz)
    except Exception:
        pass
    _propiedades_nuevas(lz, portada, elementos)
    try:
        _declarar_letras(doc)
    except Exception as e:  # Un fallo en la tabla de letras no tumba el documento.
        print(f"[generador_docx] No pude declarar las letras: {e}", file=sys.stderr)
    return doc


def main():
    parser = argparse.ArgumentParser(
        description="Generador automatizado de documentos Word (.docx) profesionales a partir de especificaciones JSON."
    )
    parser.add_argument("input_json", help="Ruta al archivo JSON de entrada con la especificación")
    parser.add_argument("output_docx", nargs="?", help="Ruta de salida para el documento de Word (opcional)")
    args = parser.parse_args()

    input_json = os.path.abspath(args.input_json)
    if not os.path.exists(input_json):
        print(f"❌ Error: Archivo JSON no encontrado: {input_json}", file=sys.stderr)
        sys.exit(1)

    if args.output_docx:
        output_docx = os.path.abspath(args.output_docx)
    else:
        output_docx = os.path.splitext(input_json)[0] + ".docx"

    out_dir = os.path.dirname(output_docx)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    print(f"📄 Leyendo especificación desde: {input_json}")

    try:
        with open(input_json, "r", encoding="utf-8") as f:
            json_data = json.load(f)

        doc = build_docx_from_json(json_data, base_dir=os.path.dirname(input_json))
        doc.save(output_docx)

        size = os.path.getsize(output_docx)
        print(f"✅ [OK] Documento Word generado exitosamente: {output_docx} ({size / 1024:.1f} KB)")
        try:
            if sys.platform == "win32":
                try:
                    os.startfile(output_docx)
                except Exception:
                    os.system(f'start "" "{output_docx}"')
            elif sys.platform == "darwin":
                import subprocess
                subprocess.run(["open", output_docx], check=False)
            else:
                import subprocess
                subprocess.run(["xdg-open", output_docx], check=False)
        except Exception:
            pass
        sys.exit(0)
    except Exception as e:
        import traceback
        print(f"❌ [ERROR] Falló la compilación del documento: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
