# -*- coding: utf-8 -*-
"""Operaciones de Word, Excel y PowerPoint por su automatización COM, que ejecuta el ayudante de la
PC (`FUENTE_CS`).
"""

from __future__ import annotations

import math
import ntpath
import re
import unicodedata
from typing import Optional, Tuple

# Ensamblados que necesita el ayudante de Office. `Microsoft.CSharp` da `dynamic`.
REFERENCIAS = ("Microsoft.CSharp", "System.Web.Extensions")

# De qué programa es una ventana, por su proceso.
_POR_PROCESO = {"excel": "excel", "winword": "word", "powerpnt": "powerpoint"}
_POR_NOMBRE = {"excel": "excel", "word": "word", "winword": "word", "powerpoint": "powerpoint", "powerpnt": "powerpoint",
               "ppt": "powerpoint", "hoja de calculo": "excel", "documento": "word", "presentacion": "powerpoint"}
NOMBRES = {"excel": "Excel", "word": "Word", "powerpoint": "PowerPoint"}

# Campos del sistema que lee el ayudante; deben estar en `tool_schemas._operacion` o aquí.
# `ultima_pagina` evita pasarse del plazo.
CAMPOS_DEL_SISTEMA = frozenset({"ultima_pagina", "plan_de_diseno", "crudo", "inicio", "fin", "huella", "exacto", "anadir"})
# Campos que lee Python, no el ayudante. `paginas` filtra las páginas de `fotos` tras exportar el
# documento; `diseno` se traduce a `plan_de_diseno`.
CAMPOS_DE_PYTHON = frozenset({"paginas", "diseno"})

# Operaciones de cada programa. Las que solo miran no piden permiso.
# `fotos` también en Excel, y `revisar` en los tres programas.
OPERACIONES = {
    "excel": ("celdas", "leer", "formato", "grafico", "hoja", "tabla", "ordenar", "borrar", "ajustar", "guardar",
              "nuevo", "abrir", "fotos", "revisar", "copiar_de", "imagen", "ajustar_imagen"),
    "word": ("escribir", "tabla", "leer", "reemplazar", "copiar_de", "formato", "imagen", "ajustar_imagen", "salto",
             "guardar", "nuevo", "abrir", "fotos", "revisar", "aplicar_diseno"),
    "powerpoint": ("diapositiva", "texto", "leer", "guardar", "nuevo", "abrir", "fotos", "revisar", "imagen",
                   "ajustar_imagen"),
}
# `revisar`, como `leer` y `fotos`, solo mira: no pide permiso ni cambia nada.
SOLO_MIRAN = frozenset({"leer", "fotos", "revisar"})
# Sacan fotos de las páginas: el ayudante deja un PDF en los temporales de la PC
# y Atlas lo convierte en imágenes (`ventanas.Escritorio.oficina`).
SACAN_FOTOS = frozenset({"fotos"})
# Excel: tras estas, la revisión del DONE mira la hoja (`agente._revision_pendiente`); `celdas` no.
# En Word y PowerPoint, todo lo que no solo lee.
CAMBIAN_EL_DISENO_DE_EXCEL = frozenset({"formato", "grafico", "tabla", "imagen",
                                        "ajustar_imagen"})
# Tope de páginas que una `fotos` puede pedir de cerca: más no aportan y cada una
# cuesta muchos tokens.
_TOPE_DE_PAGINAS = 50
#: Tras estas, la ventana del documento puede ser otra: hay que volver a buscarla.
CAMBIAN_DE_DOCUMENTO = frozenset({"nuevo", "abrir"})
# Solo cambian el aspecto: si salen bien, en modo diseño se fotografía el resultado. `ordenar` y
# `borrar` no entran: cambian datos.
CAMBIAN_EL_ASPECTO = frozenset({"formato", "tabla", "grafico", "imagen", "salto", "diapositiva", "texto", "hoja",
                                "escribir", "reemplazar", "copiar_de", "ajustar", "aplicar_diseno",
                                "ajustar_imagen"})

_ALIAS_DE_OP = {
    "resize_image": "ajustar_imagen", "move_image": "ajustar_imagen", "mover_imagen": "ajustar_imagen",
    "cells": "celdas", "write_cells": "celdas", "celda": "celdas", "write": "escribir", "texto_nuevo": "escribir",
    "parrafo": "escribir", "párrafo": "escribir", "read": "leer", "format": "formato", "chart": "grafico",
    "gráfico": "grafico", "sheet": "hoja", "table": "tabla", "sort": "ordenar", "clear": "borrar", "limpiar": "borrar",
    "autofit": "ajustar", "save": "guardar", "new": "nuevo", "open": "abrir", "replace": "reemplazar",
    "copy_from": "copiar_de", "copiar": "copiar_de", "image": "imagen", "page_break": "salto", "slide": "diapositiva",
    "text": "texto", "review": "revisar", "check": "revisar", "photos": "fotos", "foto": "fotos",
    "diseno": "aplicar_diseno", "diseño": "aplicar_diseno", "aplicar_diseño": "aplicar_diseno",
    "apply_design": "aplicar_diseno",
}
_TOPE_DE_OPERACIONES = 40
#: «\n» escrito con sus dos caracteres (barra y ene), que no es un salto de línea.
_SALTO_ESCRITO = chr(92) + "n"
_RETORNO_ESCRITO = chr(92) + "r"
# Nombres del botón «en blanco» de la pantalla de inicio de cada programa, sin tildes ni espacios.
EN_BLANCO = frozenset({"libroenblanco", "documentoenblanco", "presentacionenblanco", "blankworkbook", "blankdocument",
                       "blankpresentation"})
_TOPE_DE_CELDAS = 20000
# Máximo de caracteres que `leer` devuelve de un Word de una vez. Sin `tope`, el ayudante usa
# 12000.
_TOPE_DE_LECTURA = 200000
#: Excel no admite nombres de hoja de más de 31 caracteres: corta el resto.
_LARGO_DE_HOJA = 31
# Convierte un tamaño con unidad («8 cm», «50 %», «3 in», «300 pt») a puntos (`ancho`, `alto`)
# o a tanto por ciento (`ancho_pct`).
_UNIDADES = {"cm": 72 / 2.54, "mm": 72 / 25.4, "in": 72.0, "pulgadas": 72.0, "pulgada": 72.0, "pt": 1.0, "puntos": 1.0,
             "": 1.0}
# Valores de `ajuste` de una imagen de Word y los sinónimos aceptados para cada uno.
_AJUSTES = {"en_linea": ("en_linea", "enlinea", "linea", "inline", "en linea"), "cuadrado": ("cuadrado", "square"),
            "estrecho": ("estrecho", "tight", "ajustado"), "arriba_abajo": ("arriba_abajo", "arribayabajo", "topbottom",
                                                                             "arriba y abajo", "top_bottom"),
            "detras": ("detras", "detrás", "behind", "fondo", "detras_del_texto"),
            "delante": ("delante", "front", "encima", "delante_del_texto")}
#: Dónde va una imagen en una diapositiva (`posicion`).
_POSICIONES = {"centro": ("centro", "centrada", "center", "medio"), "derecha": ("derecha", "right"),
               "izquierda": ("izquierda", "left"), "completa": ("completa", "fondo", "toda", "full", "entera")}
# Capas de `ajustar_imagen` (`capa`): delante o detrás de las demás formas, como el ZOrder de
# Office.
_CAPAS = {"delante": ("delante", "encima", "front", "alfrente", "al_frente", "arriba"),
          "detras": ("detras", "detrás", "back", "atras", "atrás", "debajo", "alfondo", "al_fondo")}
# Parámetros que puede cambiar `ajustar_imagen`.
_AJUSTA_UNA_IMAGEN = frozenset({"ancho", "alto", "ancho_pct", "alinear", "ajuste", "donde", "tras", "celda", "posicion",
                                "capa", "a_diapositiva"})


def _medida(valor) -> Tuple[Optional[float], Optional[float], bool]:
    """`(puntos, por ciento, se entendió)` de un tamaño: un número (puntos) o un texto como «8 cm» o «50 %»."""
    if valor is None or isinstance(valor, bool):
        return None, None, valor is None
    if isinstance(valor, (int, float)):
        return (float(valor), None, True) if 0 < float(valor) < 5000 else (None, None, False)
    texto = str(valor).strip().lower().replace(",", ".")
    hallado = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(%|cm|mm|in|pulgadas?|pt|puntos)?", texto)
    if not hallado:
        return None, None, False
    numero, unidad = float(hallado.group(1)), hallado.group(2) or ""
    if unidad == "%":
        return (None, numero, True) if 0 < numero <= 100 else (None, None, False)
    puntos = numero * _UNIDADES[unidad]
    return (puntos, None, True) if 0 < puntos < 5000 else (None, None, False)


def _uno_de(valor, opciones: dict) -> Optional[str]:
    """La clave de `opciones` que nombra `valor` (sin tildes, mayúsculas ni espacios de más), o None."""
    llano = _sin_tildes(str(valor or "").strip().lower()).replace("-", "_")
    for clave, nombres in opciones.items():
        if llano in nombres or llano.replace(" ", "_") in nombres or llano.replace("_", "") in nombres:
            return clave
    return None


def _imagen_valida(n: int, programa: str, limpia: dict, pide_ruta: bool = False) -> str:
    """Valida `imagen` y la deja en su forma (tamaño en puntos o `ancho_pct`); devuelve "" o el
    motivo. `ajustar_imagen`, igual sin `ruta`: `imagen` (desde 1, o nombre), `capa` y
    `a_diapositiva`.
    """
    op = str(limpia.get("op") or "imagen")
    if pide_ruta and not str(limpia.get("ruta") or "").strip():
        return (f"La operación {n} (`imagen`) necesita `ruta`: la ruta completa de la imagen en su PC (la que te dio "
                f"IMAGE, o una suya). Si la imagen hay que crearla, primero IMAGE.")
    if op == "ajustar_imagen":
        motivo = _cual_imagen_valida(n, programa, limpia)
        if motivo:
            return motivo
    for campo in ("ancho", "alto"):
        if campo in limpia:
            puntos, pct, ok = _medida(limpia.pop(campo))
            if not ok:
                return (f"En la operación {n} (`{op}`), `{campo}` no es un tamaño: en puntos (227), o «8 cm», o, en Word "
                        f"y PowerPoint, `ancho_pct` (50 = la mitad del ancho útil).")
            if puntos:
                limpia[campo] = round(puntos, 1)
            elif pct and campo == "ancho":
                limpia.setdefault("ancho_pct", pct)
    if "ancho_pct" in limpia:
        try:
            pct = float(str(limpia.pop("ancho_pct")).strip().rstrip("%").strip().replace(",", "."))
        except ValueError:
            pct = 0.0
        if not 0 < pct <= 100:
            return f"En la operación {n} (`{op}`), `ancho_pct` va de 1 a 100 (50 = la mitad del ancho útil)."
        if programa == "excel":
            return f"En la operación {n} (`{op}`), en Excel el tamaño va en puntos (`ancho`: 227 son 8 cm), no en %."
        limpia["ancho_pct"] = pct
    if "ajuste" in limpia:
        ajuste = _uno_de(limpia.get("ajuste"), _AJUSTES)
        if programa == "word" and not ajuste:
            return (f"En la operación {n} (`{op}`), `ajuste` no es ninguno de estos: " + ", ".join(_AJUSTES) + ".")
        limpia["ajuste"] = ajuste or "en_linea"
    if "posicion" in limpia:
        posicion = _uno_de(limpia.get("posicion"), _POSICIONES)
        if programa == "powerpoint" and not posicion:
            return f"En la operación {n} (`{op}`), `posicion` no es ninguna de estas: " + ", ".join(_POSICIONES) + "."
        limpia["posicion"] = posicion or "centro"
    if op == "ajustar_imagen" and not (_AJUSTA_UNA_IMAGEN & set(limpia)):
        return (f"La operación {n} (`ajustar_imagen`) no dice qué cambiar de la imagen: su tamaño (`ancho`, `alto` o "
                f"`ancho_pct`), dónde va ({_DONDE_VA_UNA_IMAGEN.get(programa, '')}) o `capa` (delante o detras).")
    return ""


# Qué parámetro de `ajustar_imagen` vale en cada programa.
_DONDE_VA_UNA_IMAGEN = {"word": "`donde` o `tras` para otro párrafo, `alinear`, `ajuste`", "excel": "`celda`",
                        "powerpoint": "`posicion` o `a_diapositiva`"}


def _cual_imagen_valida(n: int, programa: str, limpia: dict) -> str:
    """Valida `imagen`, `capa` y `a_diapositiva` de un `ajustar_imagen`. Devuelve "" si valen."""
    if "imagen" in limpia:
        bruto = limpia.pop("imagen")
        texto = "" if isinstance(bruto, bool) else str(bruto).strip()
        if re.fullmatch(r"-?\d+(?:\.0+)?", texto):
            numero = int(float(texto))
            if numero < 1:
                return (f"En la operación {n} (`ajustar_imagen`), `imagen` {numero} no existe: se cuentan desde 1, en el "
                        f"orden en que salen en el estado del documento.")
            limpia["imagen"] = numero
        elif texto:
            limpia["imagen"] = texto[:120]
    if "capa" in limpia:
        capa = _uno_de(limpia.get("capa"), _CAPAS)
        if not capa:
            return f"En la operación {n} (`ajustar_imagen`), `capa` es delante o detras."
        limpia["capa"] = capa
    if "a_diapositiva" in limpia:
        if programa != "powerpoint":
            return f"En la operación {n} (`ajustar_imagen`), `a_diapositiva` solo vale en PowerPoint."
        try:
            destino = int(float(str(limpia.get("a_diapositiva")).strip()))
        except (TypeError, ValueError, OverflowError):
            destino = 0
        if destino < 1:
            return f"En la operación {n} (`ajustar_imagen`), `a_diapositiva` es el número de la diapositiva (desde 1)."
        limpia["a_diapositiva"] = destino
    return ""


def programa_de(app_o_nombre) -> str:
    """`"excel"`, `"word"` o `"powerpoint"` si eso es de Office (un proceso «EXCEL.EXE» o un nombre «Excel»)."""
    texto = str(app_o_nombre or "").strip().lower()
    base = re.sub(r"\.exe$", "", ntpath.basename(texto))
    if base in _POR_PROCESO:
        return _POR_PROCESO[base]
    plano = (texto.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u"))
    for clave, programa in _POR_NOMBRE.items():
        if plano == clave or plano == "microsoft " + clave:
            return programa
    return ""


def _fila(valor) -> list:
    """Devuelve una fila como lista de celdas, desde una lista o un texto separado por `|` o
    tabuladores. `\\|` es una barra literal.
    """
    if isinstance(valor, (list, tuple)):
        return [("" if c is None else c) for c in valor]
    texto = str(valor if valor is not None else "")
    if "\t" in texto and "|" not in texto:
        return [c.strip() for c in texto.split("\t")]
    celdas = [c.replace("\x00", "|").strip() for c in texto.replace("\\|", "\x00").split("|")]
    # «| a | b |» (como una tabla de Markdown): las barras de los extremos no son celdas vacías.
    if len(celdas) > 2 and celdas[0] == "" and celdas[-1] == "":
        celdas = celdas[1:-1]
    return celdas


def _tope_de_lectura(valor) -> int:
    """Devuelve el `tope` de un `leer`: un entero de 1 a `_TOPE_DE_LECTURA`, o 0 si no lo es (0,5,
    `true` e infinito dan 0).
    """
    if isinstance(valor, bool):
        return 0
    if isinstance(valor, int):
        return int(min(valor, _TOPE_DE_LECTURA)) if valor >= 1 else 0
    try:
        numero = float(valor.strip() if isinstance(valor, str) else valor)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(numero) or numero < 1:
        return 0
    return int(min(numero, _TOPE_DE_LECTURA))


def _paginas_pedidas(valor) -> list:
    """Devuelve las páginas pedidas en `paginas`, en orden, sin repetir y con `_TOPE_DE_PAGINAS`
    como máximo.

    Acepta [2, 3], 2, "2-4" o "1, 3"; lo que no es página (0, -1, 2,5, «la última») se descarta.
    """
    numeros = set()
    for trozo in (valor if isinstance(valor, (list, tuple)) else [valor]):
        if isinstance(trozo, bool):
            continue
        if isinstance(trozo, (int, float)):
            if isinstance(trozo, float) and (not math.isfinite(trozo) or trozo != int(trozo)):
                continue
            if 1 <= int(trozo) <= 9999:
                numeros.add(int(trozo))
            continue
        texto = re.sub(r"\s*[-–]\s*", "-", str(trozo if trozo is not None else ""))
        for parte in re.split(r"[,;\s]+", texto.strip()):
            hallado = re.fullmatch(r"(\d{1,4})(?:-(\d{1,4}))?", parte)
            if not hallado:
                continue
            desde = int(hallado.group(1))
            hasta = int(hallado.group(2) or desde)
            if 1 <= desde <= hasta:
                numeros.update(range(desde, min(hasta, desde + _TOPE_DE_PAGINAS - 1) + 1))
    return sorted(numeros)[:_TOPE_DE_PAGINAS]


# Respaldo de `herramientas.generador_docx.ESTILOS`, usado si no se puede importar.

# Orden de cada tupla: letra, letra de títulos, tamaño, interlineado, espacio (pt), margen (cm),
# justificado, sangría (cm) y cuatro colores.
_DISENOS_DE_RESPALDO = {
    "corporativo": ("Calibri", None, 11, 1.15, 6, 2.5, False, 0, "1F3A5F", None, "262626", "595959"),
    "moderno": ("Segoe UI", "Segoe UI Semibold", 10, 1.2, 6, 2.3, False, 0, "0F766E", None, "334155", "64748B"),
    "elegante": ("Georgia", "Georgia", 10.5, 1.25, 6, 2.8, True, 0, "2B2B2B", "8C6D3F", "262626", "6B6560"),
    "minimalista": ("Calibri", "Calibri Light", 10.5, 1.3, 8, 3.0, False, 0, "1A1A1A", None, "262626", "6E6E6E"),
    "creativo": ("Trebuchet MS", "Century Gothic", 10.5, 1.2, 6, 2.3, False, 0, "5B21B6", "F97316", "2A2438", "6B6380"),
    "apa": ("Times New Roman", None, 12, 2.0, 0, 2.54, False, 1.27, "000000", "000000", "000000", "000000"),
}
# Números de los estilos integrados de Word (WdBuiltinStyle); valen en cualquier idioma.
_ESTILOS_DE_WORD = (("normal", -1, "Normal"), ("titulo", -63, "Título"), ("subtitulo", -75, "Subtítulo"),
                    ("titulo1", -2, "Título 1"), ("titulo2", -3, "Título 2"), ("titulo3", -4, "Título 3"),
                    ("leyenda", -35, "Descripción"))
_CM_EN_PUNTOS = 28.3465
# Sangría solo en Normal; los demás estilos la fijan a 0 (Word la hereda). Las tablas la pierden en
# el ayudante (`WdDiseno`, `WdTabla`).
_SIN_SANGRIA = {"sangria": 0.0}
_ALINEADO = {"center": "centro", "right": "derecha", "justify": "justificado"}
_DISENOS: Optional[dict] = None


def _sin_tildes(texto) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto or "")) if not unicodedata.combining(c))


def _plan_del_generador(nombre: str, pr: dict, paleta, hexa) -> dict:
    """Plan de un diseño de `generador_docx.ESTILOS` (`pr`), con los colores de su paleta.

    Sin letra de títulos, usa la del cuerpo: el generador quita la del tema. H1-H3 suman su
    tamaño al del cuerpo.
    """
    pal = paleta({}, preset=pr)

    def color(clave):
        return "#" + (pal.get(clave) or hexa(clave, pal["texto"]))
    cuerpo, tam = pr["fuente"], float(pr["tam"])
    de_titulos = pr.get("fuente_titulos") or cuerpo
    normal = {"fuente": cuerpo, "tamano": tam, "color": "#" + pal["texto"], "interlineado": float(pr["interlineado"]),
              "antes": 0, "despues": float(pr["despues"]), "alinear": "justificado" if pr["justificar"] else "izquierda"}
    # Sangría de primera línea del estilo Normal, en puntos, según `sangria_cm` del diseño.
    normal["sangria"] = round(float(pr.get("sangria_cm") or 0) * _CM_EN_PUNTOS, 1)
    estilos = {"normal": normal}
    for clave in ("titulo", "subtitulo"):
        t = pr[clave]
        e = {"fuente": de_titulos, "tamano": float(t.get("tam") or tam), "color": color(t["color"]), "antes": 0,
             "despues": float(t.get("despues") or 0), "alinear": _ALINEADO.get(t.get("alinear"), "izquierda"),
             "cursiva": bool(t.get("cursiva", False))}
        negrita = t.get("negrita", True if clave == "titulo" else None)
        if negrita is not None:
            e["negrita"] = bool(negrita)
        if t.get("versalitas"):
            e["versalitas"] = True
        if t.get("espaciado"):
            e["espaciado"] = round(float(t["espaciado"]) / 20.0, 2)  # El espaciado del generador viene en 1/20 de punto.
        if pr.get("norma"):
            e["interlineado"] = float(pr["interlineado"])
        estilos[clave] = e
    for nivel, t in enumerate(pr["titulos"], start=1):
        e = {"fuente": cuerpo if t.get("fuente") == "cuerpo" else de_titulos, "tamano": tam + float(t["tam"]),
             "color": color(t["color"]), "negrita": bool(t.get("negrita", True)), "cursiva": bool(t.get("cursiva", False)),
             "antes": float(t.get("antes") or 0), "despues": float(t.get("despues") or 0),
             "alinear": _ALINEADO.get(t.get("alinear"), "izquierda")}
        if t.get("versalitas"):
            e["versalitas"] = True
        if t.get("espaciado"):
            e["espaciado"] = round(float(t["espaciado"]) / 20.0, 2)
        if t.get("adorno") in ("barra", "filete", "banda"):
            # Adorno de los títulos: barra y filete en el acento; banda en el principal,
            # con letra blanca. Si el ayudante no la admite, se pinta del principal.
            e["adorno"] = t["adorno"]
            e["color_adorno"] = "#" + (pal["principal"] if t["adorno"] == "banda" else pal["acento"])
        estilos[f"titulo{nivel}"] = e
    t = pr["leyenda"]
    estilos["leyenda"] = {"tamano": float(t.get("tam") or tam), "color": color(t["color"]), "negrita": False,
                          "cursiva": bool(t.get("cursiva", False)), "antes": float(t.get("antes") or 0),
                          "despues": float(t.get("despues") or 0)}
    # Número de página: «Página X de Y» a la derecha.
    # Solo el número, centrado (elegante) o a la derecha (minimalista). En APA, arriba y sin pie.
    numero = ("arriba" if pr.get("encabezado") == "apa" else
              {"x_de_y": "x_de_y", "centro": "centro", "discreto": "derecha"}.get(pr.get("pie"), ""))
    return {"nombre": nombre, "margen_cm": float(pr["margen_cm"]), "numero": numero,
            "estilos": [dict(_SIN_SANGRIA, **estilos[clave], numero=n, nombre=rotulo)
                        for clave, n, rotulo in _ESTILOS_DE_WORD]}


def _plan_de_respaldo(nombre: str, fila: tuple) -> dict:
    """Plan de respaldo desde la ficha de Word, si no se puede leer el generador; mismo formato,
    menos detalle.
    """
    cuerpo, de_titulos, tam, interlineado, despues, margen, justificar, sangria, principal, acento, texto, suave = fila
    de_titulos = de_titulos or cuerpo
    apa, centrado = nombre == "apa", nombre in ("apa", "elegante")
    normal = {"fuente": cuerpo, "tamano": float(tam), "color": "#" + texto, "interlineado": float(interlineado),
              "antes": 0, "despues": float(despues), "alinear": "justificado" if justificar else "izquierda"}
    normal["sangria"] = round(float(sangria or 0) * _CM_EN_PUNTOS, 1)        # solo en el cuerpo: ver `_SIN_SANGRIA`
    estilos = {
        "normal": normal,
        "titulo": {"fuente": de_titulos, "tamano": float(tam if apa else 26), "color": "#" + (texto if apa else principal),
                   "negrita": True, "antes": 0, "despues": 0 if apa else 6, "alinear": "centro" if centrado else "izquierda"},
        "subtitulo": {"fuente": de_titulos, "tamano": float(tam if apa else 13), "color": "#" + suave, "antes": 0,
                      "despues": 0 if apa else 14, "alinear": "centro" if centrado else "izquierda"},
        "leyenda": {"tamano": float(tam if apa else 9), "color": "#" + suave, "negrita": False, "antes": 4, "despues": 10}}
    for nivel, suma in ((1, 0 if apa else 5), (2, 0 if apa else 2), (3, 0 if apa else 0.5)):
        estilos[f"titulo{nivel}"] = {"fuente": de_titulos, "tamano": float(tam) + suma,
                                     "color": "#" + (acento if nivel == 2 and acento and not apa else principal),
                                     "negrita": True, "cursiva": apa and nivel == 3, "antes": 0 if apa else 14,
                                     "despues": 0 if apa else 4,
                                     "alinear": "centro" if centrado and nivel == 1 else "izquierda"}
    numero = "arriba" if apa else {"elegante": "centro", "minimalista": "derecha"}.get(nombre, "x_de_y")
    return {"nombre": nombre, "margen_cm": float(margen), "numero": numero,
            "estilos": [dict(_SIN_SANGRIA, **estilos[clave], numero=n, nombre=rotulo)
                        for clave, n, rotulo in _ESTILOS_DE_WORD]}


def disenos_de_atlas() -> dict:
    """Devuelve {nombre: plan} de los diseños de Word: del generador o, si falla, de la ficha.

    Importar el generador tarda (python-docx): `Escritorio.oficina` lo carga en otro hilo antes
    de normalizar.
    """
    global _DISENOS
    if _DISENOS is not None:
        return _DISENOS
    planes = {}
    try:
        from herramientas import generador_docx as generador
        for nombre, pr in generador.ESTILOS.items():
            planes[nombre] = _plan_del_generador(nombre, pr, generador._paleta, generador._hex)
    except Exception:
        planes = {}
    if not planes:
        planes = {nombre: _plan_de_respaldo(nombre, fila) for nombre, fila in _DISENOS_DE_RESPALDO.items()}
    _DISENOS = planes
    return planes


def hace_falta_cargar_disenos(operaciones) -> bool:
    """Indica si hay que leer los diseños de Atlas: la orden trae `aplicar_diseno` y aún no se han
    leído.
    """
    if _DISENOS is not None:
        return False
    lista = operaciones if isinstance(operaciones, list) else [operaciones]
    for o in lista:
        if isinstance(o, dict):
            op = str(o.get("op") or o.get("operacion") or o.get("operación") or "").strip().lower()
            if _ALIAS_DE_OP.get(op, op) == "aplicar_diseno":
                return True
    return False


def plan_de_diseno(pedido) -> Tuple[dict, str]:
    """Devuelve (plan, "") para el diseño `pedido`, o ({}, motivo) con la lista de válidos.

    Ignora tildes y mayúsculas; acepta nombres del generador («académico» es «apa»). Un diseño
    desconocido es error.
    """
    planes = disenos_de_atlas()
    nombre = re.sub(r"\s+", " ", _sin_tildes(pedido).strip().lower())
    if re.match(r"apa(?![a-z])", nombre):
        nombre = "apa"
    try:
        from herramientas.generador_docx import _ALIAS_DE_ESTILO as alias
    except Exception:
        alias = {"academico": "apa", "academic": "apa", "corporate": "corporativo", "empresarial": "corporativo",
                 "modern": "moderno", "elegant": "elegante", "clasico": "elegante", "minimal": "minimalista",
                 "creative": "creativo"}
    nombre = alias.get(nombre, nombre)
    if not nombre:
        return {}, ("necesita `diseno`: el nombre de uno de los diseños de Atlas (" + ", ".join(planes) + ").")
    if nombre not in planes:
        return {}, (f"«{pedido}» no es un diseño de Atlas. Los que hay: " + ", ".join(planes) + " («académico» es «apa»).")
    return dict(planes[nombre]), ""


# Colores con nombre que entiende el ayudante (`Color` en `FUENTE_CS`).
# Lo demás va en #RRGGBB.
_COLORES_CON_NOMBRE = ("negro", "blanco", "rojo", "verde", "azul", "amarillo", "naranja", "gris", "morado", "celeste",
                       "rosa")
_TOPE_DE_COLORES = 12


def _colores_pedidos(valor) -> Tuple[list, str]:
    """Devuelve (colores, "") para un `grafico` (#RRGGBB, #RGB o nombres); si alguno no vale, ([],
    ese).

    Se valida antes del viaje: en la PC un color malo dejaría el gráfico a medias.
    """
    trozos = valor if isinstance(valor, (list, tuple)) else re.split(r"[,;]", str(valor or ""))
    colores = []
    for trozo in trozos:
        texto = str(trozo if trozo is not None else "").strip().lower()
        if not texto:
            continue
        if texto in _COLORES_CON_NOMBRE:
            colores.append(texto)
        elif re.fullmatch(r"#?[0-9a-f]{6}", texto) or re.fullmatch(r"#?[0-9a-f]{3}", texto):
            hexa = texto.lstrip("#")
            colores.append("#" + ("".join(c * 2 for c in hexa) if len(hexa) == 3 else hexa).upper())
        else:
            return [], str(trozo)
    return colores[:_TOPE_DE_COLORES], ""


def _renombra(operacion) -> Tuple[str, str]:
    """Devuelve (hoja actual, nombre nuevo) si `hoja` trae `nuevo_nombre`; si no, dos cadenas
    vacías.

    El nombre nuevo se corta a 31 caracteres, el límite de Excel.
    """
    if not isinstance(operacion, dict) or operacion.get("op") != "hoja":
        return "", ""
    nuevo = str(operacion.get("nuevo_nombre") or "").strip()
    if not nuevo:
        return "", ""
    return str(operacion.get("nombre") or "").strip()[:60], nuevo[:_LARGO_DE_HOJA]


def normalizar(programa: str, operaciones) -> Tuple[list, str]:
    """Devuelve (operaciones listas para el ayudante, "") o ([], motivo).

    Se valida antes de pedir permiso y de enviar nada a la PC, para no fallar a medias allí.
    """
    if programa not in OPERACIONES:
        return [], "OFFICE trabaja sobre Word, Excel o PowerPoint."
    if isinstance(operaciones, dict):
        operaciones = [operaciones]
    if not isinstance(operaciones, list) or not operaciones:
        return [], ("OFFICE necesita `operaciones`: una lista como [{\"op\": \"" + OPERACIONES[programa][0]
                    + "\", …}]. Las de " + NOMBRES[programa] + ": " + ", ".join(OPERACIONES[programa]) + ".")
    if len(operaciones) > _TOPE_DE_OPERACIONES:
        return [], f"Son demasiadas operaciones de una vez ({len(operaciones)}): manda como mucho {_TOPE_DE_OPERACIONES} por turno."
    limpias, celdas = [], 0
    for n, bruta in enumerate(operaciones, 1):
        if not isinstance(bruta, dict):
            return [], f"La operación {n} no es un objeto con `op`."
        op = str(bruta.get("op") or bruta.get("operacion") or bruta.get("operación") or "").strip().lower()
        op = _ALIAS_DE_OP.get(op, op)
        if op not in OPERACIONES[programa]:
            return [], (f"La operación {n} («{op or '?'}») no existe en {NOMBRES[programa]}. Las que hay: "
                        + ", ".join(OPERACIONES[programa]) + ".")
        limpia = {k: v for k, v in bruta.items() if v is not None and k not in ("op", "operacion", "operación")}
        limpia["op"] = op
        limpia.pop("crudo", None)           # lo pone COPY, nunca el modelo (ver CAMPOS_DEL_SISTEMA)
        if isinstance(limpia.get("texto"), str) and _SALTO_ESCRITO in limpia["texto"]:
            # A veces el modelo escribe el salto de línea como texto (barra y n) en vez de un
            # salto real; aquí se convierte.
            limpia["texto"] = limpia["texto"].replace(_RETORNO_ESCRITO + _SALTO_ESCRITO, "\n").replace(_SALTO_ESCRITO, "\n")
        filas = limpia.pop("filas", None)
        if filas is None:
            filas = limpia.pop("valores", None)
        if filas is not None:
            if isinstance(filas, str):
                filas = [f for f in filas.replace("\r", "").split("\n") if f.strip()]
            if not isinstance(filas, list):
                return [], f"En la operación {n}, `filas` tiene que ser una lista de filas."
            limpia["filas"] = [_fila(f) for f in filas]
            celdas += sum(len(f) for f in limpia["filas"])
        if op == "diapositiva" and "diseno" in limpia:
            # Acepta `diseno` como alias de `tipo` en las diapositivas. El C# no lo conoce:
            # la tolerancia vive aquí.
            diseno = limpia.pop("diseno")
            if not str(limpia.get("tipo") or "").strip():
                limpia["tipo"] = diseno
        if op == "hoja" and not str(limpia.get("nombre") or "").strip() and str(limpia.get("hoja") or "").strip():
            # Una `hoja` sin `nombre` toma el valor de `hoja`: el modelo a veces lo pone ahí.
            limpia["nombre"] = limpia.pop("hoja")
        if op == "leer" and "tope" in limpia:
            # `tope` es un entero ≥ 1 limitado a `_TOPE_DE_LECTURA`: el ayudante lo usa tal cual en
            # `t.Substring(0, tope)` y un valor fuera de rango lo rompe.
            tope = _tope_de_lectura(limpia.pop("tope"))
            if tope:
                limpia["tope"] = tope
        if op == "leer" and "desde" in limpia:
            # `desde` de una lectura: entero de 0 en adelante; lo demás se quita.
            bruto = limpia.pop("desde")
            try:
                desde = 0 if isinstance(bruto, bool) else int(float(str(bruto).strip()))
            except (TypeError, ValueError, OverflowError):
                desde = 0
            if 0 < desde < 10 ** 9:
                limpia["desde"] = desde
        if op == "copiar_de" and programa == "excel" and not str(limpia.get("rango") or "").strip():
            return [], (f"La operación {n} (`copiar_de`) necesita `rango`: lo que se copia del otro libro (Datos!A1:F37); y "
                        f"`origen` (su nombre) y `destino` (la celda de este libro donde empieza).")
        if op == "fotos" and ("paginas" in limpia or "diapositiva" in limpia):
            # `paginas` debe ser una lista de números; lo que no lo sea se quita. Sin `paginas`
            # se usa `diapositiva` (un número suelto, como en PowerPoint).
            paginas = _paginas_pedidas(limpia.pop("paginas", None) if "paginas" in limpia else limpia.pop("diapositiva"))
            limpia.pop("diapositiva", None)
            if paginas:
                limpia["paginas"] = paginas
        if op == "aplicar_diseno":
            # `aplicar_diseno` toma el nombre del diseño de `diseno` (también `estilo` o `nombre`).
            # El ayudante recibe el plan ya traducido en `plan_de_diseno`.
            pedido = limpia.pop("diseno", None) or limpia.pop("estilo", None) or limpia.pop("nombre", None)
            limpia.pop("plan_de_diseno", None)
            plan, motivo = plan_de_diseno(pedido)
            if motivo:
                return [], f"La operación {n} (`aplicar_diseno`): {motivo}"
            limpia["plan_de_diseno"] = plan
        if op == "grafico" and "colores" in limpia:
            colores, malo = _colores_pedidos(limpia.pop("colores"))
            if malo:
                return [], (f"En la operación {n} (`grafico`), «{malo}» no es un color: usa #RRGGBB (#1B365D) o un "
                            f"nombre ({', '.join(_COLORES_CON_NOMBRE)}).")
            if colores:
                limpia["colores"] = colores
        if op == "celdas" and not limpia.get("filas"):
            return [], (f"La operación {n} (`celdas`) necesita `filas`: una lista de filas, cada una con sus celdas "
                        f"separadas por | («Mes|Ventas»). Y `rango`: la celda de arriba a la izquierda (A1).")
        if op in ("escribir",) and not str(limpia.get("texto") or "").strip():
            return [], f"La operación {n} (`escribir`) necesita `texto`."
        if op in ("imagen", "ajustar_imagen"):
            # `ajustar_imagen` se valida como `imagen`, salvo que no pide `ruta` (`pide_ruta`).
            motivo = _imagen_valida(n, programa, limpia, pide_ruta=op == "imagen")
            if motivo:
                return [], motivo
        limpias.append(limpia)
    if celdas > _TOPE_DE_CELDAS:
        return [], f"Son demasiadas celdas de una vez ({celdas}): repártelas en varios turnos."
    return limpias, ""


_VERBOS = {
    "celdas": "escribir en las celdas", "formato": "dar formato", "grafico": "crear un gráfico", "hoja": "preparar una hoja",
    "tabla": "insertar una tabla", "ordenar": "ordenar los datos", "borrar": "vaciar celdas", "ajustar": "ajustar las columnas",
    "guardar": "guardarlo", "nuevo": "crear uno nuevo", "abrir": "abrir un fichero", "escribir": "escribir texto",
    "reemplazar": "reemplazar texto", "copiar_de": "copiar de otro documento", "imagen": "poner una imagen",
    "ajustar_imagen": "mover o cambiar de tamaño una imagen",
    "salto": "insertar un salto de página", "diapositiva": "añadir diapositivas", "texto": "cambiar el texto de una diapositiva",
    "fotos": "fotografiar sus páginas", "revisar": "medir su diseño",
    "aplicar_diseno": "aplicar un diseño de Atlas a TODO el documento (letras, tamaños y colores de sus estilos, márgenes y "
                      "número de página)",
}


def solo_mira(operaciones: list) -> bool:
    return all(o.get("op") in SOLO_MIRAN for o in operaciones)


def pide_permiso(programa: str, operaciones: list) -> bool:
    """Indica si la orden pide permiso en modo manual: cualquier operación que no solo mira, y
    `fotos` en Excel.

    En Excel, `fotos` cambia la página sin Ctrl+Z; en Word y PowerPoint solo exporta una copia.
    """
    if not solo_mira(operaciones):
        return True
    return programa == "excel" and any(o.get("op") in SACAN_FOTOS for o in operaciones)


def cambia_el_diseno(programa: str, operaciones: list) -> bool:
    """Indica si la orden cambia el diseño y hay que revisarlo al terminar. En Excel son formato,
    gráficos y tablas; en Word y PowerPoint, cualquier operación salvo abrir, crear en blanco o
    guardar.
    """
    ops = [o.get("op") for o in (operaciones or []) if isinstance(o, dict)]
    if programa == "excel":
        return any(op in CAMBIAN_EL_DISENO_DE_EXCEL for op in ops)
    return any(op not in SOLO_MIRAN and op not in NO_CAMBIAN_EL_DISENO for op in ops)


# En Word y PowerPoint, abrir, crear en blanco o guardar (también exportar a PDF)
# no cambian el diseño (`NO_CAMBIAN_EL_DISENO`).
NO_CAMBIAN_EL_DISENO = frozenset({"abrir", "nuevo", "guardar"})


def toca_el_documento(operaciones: list) -> bool:
    """Indica si la orden cambia algo del documento: lo que no solo mira, salvo abrir, crear en
    blanco o guardar. En Excel cuentan también `celdas`, `ajustar`, `ordenar`, `borrar` y `hoja`.
    """
    ops = [o.get("op") for o in (operaciones or []) if isinstance(o, dict)]
    return any(op not in SOLO_MIRAN and op not in NO_CAMBIAN_EL_DISENO for op in ops)


def _renombrar_en_llano(operacion) -> str:
    """«renombrar la hoja «Ventas 2025» a «Datos»» si la operación renombra una hoja; si no, ""."""
    viejo, nuevo = _renombra(operacion)
    if not nuevo:
        return ""
    return (f"renombrar la hoja «{viejo}» a «{nuevo}»" if viejo else f"renombrar una hoja a «{nuevo}»")


def describir(programa: str, operaciones: list) -> str:
    """Describe la orden para el permiso que se pide al usuario.

    `hoja` con `nuevo_nombre` renombra una hoja existente: el permiso dice qué hoja y el nombre
    nuevo, porque en Excel no se deshace con Ctrl+Z.
    """
    vistos = []
    for o in operaciones:
        verbo = _renombrar_en_llano(o) or _VERBOS.get(o.get("op"))
        if o.get("op") == "aplicar_diseno" and isinstance(o.get("plan_de_diseno"), dict):
            # `aplicar_diseno` cambia todo el documento; el permiso lo dice con el nombre del
            # diseño.
            verbo = (f"aplicar el diseño «{o['plan_de_diseno'].get('nombre')}» de Atlas a TODO el documento (letras, "
                     f"tamaños y colores de sus estilos, márgenes y número de página)")
        if programa == "excel" and o.get("op") in SACAN_FOTOS:
            # En Excel, `fotos` cambia la página de la hoja un momento y la deja como estaba; el
            # permiso lo dice.
            verbo = "ajustar un momento la página de la hoja para fotografiarla (luego queda como estaba)"
        if verbo and verbo not in vistos:
            vistos.append(verbo)
    if not vistos:
        return f"leer el documento de {NOMBRES.get(programa, 'Office')}"
    frase = ", ".join(vistos[:-1]) + (" y " if len(vistos) > 1 else "") + vistos[-1]
    return f"{frase} en el documento de {NOMBRES.get(programa, 'Office')} (por dentro, sin usar tu teclado)"


def etiqueta(programa: str, operaciones: list) -> str:
    """Línea corta de la tarjeta del panel. Un renombrado muestra los nombres, no «hoja»."""
    cuantas = {}
    for o in operaciones:
        clave = _renombrar_en_llano(o) or o.get("op")
        cuantas[clave] = cuantas.get(clave, 0) + 1
    partes = [(f"{n}× " if n > 1 else "") + op for op, n in cuantas.items()]
    return f"{NOMBRES.get(programa, 'Office')}: " + ", ".join(partes[:5]) + ("…" if len(partes) > 5 else "")


# Rótulo de la flecha mientras corre cada operación; el ayudante lo muestra antes de hacerla
# (`narrar`).
EN_CURSO = {
    "celdas": "Rellenando celdas", "formato": "Dando formato", "grafico": "Creando el gráfico",
    "hoja": "Preparando una hoja", "tabla": "Poniendo una tabla", "ordenar": "Ordenando los datos",
    "borrar": "Vaciando celdas", "ajustar": "Ajustando las columnas", "guardar": "Guardando",
    "nuevo": "Creando un documento nuevo", "abrir": "Abriendo un fichero", "escribir": "Escribiendo",
    "reemplazar": "Reemplazando texto", "copiar_de": "Copiando de otro documento", "imagen": "Colocando la imagen",
    "ajustar_imagen": "Ajustando la imagen", "salto": "Poniendo un salto de página",
    "diapositiva": "Añadiendo la diapositiva", "texto": "Cambiando el texto de la diapositiva",
    "aplicar_diseno": "Aplicando el diseño", "leer": "Leyendo el documento",
    "fotos": "Mirando cómo quedaron las páginas", "revisar": "Revisando el diseño",
}
_LO_NUEVO = {"excel": "Creando un libro nuevo", "word": "Creando un documento nuevo",
             "powerpoint": "Creando una presentación nueva"}
# Letras máximas de un texto citado en un rótulo (`_LETRAS_DEL_ROTULO`).
_LETRAS_DEL_ROTULO = 30
_UNA_CELDA = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d{1,7})$")


def _entre_comillas(texto, tope: int = _LETRAS_DEL_ROTULO) -> str:
    """«…» con las primeras `tope` letras del texto, en una línea; si se corta, con «…» dentro."""
    t = " ".join(str(texto or "").split())
    return "«" + (t if len(t) <= tope else t[:tope].rstrip() + "…") + "»"


def _bloque_en_llano(operacion: dict) -> str:
    """Rango que ocupa un bloque de `celdas` («B2:F20»): su `rango`, o desde su esquina superior
    izquierda (A1 por defecto) hasta sus filas. Con la hoja delante si la trae («Datos!A1:B2»).
    """
    rango = str(operacion.get("rango") or "A1").strip()
    if ":" in rango:
        return rango
    hoja, _, celda = rango.rpartition("!")
    hallada = _UNA_CELDA.match(celda)
    filas = [f for f in (operacion.get("filas") or []) if isinstance(f, list)]
    alto, ancho = len(filas), max((len(f) for f in filas), default=0)
    if not hallada or alto * ancho <= 1:
        return rango
    columna = 0
    for letra in hallada.group(1).upper():
        columna = columna * 26 + ord(letra) - 64
    columna += ancho - 1
    letras = ""
    while columna > 0:
        columna, resto = divmod(columna - 1, 26)
        letras = chr(65 + resto) + letras
    fin = f"{letras}{int(hallada.group(2)) + alto - 1}"
    return f"{rango}:{fin}"


def rotulo_en_curso(programa: str, operacion) -> str:
    """Rótulo de la flecha mientras se hace la operación, solo con lo que trae; no inventa datos.
    Una operación desconocida da «Trabajando en el documento».
    """
    o = operacion if isinstance(operacion, dict) else {}
    op = str(o.get("op") or "")
    base = EN_CURSO.get(op)
    if not base:
        return "Trabajando en el documento"
    if op == "escribir":
        estilo = re.sub(r"[^a-z0-9]", "", _sin_tildes(o.get("estilo")).lower())
        # Como los traduce el ayudante (`Estilo` en FUENTE_CS).
        if estilo.startswith(("listanum", "numerada", "numeros", "listnumber")):
            return "Escribiendo una lista numerada"
        if estilo.startswith(("lista", "vinet", "bullet", "listbullet")):
            return "Escribiendo una lista"
        que = _entre_comillas(o.get("texto"))
        if estilo in ("titulo", "title"):
            return f"Escribiendo el título {que}"
        if estilo in ("subtitulo", "subtitle"):
            return f"Escribiendo el subtítulo {que}"
        if re.fullmatch(r"(titulo|h|heading|encabezado)[123]", estilo):
            return f"Escribiendo el apartado {que}"
        return f"Escribiendo {que}"
    if op == "celdas":
        return f"Rellenando {_bloque_en_llano(o)}"
    rango = str(o.get("rango") or "").strip()
    if op == "formato":
        if programa == "word":
            buscado = str(o.get("buscar") or "").strip()
            return f"Dando formato a {_entre_comillas(buscado)}" if buscado else "Dando formato a todo el documento"
        return f"Dando formato a {rango}" if rango else base
    if op in ("ordenar", "borrar", "ajustar") and rango:
        return {"ordenar": "Ordenando", "borrar": "Vaciando", "ajustar": "Ajustando las columnas de"}[op] + f" {rango}"
    if op == "tabla" and programa == "excel" and rango:
        return f"Poniendo una tabla en {rango}"
    if op in ("grafico", "diapositiva") and str(o.get("titulo") or "").strip():
        return f"{base} {_entre_comillas(o.get('titulo'))}"
    if op == "texto" and str(o.get("diapositiva") or "").strip().isdigit():
        return f"Cambiando el texto de la diapositiva {str(o.get('diapositiva')).strip()}"
    if op in ("imagen", "guardar", "abrir") and str(o.get("ruta") or "").strip():
        nombre = ntpath.basename(str(o.get("ruta")).strip().replace("/", "\\").rstrip("\\"))
        if nombre:
            verbo = {"imagen": "Colocando la imagen", "guardar": "Guardando", "abrir": "Abriendo"}[op]
            return f"{verbo} {_entre_comillas(nombre, 40)}"
    if op == "ajustar_imagen" and str(o.get("imagen") or "").strip():
        cual = str(o.get("imagen")).strip()
        return f"Ajustando la imagen {cual}" if cual.isdigit() else f"Ajustando la imagen {_entre_comillas(cual)}"
    if op == "aplicar_diseno":
        plan = o.get("plan_de_diseno") if isinstance(o.get("plan_de_diseno"), dict) else {}
        nombre = str(plan.get("nombre") or o.get("diseno") or "").strip()
        return f"Aplicando el diseño {_entre_comillas(nombre)}" if nombre else base
    if op == "hoja":
        renombrar = _renombrar_en_llano(o)
        if renombrar:
            return "Renombrando" + renombrar[len("renombrar"):]
        nombre = str(o.get("nombre") or "").strip()
        return f"Preparando la hoja {_entre_comillas(nombre)}" if nombre else base
    if op == "reemplazar" and str(o.get("buscar") or "").strip():
        return f"Reemplazando {_entre_comillas(o.get('buscar'))}"
    if op == "copiar_de" and str(o.get("origen") or "").strip():
        return f"Copiando de {_entre_comillas(o.get('origen'))}"
    if op == "nuevo":
        return _LO_NUEVO.get(programa, base)
    return base


def rotulos_en_curso(programa: str, operaciones) -> list:
    """Un rótulo por operación, en el mismo orden: el ayudante usa el de la operación i antes de
    hacerla (`narrar.rotulos`).
    """
    return [rotulo_en_curso(programa, o) for o in (operaciones or [])]


_MOTIVOS = {
    "no_abierto": ("{programa} no está abierto en esa PC: ábrelo con OPEN_APP y repite. Si lo que quieres es un "
                   "documento nuevo, tras abrirlo empieza las operaciones con `nuevo`."),
    # Si el programa tiene una celda en edición, es del usuario: no se pulsa Intro ni Escape.
    # El escritorio espera y repite solo (`Escritorio.oficina`).
    "ocupado": ("{programa} está ocupado y no atiende: hay una celda EN EDICIÓN o un cuadro de diálogo abierto en su "
                "ventana. Si es un cuadro que abriste tú, atiéndelo. Si es una celda a medio escribir, es de él: no la "
                "toques (ni Intro ni Escape); WAIT unos segundos y repite, o CONSULTAR si sigue así."),
    "arrancando": ("{programa} está abierto pero todavía no atiende (acaba de arrancar, o enseña un cuadro que hay "
                   "que cerrar antes): WAIT 3 segundos y repite."),
}


def redactar(programa: str, operaciones: list, dicho) -> Tuple[bool, str, Optional[str]]:
    """Devuelve (ok, lo que lee el agente, estado) de la respuesta del ayudante.

    `estado` es None si no contestó: no se sabe cómo quedó el documento.
    """
    nombre = NOMBRES.get(programa, "Office")
    if not isinstance(dicho, dict) or not dicho:
        return False, (f"El ayudante de Office de la PC no contestó, así que no sé si {nombre} llegó a cambiar: lee "
                       f"el documento antes de repetir nada."), None
    hechos = [str(h) for h in (dicho.get("hechos") or []) if str(h).strip()]
    estado = dicho.get("estado") if isinstance(dicho.get("estado"), str) else None
    if dicho.get("ok"):
        return True, " ".join(hechos) or "Hecho.", estado
    error = str(dicho.get("error") or "no se pudo completar")
    error = _MOTIVOS.get(error, error).replace("{programa}", nombre)
    try:
        cual = int(dicho.get("fallo_en"))
    except (TypeError, ValueError):
        cual = -1
    donde = ""
    if 0 <= cual < len(operaciones):
        donde = f"Falló la operación {cual + 1} (`{operaciones[cual].get('op')}`): "
    previo = (" Lo anterior SÍ quedó hecho: " + " ".join(hechos)) if hechos else ""
    resto = len(operaciones) - cual - 1 if cual >= 0 else 0
    despues = ("" if resto <= 0 else " La operación de después NO se ejecutó." if resto == 1
               else f" Las {resto} operaciones de después NO se ejecutaron.")
    return False, donde + error + previo + despues, estado


FUENTE_CS = r'''// Ayudante de Office de Atlas. Word, Excel y PowerPoint por su propia automatización (COM): trabaja DENTRO
// del documento que el usuario tiene abierto, de fondo. No pone su ventana delante ni usa su teclado; y con `vigilar`, si
// la ventana de Office que maneja (o una nueva que crea) se pone delante sola mientras trabaja, le devuelve la suya
// (`VigiaDeOffice`).
//   oficina <carga>   carga = JSON en base64 (`-` = por la entrada estándar):
//                     {programa: excel|word|powerpoint, ventana: <hwnd o 0>, operaciones: [{op, …}, …], vigilar}
// Contesta una línea JSON: {ok, hechos: [...], error, fallo_en, estado, documento, foco}. Compila con el C# 5 de
// .NET Framework (Add-Type), con Microsoft.CSharp para `dynamic`.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

public static class AtlasOficina
{
    delegate bool Enum(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr p, Enum f, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("oleacc.dll")] static extern int AccessibleObjectFromWindow(IntPtr h, uint id, ref Guid iid, [MarshalAs(UnmanagedType.IDispatch)] out object o);

    class Fallo : Exception { public Fallo(string m) : base(m) { } }
    static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
    static dynamic App, Doc; static string Prog = "";
    static List<string> Hechos = new List<string>();

    static string S(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v != null ? Convert.ToString(v, Inv) : null; }
    static double D(Dictionary<string, object> d, string k, double def) { object v; if (!d.TryGetValue(k, out v) || v == null) return def; try { return Convert.ToDouble(v, Inv); } catch { return def; } }
    static bool Tiene(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v != null; }
    static bool B(Dictionary<string, object> d, string k)
    {
        object v; if (!d.TryGetValue(k, out v) || v == null) return false;
        if (v is bool) return (bool)v;
        string s = Convert.ToString(v, Inv).Trim().ToLowerInvariant(); return s == "true" || s == "1" || s == "si" || s == "sí" || s == "yes";
    }
    static JavaScriptSerializer NuevoJson() { var j = new JavaScriptSerializer(); j.MaxJsonLength = int.MaxValue; j.RecursionLimit = 200; return j; }
    static string T(object v) { return v == null ? "" : (Convert.ToString(v, Inv) ?? ""); }
    static string Una(string t, int tope)
    {
        t = string.Join(" ", (t ?? "").Split(new[] { ' ', '\t', '\r', '\n', '\a', '\v', '\f' }, StringSplitOptions.RemoveEmptyEntries));
        return t.Length <= tope ? t : t.Substring(0, tope - 1) + "…";
    }
    static string Llano(string t)
    {
        var sb = new StringBuilder();
        foreach (char c in (t ?? "").Normalize(NormalizationForm.FormD)) if (char.IsLetterOrDigit(c)) sb.Append(char.ToLowerInvariant(c));
        return sb.ToString();
    }
    static int Color(string c)
    {
        c = (c ?? "").Trim().ToLowerInvariant();
        var nombres = new Dictionary<string, string> { { "negro", "000000" }, { "blanco", "ffffff" }, { "rojo", "c00000" }, { "verde", "00a651" },
            { "azul", "1b365d" }, { "amarillo", "ffd966" }, { "naranja", "ed7d31" }, { "gris", "7f7f7f" }, { "morado", "7030a0" },
            { "celeste", "5b9bd5" }, { "rosa", "ff66cc" } };
        string hex; if (!nombres.TryGetValue(c, out hex)) hex = c.TrimStart('#');
        if (hex.Length == 3) hex = "" + hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
        int v; if (hex.Length != 6 || !int.TryParse(hex, NumberStyles.HexNumber, Inv, out v))
            throw new Fallo("«" + c + "» no es un color: usa #RRGGBB (por ejemplo #1B365D) o un nombre (rojo, verde, azul, amarillo, naranja, gris, negro, blanco).");
        return ((v & 0xFF) << 16) | (v & 0xFF00) | ((v >> 16) & 0xFF);
    }
    static string Ruta(string ruta, string ext)
    {
        ruta = Environment.ExpandEnvironmentVariables((ruta ?? "").Trim().Trim('"'));
        if (ruta.StartsWith("~")) ruta = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) + ruta.Substring(1);
        if (!Path.IsPathRooted(ruta)) ruta = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), ruta);
        else ruta = SuPerfil(ruta);
        if (Path.GetExtension(ruta).Length == 0 && ext != null) ruta += ext;
        return Path.GetFullPath(ruta);
    }
    // Una ruta bajo la carpeta de los perfiles cuyo usuario NO EXISTE en esta PC la inventó el modelo de memoria.
    // Se rehace con el perfil propio: Documents/Documentos, Desktop/Escritorio, Pictures/Imágenes y Downloads/Descargas
    // van a esas carpetas de verdad (pueden estar en OneDrive); cualquier otra, al perfil. La de un usuario que SÍ existe
    // no se toca: puede ser de otro usuario de la PC. `RehechaDe` lo apunta para decirlo (`Rehecha`) y se limpia en `Main`.
    // Sin nombre de fichero detrás de la carpeta no se rehace nada: `Path.Combine` daría la propia carpeta y `Ruta` le
    // pegaría la extensión.
    static string RehechaDe, RehechaA;
    static string SuPerfil(string ruta)
    {
        try
        {
            char barra = Path.DirectorySeparatorChar;
            string perfil = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), prefijo = Perfiles();
            if (prefijo == null) return ruta;
            string completa = Path.GetFullPath(ruta);
            if (!completa.StartsWith(prefijo, StringComparison.OrdinalIgnoreCase)) return ruta;
            string[] trozos = completa.Substring(prefijo.Length).Split(new char[] { barra }, 3);
            if (trozos.Length < 2 || trozos[0].Length == 0 || Directory.Exists(prefijo + trozos[0])) return ruta;
            string primera = Llano(trozos[1]), resto = trozos.Length > 2 ? trozos[2] : "", carpeta = "", que = "";
            if (primera == "documents" || primera == "documentos" || primera == "misdocumentos" || primera == "mydocuments")
            { carpeta = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments); que = "su carpeta Documentos"; }
            else if (primera == "desktop" || primera == "escritorio")
            { carpeta = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory); que = "su Escritorio"; }
            else if (primera == "pictures" || primera == "imagenes" || primera == "misimagenes" || primera == "mypictures")
            { carpeta = Environment.GetFolderPath(Environment.SpecialFolder.MyPictures); que = "su carpeta Imágenes"; }
            else if (primera == "downloads" || primera == "descargas")
            { carpeta = Descargas(perfil); que = "su carpeta Descargas"; }
            if (string.IsNullOrEmpty(carpeta))
            {
                // Ninguna conocida (o esa no existe en su PC): lo que venía detrás del usuario, en su perfil.
                carpeta = perfil; que = "su carpeta de usuario";
                resto = completa.Substring(prefijo.Length + trozos[0].Length + 1);
            }
            if (resto.Trim(barra).Length == 0) return ruta;
            RehechaDe = prefijo + trozos[0]; RehechaA = que;
            return Path.Combine(carpeta, resto);
        }
        catch { return ruta; }
    }
    // La carpeta de los perfiles de esta PC con su barra al final (la madre de su perfil, sin escribirla a fuego), o null.
    // La usan `SuPerfil` y `ParaGuardar`.
    static string Perfiles()
    {
        char barra = Path.DirectorySeparatorChar;
        string perfil = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        string perfiles = string.IsNullOrEmpty(perfil) ? null : Path.GetDirectoryName(perfil);
        return string.IsNullOrEmpty(perfiles) ? null : perfiles.TrimEnd(barra) + barra;
    }
    // Su carpeta Descargas de verdad (puede estar movida a otro disco): la dice su registro, sin P/Invoke. Si no, la de siempre.
    static string Descargas(string perfil)
    {
        try
        {
            object v = Microsoft.Win32.Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                                                         "{374DE290-123F-4565-9164-39C4925E467B}", null);
            string d = Environment.ExpandEnvironmentVariables(T(v));
            if (d.Length > 0 && Directory.Exists(d)) return d;
        }
        catch { }
        return Path.Combine(perfil, "Downloads");
    }
    // Lo que se dice cuando `SuPerfil` rehízo una ruta ("" si no). Con «OJO, revisa» (`agente._AVISOS_DEL_AYUDANTE`): el
    // resumen del modelo pudo escribirse con la ruta inventada, y el sistema no cierra la misión sin que lo lea.
    static string Rehecha(string verbo)
    {
        if (RehechaDe == null) return "";
        return "(OJO, revisa: la carpeta " + RehechaDe + " no existe en esta PC; " + verbo + " en " + RehechaA + ".)";
    }
    static string Libre(string ruta)
    {
        if (!File.Exists(ruta)) return ruta;
        string dir = Path.GetDirectoryName(ruta), nom = Path.GetFileNameWithoutExtension(ruta), ext = Path.GetExtension(ruta);
        for (int n = 2; n < 500; n++) { string otra = Path.Combine(dir, nom + " (" + n + ")" + ext); if (!File.Exists(otra)) return otra; }
        return ruta;
    }
    static void ParaGuardar(string ruta, string actual, Dictionary<string, object> o)
    {
        string dir = Path.GetDirectoryName(ruta);
        // La pista de la carpeta Documentos de verdad solo va si la que falta es de un perfil (también el propio: con
        // Documentos en OneDrive, la carpeta Documents del perfil no existe). Con otra carpeta, el modelo seguía la pista y
        // guardaba en Documentos sin preguntar.
        if (!Directory.Exists(dir))
        {
            string perfiles = Perfiles();
            bool dePerfil = RehechaDe != null || (perfiles != null && (dir + Path.DirectorySeparatorChar).StartsWith(perfiles, StringComparison.OrdinalIgnoreCase));
            throw new Fallo("No existe la carpeta " + dir + "." + (RehechaDe == null ? "" : " " + Rehecha("la busqué"))
                + (dePerfil ? " Su carpeta Documentos es " + Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)
                   + ": da solo el nombre del fichero para guardarlo ahí." : ""));
        }
        if (File.Exists(ruta) && !string.Equals(ruta, actual, StringComparison.OrdinalIgnoreCase) && !B(o, "reemplazar"))
            throw new Fallo("Ya existe " + ruta + ": elige otro nombre, o repite con `reemplazar: true` si el usuario pidió sustituirlo.");
    }
    static string Existente(Dictionary<string, object> o)
    {
        // El error nombra la operación que pidió la ruta, no siempre `abrir`.
        string ruta = S(o, "ruta"); if (string.IsNullOrEmpty(ruta)) throw new Fallo("`" + (S(o, "op") ?? "abrir") + "` necesita `ruta`: la del fichero, completa.");
        ruta = Ruta(ruta, null);
        if (!File.Exists(ruta)) throw new Fallo("No existe el fichero " + ruta + "." + (RehechaDe == null ? "" : " " + Rehecha("lo busqué")));
        return ruta;
    }
    static List<List<object>> Filas(Dictionary<string, object> o)
    {
        var filas = new List<List<object>>(); object bruto;
        if (!o.TryGetValue("filas", out bruto) || bruto == null || bruto is string) return filas;
        var lista = bruto as IEnumerable; if (lista == null) return filas;
        foreach (object f in lista)
        {
            var fila = new List<object>();
            if (f is string || !(f is IEnumerable)) fila.Add(f);
            else foreach (object c in (IEnumerable)f) fila.Add(c);
            filas.Add(fila);
        }
        return filas;
    }

    // ── A qué programa y a qué documento ─────────────────────────────────
    // La ventana que maneja el agente dice de qué documento se trata (cada libro y cada documento tienen la
    // suya): su objeto se pide a la propia ventana. Sin ventana, el que esté activo en ese programa.
    static void Conectar(IntPtr ventana)
    {
        string clase, progid;
        if (Prog == "excel") { clase = "EXCEL7"; progid = "Excel.Application"; }
        else if (Prog == "word") { clase = "_WwG"; progid = "Word.Application"; }
        else if (Prog == "powerpoint") { clase = "paneClassDC"; progid = "PowerPoint.Application"; }
        else throw new Fallo("programa desconocido: " + Prog);
        if (ventana != IntPtr.Zero && IsWindow(ventana))
        {
            IntPtr hallado = IntPtr.Zero;
            EnumChildWindows(ventana, delegate(IntPtr h, IntPtr l)
            {
                var s = new StringBuilder(64); GetClassName(h, s, 64);
                if (s.ToString() == clase) { hallado = h; return false; }
                return true;
            }, IntPtr.Zero);
            if (hallado != IntPtr.Zero)
            {
                Guid iid = new Guid("00020400-0000-0000-C000-000000000046"); object o;
                if (AccessibleObjectFromWindow(hallado, 0xFFFFFFF0, ref iid, out o) >= 0 && o != null)
                {
                    try
                    {
                        dynamic w = o; App = w.Application;
                        if (Prog == "excel") Doc = w.ActiveSheet.Parent;
                        else if (Prog == "word") Doc = w.Document;
                        else Doc = w.Presentation;
                    }
                    catch { Doc = null; }
                }
            }
        }
        if (App == null)
        {
            // Recién arrancado, Office tarda un momento en dejarse encontrar: con su ventana a la vista se insiste.
            bool hayVentana = ventana != IntPtr.Zero && IsWindow(ventana); int veces = hayVentana ? 4 : 1;
            for (int k = 0; k < veces && App == null; k++)
            {
                try { App = Marshal.GetActiveObject(progid); }
                catch { if (k < veces - 1) Thread.Sleep(250); }
            }
            if (App == null) throw new Fallo(hayVentana ? "arrancando" : "no_abierto");
        }
    }

    static bool Ocupado(Exception e)
    {
        var c = e as COMException; if (c == null) return false;
        uint h = (uint)c.ErrorCode; return h == 0x800AC472 || h == 0x80010001 || h == 0x8001010A;
    }
    static bool Listo()
    {
        try
        {
            if (Prog == "excel") return Convert.ToBoolean(App.Ready);
            string n = T(App.Name); return true;
        }
        catch (COMException e) { return !Ocupado(e); }
    }
    static bool EdicionCancelada;
    // Espera a que el programa atienda. Con una celda EN EDICIÓN Excel no atiende nada. Si el libro lo abrió esta
    // misma misión (`soltar`), lo que haya ahí es una tecla perdida que cayó al abrirse Excel, y se cancela con un
    // Escape POR MENSAJE a su editor, sin poner la ventana delante.
    static void Esperar(IntPtr ventana, bool soltar)
    {
        for (int k = 0; k < 28; k++)
        {
            if (Listo()) return;
            if (k == 5 && soltar && Prog == "excel" && ventana != IntPtr.Zero && IsWindow(ventana))
                EnumChildWindows(ventana, delegate(IntPtr h, IntPtr l)
                {
                    var s = new StringBuilder(64); GetClassName(h, s, 64);
                    if (s.ToString() != "EXCEL6" || !IsWindowVisible(h)) return true;
                    PostMessage(h, 0x0100, new IntPtr(0x1B), new IntPtr(0x00010001));
                    PostMessage(h, 0x0101, new IntPtr(0x1B), new IntPtr(unchecked((int)0xC0010001)));
                    EdicionCancelada = true; return false;
                }, IntPtr.Zero);
            Thread.Sleep(150);
        }
        throw new Fallo("ocupado");
    }

    // ── Los hechos de diseño ─────────────────────────────────────────────
    // `revisar` mide el diseño por dentro, sin foto y sin tocar nada: lo que se puede CONTAR (un título de otro color que
    // los demás, un texto que se sale de su caja, un «###»). La foto (`fotos`) queda para el gusto. Cada revisión tiene
    // su tope de elementos y de tiempo (`Hasta`, 20 s), muy por debajo del plazo de la orden: de un documento enorme se
    // mide lo que dé tiempo y se dice hasta dónde.
    static DateTime Hasta = DateTime.MaxValue;
    static bool Agotado() { return DateTime.UtcNow > Hasta; }
    static string Hex(int bgr) { return "#" + (bgr & 0xFF).ToString("X2") + ((bgr >> 8) & 0xFF).ToString("X2") + ((bgr >> 16) & 0xFF).ToString("X2"); }
    static string Num(double v) { return Math.Round(v, 1).ToString("0.#", Inv).Replace('.', ','); }
    static void Contar(Dictionary<string, int> d, string k) { int n; d.TryGetValue(k, out n); d[k] = n + 1; }
    // «Calibri 11 pt (12), Arial 11 pt (1)»: de lo más visto a lo menos, como mucho `tope`.
    static string Recuento(Dictionary<string, int> d, int tope)
    {
        var l = new List<KeyValuePair<string, int>>(d);
        l.Sort(delegate(KeyValuePair<string, int> a, KeyValuePair<string, int> b) { return b.Value.CompareTo(a.Value); });
        var p = new List<string>();
        for (int k = 0; k < l.Count && k < tope; k++) p.Add(l[k].Key + " (" + l[k].Value + ")");
        return string.Join(", ", p) + (l.Count > tope ? " y " + (l.Count - tope) + " más" : "");
    }
    static string Lista(List<string> l, int tope) { return string.Join(", ", l.GetRange(0, Math.Min(tope, l.Count))) + (l.Count > tope ? " y " + (l.Count - tope) + " más" : ""); }
    static double Lin(double c) { return c <= 0.03928 ? c / 12.92 : Math.Pow((c + 0.055) / 1.055, 2.4); }
    static double Luz(int bgr) { return 0.2126 * Lin((bgr & 0xFF) / 255.0) + 0.7152 * Lin(((bgr >> 8) & 0xFF) / 255.0) + 0.0722 * Lin(((bgr >> 16) & 0xFF) / 255.0); }
    // El contraste entre dos colores, como lo mide WCAG: de 1 (iguales) a 21 (negro sobre blanco). Por debajo de 4,5 cuesta leer.
    static double Contraste(int a, int b) { double x = Luz(a), y = Luz(b); return (Math.Max(x, y) + 0.05) / (Math.Min(x, y) + 0.05); }

    // ══ EXCEL ════════════════════════════════════════════════════════════
    static dynamic Libro()
    {
        if (Doc != null) return Doc;
        try { dynamic w = App.ActiveWorkbook; if (w != null) { Doc = w; return w; } } catch (COMException) { }
        int protegidas = 0; try { protegidas = Convert.ToInt32(App.ProtectedViewWindows.Count); } catch { }
        throw new Fallo(protegidas > 0
            ? "El libro está en Vista protegida: pulsa «Habilitar edición» en su ventana y repite."
            : "Excel está abierto pero sin ningún libro: empieza las operaciones con `nuevo` (libro en blanco) o con `abrir` (y su `ruta`).");
    }
    static dynamic HojaDe(string nombre)
    {
        dynamic wb = Libro();
        if (string.IsNullOrEmpty(nombre)) return wb.ActiveSheet;
        var hay = new List<string>();
        foreach (dynamic h in wb.Worksheets)
        {
            string n = T(h.Name); hay.Add(n);
            if (string.Equals(n, nombre.Trim(), StringComparison.OrdinalIgnoreCase)) return h;
        }
        throw new Fallo("No hay ninguna hoja «" + nombre + "». Las que hay: " + string.Join(", ", hay) + ". Créala antes con la operación `hoja`.");
    }
    // «Datos!A1:B6», o «A1:B6» con `hoja` aparte (o en la hoja activa).
    static dynamic Rango(Dictionary<string, object> o, string clave, string defecto)
    {
        string r = (S(o, clave) ?? defecto ?? "").Trim(); string hoja = S(o, "hoja");
        if (r.Length == 0 && defecto == null) throw new Fallo("Falta `" + clave + "`: el rango en notación de Excel (A1, B2:D10, Hoja2!A1:C5).");
        // «Datos!A1:A4,Datos!D1:D4» (dos columnas salteadas): la hoja se toma del primer trozo y se quita de todos.
        var trozos = new List<string>();
        foreach (string parte in r.Split(','))
        {
            string p = parte.Trim(); int corte = p.LastIndexOf('!');
            if (corte > 0) { if (trozos.Count == 0) hoja = p.Substring(0, corte).Trim('\'', ' '); p = p.Substring(corte + 1); }
            if (p.Length > 0) trozos.Add(p);
        }
        r = string.Join(",", trozos);
        dynamic h = HojaDe(hoja);
        if (r.Length == 0) return h.UsedRange;
        try
        {
            // Varias áreas se UNEN una a una: escritas juntas, el separador depende del idioma de su Excel.
            dynamic junto = h.Range[trozos[0].Replace("$", "")];
            for (int k = 1; k < trozos.Count; k++) junto = App.Union(junto, h.Range[trozos[k].Replace("$", "")]);
            return junto;
        }
        catch (COMException) { throw new Fallo("«" + r + "» no es un rango válido: usa la notación de Excel (A1, B2:D10, Hoja2!A1:C5)."); }
    }
    static string Dir(dynamic r) { return T(r.Address[false, false]); }
    static string Nombre(dynamic r) { return T(r.Worksheet.Name) + "!" + Dir(r); }
    static string Cuantas(int n, string que) { return n + " " + que + (n == 1 ? "" : "s"); }
    static string Col(int n) { string s = ""; while (n > 0) { int r = (n - 1) % 26; s = (char)('A' + r) + s; n = (n - 1) / 26; } return s; }
    static string ErrorDe(int c)
    {
        switch (c)
        {
            case -2146826281: return "#DIV/0!"; case -2146826246: return "#N/A"; case -2146826259: return "#NAME?";
            case -2146826288: return "#NULL!"; case -2146826252: return "#NUM!"; case -2146826265: return "#REF!";
            case -2146826273: return "#VALUE!";
        }
        return "#ERROR";
    }
    static string Ver(object v)
    {
        if (v == null) return "";
        if (v is DateTime) { var t = (DateTime)v; return t.TimeOfDay.Ticks == 0 ? t.ToString("yyyy-MM-dd", Inv) : t.ToString("yyyy-MM-dd HH:mm", Inv); }
        if (v is double) { double x = (double)v; return x == Math.Floor(x) && Math.Abs(x) < 1e15 ? x.ToString("0", Inv) : x.ToString("0.####", Inv); }
        if (v is decimal) return ((decimal)v).ToString("0.####", Inv);
        if (v is int) return ErrorDe((int)v);
        if (v is bool) return (bool)v ? "VERDADERO" : "FALSO";
        string s = T(v).Replace("\r", " ").Replace("\n", " ").Replace("|", "/");
        return s.Length > 44 ? s.Substring(0, 43) + "…" : s;
    }
    static string Rejilla(dynamic r, bool formulas, int maxF, int maxC, int maxLetras)
    {
        int nf = Convert.ToInt32(r.Rows.Count), nc = Convert.ToInt32(r.Columns.Count), f0 = Convert.ToInt32(r.Row), c0 = Convert.ToInt32(r.Column);
        int vf = Math.Min(nf, maxF), vc = Math.Min(nc, maxC);
        dynamic trozo = r.Cells[1, 1].Resize[vf, vc];
        object bruto;
        if (formulas) bruto = trozo.Formula;
        else { try { bruto = trozo.Value[10]; } catch { bruto = trozo.Value2; } }
        var m = bruto as object[,];
        var sb = new StringBuilder(); sb.Append("     ");
        for (int j = 0; j < vc; j++) sb.Append(j > 0 ? " | " : "").Append(Col(c0 + j));
        bool cortado = false;
        for (int i = 0; i < vf; i++)
        {
            sb.Append('\n').Append((f0 + i).ToString(Inv).PadLeft(4)).Append(' ');
            for (int j = 0; j < vc; j++)
            {
                object v = m != null ? m[m.GetLowerBound(0) + i, m.GetLowerBound(1) + j] : bruto;
                sb.Append(j > 0 ? " | " : "").Append(Ver(v));
            }
            if (sb.Length > maxLetras && i < vf - 1) { cortado = true; break; }
        }
        if (cortado || nf > vf || nc > vc)
            sb.Append("\n     … (son " + nf + " filas × " + nc + " columnas y aquí no caben todas: pide el trozo que te interese con la operación `leer` y su `rango`)");
        return sb.ToString();
    }
    static object Celda(object v)
    {
        if (v == null) return "";
        if (v is bool || v is string) return v;
        try { return Convert.ToDouble(v, Inv); } catch { return T(v); }
    }
    // Las columnas se ensanchan si lo escrito no cabe (un número saldría como ####); nunca se estrechan.
    static void Ensanchar(dynamic rango)
    {
        try
        {
            int n = Convert.ToInt32(rango.Columns.Count);
            for (int j = 1; j <= n && j <= 60; j++)
            {
                dynamic col = rango.Columns[j].EntireColumn; double antes = Convert.ToDouble(col.ColumnWidth);
                col.AutoFit(); double ahora = Convert.ToDouble(col.ColumnWidth);
                if (ahora < antes) col.ColumnWidth = antes; else if (ahora > 60) col.ColumnWidth = 60;
            }
        }
        catch { }
    }
    // La vista es del usuario: Python manda dónde la dejó Atlas en la orden anterior (`vista`). Si ya no está ahí, la
    // movió el usuario y esta orden no la mueve (`NoMover`): llevarla a cada bloque escrito le impedía desplazarse.
    static bool NoMover;
    static void VistaSuya(Dictionary<string, object> d)
    {
        try
        {
            object bruta; d.TryGetValue("vista", out bruta);
            var v = bruta as Dictionary<string, object>;
            if (v == null) return;
            dynamic win = Libro().Windows[1];
            NoMover = Convert.ToInt32(win.ScrollRow) != (int)D(v, "fila", 0) || Convert.ToInt32(win.ScrollColumn) != (int)D(v, "columna", 0);
        }
        catch { }
    }
    // En el Excel actual, `Formula` mete la intersección implícita (=@FILTER(…)) y una matriz dinámica no se desborda:
    // da un solo valor o un error. `Formula2` la escribe como se teclearía. Un Excel antiguo no la tiene: ahí, `Formula`.
    static bool SinFormula2;
    static void Formula2(dynamic r, object v)
    {
        if (!SinFormula2)
        {
            try { r.Formula2 = v; return; }
            catch (COMException e) { if (e.ErrorCode != unchecked((int)0x80020006)) throw; SinFormula2 = true; }
            catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) { SinFormula2 = true; }
        }
        r.Formula = v;
    }
    // Si lo cambiado no está a la vista en la hoja activa, se desplaza hasta allí: tras escribir, `formato`, `tabla`,
    // `ordenar`, `borrar`, `ajustar`, `grafico` e `imagen` (de un gráfico o una imagen, la celda de su esquina). Nunca
    // activa la ventana ni la hoja, ni toca la selección. La flecha de Atlas va a esa celda (`UltimoRango`) aunque la
    // vista sea del usuario (`NoMover`), solo si está a la vista (`PuntoDelDocumento`).
    static void Mostrar(dynamic rango)
    {
        UltimoRango = rango;
        if (NoMover) return;
        try
        {
            dynamic h = rango.Worksheet; dynamic wb = h.Parent;
            if (T(wb.ActiveSheet.Name) != T(h.Name)) return;
            dynamic win = wb.Windows[1];
            if (App.Intersect(win.VisibleRange, rango.Cells[1, 1]) == null)
            {
                win.ScrollRow = Math.Max(1, Convert.ToInt32(rango.Row) - 2); win.ScrollColumn = Math.Max(1, Convert.ToInt32(rango.Column) - 1);
            }
        }
        catch { }
    }

    static string XlCeldas(Dictionary<string, object> o)
    {
        var filas = Filas(o); int nf = filas.Count, nc = 0;
        foreach (var f in filas) nc = Math.Max(nc, f.Count);
        if (nf == 0 || nc == 0) throw new Fallo("`celdas` necesita `filas`: una lista de filas, cada una con sus celdas.");
        dynamic origen = Rango(o, "rango", "A1").Cells[1, 1];
        dynamic destino = origen.Resize[nf, nc];
        int habia = 0; try { habia = Convert.ToInt32(App.WorksheetFunction.CountA(destino)); } catch { }
        var bloque = new object[nf, nc];
        for (int i = 0; i < nf; i++) for (int j = 0; j < nc; j++) bloque[i, j] = j < filas[i].Count ? Celda(filas[i][j]) : "";
        var malas = new List<string>();
        try { Formula2(destino, bloque); }
        catch (COMException e)
        {
            if (Ocupado(e)) throw;
            // Una fórmula que Excel no entiende hace fallar el bloque entero: se va celda a celda para dar con ella.
            for (int i = 0; i < nf; i++) for (int j = 0; j < nc; j++)
            {
                dynamic c = destino.Cells[i + 1, j + 1]; object v = bloque[i, j];
                try { Formula2(c, v); }
                catch (COMException)
                {
                    try { c.FormulaLocal = v; }
                    catch (COMException) { c.Value2 = "'" + T(v); malas.Add(Dir(c) + " (Excel no entiende esa fórmula: quedó como texto)"); }
                }
            }
        }
        // #NAME?: el nombre de la función venía en el idioma de su Excel (SUMA) y no en inglés (SUM). Se prueba así.
        for (int i = 0; i < nf; i++) for (int j = 0; j < nc; j++)
        {
            string s = bloque[i, j] as string; if (s == null || !s.StartsWith("=")) continue;
            dynamic c = destino.Cells[i + 1, j + 1]; object v = c.Value2;
            if (v is int && (int)v == -2146826259) { try { c.FormulaLocal = s; v = c.Value2; } catch (COMException) { } }
            if (v is int) malas.Add(Dir(c) + " da " + ErrorDe((int)v));
        }
        if (!Tiene(o, "ajustar") || B(o, "ajustar")) Ensanchar(destino);
        Mostrar(destino);
        return "Escrito en " + Nombre(destino) + " (" + Cuantas(nf, "fila") + " × " + Cuantas(nc, "columna") + ")"
            + Sustituidas(habia) + "."
            + (malas.Count > 0 ? " OJO, revisa: " + string.Join("; ", malas.GetRange(0, Math.Min(8, malas.Count))) + "." : "");
    }
    // Lo que ya tenían las celdas donde se escribe o se pega, dicho (en Excel, lo hecho por dentro no se deshace con Ctrl+Z).
    static string Sustituidas(int habia)
    {
        if (habia <= 0) return "";
        return "; " + (habia == 1 ? "1 de esas celdas ya tenía algo y quedó sustituida" : habia + " de esas celdas ya tenían algo y quedaron sustituidas");
    }
    static string XlLeer(Dictionary<string, object> o)
    {
        dynamic r = Rango(o, "rango", "");
        if (B(o, "crudo")) return XlCrudo(r);
        return "Contenido de " + Nombre(r) + (B(o, "formulas") ? " (fórmulas)" : "") + ":\n" + Rejilla(r, B(o, "formulas"), 120, 26, 9000);
    }
    // Con `crudo` (lo pone Python para COPY) la lectura no se recorta a 44 caracteres por celda ni a 120 filas: va en
    // `datos`, con lo que vale cada celda (`filas`) y lo que se ve (`textos`, con su formato de número). El Sentinel corta
    // la salida de una orden en 2 MiB: se para hacia 1,4 MB, al final de una fila, y se dice hasta cuál.
    static Dictionary<string, object> Datos;
    const long TopeDeDatos = 1400000;
    static object Crudo(object v)
    {
        if (v == null) return "";
        if (v is DateTime) { var t = (DateTime)v; return t.TimeOfDay.Ticks == 0 ? t.ToString("yyyy-MM-dd", Inv) : t.ToString("yyyy-MM-dd HH:mm:ss", Inv); }
        if (v is int) return ErrorDe((int)v);
        if (v is decimal) return Convert.ToDouble(v, Inv);
        if (v is double || v is bool || v is string) return v;
        return T(v);
    }
    static string Visto(object v)
    {
        object c = Crudo(v);
        if (c is double) { double x = (double)c; return x == Math.Floor(x) && Math.Abs(x) < 1e15 ? x.ToString("0", Inv) : x.ToString("0.##########", Inv); }
        if (c is bool) return (bool)c ? "VERDADERO" : "FALSO";
        return T(c);
    }
    static string XlCrudo(dynamic r)
    {
        try { r = r.Areas[1]; } catch { }
        int nf = Convert.ToInt32(r.Rows.Count), nc = Convert.ToInt32(r.Columns.Count), f0 = Convert.ToInt32(r.Row);
        if (nc > 500) throw new Fallo("Son " + nc + " columnas: copia como mucho 500 de una vez (un `rango` más estrecho).");
        int vf = Math.Min(nf, Math.Max(1, 200000 / nc)); dynamic trozo = r.Cells[1, 1].Resize[vf, nc];
        object bruto; try { bruto = trozo.Value[10]; } catch { bruto = trozo.Value2; }
        var m = bruto as object[,];
        bool conFormulas = false; try { object hf = trozo.HasFormula; conFormulas = !(hf is bool) || (bool)hf; } catch { }
        bool porCelda = (long)vf * nc <= 4000; var filas = new ArrayList(); var textos = new ArrayList(); long peso = 0; int hechas = 0;
        for (int i = 0; i < vf; i++)
        {
            var fila = new ArrayList(); var vista = new ArrayList();
            for (int j = 0; j < nc; j++)
            {
                object v = m != null ? m[m.GetLowerBound(0) + i, m.GetLowerBound(1) + j] : bruto;
                string se = Visto(v);
                if (porCelda) { try { string t = T(trozo.Cells[i + 1, j + 1].Text); if (t.Length > 0 && t.Trim('#').Length > 0) se = t; } catch { } }
                fila.Add(Crudo(v)); vista.Add(se);
                peso += Encoding.UTF8.GetByteCount(T(Crudo(v))) + Encoding.UTF8.GetByteCount(se) + 8;
            }
            filas.Add(fila); textos.Add(vista); hechas++;
            if (peso > TopeDeDatos && i < vf - 1) break;
        }
        bool cortado = hechas < nf; int hasta = f0 + hechas - 1;
        Datos = new Dictionary<string, object> { { "rango", Nombre(r) }, { "libro", T(r.Worksheet.Parent.Name) }, { "filas", filas },
            { "textos", textos }, { "columnas", nc }, { "filas_total", nf }, { "formulas", conFormulas }, { "cortado", cortado }, { "hasta_fila", hasta } };
        return "Leído " + Nombre(r) + " entero (" + Cuantas(hechas, "fila") + " × " + Cuantas(nc, "columna") + (conFormulas ? ", con fórmulas" : "") + ")"
            + (cortado ? "; cortado en la fila " + hasta + " de " + (f0 + nf - 1) + ": no cabe más de una vez" : "") + ".";
    }
    // Copia entre libros (o hojas) sin portapapeles: `Range.Copy(destino)` lleva valores, fórmulas y formato de una vez
    // y no toca el portapapeles de Windows, que es del usuario. Con `solo_valores`, Value2. Solo entre libros del MISMO
    // Excel: si el origen está en otra instancia, se dice y Python pasa los valores.
    // Primero el nombre EXACTO, con su extensión; sin extensión, solo si es de UN libro. Si no, con «Ventas.xlsx» (el
    // destino) y «Ventas.csv» abiertos se cogería el propio destino.
    static dynamic LibroLlamado(string nombre)
    {
        if (string.IsNullOrEmpty(nombre)) return Libro();
        var hay = new List<string>(); var parecidos = new List<dynamic>(); var suyos = new List<string>();
        string q = Llano(Path.GetFileNameWithoutExtension(nombre));
        foreach (dynamic w in App.Workbooks)
        {
            string n = T(w.Name); hay.Add(n);
            if (string.Equals(n, nombre.Trim(), StringComparison.OrdinalIgnoreCase)) return w;
            if (Llano(Path.GetFileNameWithoutExtension(n)) == q) { parecidos.Add(w); suyos.Add(n); }
        }
        if (parecidos.Count == 1) return parecidos[0];
        if (parecidos.Count > 1) throw new Fallo("Hay varios libros abiertos que se llaman «" + nombre + "» (" + string.Join(", ", suyos) + "): di cuál, con su extensión.");
        throw new Fallo("«" + nombre + "» no está abierto en este Excel (aquí están: " + string.Join(", ", hay) + ").");
    }
    static string XlCopiarDe(Dictionary<string, object> o)
    {
        dynamic src = LibroLlamado(S(o, "origen")); string texto = (S(o, "rango") ?? "").Trim();
        if (texto.Length == 0) throw new Fallo("`copiar_de` necesita `rango`: lo que se copia del otro libro (Datos!A1:F37).");
        dynamic hoja = src.ActiveSheet; int corte = texto.LastIndexOf('!');
        if (corte > 0)
        {
            string nombre = texto.Substring(0, corte).Trim('\'', ' '); hoja = null;
            foreach (dynamic h in src.Worksheets) if (string.Equals(T(h.Name), nombre, StringComparison.OrdinalIgnoreCase)) hoja = h;
            if (hoja == null) throw new Fallo("En «" + T(src.Name) + "» no hay ninguna hoja «" + nombre + "».");
            texto = texto.Substring(corte + 1);
        }
        dynamic origen;
        try { origen = hoja.Range[texto.Replace("$", "")]; } catch (COMException) { throw new Fallo("«" + texto + "» no es un rango válido: usa la notación de Excel (A1:F37)."); }
        int nf = Convert.ToInt32(origen.Rows.Count), nc = Convert.ToInt32(origen.Columns.Count);
        dynamic zona = Rango(o, "destino", "A1").Cells[1, 1].Resize[nf, nc]; bool valores = B(o, "solo_valores");
        // Lo que ya había donde cae se cuenta ANTES y se dice, como en `celdas`.
        int habia = 0; try { habia = Convert.ToInt32(App.WorksheetFunction.CountA(zona)); } catch { }
        if (valores) zona.Value2 = origen.Value2; else origen.Copy(zona);
        Ensanchar(zona); Mostrar(zona);
        return "Copiado de «" + T(src.Name) + "» " + T(hoja.Name) + "!" + Dir(origen) + " a " + Nombre(zona) + " (" + Cuantas(nf, "fila") + " × "
            + Cuantas(nc, "columna") + (valores ? ", solo los valores" : ", con sus fórmulas y su formato") + ")" + Sustituidas(habia) + ".";
    }
    static string XlFormato(Dictionary<string, object> o)
    {
        dynamic r = Rango(o, "rango", null);
        if (Tiene(o, "negrita")) r.Font.Bold = B(o, "negrita");
        if (Tiene(o, "cursiva")) r.Font.Italic = B(o, "cursiva");
        if (Tiene(o, "tamano")) r.Font.Size = D(o, "tamano", 11);
        if (Tiene(o, "color")) r.Font.Color = Color(S(o, "color"));
        if (Tiene(o, "fondo")) r.Interior.Color = Color(S(o, "fondo"));
        if (Tiene(o, "formato_numero")) r.NumberFormat = S(o, "formato_numero");
        if (Tiene(o, "alinear"))
        {
            string a = Llano(S(o, "alinear"));
            r.HorizontalAlignment = a.StartsWith("cent") ? -4108 : a.StartsWith("der") || a.StartsWith("rig") ? -4152 : -4131;
        }
        if (B(o, "combinar")) { r.Merge(); r.HorizontalAlignment = -4108; r.VerticalAlignment = -4108; }
        if (B(o, "bordes")) r.Borders.LineStyle = 1;
        if (B(o, "ajustar_texto")) r.WrapText = true;
        if (Tiene(o, "ancho")) r.ColumnWidth = D(o, "ancho", 12);
        if (Tiene(o, "alto")) r.RowHeight = D(o, "alto", 15);
        Mostrar(r);
        return "Formato aplicado a " + Nombre(r) + ".";
    }
    static int TipoDeGrafico(string t)
    {
        t = Llano(t ?? "columnas");
        if (t.StartsWith("barr") || t == "bar") return 57;
        if (t.StartsWith("line") || t.StartsWith("líne")) return 65;
        if (t.StartsWith("circ") || t.StartsWith("tart") || t.StartsWith("past") || t == "pie") return 5;
        if (t.StartsWith("anill") || t.StartsWith("don") || t.StartsWith("dough")) return -4120;
        if (t.StartsWith("area")) return 1;
        if (t.StartsWith("disp") || t.StartsWith("scat") || t == "xy") return -4169;
        if (t.StartsWith("apil") || t.StartsWith("stack")) return 52;
        return 51;
    }
    static string XlGrafico(Dictionary<string, object> o)
    {
        dynamic datos = Rango(o, "rango", null); dynamic ancla;
        if (!string.IsNullOrEmpty(S(o, "celda"))) ancla = Rango(o, "celda", null).Cells[1, 1];
        else { dynamic hd = datos.Worksheet; ancla = hd.Cells[Convert.ToInt32(datos.Row), Convert.ToInt32(datos.Column) + Convert.ToInt32(datos.Columns.Count) + 1]; }
        dynamic h = ancla.Worksheet;
        dynamic marco = h.ChartObjects().Add(Convert.ToDouble(ancla.Left), Convert.ToDouble(ancla.Top), D(o, "ancho", 420), D(o, "alto", 260));
        dynamic g = marco.Chart; g.SetSourceData(datos); g.ChartType = TipoDeGrafico(S(o, "tipo"));
        string titulo = S(o, "titulo");
        if (!string.IsNullOrEmpty(titulo)) { g.HasTitle = true; g.ChartTitle.Text = titulo; }
        object colores; string pintado = "";
        if (o.TryGetValue("colores", out colores) && colores is IEnumerable && !(colores is string))
        {
            int pedidos = 0; foreach (object c in (IEnumerable)colores) pedidos++;
            int puestos = Pintar(g, (IEnumerable)colores);
            pintado = puestos > 0 ? ", con sus colores (" + puestos + " " + (puestos == 1 ? "serie o porción" : "series o porciones") + ")"
                : pedidos > 0 ? " (los colores no se pudieron poner: quedan los de Office)" : "";
        }
        Mostrar(ancla);
        return "Gráfico" + (string.IsNullOrEmpty(titulo) ? "" : " «" + titulo + "»") + " creado en " + T(h.Name) + " (esquina en " + Dir(ancla)
            + ") con los datos de " + Nombre(datos) + pintado + ".";
    }
    // Una imagen en Excel va anclada a su `celda` (sin ella, a la derecha de los datos, como un gráfico), se mueve con sus
    // celdas (Placement = xlMove, 2) y no se deforma. Sin tamaño, como mucho 480 pt de ancho, para que no tape la hoja.
    static string XlImagen(Dictionary<string, object> o)
    {
        string ruta = Existente(o); dynamic ancla;
        if (!string.IsNullOrEmpty(S(o, "celda"))) ancla = Rango(o, "celda", null).Cells[1, 1];
        else { dynamic hu = HojaDe(S(o, "hoja")).UsedRange; ancla = hu.Worksheet.Cells[Convert.ToInt32(hu.Row), Convert.ToInt32(hu.Column) + Convert.ToInt32(hu.Columns.Count) + 1]; }
        dynamic h = ancla.Worksheet;
        dynamic f = h.Shapes.AddPicture(ruta, 0, -1, Convert.ToDouble(ancla.Left), Convert.ToDouble(ancla.Top), -1, -1);
        Titular(f, ruta);
        double w = Convert.ToDouble(f.Width), alto = Convert.ToDouble(f.Height);
        double nuevo = D(o, "ancho", 0) > 0 ? D(o, "ancho", 0) : D(o, "alto", 0) > 0 && alto > 0 ? w * D(o, "alto", 0) / alto : Math.Min(w, 480);
        Medir(f, nuevo);
        try { f.Placement = 2; } catch { }
        Mostrar(ancla);
        return "Imagen " + Path.GetFileName(ruta) + " puesta en " + T(h.Name) + " (esquina en " + Dir(ancla) + ", " + Num(Convert.ToDouble(f.Width)) + " × " + Num(Convert.ToDouble(f.Height)) + " pt).";
    }
    // Una forma de Office a `ancho` puntos SIN deformarla: su alto sale de su proporción.
    static void Medir(dynamic f, double ancho)
    {
        double w = Convert.ToDouble(f.Width), h = Convert.ToDouble(f.Height);
        if (ancho <= 0 || w <= 0) return;
        try { f.LockAspectRatio = -1; } catch { }
        f.Width = (float)ancho; f.Height = (float)(h * ancho / w);
    }
    // ══ MOVER Y AJUSTAR UNA IMAGEN YA PUESTA ══════
    // `ajustar_imagen` cambia ESA imagen, en vivo, por dentro y sin portapapeles. Cuál es lo dice `imagen`: su número, en
    // el orden en que salen en el estado del documento (en Word, las de en línea y luego las flotantes; en Excel, las de
    // la hoja; en PowerPoint, las de su diapositiva), o su nombre.
    // Las que pone Atlas llevan de título «Atlas: <fichero>» (`Titular`) para encontrarlas por él.
    static void Titular(dynamic f, string ruta) { try { f.Title = "Atlas: " + Path.GetFileName(ruta); } catch { } }
    static string NombreDeImagen(dynamic s)
    {
        string t = ""; try { t = T(s.Title); } catch { }
        if (t.StartsWith("Atlas: ")) t = t.Substring(7);
        if (t.Trim().Length == 0) { try { t = T(s.Name); } catch { } }
        t = Una(t, 60); return t.Length > 0 ? t : "sin nombre";
    }
    static string Medidas(dynamic s) { return Num(Convert.ToDouble(s.Width)) + " × " + Num(Convert.ToDouble(s.Height)) + " pt"; }
    static string SinExtension(string t) { int p = t.LastIndexOf('.'); return p > 0 ? t.Substring(0, p) : t; }
    // «1 · portada.png · 430 × 280 pt · en línea», una por línea; como mucho `tope`.
    static string Numeradas(List<object> todas, List<string> donde, int tope) { return Numeradas(todas, donde, tope, false); }
    // Con `cortado`, quien las recorrió se paró antes de verlas todas (el estado de Excel): las de más se dicen sin un
    // total, que no se sabe.
    static string Numeradas(List<object> todas, List<string> donde, int tope, bool cortado)
    {
        var sb = new StringBuilder();
        for (int k = 0; k < todas.Count && k < tope; k++)
        {
            dynamic s = todas[k]; string medida = ""; try { medida = " · " + Medidas(s); } catch { }
            sb.Append("\n  " + (k + 1) + " · " + NombreDeImagen(s) + medida + (donde[k].Length > 0 ? " · " + donde[k] : ""));
        }
        if (todas.Count > tope) sb.Append(cortado ? "\n  … (y más)" : "\n  … (y " + (todas.Count - tope) + " más)");
        return sb.ToString();
    }
    // La que nombra `imagen` (su número desde 1, o su nombre, con o sin extensión); sin `imagen`, la única que hay. Si no está,
    // el error dice cuáles hay.
    static int CualImagen(Dictionary<string, object> o, List<object> todas, List<string> donde, string sitio)
    {
        string pedida = (S(o, "imagen") ?? "").Trim(); int k;
        if (todas.Count == 0) throw new Fallo("No hay ninguna imagen " + sitio + ".");
        string lista = " Las que hay:" + Numeradas(todas, donde, 40);
        if (pedida.Length == 0)
        {
            if (todas.Count == 1) return 0;
            throw new Fallo("Hay " + todas.Count + " imágenes " + sitio + ": di cuál con `imagen` (su número o su nombre)." + lista);
        }
        if (int.TryParse(pedida, NumberStyles.Integer, Inv, out k))
        {
            if (k >= 1 && k <= todas.Count) return k - 1;
            throw new Fallo("No hay imagen " + k + " " + sitio + ": son " + todas.Count + "." + lista);
        }
        string llana = Llano(pedida), sinExt = Llano(SinExtension(pedida));
        for (int j = 0; j < todas.Count; j++)
        {
            string nombre = NombreDeImagen(todas[j]);
            if (Llano(nombre) == llana || Llano(SinExtension(nombre)) == sinExt) return j;
        }
        throw new Fallo("No hay ninguna imagen «" + Una(pedida, 40) + "» " + sitio + "." + lista);
    }
    // Delante (msoBringToFront, 0) o detrás (msoSendToBack, 1) de las demás formas.
    static void Capa(dynamic f, Dictionary<string, object> o, List<string> cambios)
    {
        string c = Llano(S(o, "capa") ?? ""); if (c.Length == 0) return;
        bool delante = !c.StartsWith("detr"); f.ZOrder(delante ? 0 : 1);
        cambios.Add(delante ? "delante de las demás formas" : "detrás de las demás formas");
    }
    static string Ajustada(int numero, string nombre, List<string> cambios)
    {
        return "Imagen " + numero + " («" + nombre + "») ajustada: " + (cambios.Count > 0 ? string.Join(", ", cambios) : "quedó como estaba") + ".";
    }
    // Las imágenes de una hoja de Excel (fotos, enlazadas o no; ni gráficos ni controles), con la celda de su esquina:
    // como mucho `tope`, y la celda solo de las `conSitio` primeras, porque `TopLeftCell` es un viaje a Excel por imagen.
    static List<object> ImagenesDeLaHoja(dynamic h, List<string> donde, int tope, int conSitio)
    {
        var l = new List<object>(); int n = 0; try { n = Convert.ToInt32(h.Shapes.Count); } catch { }
        for (int k = 1; k <= n && l.Count < tope; k++)
        {
            try
            {
                dynamic s = h.Shapes.Item(k); int t = Convert.ToInt32(s.Type); if (t != 13 && t != 11) continue;
                string esquina = ""; if (l.Count < conSitio) { try { esquina = "en " + Dir(s.TopLeftCell); } catch { } }
                l.Add(s); donde.Add(esquina);
            }
            catch { }
        }
        return l;
    }
    // En Excel: su tamaño (`ancho` o `alto`, en puntos) y su `celda` (la esquina, y se mueve con sus celdas), en su hoja: la
    // de `hoja` o la activa, la misma cuyas imágenes numera el estado. La hoja NO sale de la `celda`: se movería otra imagen
    // en silencio, y en Excel un cambio por COM no se deshace con Ctrl+Z. Esa celda da el Fallo de «pasarla de hoja».
    // Pasarla a OTRA hoja no se hace: sin portapapeles solo se podría poniéndola otra vez, y eso es `imagen`.
    static string XlAjustarImagen(Dictionary<string, object> o)
    {
        string hoja = S(o, "hoja"), celda = S(o, "celda") ?? "";
        dynamic h = HojaDe(hoja); var donde = new List<string>(); var todas = ImagenesDeLaHoja(h, donde, int.MaxValue, int.MaxValue);
        int i = CualImagen(o, todas, donde, "en la hoja «" + T(h.Name) + "»"); dynamic f = todas[i];
        string nombre = NombreDeImagen(f); var cambios = new List<string>(); dynamic ancla = null;
        if (celda.Length > 0)
        {
            ancla = Rango(o, "celda", null).Cells[1, 1];
            if (T(ancla.Worksheet.Name) != T(h.Name))
                throw new Fallo("La imagen está en la hoja «" + T(h.Name) + "» y la celda es de «" + T(ancla.Worksheet.Name) + "»: pasarla de hoja no se hace por dentro (haría falta su portapapeles). Pon otra en esa hoja con `imagen` y su `ruta`.");
        }
        double w = Convert.ToDouble(f.Width), alto = Convert.ToDouble(f.Height);
        double nuevo = D(o, "ancho", 0) > 0 ? D(o, "ancho", 0) : D(o, "alto", 0) > 0 && alto > 0 ? w * D(o, "alto", 0) / alto : 0;
        if (nuevo > 0) { Medir(f, nuevo); cambios.Add("a " + Medidas(f)); }
        if (ancla != null)
        {
            f.Left = Convert.ToDouble(ancla.Left); f.Top = Convert.ToDouble(ancla.Top);
            try { f.Placement = 2; } catch { }
            cambios.Add("con su esquina en " + Dir(ancla));
        }
        Capa(f, o, cambios);
        Mostrar(ancla != null ? ancla : f.TopLeftCell);
        return Ajustada(i + 1, nombre, cambios);
    }
    // LOS COLORES DE UN GRÁFICO: uno por serie, en orden; en circular y anillo (una sola serie), uno por porción, y si
    // son menos, se repiten. En líneas, el de la línea. Lo que no se deja pintar se queda con el suyo.
    static int Pintar(dynamic g, IEnumerable colores)
    {
        var lista = new List<int>(); foreach (object c in colores) lista.Add(Color(Convert.ToString(c, Inv)));
        if (lista.Count == 0) return 0;
        int tipo = 0; try { tipo = Convert.ToInt32(g.ChartType); } catch { }
        int puestos = 0;
        if (tipo == 5 || tipo == -4120)
        {
            dynamic serie = g.SeriesCollection(1); int porciones = Convert.ToInt32(serie.Points().Count);
            for (int k = 1; k <= porciones; k++)
            {
                try { dynamic relleno = serie.Points(k).Format.Fill; relleno.Visible = -1; relleno.Solid(); relleno.ForeColor.RGB = lista[(k - 1) % lista.Count]; puestos++; }
                catch { }
            }
            return puestos;
        }
        int series = Convert.ToInt32(g.SeriesCollection().Count);
        for (int k = 1; k <= series && k <= lista.Count; k++)
        {
            try
            {
                dynamic serie = g.SeriesCollection(k);
                if (tipo == 65 || tipo == 4) { dynamic linea = serie.Format.Line; linea.Visible = -1; linea.ForeColor.RGB = lista[k - 1]; }
                else { dynamic relleno = serie.Format.Fill; relleno.Visible = -1; relleno.Solid(); relleno.ForeColor.RGB = lista[k - 1]; }
                puestos++;
            }
            catch { }
        }
        return puestos;
    }
    static string XlHoja(Dictionary<string, object> o)
    {
        string nombre = (S(o, "nombre") ?? "").Trim(); if (nombre.Length == 0) throw new Fallo("`hoja` necesita `nombre`.");
        dynamic wb = Libro(); string nuevo = (S(o, "nuevo_nombre") ?? "").Trim(); var hay = new List<string>();
        foreach (dynamic h in wb.Worksheets)
        {
            hay.Add(T(h.Name));
            if (!string.Equals(T(h.Name), nombre, StringComparison.OrdinalIgnoreCase)) continue;
            if (nuevo.Length > 0)
            {
                // Se cuenta el nombre que quedó de verdad: Excel no admite más de 31 caracteres.
                h.Name = nuevo.Length > 31 ? nuevo.Substring(0, 31) : nuevo;
                return "Hoja «" + nombre + "» renombrada a «" + T(h.Name) + "»" + (nuevo.Length > 31 ? " (Excel admite como mucho 31 caracteres: el resto se quedó fuera)." : ".");
            }
            h.Activate(); return "La hoja «" + nombre + "» ya existía: queda como hoja activa.";
        }
        // Renombrar no crea: con `nuevo_nombre` y ninguna hoja que se llame `nombre`, se dice cuáles hay sin tocar el libro.
        if (nuevo.Length > 0)
            throw new Fallo("No hay ninguna hoja «" + nombre + "» que renombrar: " + (hay.Count == 0 ? "el libro no tiene hojas de cálculo."
                : (hay.Count == 1 ? "la única que hay es «" : "las que hay son «") + string.Join("», «", hay) + "»."));
        string corto = nombre.Length > 31 ? nombre.Substring(0, 31) : nombre;
        // Un libro recién creado trae UNA hoja vacía con su nombre por defecto (Hoja1): la primera hoja con nombre
        // es esa, con el nombre cambiado. Si no, quedaba una hoja vacía de sobra delante de las demás.
        if (Convert.ToInt32(wb.Sheets.Count) == 1)
        {
            dynamic unica = wb.Sheets[1]; bool vacia = false;
            try
            {
                vacia = System.Text.RegularExpressions.Regex.IsMatch(T(unica.Name), "^(Hoja|Sheet|Feuil|Tabelle|Planilha|Foglio)[0-9]+$")
                    && Convert.ToInt32(App.WorksheetFunction.CountA(unica.UsedRange)) == 0 && Convert.ToInt32(unica.ChartObjects().Count) == 0;
            }
            catch { }
            if (vacia) { unica.Name = corto; unica.Activate(); return "Hoja «" + nombre + "» creada (es la activa; era la hoja vacía del libro nuevo)."; }
        }
        dynamic nueva = wb.Worksheets.Add(After: wb.Sheets[wb.Sheets.Count]);
        nueva.Name = corto;
        return "Hoja «" + nombre + "» creada (es la activa).";
    }
    static string XlTabla(Dictionary<string, object> o)
    {
        dynamic r = Rango(o, "rango", null); dynamic h = r.Worksheet;
        dynamic t = h.ListObjects.Add(1, r, Type.Missing, 1);
        string estilo = S(o, "estilo"); try { t.TableStyle = string.IsNullOrEmpty(estilo) ? "TableStyleMedium2" : estilo; } catch { }
        string nombre = S(o, "nombre"); if (!string.IsNullOrEmpty(nombre)) { try { t.Name = nombre; } catch { } }
        string llamada = T(t.Name); Mostrar(r);
        return "Tabla «" + llamada + "» creada sobre " + Nombre(r) + " (con filtros y bandas; en las fórmulas, " + llamada + "[columna]).";
    }
    static string XlOrdenar(Dictionary<string, object> o)
    {
        dynamic r = Rango(o, "rango", ""); string por = (S(o, "por") ?? "").Trim().ToUpperInvariant();
        if (por.Length == 0 || por.Length > 3) throw new Fallo("`ordenar` necesita `por`: la letra de la columna por la que se ordena (A, B, C…).");
        dynamic clave = r.Worksheet.Range[por + (Convert.ToInt32(r.Row) + 1)];
        r.Sort(Key1: clave, Order1: B(o, "descendente") ? 2 : 1, Header: (Tiene(o, "encabezado") && !B(o, "encabezado")) ? 2 : 1);
        Mostrar(r);
        return "Ordenado " + Nombre(r) + " por la columna " + por + (B(o, "descendente") ? " (de mayor a menor)." : " (de menor a mayor).");
    }
    static string XlGuardar(Dictionary<string, object> o)
    {
        dynamic wb = Libro(); string ruta = S(o, "ruta"), actual = T(wb.FullName);
        if (string.IsNullOrEmpty(ruta))
        {
            if (T(wb.Path).Length > 0) { wb.Save(); return "Libro guardado en " + actual + "."; }
            ruta = Libre(Ruta(Path.GetFileNameWithoutExtension(T(wb.Name)), ".xlsx"));
        }
        else ruta = Ruta(ruta, ".xlsx");
        ParaGuardar(ruta, actual, o);
        string ext = Path.GetExtension(ruta).ToLowerInvariant(); bool avisos = true;
        try { avisos = Convert.ToBoolean(App.DisplayAlerts); App.DisplayAlerts = false; } catch { }
        try
        {
            if (ext == ".pdf") { wb.ExportAsFixedFormat(0, ruta); return "Libro exportado a PDF en " + ruta + "."; }
            if (ext == ".csv") { try { wb.SaveAs(ruta, 62); } catch (COMException) { wb.SaveAs(ruta, 6); } }
            else wb.SaveAs(ruta, ext == ".xlsm" ? 52 : ext == ".xls" ? 56 : 51);
        }
        finally { try { App.DisplayAlerts = avisos; } catch { } }
        return "Libro guardado en " + ruta + ".";
    }
    // FOTOS DE UNA HOJA: la hoja activa (o `hoja`) a PDF, en horizontal y con todo su ancho en una página, para mirar
    // un panel como lo verá el usuario. Esa forma de página es TEMPORAL: vuelve a quedar como estaba, y también su
    // «guardado» (`Saved`) y los saltos de página, que Excel deja a la vista tras exportar. Sin impresora la página puede
    // no dejarse cambiar: entonces se exporta como esté, y se dice.
    //
    // El cambio de página va DENTRO del try que restaura: si Excel se ocupa a mitad, el relanzado no sale antes del
    // finally. Cada paso de la restauración insiste unos segundos si Excel está ocupado (`Insistir`). Tras restaurar se
    // relee la página: si algo no volvió, no se le pone `Saved` (taparía el cambio) y se dice qué quedó. Se exportan como
    // mucho `ultima_pagina` páginas: una hoja de datos a una página de ancho son cientos, y pasar del plazo mataría el
    // proceso sin restaurar nada. Con Autoguardado o con el libro compartido, la página no se toca: el cambio subiría a
    // la nube en segundos.
    static int PaginasEnTotal = 0;   // las páginas del documento entero, si `fotos` exportó solo las primeras
    delegate void Paso();
    // Un paso que Excel puede rechazar por estar ocupado (una celda en edición, un cuadro de diálogo): se insiste hasta 5 s.
    static bool Insistir(Paso paso)
    {
        for (int k = 0; k < 20; k++)
        {
            try { paso(); return true; }
            catch (Exception e) { if (!Ocupado(e)) return false; Thread.Sleep(250); }
        }
        return false;
    }
    static bool Igual(object a, object b) { return Convert.ToString(a, Inv) == Convert.ToString(b, Inv); }
    static string XlFotos(Dictionary<string, object> o)
    {
        string ruta = S(o, "ruta"); if (string.IsNullOrEmpty(ruta)) throw new Fallo("`fotos` necesita su `ruta` (la pone el sistema).");
        dynamic wb = Libro(); dynamic h = HojaDe(S(o, "hoja")); string nombre = T(h.Name);
        int llenas = 1, graficos = 0, hasta = (int)D(o, "ultima_pagina", 0), total = 0;
        try { llenas = Convert.ToInt32(App.WorksheetFunction.CountA(h.UsedRange)); graficos = Convert.ToInt32(h.ChartObjects().Count); } catch { }
        if (llenas == 0 && graficos == 0) throw new Fallo("La hoja «" + nombre + "» está vacía: no hay nada que fotografiar.");
        bool guardado = true, saltos = false, cambiada = false, enLaNube = false, compartido = false; string nota = "", quedo = "";
        try { guardado = Convert.ToBoolean(wb.Saved); } catch { }
        try { saltos = Convert.ToBoolean(h.DisplayPageBreaks); } catch { }
        try { enLaNube = Convert.ToBoolean(wb.AutoSaveOn); } catch { }   // no existe en los Office antiguos
        try { compartido = Convert.ToBoolean(wb.MultiUserEditing); } catch { }
        dynamic ps = null; object orientacion = null, zoom = null, ancho = null, alto = null; bool terminado = false; string porQue = "";
        try
        {
            if (enLaNube || compartido)
                nota = " (con su página como estaba: el libro " + (enLaNube ? "tiene Autoguardado" : "es compartido") + " y el cambio de página se habría guardado en su nube o visto por los demás)";
            else
            {
                try
                {
                    ps = h.PageSetup; orientacion = ps.Orientation; zoom = ps.Zoom; ancho = ps.FitToPagesWide; alto = ps.FitToPagesTall;
                    cambiada = true;
                    ps.Orientation = 2; ps.Zoom = false; ps.FitToPagesWide = 1; ps.FitToPagesTall = false;
                }
                catch (Exception e) { if (Ocupado(e)) throw; nota = " (con su página como estaba: Excel no dejó ponerla en horizontal, quizá por no tener impresora)"; }
            }
            try { total = Convert.ToInt32(h.PageSetup.Pages.Count); } catch { }
            try
            {
                if (hasta > 0 && total > hasta) { h.ExportAsFixedFormat(0, ruta, From: 1, To: hasta); PaginasEnTotal = total; }
                else h.ExportAsFixedFormat(0, ruta);
            }
            catch (COMException e) { if (Ocupado(e)) throw; throw new Fallo("Excel no pudo sacar el PDF de la hoja «" + nombre + "»: " + Una(e.Message, 200)); }
            terminado = true;
        }
        catch (Exception e) { porQue = Explicar(e); throw; }
        finally
        {
            // Se deja como estaba, una cosa cada vez (si una no se deja, las demás sí), y se comprueba que volvió.
            bool devuelta = true;
            if (cambiada)
            {
                Insistir(delegate { ps.FitToPagesWide = ancho; });
                Insistir(delegate { ps.FitToPagesTall = alto; });
                Insistir(delegate { ps.Zoom = zoom; });
                Insistir(delegate { ps.Orientation = orientacion; });
                object o2 = null, z2 = null, a2 = null, l2 = null;
                devuelta = Insistir(delegate { o2 = ps.Orientation; z2 = ps.Zoom; a2 = ps.FitToPagesWide; l2 = ps.FitToPagesTall; })
                           && Igual(o2, orientacion) && Igual(z2, zoom) && (!Igual(zoom, false) || (Igual(a2, ancho) && Igual(l2, alto)));
                if (!devuelta)
                {
                    var mal = new List<string>();
                    if (o2 == null) mal.Add("sin poder leerla");
                    else
                    {
                        if (!Igual(o2, orientacion)) mal.Add(Igual(o2, 2) ? "en horizontal" : "en vertical");
                        if (!Igual(z2, zoom)) mal.Add(Igual(z2, false) ? "ajustada a una página de ancho" : "al " + Convert.ToString(z2, Inv) + " % de tamaño");
                        else if (Igual(zoom, false)) mal.Add("con otro ajuste de páginas");
                    }
                    quedo = " · NO PUDE DEVOLVER SU PÁGINA a como estaba: quedó " + string.Join(" y ", mal)
                            + ". Díselo en el DONE: se arregla en Excel, en Diseño de página";
                }
            }
            Insistir(delegate { if (Convert.ToBoolean(h.DisplayPageBreaks) != saltos) h.DisplayPageBreaks = saltos; });
            // `Saved` solo si su página volvió de verdad: ponerlo con la página cambiada taparía el cambio.
            if (devuelta) Insistir(delegate { wb.Saved = guardado; });
            // Si se sale por un error (Excel ocupado), lo que no volvió va EN el error: el de «ocupado» solo dice «repite».
            if (!terminado && quedo.Length > 0)
                throw new Fallo("Las fotos de la hoja «" + nombre + "» no salieron (" + (porQue == "ocupado" ? "Excel se ocupó a mitad: una celda en edición o un cuadro abierto" : porQue) + ")" + quedo + ".");
        }
        return "Fotos de la hoja «" + nombre + "» listas" + nota + (PaginasEnTotal > 0 ? " (tiene " + total + " páginas: salen las " + hasta + " primeras)" : "") + quedo + ".";
    }
    // Letra y fondo de una celda TAL COMO SE VEN (con el estilo de su tabla y el formato condicional: `DisplayFormat`).
    static int[] Colores(dynamic c)
    {
        dynamic df = c; try { df = c.DisplayFormat; } catch { }
        int letra = 0, fondo = 0xFFFFFF;
        try { letra = Convert.ToInt32(Convert.ToDouble(df.Font.Color)); } catch { }
        try { fondo = Convert.ToInt32(Convert.ToDouble(df.Interior.Color)); } catch { }
        return new int[] { letra, fondo };
    }
    // HECHOS DE DISEÑO DE UNA HOJA: «###», errores, gráficos que pisan datos, se montan o no tienen
    // título, encabezados sin relleno y letra que no se lee sobre su fondo. Con topes: 200 filas × 40 columnas de valores,
    // 1500 números mirados uno a uno, 300 celdas de colores (de las 60 primeras filas) y 20 gráficos.
    static string XlRevisar(Dictionary<string, object> o)
    {
        dynamic h = HojaDe(S(o, "hoja")); string nombre = T(h.Name); Hasta = DateTime.UtcNow.AddSeconds(20);
        string cabeza = "HECHOS DE DISEÑO de la hoja «" + nombre + "» (medidos por dentro de Excel, sin foto";
        dynamic u; try { u = h.UsedRange; } catch { return cabeza + "): es una hoja de gráfico, sin celdas que medir."; }
        int f0 = Convert.ToInt32(u.Row), c0 = Convert.ToInt32(u.Column), tf = Convert.ToInt32(u.Rows.Count), tc = Convert.ToInt32(u.Columns.Count);
        int nf = Math.Min(tf, 200), nc = Math.Min(tc, 40);
        var sb = new StringBuilder(cabeza + "; datos en " + Dir(u) + (nf < tf || nc < tc ? ", medidas sus " + nf + " primeras filas y " + nc + " columnas" : "") + "):");
        object bruto = u.Cells[1, 1].Resize[nf, nc].Value2; var m = bruto as object[,];
        var almohadillas = new List<string>(); var errores = new List<string>(); var bajos = new List<string>();
        int miradas = 0, medidas = 0, problemas = 0; string encabezado = "";
        for (int i = 0; i < nf; i++)
        {
            int textos = 0, sinRelleno = 0, primera = -1, ultima = -1;
            for (int j = 0; j < nc; j++)
            {
                object v = m != null ? m[m.GetLowerBound(0) + i, m.GetLowerBound(1) + j] : bruto;
                if (v == null || (v is string && ((string)v).Trim().Length == 0)) continue;
                string dir = Col(c0 + j) + (f0 + i);
                if (v is int) { errores.Add(dir + " " + ErrorDe((int)v)); continue; }
                if (Agotado()) continue;
                dynamic c = null;
                if (v is double && miradas < 1500)
                {
                    miradas++; c = h.Cells[f0 + i, c0 + j]; string tx = T(c.Text);
                    if (tx.Length > 0 && tx.Trim('#').Length == 0) almohadillas.Add(dir);
                }
                // Los encabezados: la primera fila (de las 10 de arriba) con dos o más textos y algún número debajo.
                bool cabecera = encabezado.Length == 0 && i < 10 && i + 1 < nf && v is string;
                if (i < 60 && medidas < 300 || cabecera)
                {
                    medidas++; if (c == null) c = h.Cells[f0 + i, c0 + j];
                    int[] col = Colores(c); double r = Contraste(col[0], col[1]);
                    if (r < 4.5) bajos.Add(dir + " (" + Hex(col[0]) + " sobre " + Hex(col[1]) + ": " + Num(r) + ":1)");
                    if (cabecera) { textos++; if (col[1] == 0xFFFFFF) sinRelleno++; if (primera < 0) primera = j; ultima = j; }
                }
            }
            if (encabezado.Length == 0 && i < 10 && i + 1 < nf && textos >= 2)
            {
                bool numeros = false;
                for (int j = 0; j < nc && !numeros; j++) numeros = (m != null ? m[m.GetLowerBound(0) + i + 1, m.GetLowerBound(1) + j] : null) is double;
                if (numeros) encabezado = sinRelleno == textos ? Col(c0 + primera) + (f0 + i) + ":" + Col(c0 + ultima) + (f0 + i) : "-";
            }
        }
        var graficos = new List<string>(); var cajas = new List<double[]>(); var quienes = new List<string>(); int ng = 0;
        try { ng = Convert.ToInt32(h.ChartObjects().Count); } catch { }
        for (int k = 1; k <= ng && k <= 20; k++)
        {
            try
            {
                dynamic co = h.ChartObjects(k); string titulo = "";
                try { if (Convert.ToBoolean(co.Chart.HasTitle)) titulo = T(co.Chart.ChartTitle.Text); } catch { }
                string quien = titulo.Length > 0 ? "«" + Una(titulo, 40) + "»" : "uno SIN TÍTULO";
                string zona = Dir(co.TopLeftCell) + ":" + Dir(co.BottomRightCell); int pisa = 0;
                try { pisa = Convert.ToInt32(App.WorksheetFunction.CountA(h.Range[zona])); } catch { }
                if (pisa > 0 || titulo.Length == 0) problemas++;
                graficos.Add(quien + " en " + zona + (pisa > 0 ? ": PISA " + Cuantas(pisa, "celda") + " con datos" : ""));
                cajas.Add(new double[] { Convert.ToDouble(co.Left), Convert.ToDouble(co.Top), Convert.ToDouble(co.Width), Convert.ToDouble(co.Height) });
                quienes.Add(quien);
            }
            catch { }
        }
        var montados = new List<string>();
        for (int a = 0; a < cajas.Count; a++) for (int b = a + 1; b < cajas.Count; b++)
            if (cajas[a][0] < cajas[b][0] + cajas[b][2] - 1 && cajas[b][0] < cajas[a][0] + cajas[a][2] - 1
                && cajas[a][1] < cajas[b][1] + cajas[b][3] - 1 && cajas[b][1] < cajas[a][1] + cajas[a][3] - 1)
                montados.Add(quienes[a] + " y " + quienes[b]);
        if (almohadillas.Count > 0) sb.Append("\n- «###» (la columna es estrecha para su número o su fecha): " + Lista(almohadillas, 8) + ".");
        if (errores.Count > 0) sb.Append("\n- Errores: " + Lista(errores, 8) + ".");
        if (graficos.Count > 0) sb.Append("\n- " + Cuantas(graficos.Count, "gráfico") + ": " + string.Join("; ", graficos) + ".");
        if (montados.Count > 0) sb.Append("\n- Gráficos montados uno sobre otro: " + Lista(montados, 4) + ".");
        if (encabezado.Length > 1) sb.Append("\n- Encabezados sin relleno: " + encabezado + ".");
        if (bajos.Count > 0) sb.Append("\n- Letra que cuesta leer sobre su fondo (contraste de menos de 4,5:1): " + Lista(bajos, 6) + ".");
        problemas += almohadillas.Count + errores.Count + montados.Count + bajos.Count + (encabezado.Length > 1 ? 1 : 0);
        if (problemas == 0) sb.Append("\n- En lo medido, sin «###», errores, gráficos que pisen datos ni letra que cueste leer.");
        if (Agotado()) sb.Append("\n(Se cortó a los 20 s: lo de arriba es lo que dio tiempo a medir.)");
        return sb.ToString();
    }
    static string Excel(Dictionary<string, object> o)
    {
        switch (S(o, "op"))
        {
            case "nuevo": Doc = App.Workbooks.Add(); return "Libro nuevo creado («" + T(Doc.Name) + "»).";
            case "abrir":
            {
                string ruta = Existente(o);
                foreach (dynamic w in App.Workbooks) if (string.Equals(T(w.FullName), ruta, StringComparison.OrdinalIgnoreCase)) { Doc = w; return "Ese libro ya estaba abierto: «" + T(w.Name) + "»."; }
                Doc = App.Workbooks.Open(ruta); return "Libro abierto: «" + T(Doc.Name) + "».";
            }
            case "celdas": return XlCeldas(o);
            case "leer": return XlLeer(o);
            case "formato": return XlFormato(o);
            case "grafico": return XlGrafico(o);
            case "hoja": return XlHoja(o);
            case "tabla": return XlTabla(o);
            case "ordenar": return XlOrdenar(o);
            case "borrar": { dynamic r = Rango(o, "rango", null); r.ClearContents(); Mostrar(r); return "Vaciado el contenido de " + Nombre(r) + "."; }
            case "ajustar": { dynamic r = Rango(o, "rango", ""); r.Columns.AutoFit(); Mostrar(r); return "Columnas de " + Nombre(r) + " ajustadas a su contenido."; }
            case "copiar_de": return XlCopiarDe(o);
            case "imagen": return XlImagen(o);
            case "ajustar_imagen": return XlAjustarImagen(o);
            case "guardar": return XlGuardar(o);
            case "fotos": return XlFotos(o);
            case "revisar": return XlRevisar(o);
        }
        throw new Fallo("operación desconocida en Excel: " + S(o, "op"));
    }
    static string XlEstado()
    {
        dynamic wb; try { wb = Libro(); } catch (Fallo f) { return f.Message; }
        var sb = new StringBuilder(); bool sinRuta = T(wb.Path).Length == 0;
        sb.Append("LIBRO «" + T(wb.Name) + "» · " + (sinRuta ? "todavía sin guardar en disco" : T(wb.FullName) + (Convert.ToBoolean(wb.Saved) ? " · guardado" : " · con cambios sin guardar")));
        try { if (Convert.ToBoolean(wb.ReadOnly)) sb.Append(" · SOLO LECTURA"); } catch { }
        dynamic activa = wb.ActiveSheet; string na = T(activa.Name); var nombres = new List<string>();
        foreach (dynamic h in wb.Sheets) { string n = T(h.Name); nombres.Add(n == na ? n + " (activa)" : n); }
        sb.Append("\nHojas: " + string.Join(", ", nombres));
        dynamic u;
        try { u = activa.UsedRange; } catch { sb.Append("\nLa hoja activa «" + na + "» es una hoja de gráfico."); return sb.ToString(); }
        int llenas = 0; try { llenas = Convert.ToInt32(App.WorksheetFunction.CountA(u)); } catch { }
        int graficos = 0, tablas = 0; try { graficos = Convert.ToInt32(activa.ChartObjects().Count); tablas = Convert.ToInt32(activa.ListObjects.Count); } catch { }
        string extra = (graficos > 0 ? " · " + graficos + " gráfico(s)" : "") + (tablas > 0 ? " · " + tablas + " tabla(s)" : "");
        // Sus imágenes, numeradas como las cuenta `ajustar_imagen`. El estado sale al final de CADA orden de Excel: se recorren
        // hasta 13 (con la 13.ª se sabe que hay más) y la celda, de las 12 que se enseñan.
        var donde = new List<string>(); var suyas = ImagenesDeLaHoja(activa, donde, 13, 12);
        string imagenes = suyas.Count == 0 ? "" : "\nImágenes de «" + na + "»:" + Numeradas(suyas, donde, 12, suyas.Count > 12);
        if (llenas == 0) { sb.Append("\nLa hoja «" + na + "» está vacía" + extra + "." + imagenes); return sb.ToString(); }
        sb.Append("\nHoja «" + na + "»: datos en " + Dir(u) + " (" + Cuantas(Convert.ToInt32(u.Rows.Count), "fila") + " × " + Cuantas(Convert.ToInt32(u.Columns.Count), "columna") + ")" + extra + "\n");
        sb.Append(Rejilla(u, false, 28, 12, 2800));
        sb.Append(imagenes);
        return sb.ToString();
    }

    // ══ WORD ═════════════════════════════════════════════════════════════
    static dynamic Documento()
    {
        if (Doc != null) return Doc;
        try { if (Convert.ToInt32(App.Documents.Count) > 0) { Doc = App.ActiveDocument; return Doc; } } catch (COMException) { }
        int protegidas = 0; try { protegidas = Convert.ToInt32(App.ProtectedViewWindows.Count); } catch { }
        throw new Fallo(protegidas > 0
            ? "El documento está en Vista protegida: pulsa «Habilitar edición» en su ventana y repite."
            : "Word está abierto pero sin ningún documento: empieza las operaciones con `nuevo` (documento en blanco) o con `abrir` (y su `ruta`).");
    }
    static int Estilo(string e)
    {
        e = Llano(e ?? "normal");
        if (e == "titulo" || e == "title") return -63;
        if (e == "subtitulo" || e == "subtitle") return -75;
        if (e == "titulo1" || e == "h1" || e == "heading1" || e == "encabezado1") return -2;
        if (e == "titulo2" || e == "h2" || e == "heading2" || e == "encabezado2") return -3;
        if (e == "titulo3" || e == "h3" || e == "heading3" || e == "encabezado3") return -4;
        if (e.StartsWith("listanum") || e == "numerada" || e == "numeros" || e == "listnumber") return -50;
        if (e.StartsWith("lista") || e.StartsWith("vinet") || e == "bullet" || e == "listbullet") return -49;
        if (e == "cita" || e == "quote") return -181;
        return -1;
    }
    // Un punto de inserción en un párrafo vacío al final del documento.
    static dynamic AlFinal(dynamic doc)
    {
        string ultimo = T(doc.Paragraphs[doc.Paragraphs.Count].Range.Text);
        if (ultimo.Trim('\r', '\n', '\a', '\f', '\v', ' ').Length > 0) doc.Content.InsertParagraphAfter();
        int fin = Convert.ToInt32(doc.Content.End) - 1;
        return doc.Range(fin, fin);
    }
    // Lo último que cambió, a la vista: con `false` se ve el FINAL de lo escrito (y, si cabe en la ventana, entero).
    // Lo llama cada operación que cambia un trozo (`AsomarDesde` si el rango pudo no crecer con lo que entró); las que
    // tocan todo el documento (`aplicar_diseno`, `formato` sin `buscar`) no, y las que solo miran (`fotos`, `revisar`) no
    // la tocan. Desplazar la vista no activa la ventana ni toca su selección, y si falla se ignora.
    // Lo que cambió es también adonde va la flecha de Atlas (`UltimoRango`, `PuntoDelDocumento`).
    static void Asomar(dynamic doc, dynamic r) { UltimoRango = r; try { doc.ActiveWindow.ScrollIntoView(r, false); } catch { } }
    // De `ini` hasta el final de lo que entró (`largo` caracteres, o hasta donde acabe `r` si llega más lejos), por su final.
    static void AsomarDesde(dynamic doc, dynamic r, int ini, int largo)
    {
        try
        {
            int fin = Math.Max(ini + Math.Max(0, largo), r == null ? 0 : Convert.ToInt32(r.End));
            fin = Math.Min(fin, Convert.ToInt32(doc.Content.End)); ini = Math.Max(0, Math.Min(ini, fin));
            Asomar(doc, doc.Range(ini, fin));
        }
        catch { }
    }
    static string Buscable(string t, string cual)
    {
        t = (t ?? "").Replace("\r", " ").Replace("\n", " ").Trim();
        if (t.Length == 0) throw new Fallo("Falta `" + cual + "`: el texto que hay que buscar.");
        if (t.Length > 250) t = t.Substring(0, 250);
        return t.Replace("^", "^^");
    }
    static bool Hallar(dynamic r, string texto, bool mayusculas)
    {
        dynamic f = r.Find; f.ClearFormatting();
        return Convert.ToBoolean(f.Execute(FindText: texto, MatchCase: mayusculas, MatchWholeWord: false, MatchWildcards: false, Forward: true, Wrap: 0));
    }
    static string WdEscribir(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); string texto = (S(o, "texto") ?? "").Replace("\r\n", "\n").Replace("\r", "\n");
        if (texto.Trim().Length == 0) throw new Fallo("`escribir` necesita `texto`.");
        string donde = Llano(S(o, "donde") ?? "final"), estilo = S(o, "estilo"); dynamic r; string sitio;
        if (donde == "cursor")
        {
            // Detrás de lo que el usuario tenga seleccionado: `TypeText` sustituiría su selección.
            dynamic sel = doc.ActiveWindow.Selection; sel.Collapse(0); sel.TypeText(texto.Replace("\n", "\r"));
            if (!string.IsNullOrEmpty(estilo)) sel.Style = Estilo(estilo);
            r = sel.Range; sitio = "donde estaba el cursor";
        }
        else if (donde == "inicio" || donde == "principio")
        {
            r = doc.Range(0, 0); r.InsertAfter(texto.Replace("\n", "\r") + "\r"); r.Style = Estilo(estilo); sitio = "al principio";
        }
        else
        {
            bool tras = !string.IsNullOrEmpty(S(o, "tras"));
            r = tras ? Tras(doc, S(o, "tras")) : AlFinal(doc); r.InsertAfter(texto.Replace("\n", "\r")); r.Style = Estilo(estilo);
            sitio = tras ? "tras el párrafo de «" + Una(S(o, "tras"), 40) + "»" : "al final";
        }
        Asomar(doc, r);
        return "Escrito " + sitio + (string.IsNullOrEmpty(estilo) ? "" : " (" + estilo + ")") + ": «" + Una(texto, 60) + "».";
    }
    static string WdTabla(Dictionary<string, object> o)
    {
        var filas = Filas(o); int nf = filas.Count, nc = 0;
        foreach (var f in filas) nc = Math.Max(nc, f.Count);
        if (nf == 0 || nc == 0) throw new Fallo("`tabla` necesita `filas`: una lista de filas, cada una con sus celdas.");
        if (nc > 63) throw new Fallo("Una tabla de Word admite como mucho 63 columnas.");
        dynamic doc = Documento(); string sitio; dynamic r = Sitio(doc, o, true, false, out sitio);
        var sb = new StringBuilder();
        for (int i = 0; i < nf; i++)
        {
            for (int j = 0; j < nc; j++) { if (j > 0) sb.Append('\t'); sb.Append(j < filas[i].Count ? Una(T(filas[i][j]), 2000) : ""); }
            if (i < nf - 1) sb.Append('\r');
        }
        r.InsertAfter(sb.ToString()); r.Style = -1;
        dynamic t = r.ConvertToTable(1, nf, nc);
        try { t.Borders.Enable = 1; } catch { }
        // Sin la sangría de primera línea del cuerpo: con el diseño APA va en Normal, y las celdas, que están en Normal,
        // la heredarían.
        try { t.Range.ParagraphFormat.FirstLineIndent = 0; } catch { }
        if (!Tiene(o, "encabezado") || B(o, "encabezado")) { try { t.Rows[1].Range.Font.Bold = 1; t.Rows[1].HeadingFormat = -1; } catch { } }
        Asomar(doc, t.Range);
        return "Tabla de " + Cuantas(nf, "fila") + " × " + Cuantas(nc, "columna") + " añadida " + sitio + ".";
    }
    // El texto de un documento por líneas. Una tabla sale por filas («a | b |»): en Word cada celda acaba en
    // retorno + campana, y la fila, en otra pareja igual.
    static List<string> Lineas(string todo, int tope)
    {
        var lineas = new List<string>();
        todo = (todo ?? "").Replace("\r\a\r\a", " |\r").Replace("\r\a", " | ").Replace("\a", "").Replace("\v", "\r").Replace("\f", "\r").Replace("\n", "\r");
        foreach (string l in todo.Split('\r')) { string u = Una(l, tope); if (u.Length > 0) lineas.Add(u); }
        return lineas;
    }
    static string WdLeer(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); bool sel = B(o, "seleccion"); string que; dynamic trozo = Trozo(doc, o, false, out que);
        string bruto = T(trozo.Text), t = string.Join("\n", Lineas(bruto, 100000));
        // `tope` lo acota Python (`normalizar`); aquí, por si llega otro: menos de 1 o NaN vale 12000, y un número que
        // no cabe en un entero no pasa de 200000.
        double td = D(o, "tope", 12000); if (!(td >= 1)) td = 12000; else if (td > 200000) td = 200000;
        // `desde`: el carácter desde el que sigue una lectura larga («caracteres 12.001-24.000 de 31.500»).
        double dd = D(o, "desde", 0); int desde = dd >= 1 && dd < 1e9 ? (int)dd : 0, total = t.Length; if (desde > total) desde = total;
        int tope = (int)td; t = t.Substring(desde); bool cortado = t.Length > tope; if (cortado) t = t.Substring(0, tope);
        if (B(o, "crudo"))
        {
            // Dónde estaba lo copiado y su huella: PASTE trae ESE trozo con su formato, no lo que el usuario tenga
            // seleccionado al pegar, y si cambió desde entonces no trae otra cosa (`WdCopiarDe`).
            Datos = new Dictionary<string, object> { { "texto", t }, { "total", total }, { "desde", desde }, { "documento", T(doc.Name) }, { "que", que },
                { "inicio", Convert.ToInt32(trozo.Start) }, { "fin", Convert.ToInt32(trozo.End) }, { "huella", Huella(bruto) } };
            return "Leído de «" + T(doc.Name) + "» " + que + ": caracteres " + (t.Length == 0 ? "0" : (desde + 1) + "-" + (desde + t.Length)) + " de " + total + ".";
        }
        return (sel ? "Lo seleccionado en «" : "Texto de «") + T(doc.Name) + "»" + (que.StartsWith("el p") || que.StartsWith("desde «") ? " (" + que + ")" : "")
            + (desde > 0 ? " desde el carácter " + (desde + 1) : "") + ":\n" + (t.Length == 0 ? "(vacío)" : t)
            + (cortado ? "\n… (sigue: son " + total + " caracteres; el resto, con `desde`: " + (desde + tope) + ")" : "");
    }
    // El trozo de un documento que se lee o se copia: lo seleccionado, el párrafo de `buscar` (hasta el de `hasta`) o todo.
    static dynamic Trozo(dynamic src, Dictionary<string, object> o, bool exigir, out string que)
    {
        if (B(o, "seleccion"))
        {
            dynamic rs = src.ActiveWindow.Selection.Range; que = "lo seleccionado";
            if (exigir && Convert.ToInt32(rs.End) - Convert.ToInt32(rs.Start) < 1) throw new Fallo("En «" + T(src.Name) + "» no hay nada seleccionado: di qué copiar con `buscar` (un trozo del texto), o sin él para copiarlo entero.");
            return rs;
        }
        if (string.IsNullOrEmpty(S(o, "buscar"))) { que = "todo su contenido"; return src.Content; }
        dynamic f = src.Content;
        if (!Hallar(f, Buscable(S(o, "buscar"), "buscar"), false)) throw new Fallo("En «" + T(src.Name) + "» no aparece «" + Una(S(o, "buscar"), 60) + "».");
        dynamic p = f.Paragraphs[1].Range; que = "el párrafo de «" + Una(S(o, "buscar"), 40) + "»";
        if (string.IsNullOrEmpty(S(o, "hasta"))) return p;
        dynamic g = src.Range(Convert.ToInt32(p.End) - 1, Convert.ToInt32(src.Content.End));
        if (!Hallar(g, Buscable(S(o, "hasta"), "hasta"), false)) throw new Fallo("En «" + T(src.Name) + "» no aparece, después de eso, «" + Una(S(o, "hasta"), 60) + "».");
        que = "desde «" + Una(S(o, "buscar"), 30) + "» hasta «" + Una(S(o, "hasta"), 30) + "»";
        return src.Range(Convert.ToInt32(p.Start), Convert.ToInt32(g.Paragraphs[1].Range.End));
    }
    // Un párrafo vacío NUEVO justo detrás del que contiene `tras` (PASTE «tras: …» en Word).
    static dynamic Tras(dynamic doc, string tras)
    {
        dynamic f = doc.Content;
        if (!Hallar(f, Buscable(tras, "tras"), false)) throw new Fallo("En «" + T(doc.Name) + "» no aparece «" + Una(tras, 60) + "»: no sé detrás de qué párrafo ponerlo.");
        dynamic p = f.Paragraphs[1].Range; p.InsertParagraphAfter();
        int fin = Convert.ToInt32(p.End) - 1; return doc.Range(fin, fin);
    }
    static string WdReemplazar(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); string buscar = Buscable(S(o, "buscar"), "buscar"), por = (S(o, "texto") ?? "").Replace("\r\n", "\r").Replace("\n", "\r");
        bool soloUna = Tiene(o, "todo") && !B(o, "todo"); dynamic r = doc.Content; int n = 0;
        while (n < 1000 && Hallar(r, buscar, B(o, "mayusculas")))
        {
            r.Text = por; n++; r.Collapse(0);
            if (soloUna) break;
        }
        if (n == 0) throw new Fallo("En «" + T(doc.Name) + "» no aparece «" + Una(S(o, "buscar"), 60) + "»: léelo (operación `leer`) y copia el texto tal como está.");
        // El último tramo reemplazado, a la vista: `r` quedó plegado justo detrás de él (un `Find` que no
        // encuentra nada no mueve el rango).
        try { int tras = Convert.ToInt32(r.End); AsomarDesde(doc, null, tras - por.Length, por.Length); } catch { }
        return "Reemplazado «" + Una(S(o, "buscar"), 40) + "» por «" + Una(por, 40) + "» " + n + (n == 1 ? " vez." : " veces.");
    }
    static dynamic OtroDocumento(dynamic doc, string origen, bool exacto)
    {
        var otros = new List<dynamic>(); var nombres = new List<string>(); string yo = T(doc.FullName);
        foreach (dynamic d in App.Documents) { if (T(d.FullName) == yo) continue; otros.Add(d); nombres.Add(T(d.Name)); }
        if (exacto && string.Equals(T(doc.Name), (origen ?? "").Trim(), StringComparison.OrdinalIgnoreCase))
            throw new Fallo("Lo copiado es de este mismo documento («" + T(doc.Name) + "»).");
        if (otros.Count == 0) throw new Fallo("No hay ningún otro documento de Word abierto del que copiar: ábrelo antes (operación `abrir` con su `ruta`).");
        if (exacto)
        {
            // PASTE: el documento de donde se COPIÓ, por su nombre exacto. Por parecido («Informe» dentro de
            // «Informe v2.docx») se cogería otro documento.
            foreach (dynamic d in otros) if (string.Equals(T(d.Name), (origen ?? "").Trim(), StringComparison.OrdinalIgnoreCase)) return d;
            throw new Fallo("«" + origen + "» ya no está abierto (los abiertos: " + string.Join(", ", nombres) + ").");
        }
        if (string.IsNullOrEmpty(origen))
        {
            if (otros.Count == 1) return otros[0];
            throw new Fallo("Hay varios documentos abiertos; di de cuál copiar en `origen`: " + string.Join(", ", nombres) + ".");
        }
        string q = Llano(Path.GetFileNameWithoutExtension(origen));
        foreach (dynamic d in otros) { string n = Llano(Path.GetFileNameWithoutExtension(T(d.Name))); if (n == q) return d; }
        foreach (dynamic d in otros) { string n = Llano(T(d.Name)); if (q.Length > 0 && (n.Contains(q) || q.Contains(Llano(Path.GetFileNameWithoutExtension(T(d.Name)))))) return d; }
        throw new Fallo("No hay ningún otro documento abierto que se llame «" + origen + "». Los abiertos: " + string.Join(", ", nombres) + ".");
    }
    // Una huella del texto de un trozo: si cambia, ya no es lo que se copió.
    static string Huella(string t)
    {
        t = t ?? ""; int h = 17;
        unchecked { foreach (char c in t) h = h * 31 + c; }
        return t.Length + "-" + h.ToString(Inv);
    }
    // Dónde va lo que se pega o se escribe en Word: tras el párrafo de `tras`, al principio, donde está el cursor o al
    // final. Un texto entra en el sitio exacto del cursor, DETRÁS de lo seleccionado (no lo sustituye); una tabla, en un
    // párrafo nuevo tras el del cursor. `entero`: lo que entra acaba en salto de párrafo, y al principio no hace falta uno.
    static dynamic Sitio(dynamic doc, Dictionary<string, object> o, bool tabla, bool entero, out string sitio)
    {
        string tras = S(o, "tras"), donde = Llano(S(o, "donde") ?? "final");
        if (!string.IsNullOrEmpty(tras)) { sitio = "tras el párrafo de «" + Una(tras, 40) + "»"; return Tras(doc, tras); }
        if (donde == "inicio" || donde == "principio")
        {
            if (!entero) doc.Range(0, 0).InsertParagraphBefore();
            sitio = "al principio"; return doc.Range(0, 0);
        }
        if (donde == "cursor")
        {
            dynamic c = doc.ActiveWindow.Selection.Range; c.Collapse(0);
            if (!tabla) { sitio = "donde tenía el cursor"; return c; }
            dynamic p = c.Paragraphs[1].Range; p.InsertParagraphAfter(); int fin = Convert.ToInt32(p.End) - 1;
            sitio = "en un párrafo nuevo tras el de su cursor"; return doc.Range(fin, fin);
        }
        sitio = "al final"; return AlFinal(doc);
    }
    static string WdCopiarDe(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); dynamic src = OtroDocumento(doc, S(o, "origen"), B(o, "exacto")); string que; dynamic rs;
        if (Tiene(o, "inicio") && Tiene(o, "fin"))
        {
            // PASTE dice dónde estaba lo copiado y su huella. Si cambió (o se cerró y se abrió otro con su nombre), falla, y
            // Python pega lo copiado: nunca otra cosa.
            int a = (int)D(o, "inicio", -1), b = (int)D(o, "fin", -1), tope = Convert.ToInt32(src.Content.End);
            if (a < 0 || b <= a || b > tope) throw new Fallo("En «" + T(src.Name) + "» ya no está lo que se copió (el documento cambió).");
            rs = src.Range(a, b); que = "lo que se copió";
            if (Huella(T(rs.Text)) != (S(o, "huella") ?? "")) throw new Fallo("En «" + T(src.Name) + "» lo que se copió cambió desde entonces.");
        }
        else rs = Trozo(src, o, true, out que);
        int letras = Convert.ToInt32(rs.End) - Convert.ToInt32(rs.Start); string sitio;
        dynamic r = Sitio(doc, o, false, T(rs.Text).EndsWith("\r"), out sitio);
        int ini = Convert.ToInt32(r.Start);
        r.FormattedText = rs.FormattedText;
        AsomarDesde(doc, r, ini, letras);           // hasta el final de lo pegado
        return "Copiado de «" + T(src.Name) + "» " + que + " (" + letras + " caracteres, con su formato) a «" + T(doc.Name) + "», " + sitio + ".";
    }
    static string WdFormato(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); var rangos = new List<dynamic>(); string buscar = S(o, "buscar");
        if (string.IsNullOrEmpty(buscar)) rangos.Add(doc.Content);
        else
        {
            dynamic r = doc.Content; string t = Buscable(buscar, "buscar");
            while (rangos.Count < 300 && Hallar(r, t, false)) { rangos.Add(r.Duplicate); r.Collapse(0); }
            if (rangos.Count == 0) throw new Fallo("En «" + T(doc.Name) + "» no aparece «" + Una(buscar, 60) + "».");
        }
        foreach (dynamic r in rangos)
        {
            if (Tiene(o, "negrita")) r.Font.Bold = B(o, "negrita") ? 1 : 0;
            if (Tiene(o, "cursiva")) r.Font.Italic = B(o, "cursiva") ? 1 : 0;
            if (Tiene(o, "subrayado")) r.Font.Underline = B(o, "subrayado") ? 1 : 0;
            if (Tiene(o, "tamano")) r.Font.Size = (float)D(o, "tamano", 11);
            if (Tiene(o, "fuente")) r.Font.Name = S(o, "fuente");
            if (Tiene(o, "color")) r.Font.Color = Color(S(o, "color"));
            if (B(o, "resaltado")) r.HighlightColorIndex = 7;
            if (Tiene(o, "estilo")) r.Style = Estilo(S(o, "estilo"));
            if (Tiene(o, "alinear"))
            {
                string a = Llano(S(o, "alinear"));
                r.ParagraphFormat.Alignment = a.StartsWith("cent") ? 1 : a.StartsWith("der") || a.StartsWith("rig") ? 2 : a.StartsWith("just") ? 3 : 0;
            }
        }
        // Un trozo (`buscar`): su última aparición, a la vista. Todo el documento: la vista se queda donde estaba.
        if (!string.IsNullOrEmpty(buscar)) Asomar(doc, rangos[rangos.Count - 1]);
        return "Formato aplicado " + (string.IsNullOrEmpty(buscar) ? "a todo el documento." : "a «" + Una(buscar, 40) + "» (" + rangos.Count + (rangos.Count == 1 ? " vez)." : " veces)."));
    }
    // EL DISEÑO DE ATLAS, DE UN GOLPE: cambia los ESTILOS integrados de Word (por su número, que
    // vale en cualquier idioma: Normal -1, Título -63, Subtítulo -75, Título 1-3 -2/-3/-4, Descripción -35), los márgenes
    // de todas sus secciones y el número de página. Todo el documento cambia a la vista, y lo que se escriba después ya
    // sale con el diseño. El plan lo pone Python (`plan_de_diseno`, desde el generador de Word del Agente 3). Lo que tenga
    // formato puesto a mano no cambia: un estilo no lo pisa (`revisar` lo cuenta). Lo que falle se dice, sin tumbar el resto.
    static void EstiloDeDiseno(dynamic st, Dictionary<string, object> e)
    {
        dynamic f = st.Font, pf = st.ParagraphFormat;
        if (Tiene(e, "fuente")) f.Name = S(e, "fuente");
        if (Tiene(e, "tamano")) f.Size = (float)D(e, "tamano", 11);
        if (Tiene(e, "color")) f.Color = Color(S(e, "color"));
        if (Tiene(e, "negrita")) f.Bold = B(e, "negrita") ? 1 : 0;
        if (Tiene(e, "cursiva")) f.Italic = B(e, "cursiva") ? 1 : 0;
        if (Tiene(e, "versalitas")) f.SmallCaps = B(e, "versalitas") ? 1 : 0;
        if (Tiene(e, "espaciado")) { try { f.Spacing = (float)D(e, "espaciado", 0); } catch { } }
        if (Tiene(e, "antes")) pf.SpaceBefore = (float)D(e, "antes", 0);
        if (Tiene(e, "despues")) pf.SpaceAfter = (float)D(e, "despues", 0);
        if (Tiene(e, "interlineado")) { pf.LineSpacingRule = 5; pf.LineSpacing = (float)(12 * D(e, "interlineado", 1.15)); }
        if (Tiene(e, "alinear"))
        {
            string a = Llano(S(e, "alinear"));
            pf.Alignment = a.StartsWith("cent") ? 1 : a.StartsWith("der") ? 2 : a.StartsWith("just") ? 3 : 0;
        }
        if (Tiene(e, "sangria")) pf.FirstLineIndent = (float)D(e, "sangria", 0);
        string adorno = S(e, "adorno") ?? "", tinta = S(e, "color_adorno") ?? "";
        if (adorno.Length == 0 || tinta.Length == 0) return;
        try
        {
            // La barra (a la izquierda) y el filete (debajo), del acento; la banda, el párrafo con fondo del principal.
            if (adorno == "banda") pf.Shading.BackgroundPatternColor = Color(tinta);
            else { dynamic borde = pf.Borders[adorno == "barra" ? -2 : -3]; borde.LineStyle = 1; borde.LineWidth = adorno == "barra" ? 36 : 6; borde.Color = Color(tinta); }
        }
        catch
        {
            // Sin la banda, una letra blanca no se leería: entonces la letra va del color de la banda.
            if (adorno == "banda") f.Color = Color(tinta);
        }
    }
    // El número de página donde lo pone el diseño, SOLO si ese pie (o ese encabezado) está vacío: el suyo no se pisa.
    static string NumeroDePagina(dynamic doc, string como)
    {
        bool arriba = como == "arriba"; dynamic s = doc.Sections[1];
        dynamic zona = arriba ? s.Headers[1] : s.Footers[1];
        int campos = 0; try { campos = Convert.ToInt32(zona.Range.Fields.Count); } catch { }
        if (Una(T(zona.Range.Text), 40).Length > 0 || campos > 0) return (arriba ? "el encabezado" : "el pie") + " ya tenía algo y no se tocó";
        dynamic r = zona.Range; r.Collapse(1);
        if (como == "x_de_y")
        {
            r.InsertAfter("Página "); r.Collapse(0); r.Fields.Add(r, 33);
            r = zona.Range; r.MoveEnd(1, -1); r.Collapse(0); r.InsertAfter(" de "); r.Collapse(0); r.Fields.Add(r, 26);
        }
        else r.Fields.Add(r, 33);
        zona.Range.ParagraphFormat.Alignment = como == "centro" ? 1 : 2;
        try { zona.Range.ParagraphFormat.FirstLineIndent = 0; } catch { }      // la sangría del cuerpo (APA), no aquí
        return como == "x_de_y" ? "«Página X de Y» en el pie" : arriba ? "el número de página arriba a la derecha"
            : "el número de página " + (como == "centro" ? "centrado" : "a la derecha") + " en el pie";
    }
    static string WdDiseno(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); object bruto;
        var plan = o.TryGetValue("plan_de_diseno", out bruto) ? bruto as Dictionary<string, object> : null;
        if (plan == null) throw new Fallo("`aplicar_diseno` necesita `diseno`: corporativo, moderno, elegante, minimalista, creativo o apa.");
        var puestos = new List<string>(); var fallos = new List<string>(); object lista; double sangria = 0;
        if (plan.TryGetValue("estilos", out lista) && lista is IEnumerable && !(lista is string))
            foreach (object x in (IEnumerable)lista)
            {
                var e = x as Dictionary<string, object>; if (e == null) continue;
                string cual = S(e, "nombre") ?? "?";
                if ((int)D(e, "numero", 0) == -1) sangria = D(e, "sangria", 0);
                try { EstiloDeDiseno(doc.Styles[(int)D(e, "numero", -1)], e); puestos.Add(cual); }
                catch (Exception ex) { fallos.Add("el estilo " + cual + " (" + Explicar(ex) + ")"); }
            }
        if (puestos.Count == 0) throw new Fallo("No se pudo cambiar ningún estilo de «" + T(doc.Name) + "»" + (fallos.Count > 0 ? ": " + string.Join("; ", fallos) : "") + ".");
        var pagina = new List<string>(); double margen = D(plan, "margen_cm", 0);
        if (margen > 0)
        {
            try
            {
                float puntos = (float)(margen * 28.3465);
                foreach (dynamic s in doc.Sections) { dynamic ps = s.PageSetup; ps.TopMargin = puntos; ps.BottomMargin = puntos; ps.LeftMargin = puntos; ps.RightMargin = puntos; }
                pagina.Add("márgenes de " + Num(margen) + " cm");
            }
            catch (Exception ex) { fallos.Add("los márgenes (" + Explicar(ex) + ")"); }
        }
        if (sangria > 0)
        {
            // La sangría de primera línea (APA) es del cuerpo y va en Normal: las celdas de las tablas, que están en Normal,
            // la heredarían.
            int tablas = 0;
            try { foreach (dynamic tb in doc.Tables) { tb.Range.ParagraphFormat.FirstLineIndent = 0; tablas++; } }
            catch (Exception ex) { fallos.Add("la sangría de las tablas (" + Explicar(ex) + ")"); }
            if (tablas > 0) pagina.Add("sin sangría en " + Cuantas(tablas, "tabla"));
        }
        string numero = S(plan, "numero") ?? "";
        if (numero.Length > 0)
        {
            try { pagina.Add(NumeroDePagina(doc, numero)); }
            catch (Exception ex) { fallos.Add("el número de página (" + Explicar(ex) + ")"); }
        }
        return "Diseño «" + (S(plan, "nombre") ?? "?") + "» de Atlas aplicado a todo «" + T(doc.Name) + "»: estilos " + Lista(puestos, 8)
            + (pagina.Count > 0 ? "; " + string.Join(", ", pagina) : "") + "."
            + (fallos.Count > 0 ? " No se pudo: " + string.Join("; ", fallos) + "." : "")
            + " Lo que tenga letra, tamaño o color puestos a mano no cambia: `revisar` te dice cuántos párrafos son.";
    }
    static string WdGuardar(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); string ruta = S(o, "ruta"), actual = T(doc.FullName);
        if (string.IsNullOrEmpty(ruta))
        {
            if (T(doc.Path).Length > 0) { doc.Save(); return "Documento guardado en " + actual + "."; }
            ruta = Libre(Ruta(Path.GetFileNameWithoutExtension(T(doc.Name)), ".docx"));
        }
        else ruta = Ruta(ruta, ".docx");
        ParaGuardar(ruta, actual, o);
        string ext = Path.GetExtension(ruta).ToLowerInvariant();
        if (ext == ".pdf")
        {
            bool limpio = Limpio(doc);      // el PDF es aparte: el .docx sigue como estaba (ver `Limpio`)
            try { doc.ExportAsFixedFormat(ruta, 17); } finally { DejarLimpio(doc, limpio); }
            return "Documento exportado a PDF en " + ruta + ".";
        }
        doc.SaveAs2(ruta, ext == ".doc" ? 0 : ext == ".rtf" ? 6 : ext == ".txt" ? 7 : ext == ".odt" ? 23 : 16);
        return "Documento guardado en " + ruta + ".";
    }
    // El ancho útil (entre márgenes) de la sección de un rango, en puntos; 0 si no se sabe.
    static double AnchoUtil(dynamic rango)
    {
        try { dynamic ps = rango.Sections[1].PageSetup; return Convert.ToDouble(ps.PageWidth) - Convert.ToDouble(ps.LeftMargin) - Convert.ToDouble(ps.RightMargin); }
        catch { return 0; }
    }
    // UNA IMAGEN EN WORD, DONDE TOCA: donde digan `donde` o `tras` (`Sitio`: sin tocar la selección del usuario), en su
    // propio párrafo, sin deformarla (`ancho`, `alto` o `ancho_pct`; sin ellos, como mucho el ancho útil, para que no se
    // salga de la página), alineada (centrada si no se dice), con su `pie` (InsertCaption: lo numera Word) y su
    // `ajuste` (el texto alrededor: ConvertToShape y WrapFormat.Type).
    static string WdImagen(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); string ruta = Existente(o), sitio;
        dynamic r = Sitio(doc, o, true, false, out sitio); dynamic img = doc.InlineShapes.AddPicture(ruta, false, true, r);
        Titular(img, ruta);
        double util = AnchoUtil(img.Range), w = Convert.ToDouble(img.Width), h = Convert.ToDouble(img.Height), pct = D(o, "ancho_pct", 0);
        double nuevo = pct > 0 && util > 0 ? util * Math.Min(pct, 100) / 100 : D(o, "ancho", 0);
        if (nuevo <= 0 && D(o, "alto", 0) > 0 && h > 0) nuevo = w * D(o, "alto", 0) / h;
        if (nuevo <= 0 && util > 0 && w > util) nuevo = util;
        if (nuevo > 0) Medir(img, nuevo);
        string a = Llano(S(o, "alinear") ?? "centro"); int al = a.StartsWith("izq") || a.StartsWith("lef") ? 0 : a.StartsWith("der") || a.StartsWith("rig") ? 2 : 1;
        img.Range.ParagraphFormat.Alignment = al;
        string medida = Num(Convert.ToDouble(img.Width)) + " × " + Num(Convert.ToDouble(img.Height)) + " pt" + (util > 0 ? ", " + Math.Round(100 * Convert.ToDouble(img.Width) / util) + " % del ancho útil" : "");
        string extra = string.IsNullOrEmpty(S(o, "pie")) ? "" : Pie(doc, img.Range, S(o, "pie"));
        // Lo último que puso, a la vista: la imagen y, si lo lleva, su pie, que va en el párrafo de debajo. Antes de
        // `Rodear`: una imagen que pasa a flotante deja de tener su rango.
        dynamic puesto = img.Range;
        if (extra.Length > 0)
        {
            try { dynamic debajo = Siguiente(img.Range.Paragraphs[1]); if (debajo != null) puesto = doc.Range(Convert.ToInt32(img.Range.Start), Convert.ToInt32(debajo.Range.End)); }
            catch { }
        }
        Asomar(doc, puesto);
        string ajuste = Llano(S(o, "ajuste") ?? "");
        if (ajuste.Length > 0 && ajuste != "enlinea") extra += Rodear(img, ajuste, al);
        return "Imagen " + Path.GetFileName(ruta) + " insertada " + sitio + " (" + medida + ")" + extra + ".";
    }
    // El pie de una imagen, numerado por Word («Figura 1: …» en su idioma: la etiqueta va por su número, wdCaptionFigure
    // = -1). Si InsertCaption no sale, un párrafo con el estilo de los pies («Descripción», wdStyleCaption = -35).
    static string Pie(dynamic doc, dynamic rango, string pie)
    {
        try { rango.InsertCaption(-1, ": " + pie, "", 1, false); return ", con su pie"; }
        catch
        {
            dynamic p = rango.Paragraphs[1].Range; p.InsertParagraphAfter();
            int fin = Convert.ToInt32(p.End) - 1; dynamic q = doc.Range(fin, fin); q.InsertAfter(pie); q.Style = -35;
            return ", con su pie (sin numerar)";
        }
    }
    // El texto alrededor de una imagen de Word: en línea va en su párrafo; las demás la hacen flotante (ConvertToShape)
    // con su WrapFormat.Type (cuadrado 0, estrecho 1, delante 3, arriba y abajo 4, detrás 5), a su lado de los márgenes.
    static string Rodear(dynamic img, string ajuste, int al)
    {
        string dicho; Rodeada(img, ajuste, al, out dicho); return dicho;
    }
    // Lo mismo, y devuelve la forma flotante en que quedó (`ajustar_imagen` la sigue tocando). Con
    // `al` menor que 0 no se lleva a ningún lado: se queda donde la deja Word.
    static dynamic Rodeada(dynamic img, string ajuste, int al, out string dicho)
    {
        int tipo = TipoDeAjuste(ajuste);
        if (tipo < 0) throw new Fallo("`ajuste` no es ninguno de estos: en_linea, cuadrado, estrecho, arriba_abajo, detras, delante.");
        dynamic s = img.ConvertToShape(); s.WrapFormat.Type = tipo;
        if (al >= 0) AlLado(s, al);
        dicho = tipo == 5 ? ", detrás del texto" : tipo == 3 ? ", delante del texto" : ", con el texto alrededor";
        return s;
    }
    static int TipoDeAjuste(string ajuste)
    {
        return ajuste.StartsWith("cuadr") ? 0 : ajuste.StartsWith("estrech") ? 1 : ajuste.StartsWith("delant") ? 3 : ajuste.StartsWith("arriba") ? 4 : ajuste.StartsWith("detr") ? 5 : -1;
    }
    // Una forma flotante a su lado de los márgenes: izquierda, derecha o centrada (wdShapeLeft, wdShapeRight, wdShapeCenter).
    static void AlLado(dynamic s, int al)
    {
        try { s.RelativeHorizontalPosition = 0; s.Left = al == 0 ? -999998 : al == 2 ? -999996 : -999995; } catch { }
    }
    // Las imágenes de un documento: «2 imágenes en línea (430 × 280 pt, 120 × 80 pt) · 1 imagen o
    // forma flotante». Con `medir`, cada una frente al ancho útil de la página (entre márgenes). "" si no hay ninguna.
    static string ImagenesDe(dynamic doc, bool medir)
    {
        int enLinea = 0, flotantes = 0; double util = 0;
        try { enLinea = Convert.ToInt32(doc.InlineShapes.Count); } catch { }
        try { flotantes = Convert.ToInt32(doc.Shapes.Count); } catch { }
        if (enLinea + flotantes == 0) return "";
        if (medir) { try { dynamic ps = doc.Sections[1].PageSetup; util = Convert.ToDouble(ps.PageWidth) - Convert.ToDouble(ps.LeftMargin) - Convert.ToDouble(ps.RightMargin); } catch { } }
        var medidas = new List<string>();
        for (int k = 1; k <= enLinea && k <= 8; k++)
        {
            try
            {
                dynamic s = doc.InlineShapes[k]; double w = Convert.ToDouble(s.Width), h = Convert.ToDouble(s.Height);
                medidas.Add(Num(w) + " × " + Num(h) + " pt" + (util > 0 ? ", " + Math.Round(100 * w / util) + " % del ancho útil" + (w > util + 1 ? ": SE SALE del margen" : "") : ""));
            }
            catch { }
        }
        string texto = enLinea == 0 ? "" : enLinea + (enLinea == 1 ? " imagen" : " imágenes") + " en línea" + (medidas.Count > 0 ? " (" + string.Join("; ", medidas) + (enLinea > medidas.Count ? "…" : "") + ")" : "");
        if (flotantes > 0) texto += (texto.Length > 0 ? " · " : "") + flotantes + (flotantes == 1 ? " imagen o forma flotante" : " imágenes o formas flotantes");
        // Y DEBAJO, NUMERADAS: «1 · portada.png · 430 × 280 pt · en línea», como las cuenta
        // `ajustar_imagen`. La línea de arriba no cambia: la leen `revisar` (HECHOS DE DISEÑO), el estado y el revisor de
        // diseño. Quien la pone en una línea la separa con `PartirImagenes`.
        var donde = new List<string>(); var vistas = ImagenesDeWord(doc, donde, 12);
        texto += Numeradas(vistas, donde, 12);
        if (enLinea + flotantes > vistas.Count) texto += "\n  … (y " + (enLinea + flotantes - vistas.Count) + " más)";
        return texto;
    }
    // La línea de `ImagenesDe` y, aparte, su lista numerada (con su salto delante).
    static string PartirImagenes(string imagenes, out string numeradas)
    {
        int corte = imagenes.IndexOf('\n'); numeradas = corte >= 0 ? imagenes.Substring(corte) : "";
        return corte >= 0 ? imagenes.Substring(0, corte) : imagenes;
    }
    // Las imágenes y formas de un Word, en el orden en que se numeran: las de en línea y después las flotantes.
    static List<object> ImagenesDeWord(dynamic doc, List<string> donde, int tope)
    {
        var l = new List<object>(); int a = 0, b = 0;
        try { a = Convert.ToInt32(doc.InlineShapes.Count); } catch { }
        try { b = Convert.ToInt32(doc.Shapes.Count); } catch { }
        for (int k = 1; k <= a && l.Count < tope; k++) { try { l.Add(doc.InlineShapes[k]); donde.Add("en línea"); } catch { } }
        for (int k = 1; k <= b && l.Count < tope; k++) { try { l.Add(doc.Shapes[k]); donde.Add("flotante"); } catch { } }
        return l;
    }
    static int FormasEn(dynamic doc)
    {
        int a = 0, b = 0;
        try { a = Convert.ToInt32(doc.InlineShapes.Count); } catch { }
        try { b = Convert.ToInt32(doc.Shapes.Count); } catch { }
        return a + b;
    }
    // Cómo la rodea el texto ahora (para volver a rodearla igual) y a qué lado está, si se puso con `AlLado` (-1 si no).
    static string AjusteDe(dynamic s)
    {
        int t = -1; try { t = Convert.ToInt32(s.WrapFormat.Type); } catch { }
        return t == 1 || t == 2 ? "estrecho" : t == 3 ? "delante" : t == 4 ? "arriba" : t == 5 ? "detras" : "cuadrado";
    }
    static int LadoDe(dynamic s)
    {
        double l = 0; try { l = Convert.ToDouble(s.Left); } catch { return -1; }
        return l == -999998 ? 0 : l == -999996 ? 2 : l == -999995 ? 1 : -1;
    }
    // ¿Está sola en su párrafo, como las pone `imagen`? Su texto en bruto es EXACTAMENTE la imagen y el fin de párrafo, y
    // el párrafo no ancla formas flotantes. Se mira ANTES de copiarla. No basta con que `Llano` quede vacío: un salto de
    // página o de sección (chr 12), de columna (chr 14) o la llamada de una nota al pie (chr 2) se borrarían con el párrafo,
    // y uno que ancla una flotante se la llevaría (`AlFinal` reutiliza el párrafo vacío que deja `ConvertToShape`).
    static bool SolaEnSuParrafo(dynamic doc, dynamic img)
    {
        try
        {
            dynamic p = img.Range.Paragraphs[1].Range; string t = T(p.Text);
            if (t.Length != 2 || t[1] != '\r' || Convert.ToInt32(p.InlineShapes.Count) != 1) return false;
            if (Convert.ToInt32(p.ShapeRange.Count) != 0) return false;
            return Convert.ToInt32(p.End) < Convert.ToInt32(doc.Content.End);
        }
        catch { return false; }
    }
    // Quita una imagen en línea de su sitio: con su párrafo si estaba sola en él (`SolaEnSuParrafo`, mirado antes de
    // copiarla, y otra vez aquí); si no, solo ella.
    static void QuitarDeSuSitio(dynamic img, bool conSuParrafo)
    {
        if (conSuParrafo)
        {
            dynamic p = img.Range.Paragraphs[1].Range;
            if (T(p.Text).Length == 2 && Convert.ToInt32(p.InlineShapes.Count) == 1) { p.Delete(); return; }
        }
        img.Range.Delete();
    }
    // Su pie: el párrafo de justo debajo, con el estilo de los pies (wdStyleCaption,
    // -35) o con el número que pone InsertCaption (un campo SEQ, wdFieldSequence = 12), como lo deja `Pie`. null si no.
    static dynamic PieDe(dynamic doc, dynamic img)
    {
        try
        {
            dynamic sig = img.Range.Paragraphs[1].Next(); if (sig == null) return null;
            dynamic r = sig.Range;
            if (T(r.Text).Trim().Length == 0 || Convert.ToInt32(r.InlineShapes.Count) > 0) return null;
            bool esPie = false;
            try { esPie = T(sig.Style.NameLocal) == T(doc.Styles[-35].NameLocal); } catch { }
            if (!esPie) { try { foreach (dynamic c in r.Fields) { if (Convert.ToInt32(c.Type) == 12) { esPie = true; break; } } } catch { } }
            return esPie ? sig : null;
        }
        catch { return null; }
    }
    // Word renumera los pies (sus campos SEQ) tras moverlos.
    static void Renumerar(dynamic doc)
    {
        try { foreach (dynamic c in doc.Fields) { try { if (Convert.ToInt32(c.Type) == 12) c.Update(); } catch { } } } catch { }
    }
    // Lleva su pie detrás de la imagen ya copiada (`nueva`) y quita el de antes, sin portapapeles: su texto con su
    // FormattedText (con su número) en un párrafo nuevo bajo ella, con el estilo y la alineación del suyo. Devuelve lo que
    // pasó, para el resultado: si no se pudo, que se quedó donde estaba.
    static string LlevarElPie(dynamic doc, dynamic nueva, dynamic pie)
    {
        int en;
        try { dynamic suyo = nueva.Range.Paragraphs[1].Range; suyo.InsertParagraphAfter(); en = Convert.ToInt32(suyo.End) - 1; }
        catch { return "; su pie no se pudo llevar y se quedó donde estaba"; }
        try
        {
            dynamic origen = pie.Range; int a = Convert.ToInt32(origen.Start), b = Convert.ToInt32(origen.End) - 1;
            doc.Range(en, en).FormattedText = doc.Range(a, b).FormattedText;
            dynamic nuevo = doc.Range(en, en).Paragraphs[1];
            try { nuevo.Style = pie.Style; } catch { }
            try { nuevo.Alignment = pie.Alignment; } catch { }
        }
        catch
        {
            try { dynamic vacio = doc.Range(en, en + 1); if (T(vacio.Text) == "\r") vacio.Delete(); } catch { }
            return "; su pie no se pudo llevar y se quedó donde estaba";
        }
        try
        {
            dynamic viejo = pie.Range;
            if (Convert.ToInt32(viejo.End) < Convert.ToInt32(doc.Content.End)) viejo.Delete();
            else { doc.Range(Convert.ToInt32(viejo.Start), Convert.ToInt32(viejo.End) - 1).Delete(); try { pie.Style = -1; } catch { } }
        }
        catch { Renumerar(doc); return ", con su pie (el de antes no se pudo quitar: mira que no quede repetido)"; }
        Renumerar(doc);
        return ", con su pie";
    }
    static string Lado(int al) { return al == 0 ? "a la izquierda" : al == 2 ? "a la derecha" : "centrada"; }
    // EN WORD: su tamaño (sin deformarla), `alinear`, `ajuste` (el texto alrededor, o `en_linea`),
    // `capa` (delante o detrás de las demás formas, si es flotante) y `donde`/`tras` para pasarla a otro párrafo. Sin
    // portapapeles: la de en línea se copia con su `FormattedText` al sitio nuevo y se borra la de antes. Una flotante cuelga
    // de un párrafo con su texto (copiar ese rango lo duplicaría entero): antes se pasa a en línea (`ConvertToInlineShape`),
    // se mueve igual y se vuelve a rodear con su ajuste. Va dentro del `UndoRecord` que abre la orden en Word (un Ctrl+Z la
    // deshace entera), y al final se comprueba que quedan las mismas imágenes y formas que antes.
    static string WdAjustarImagen(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); var donde = new List<string>(); var todas = ImagenesDeWord(doc, donde, int.MaxValue);
        int i = CualImagen(o, todas, donde, "en «" + T(doc.Name) + "»"), antes = FormasEn(doc);
        dynamic img = todas[i]; bool flota = donde[i] == "flotante"; string nombre = NombreDeImagen(img);
        string ajuste = Llano(S(o, "ajuste") ?? ""), tenia = flota ? AjusteDe(img) : "enlinea", queda = ajuste.Length > 0 ? ajuste : tenia;
        bool mover = Tiene(o, "donde") || Tiene(o, "tras");
        // Lo que no se puede hacer se dice ANTES de tocar nada.
        if (queda != "enlinea" && TipoDeAjuste(queda) < 0) throw new Fallo("`ajuste` no es ninguno de estos: en_linea, cuadrado, estrecho, arriba_abajo, detras, delante.");
        if (Tiene(o, "capa") && queda == "enlinea") throw new Fallo("Una imagen en línea va en su párrafo, ni delante ni detrás de nada: para eso dale también un `ajuste` (delante o detras del texto, o cuadrado).");
        int al = -1, lado = flota ? LadoDe(img) : -1;
        if (Tiene(o, "alinear")) { string a = Llano(S(o, "alinear")); al = a.StartsWith("izq") || a.StartsWith("lef") ? 0 : a.StartsWith("der") || a.StartsWith("rig") ? 2 : 1; }
        var cambios = new List<string>();
        // 1) Su tamaño, sin deformarla.
        double util = 0; try { util = AnchoUtil(flota ? img.Anchor : img.Range); } catch { }
        double w = Convert.ToDouble(img.Width), h = Convert.ToDouble(img.Height), pct = D(o, "ancho_pct", 0);
        double nuevo = pct > 0 && util > 0 ? util * Math.Min(pct, 100) / 100 : D(o, "ancho", 0);
        if (nuevo <= 0 && D(o, "alto", 0) > 0 && h > 0) nuevo = w * D(o, "alto", 0) / h;
        if (nuevo > 0)
        {
            Medir(img, nuevo);
            cambios.Add("a " + Medidas(img) + (util > 0 ? " (" + Math.Round(100 * Convert.ToDouble(img.Width) / util) + " % del ancho útil)" : ""));
        }
        // 2) A en línea (para moverla, o porque se pide).
        if (flota && (mover || queda == "enlinea"))
        {
            try { img = img.ConvertToInlineShape(); }
            catch { throw new Fallo("Esa forma flotante («" + nombre + "») no se deja pasar a en línea (un cuadro de texto o un gráfico): no se puede cambiar de párrafo ni poner en línea. Su tamaño, su `ajuste` y su `capa` sí."); }
            flota = false;
            if (queda == "enlinea") cambios.Add("en línea con el texto");
        }
        // 3) A otro párrafo: copia en el sitio nuevo (con su título) y fuera la de antes.
        if (mover)
        {
            int alineada = 1; try { alineada = Convert.ToInt32(img.Range.ParagraphFormat.Alignment); } catch { }
            // Lo de alrededor se mira ANTES de copiarla: si está sola en su párrafo y si debajo va su pie, que se mueve con ella.
            bool sola = SolaEnSuParrafo(doc, img); dynamic pie = PieDe(doc, img);
            string sitio; dynamic destino = Sitio(doc, o, true, false, out sitio); int ini = Convert.ToInt32(destino.Start);
            destino.FormattedText = img.Range.FormattedText;
            dynamic nueva = doc.Range(ini, ini + 1).InlineShapes[1];
            try { nueva.Title = T(img.Title); } catch { }
            string conPie = pie != null ? LlevarElPie(doc, nueva, pie) : "";
            QuitarDeSuSitio(img, sola); img = nueva;
            try { img.Range.ParagraphFormat.Alignment = al >= 0 ? al : lado >= 0 ? lado : alineada; } catch { }
            cambios.Add("movida " + sitio + conPie);
        }
        // 4) Cómo la rodea el texto y a qué lado va.
        if (!flota && queda != "enlinea")
        {
            string dicho; img = Rodeada(img, queda, al >= 0 ? al : lado, out dicho); flota = true;
            cambios.Add(dicho.TrimStart(',', ' ') + (al >= 0 ? ", " + Lado(al) : ""));
        }
        else if (flota)
        {
            if (ajuste.Length > 0 && ajuste != tenia) { img.WrapFormat.Type = TipoDeAjuste(ajuste); cambios.Add(ajuste.StartsWith("detr") ? "detrás del texto" : ajuste.StartsWith("delant") ? "delante del texto" : "con el texto alrededor"); }
            if (al >= 0) { AlLado(img, al); cambios.Add(Lado(al)); }
        }
        else if (al >= 0 && !mover) { img.Range.ParagraphFormat.Alignment = al; cambios.Add(Lado(al)); }
        else if (al >= 0) cambios.Add(Lado(al));
        if (flota) Capa(img, o, cambios);
        // 5) Ni una de más ni una de menos.
        int despues = FormasEn(doc);
        if (despues != antes) throw new Fallo("Al moverla, el documento quedó con " + despues + " imágenes o formas y tenía " + antes + ": revisa cómo quedó (Ctrl+Z deshace esta orden entera).");
        try { Asomar(doc, flota ? img.Anchor : img.Range); } catch { }
        return Ajustada(i + 1, nombre, cambios);
    }
    static string ColorDeWord(dynamic f)
    {
        int c;
        try { c = Convert.ToInt32(f.TextColor.RGB); } catch { try { c = Convert.ToInt32(f.Color); } catch { return "color ?"; } }
        if (c == -16777216) return "automático";
        if (c == 9999999 || c < 0 || c > 0xFFFFFF) return "colores mezclados";
        return Hex(c);
    }
    static string LetraDe(dynamic f)
    {
        string n = ""; double t = 0;
        try { n = T(f.Name); } catch { }
        try { t = Convert.ToDouble(f.Size); } catch { }
        return (n.Length > 0 ? n : "letras mezcladas") + " " + (t > 0 && t < 2000 ? Num(t) + " pt" : "tamaños mezclados") + " " + ColorDeWord(f);
    }
    static string Alineacion(dynamic p)
    {
        try { int a = Convert.ToInt32(p.Alignment); return a == 1 ? "centrado" : a == 2 ? "a la derecha" : a == 3 ? "justificado" : "a la izquierda"; }
        catch { return "alineación ?"; }
    }
    static dynamic Siguiente(dynamic p) { try { return p.Next(); } catch { return null; } }
    static readonly string[] Niveles = { "Título del documento (#)", "Apartados (##)", "Subapartados (###)" };
    // HECHOS DE DISEÑO DE UN WORD: por cada nivel de título y en el cuerpo, qué letras, tamaños,
    // colores y alineaciones hay y cuántas veces; las letras del documento; las imágenes frente al ancho útil; los párrafos
    // vacíos (el tramo más largo); y el formato puesto a mano. Hasta 400 párrafos (de uno en uno con `Next`: pedir el
    // número k cada vez recorre el documento desde el principio) y 20 s.
    static string WdRevisar(Dictionary<string, object> o)
    {
        dynamic doc = Documento(); Hasta = DateTime.UtcNow.AddSeconds(20);
        string estiloTitulo = ""; try { estiloTitulo = T(doc.Styles[-63].NameLocal); } catch { }
        var titulos = new SortedDictionary<int, Dictionary<string, int>>(); var cuerpo = new Dictionary<string, int>(); var letras = new Dictionary<string, int>();
        int total = Convert.ToInt32(doc.Paragraphs.Count), vistos = 0, vacios = 0, racha = 0, peor = 0, directo = 0; string anterior = "", trasDe = "";
        dynamic p = null; try { p = doc.Paragraphs[1]; } catch { }
        for (int k = 1; p != null && k <= 400 && !Agotado(); k++, p = Siguiente(p))
        {
            vistos = k;
            try
            {
                dynamic r = p.Range; string bruto = T(r.Text);
                if (bruto.IndexOf('\f') >= 0 || Convert.ToInt32(r.Tables.Count) > 0) { racha = 0; continue; }
                string texto = Una(bruto.Replace(' ', ' '), 50); int imagenes = Convert.ToInt32(r.InlineShapes.Count);
                if (imagenes > 0 && texto.Length <= 1) { racha = 0; continue; }
                if (texto.Length == 0) { vacios++; racha++; if (racha > peor) { peor = racha; trasDe = anterior; } continue; }
                racha = 0; anterior = texto;
                dynamic st = p.Style; int nivel = Convert.ToInt32(p.OutlineLevel);
                if (nivel >= 10 && k <= 4 && estiloTitulo.Length > 0 && T(st.NameLocal) == estiloTitulo) nivel = 0;
                // Sin la marca de párrafo: `p.Range` la incluye, y `formato` con `buscar` colorea el texto y no la marca. Con la
                // marca dentro, Word da la letra «mezclada» (Name "", Color sin definir).
                dynamic medido = r;
                if (bruto.Length > 1) { medido = r.Duplicate; medido.MoveEnd(1, -1); }
                dynamic f = medido.Font; string nombre = T(f.Name), letra = LetraDe(f);
                if (nombre.Length > 0) Contar(letras, nombre);
                if (nivel < 10)
                {
                    if (!titulos.ContainsKey(nivel)) titulos[nivel] = new Dictionary<string, int>();
                    Contar(titulos[nivel], letra + ", " + Alineacion(p));
                }
                else Contar(cuerpo, letra);
                try
                {
                    // La letra del estilo puede ser la del TEMA («+Cuerpo», «+Títulos»): esa no se compara por su nombre,
                    // o contaría como puesto a mano cada párrafo del documento.
                    dynamic ef = st.Font; string delEstilo = T(ef.Name);
                    if ((nombre.Length > 0 && !delEstilo.StartsWith("+") && nombre != delEstilo) || Math.Abs(Convert.ToDouble(f.Size) - Convert.ToDouble(ef.Size)) > 0.1
                        || ColorDeWord(f) != ColorDeWord(ef)) directo++;
                }
                catch { }
            }
            catch { }
        }
        var sb = new StringBuilder("HECHOS DE DISEÑO de «" + T(doc.Name) + "» (medidos por dentro de Word, sin foto; " + (vistos < total ? vistos + " de " + total : total.ToString()) + " párrafos):");
        foreach (KeyValuePair<int, Dictionary<string, int>> par in titulos)
        {
            string que = par.Key < Niveles.Length ? Niveles[par.Key] : "Títulos de nivel " + par.Key + " (" + new string('#', Math.Min(par.Key + 1, 5)) + ")";
            sb.Append("\n- " + que + ": " + Recuento(par.Value, 3) + (par.Value.Count > 1 ? " ← NO son todos iguales" : "") + ".");
        }
        if (titulos.Count == 0) sb.Append("\n- Ningún párrafo con estilo de título: los apartados no se distinguen del cuerpo por su estilo.");
        if (cuerpo.Count > 0) sb.Append("\n- Cuerpo: " + Recuento(cuerpo, 3) + ".");
        if (letras.Count > 0) sb.Append("\n- Letras del documento: " + Recuento(letras, 4) + (letras.Count > 2 ? " ← más de dos" : "") + ".");
        string numeradas, imagenesDelDoc = PartirImagenes(ImagenesDe(doc, true), out numeradas);
        if (imagenesDelDoc.Length > 0) sb.Append("\n- Imágenes: " + imagenesDelDoc + "." + numeradas);
        if (vacios > 0) sb.Append("\n- Párrafos vacíos: " + vacios + (peor > 1 ? " (el tramo más largo, " + peor + " seguidos" + (trasDe.Length > 0 ? " tras «" + trasDe + "»" : " al principio") + ")" : "") + ".");
        if (directo > 0) sb.Append("\n- Formato puesto a mano (letra, tamaño o color distintos de los de su estilo): " + Cuantas(directo, "párrafo") + ".");
        if (vistos < total) sb.Append("\n(Se midieron los " + vistos + " primeros párrafos" + (Agotado() ? ": se cortó a los 20 s" : "") + ".)");
        return sb.ToString();
    }
    static string Word(Dictionary<string, object> o)
    {
        switch (S(o, "op"))
        {
            case "nuevo": Doc = App.Documents.Add(); return "Documento nuevo creado («" + T(Doc.Name) + "»).";
            case "abrir":
            {
                string ruta = Existente(o);
                foreach (dynamic d in App.Documents) if (string.Equals(T(d.FullName), ruta, StringComparison.OrdinalIgnoreCase)) { Doc = d; return "Ese documento ya estaba abierto: «" + T(d.Name) + "»."; }
                Doc = App.Documents.Open(ruta); return "Documento abierto: «" + T(Doc.Name) + "».";
            }
            case "escribir": return WdEscribir(o);
            case "fotos":
            {
                // Una COPIA en PDF para mirar el diseño: ExportAsFixedFormat no cambia dónde está guardado.
                string ruta = S(o, "ruta"); if (string.IsNullOrEmpty(ruta)) throw new Fallo("`fotos` necesita su `ruta` (la pone el sistema).");
                // Como mucho `ultima_pagina` páginas: las que caben en las miniaturas, o hasta la última pedida
                // (wdExportFromTo = 3).
                dynamic doc = Documento(); int hasta = (int)D(o, "ultima_pagina", 0), paginas = 0; bool limpio = Limpio(doc);
                try
                {
                    try { paginas = Convert.ToInt32(doc.ComputeStatistics(2)); } catch { }
                    if (hasta > 0 && paginas > hasta) { doc.ExportAsFixedFormat(ruta, 17, false, 0, 3, 1, hasta); PaginasEnTotal = paginas; }
                    else doc.ExportAsFixedFormat(ruta, 17);
                }
                finally { DejarLimpio(doc, limpio); }       // una copia para mirar no deja «cambios sin guardar»
                return "Fotos de «" + T(doc.Name) + "» listas (" + paginas + " página(s)" + (PaginasEnTotal > 0 ? ": salen las " + hasta + " primeras" : "") + ").";
            }
            case "tabla": return WdTabla(o);
            case "leer": return WdLeer(o);
            case "reemplazar": return WdReemplazar(o);
            case "copiar_de": return WdCopiarDe(o);
            case "formato": return WdFormato(o);
            case "imagen": return WdImagen(o);
            case "ajustar_imagen": return WdAjustarImagen(o);
            case "salto":
            {
                // Y el final, a la vista: ahí sigue lo que se escriba.
                dynamic doc = Documento(); AlFinal(doc).InsertBreak(7);
                try { int fin = Convert.ToInt32(doc.Content.End) - 1; AsomarDesde(doc, null, fin, 0); } catch { }
                return "Salto de página insertado al final.";
            }
            case "guardar": return WdGuardar(o);
            case "revisar": return WdRevisar(o);
            case "aplicar_diseno": return WdDiseno(o);
        }
        throw new Fallo("operación desconocida en Word: " + S(o, "op"));
    }
    // LEER NO ENSUCIA EL DOCUMENTO. Contar sus páginas (`ComputeStatistics(2)`), exportarlo a PDF o pedir dónde cae un
    // rango en la pantalla (`GetPoint`) obliga a Word a repaginar, y repaginar pone `Saved` en falso. El estado diría
    // «con cambios sin guardar» justo después de `guardar`, y al cerrar Word preguntaría por cambios que no hay. Lo que
    // solo mira deja `Saved` como estaba, como `wb.Saved` en Excel.
    static bool Limpio(dynamic doc) { try { return Convert.ToBoolean(doc.Saved); } catch { return false; } }
    static void DejarLimpio(dynamic doc, bool limpio) { if (limpio) { try { doc.Saved = true; } catch { } } }
    static string WdEstado()
    {
        dynamic doc; try { doc = Documento(); } catch (Fallo f) { return f.Message; }
        var sb = new StringBuilder(); bool sinRuta = T(doc.Path).Length == 0; int palabras = 0, paginas = 0, tablas = 0;
        bool limpio = Limpio(doc);          // ANTES de contar: contar las páginas repagina (ver `Limpio`)
        try { palabras = Convert.ToInt32(doc.ComputeStatistics(0)); paginas = Convert.ToInt32(doc.ComputeStatistics(2)); tablas = Convert.ToInt32(doc.Tables.Count); } catch { }
        DejarLimpio(doc, limpio);
        sb.Append("DOCUMENTO «" + T(doc.Name) + "» · " + (sinRuta ? "todavía sin guardar en disco" : T(doc.FullName) + (limpio ? " · guardado" : " · con cambios sin guardar")));
        // Las imágenes se cuentan: un documento con solo una imagen no está vacío.
        // Y debajo de la cabecera, numeradas: con ellas se nombran en `ajustar_imagen`.
        string numeradas, imagenes = PartirImagenes(ImagenesDe(doc, false), out numeradas);
        sb.Append(" · " + paginas + " pág. · " + palabras + " palabras" + (tablas > 0 ? " · " + tablas + " tabla(s)" : "") + (imagenes.Length > 0 ? " · " + imagenes : ""));
        try { if (Convert.ToBoolean(doc.ReadOnly)) sb.Append(" · SOLO LECTURA"); } catch { }
        sb.Append(numeradas);
        int total = Convert.ToInt32(doc.Paragraphs.Count);
        if (palabras == 0 && tablas == 0) { sb.Append(imagenes.Length > 0 ? "\nNo tiene texto: solo las imágenes o formas de arriba." : "\nEl documento está vacío."); return sb.ToString(); }
        // Qué párrafos son título: se miran los primeros (su nivel de esquema; y el estilo «Título», que no lo tiene).
        var niveles = new Dictionary<string, int>(); string estiloTitulo = "";
        try { estiloTitulo = T(doc.Styles[-63].NameLocal); } catch { }
        for (int k = 1; k <= total && k <= 90; k++)
        {
            try
            {
                dynamic p = doc.Paragraphs[k]; int nivel = Convert.ToInt32(p.OutlineLevel);
                if (nivel >= 10 && k <= 4 && estiloTitulo.Length > 0 && T(p.Style.NameLocal) == estiloTitulo) nivel = 0;
                if (nivel < 10) { string clave = Una(T(p.Range.Text), 170); if (clave.Length > 0 && !niveles.ContainsKey(clave)) niveles[clave] = nivel; }
            }
            catch { }
        }
        sb.Append("\nSu contenido (# = título del documento, ## = apartado, ### = subapartado; «a | b |» = fila de una tabla):");
        var lineas = Lineas(T(doc.Content.Text), 170);
        for (int k = 0; k < lineas.Count; k++)
        {
            if (k == 32 && lineas.Count > 46) { sb.Append("\n  … (" + (lineas.Count - 44) + " líneas más: operación `leer` para verlo entero) …"); k = lineas.Count - 12; }
            int nivel; sb.Append("\n" + (niveles.TryGetValue(lineas[k], out nivel) ? new string('#', Math.Min(nivel + 1, 5)) + " " : "  ") + lineas[k]);
        }
        return sb.ToString();
    }

    // ══ POWERPOINT ═══════════════════════════════════════════════════════
    static dynamic Presentacion()
    {
        if (Doc != null) return Doc;
        int abiertas = 0; try { abiertas = Convert.ToInt32(App.Presentations.Count); } catch (COMException) { }
        if (abiertas > 0)
        {   // La activa; y si ninguna tiene la ventana delante (o no tiene ventana), la primera.
            try { Doc = App.ActivePresentation; } catch (COMException) { Doc = App.Presentations[1]; }
            return Doc;
        }
        throw new Fallo("PowerPoint está abierto pero sin ninguna presentación: empieza las operaciones con `nuevo` o con `abrir` (y su `ruta`).");
    }
    // LAS FOTOS Y EL PDF DE POWERPOINT, POR UNA COPIA. Llamado por automatización tardía (`dynamic`), el
    // ExportAsFixedFormat de PowerPoint contesta «Type mismatch». `SaveCopyAs` en PDF (ppSaveAsPDF = 32) sí enlaza, y es
    // una COPIA: no cambia dónde está guardada la presentación ni su nombre. Si esa versión no la hace, `SaveAs` en PDF,
    // que también la deja como estaba (PowerPoint no abre un PDF). Y `Saved` como estaba (ver `Limpio`): en PowerPoint es
    // un MsoTriState, así que se repone con -1 (msoTrue), no con `true`.
    static void PdfDePowerPoint(dynamic pres, string ruta)
    {
        bool limpio = Limpio(pres);
        try
        {
            try { pres.SaveCopyAs(ruta, 32); }
            catch (Exception e) { if (e is Fallo || Ocupado(e)) throw; pres.SaveAs(ruta, 32); }
        }
        finally { if (limpio) { try { pres.Saved = -1; } catch { } } }
    }
    // La diapositiva que se acaba de tocar, a la vista en su ventana: tras `diapositiva`, `texto` e `imagen` (también la
    // de fondo), como `Asomar` en Word y `Mostrar` en Excel. `GotoSlide` no activa la ventana, pero SÍ cambia la
    // diapositiva actual de la vista Normal: lo que el usuario tuviera seleccionado o a medio escribir en otra dejaría de
    // estarlo. Por eso, con formas o texto seleccionados (`Selection.Type` 2 y 3) o varias diapositivas marcadas, no se
    // mueve; si la selección no se puede leer, tampoco, y si falla, se ignora.
    // La diapositiva tocada es adonde va la flecha (`UltimaDiapo`), si es la que está a la vista.
    static void IrALaDiapositiva(dynamic pres, int n)
    {
        UltimaDiapo = n;
        try
        {
            dynamic ventana = pres.Windows[1], sel = ventana.Selection; int tipo = Convert.ToInt32(sel.Type);
            if (tipo == 2 || tipo == 3) return;
            if (tipo == 1 && Convert.ToInt32(sel.SlideRange.Count) > 1) return;
            ventana.View.GotoSlide(n);
        }
        catch { }
    }
    // Devuelve cuántos caracteres tenía el cuerpo. Con `anadir` (PASTE), lo nuevo va DETRÁS de lo que tenía, en un
    // párrafo aparte; sin él, lo sustituye (`texto`).
    static int Textos(dynamic s, string titulo, string texto, bool anadir)
    {
        bool conTitulo = false; try { conTitulo = Convert.ToInt32(s.Shapes.HasTitle) != 0; } catch { }
        string nombreDelTitulo = ""; if (conTitulo) { try { nombreDelTitulo = T(s.Shapes.Title.Name); } catch { } }
        if (titulo != null && conTitulo) s.Shapes.Title.TextFrame.TextRange.Text = titulo;
        if (texto == null) return 0;
        string cuerpo = texto.Replace("\r\n", "\r").Replace("\n", "\r");
        foreach (dynamic f in s.Shapes)
        {
            if (Convert.ToInt32(f.HasTextFrame) == 0 || T(f.Name) == nombreDelTitulo) continue;
            dynamic tr = f.TextFrame.TextRange; string habia = T(tr.Text);
            if (anadir && habia.Trim().Length > 0) tr.InsertAfter((habia.EndsWith("\r") ? "" : "\r") + cuerpo);
            else tr.Text = cuerpo;
            return habia.Trim().Length > 0 ? habia.Length : 0;
        }
        dynamic caja = s.Shapes.AddTextbox(1, 60, conTitulo ? 150 : 60, 600, 300); caja.TextFrame.TextRange.Text = cuerpo;
        return 0;
    }
    // Las imágenes de una diapositiva (las fotos, también la de un marcador de imagen), en el orden de sus formas: las mismas
    // que cuenta `PpEstado`.
    static List<object> ImagenesDeLaDiapositiva(dynamic s, List<string> donde, int tope)
    {
        var l = new List<object>(); int n = 0; try { n = Convert.ToInt32(s.Shapes.Count); } catch { }
        for (int k = 1; k <= n && l.Count < tope; k++)
        {
            try
            {
                dynamic f = s.Shapes[k]; int t = Convert.ToInt32(f.Type);
                if (t == 13 || (t == 14 && Convert.ToInt32(f.PlaceholderFormat.ContainedType) == 13)) { l.Add(f); donde.Add(""); }
            }
            catch { }
        }
        return l;
    }
    // EN POWERPOINT: en su `diapositiva` (o la que tiene a la vista), su tamaño (sin deformarla), su
    // `posicion` (como al ponerla: `Caja`, `Colocar` y `Fondo`), su `capa` y `a_diapositiva`. A OTRA diapositiva una forma no
    // pasa por dentro sin portapapeles: se pone otra vez desde su fichero (`ruta`), con el mismo recorte, tamaño, sitio y
    // capa, y se borra la de antes; solo si la puso Atlas desde ese fichero (su título). Sin `ruta`, o si no, se dice.
    static string PpAjustarImagen(Dictionary<string, object> o)
    {
        dynamic pres = Presentacion(); int total = Convert.ToInt32(pres.Slides.Count), n = (int)D(o, "diapositiva", 0), a = (int)D(o, "a_diapositiva", 0);
        if (total == 0) throw new Fallo("La presentación no tiene diapositivas.");
        if (n == 0) { try { n = Convert.ToInt32(pres.Windows[1].View.Slide.SlideIndex); } catch { n = 1; } }
        if (n < 1 || n > total) throw new Fallo("No hay diapositiva " + n + ": son " + total + ".");
        if (a != 0 && (a < 1 || a > total)) throw new Fallo("No hay diapositiva " + a + " a la que llevarla: son " + total + ".");
        dynamic s = pres.Slides[n]; var donde = new List<string>(); var todas = ImagenesDeLaDiapositiva(s, donde, int.MaxValue);
        int i = CualImagen(o, todas, donde, "en la diapositiva " + n); dynamic f = todas[i]; string nombre = NombreDeImagen(f);
        double W = Convert.ToDouble(pres.PageSetup.SlideWidth), H = Convert.ToDouble(pres.PageSetup.SlideHeight);
        var cambios = new List<string>(); int destino = n;
        if (a != 0 && a != n)
        {
            if (string.IsNullOrEmpty(S(o, "ruta")))
                throw new Fallo("Para llevarla a la diapositiva " + a + " hace falta su `ruta` en su PC (la que te dio IMAGE, o la de su fichero): por dentro, una forma solo pasa a otra diapositiva poniéndola otra vez, y sin su fichero haría falta su portapapeles, que no se toca.");
            string ruta = Existente(o); string titulo = ""; try { titulo = T(f.Title); } catch { }
            // SOLO UNA IMAGEN QUE PUSO ATLAS DESDE ESE FICHERO (su título), y antes de tocar nada: rehacerla desde `ruta` sin
            // compararlas podría borrar una foto del usuario, y aun con la ruta buena se pierden su borde, sus efectos, su
            // animación, su enlace y su texto alternativo. Las que pone `imagen` llevan «Atlas: <fichero>».
            if (!string.Equals(titulo.Trim(), "Atlas: " + Path.GetFileName(ruta), StringComparison.OrdinalIgnoreCase))
                throw new Fallo("La imagen " + (i + 1) + " («" + nombre + "») " + (titulo.StartsWith("Atlas: ") ? "la puso Atlas desde otro fichero, no desde «" + Path.GetFileName(ruta) + "»" : "no la puso Atlas")
                    + ": por dentro solo se puede llevar a otra diapositiva rehaciéndola desde su fichero, y perdería lo suyo (borde, efectos, animación, enlace). No se tocó nada. Moverla tal cual pasa por su portapapeles, que no se toca: díselo, o cámbiala en su diapositiva.");
            dynamic s2 = pres.Slides[a];
            dynamic g = s2.Shapes.AddPicture(ruta, 0, -1, 0, 0, -1, -1);
            try { dynamic pf = f.PictureFormat, pg = g.PictureFormat; pg.CropLeft = pf.CropLeft; pg.CropRight = pf.CropRight; pg.CropTop = pf.CropTop; pg.CropBottom = pf.CropBottom; } catch { }
            g.LockAspectRatio = 0; g.Left = f.Left; g.Top = f.Top; g.Width = f.Width; g.Height = f.Height;
            try { g.LockAspectRatio = -1; } catch { }
            try { if (Convert.ToInt32(f.ZOrderPosition) == 1) g.ZOrder(1); } catch { }
            if (titulo.Length > 0) { try { g.Title = titulo; } catch { } } else Titular(g, ruta);
            f.Delete(); f = g; s = s2; destino = a; cambios.Add("llevada a la diapositiva " + a + " (rehecha desde su fichero)");
        }
        string pos = Llano(S(o, "posicion") ?? "");
        double w = Convert.ToDouble(f.Width), h = Convert.ToDouble(f.Height), pct = D(o, "ancho_pct", 0);
        double nuevo = pct > 0 ? W * Math.Min(pct, 100) / 100 : D(o, "ancho", 0);
        if (nuevo <= 0 && D(o, "alto", 0) > 0 && h > 0) nuevo = w * D(o, "alto", 0) / h;
        if (pos.StartsWith("complet"))
        {
            // Desde su tamaño de origen y sin recortes, como al ponerla de fondo.
            try { dynamic pf = f.PictureFormat; pf.CropLeft = 0; pf.CropRight = 0; pf.CropTop = 0; pf.CropBottom = 0; f.LockAspectRatio = 0; f.ScaleHeight(1, -1); f.ScaleWidth(1, -1); } catch { }
            Fondo(f, W, H); cambios.Add("de fondo en toda la diapositiva (recortada al centro, detrás del texto)");
        }
        else
        {
            if (nuevo > 0) Medir(f, nuevo);
            int estrechados = pos.Length > 0 ? Colocar(pres, s, f, pos, nuevo <= 0) : 0;
            if (nuevo > 0 || pos.Length > 0)
                cambios.Add((pos.Length > 0 ? (pos.StartsWith("derech") ? "a la derecha" : pos.StartsWith("izq") ? "a la izquierda" : "centrada") + ", " : "a ") + Medidas(f)
                    + (estrechados == 1 ? "; un cuadro de texto se estrechó para no pisarla" : estrechados > 1 ? "; " + estrechados + " cuadros de texto se estrecharon para no pisarla" : ""));
        }
        Capa(f, o, cambios);
        IrALaDiapositiva(pres, destino);
        return Ajustada(i + 1, nombre, cambios);
    }
    static string Power(Dictionary<string, object> o)
    {
        switch (S(o, "op"))
        {
            case "nuevo": Doc = App.Presentations.Add(-1); return "Presentación nueva creada («" + T(Doc.Name) + "»).";
            case "abrir":
            {
                string ruta = Existente(o);
                foreach (dynamic p in App.Presentations) if (string.Equals(T(p.FullName), ruta, StringComparison.OrdinalIgnoreCase)) { Doc = p; return "Esa presentación ya estaba abierta: «" + T(p.Name) + "»."; }
                Doc = App.Presentations.Open(ruta); return "Presentación abierta: «" + T(Doc.Name) + "».";
            }
            case "fotos":
            {
                string ruta = S(o, "ruta"); if (string.IsNullOrEmpty(ruta)) throw new Fallo("`fotos` necesita su `ruta` (la pone el sistema).");
                dynamic pres = Presentacion(); PdfDePowerPoint(pres, ruta);        // una copia en PDF
                return "Fotos de «" + T(pres.Name) + "» listas (" + Convert.ToInt32(pres.Slides.Count) + " diapositiva(s)).";
            }
            case "diapositiva":
            {
                dynamic pres = Presentacion(); string titulo = S(o, "titulo"), texto = S(o, "texto"), d = Llano(S(o, "tipo") ?? "");
                int diseno = d.StartsWith("port") || d == "titulo" ? 1 : d.StartsWith("solo") ? 11 : d.StartsWith("blanc") || d.StartsWith("enblanc") ? 12 : d.StartsWith("dos") ? 3 : 2;
                dynamic s = pres.Slides.Add(Convert.ToInt32(pres.Slides.Count) + 1, diseno);
                Textos(s, titulo, texto, false);
                IrALaDiapositiva(pres, Convert.ToInt32(s.SlideIndex));
                return "Diapositiva " + T(s.SlideIndex) + " añadida" + (string.IsNullOrEmpty(titulo) ? "." : ": «" + Una(titulo, 60) + "».");
            }
            case "texto":
            {
                dynamic pres = Presentacion(); int n = (int)D(o, "diapositiva", 0), total = Convert.ToInt32(pres.Slides.Count);
                if (n < 1 || n > total) throw new Fallo("`texto` necesita `diapositiva`: su número, del 1 al " + total + ".");
                bool anadir = B(o, "anadir"); int habia = Textos(pres.Slides[n], S(o, "titulo"), S(o, "texto"), anadir);
                IrALaDiapositiva(pres, n);
                if (anadir && habia > 0) return "Añadido al texto de la diapositiva " + n + ", detrás de los " + habia + " caracteres que ya tenía.";
                return "Cambiado el texto de la diapositiva " + n + (habia > 0 ? " (tenía " + habia + " caracteres, que se sustituyeron)." : ".");
            }
            case "leer": return PpLeer(o);
            case "revisar": return PpRevisar(o);
            case "imagen": return PpImagen(o);
            case "ajustar_imagen": return PpAjustarImagen(o);
            case "guardar":
            {
                dynamic pres = Presentacion(); string ruta = S(o, "ruta"), actual = T(pres.FullName);
                if (string.IsNullOrEmpty(ruta))
                {
                    if (T(pres.Path).Length > 0) { pres.Save(); return "Presentación guardada en " + actual + "."; }
                    ruta = Libre(Ruta(Path.GetFileNameWithoutExtension(T(pres.Name)), ".pptx"));
                }
                else ruta = Ruta(ruta, ".pptx");
                ParaGuardar(ruta, actual, o);
                // El PDF es una copia (ver `PdfDePowerPoint`): la presentación sigue siendo la suya.
                if (Path.GetExtension(ruta).ToLowerInvariant() == ".pdf") { PdfDePowerPoint(pres, ruta); return "Presentación exportada a PDF en " + ruta + "."; }
                pres.SaveAs(ruta, 24);
                return "Presentación guardada en " + ruta + ".";
            }
        }
        throw new Fallo("operación desconocida en PowerPoint: " + S(o, "op"));
    }
    // UNA IMAGEN EN POWERPOINT: en su `diapositiva` (o la que está a la vista), sin deformarla y dentro de la diapositiva,
    // en su `posicion`: centro, derecha o izquierda
    // (la mitad, bajo el título; el texto que choque con ella se estrecha, como lo haría una persona), o completa (toda la
    // diapositiva, recortada al centro y al fondo, detrás del texto).
    static string PpImagen(Dictionary<string, object> o)
    {
        dynamic pres = Presentacion(); string ruta = Existente(o); int total = Convert.ToInt32(pres.Slides.Count), n = (int)D(o, "diapositiva", 0);
        if (total == 0) throw new Fallo("La presentación no tiene diapositivas: añade una con `diapositiva` antes.");
        if (n == 0) { try { n = Convert.ToInt32(pres.Windows[1].View.Slide.SlideIndex); } catch { n = total; } }
        if (n < 1 || n > total) throw new Fallo("No hay diapositiva " + n + ": son " + total + ".");
        dynamic s = pres.Slides[n]; double W = Convert.ToDouble(pres.PageSetup.SlideWidth), H = Convert.ToDouble(pres.PageSetup.SlideHeight);
        string pos = Llano(S(o, "posicion") ?? "centro"); bool completa = pos.StartsWith("complet");
        dynamic f = s.Shapes.AddPicture(ruta, 0, -1, 0, 0, -1, -1);
        Titular(f, ruta);
        double w = Convert.ToDouble(f.Width), h = Convert.ToDouble(f.Height);
        if (completa)
        {
            Fondo(f, W, H);
            IrALaDiapositiva(pres, n);
            return "Imagen " + Path.GetFileName(ruta) + " puesta de fondo en toda la diapositiva " + n + " (recortada al centro, detrás del texto).";
        }
        bool lado = pos.StartsWith("derech") || pos.StartsWith("izq");
        double[] caja = Caja(pres, s, pos);
        double pct = D(o, "ancho_pct", 0), nuevo = pct > 0 ? W * Math.Min(pct, 100) / 100 : D(o, "ancho", 0);
        if (nuevo <= 0 && D(o, "alto", 0) > 0) nuevo = w * D(o, "alto", 0) / h;
        if (nuevo <= 0) nuevo = Math.Min(w, Math.Min(caja[1], caja[3] * w / h));
        Medir(f, nuevo);
        double fw = Convert.ToDouble(f.Width), fh = Convert.ToDouble(f.Height);
        int estrechados = Colocar(pres, s, f, pos, false);
        IrALaDiapositiva(pres, n);
        return "Imagen " + Path.GetFileName(ruta) + " puesta en la diapositiva " + n + " (" + (lado ? "a la " + (pos.StartsWith("derech") ? "derecha" : "izquierda") : "centrada") + ", " + Num(fw) + " × " + Num(fh) + " pt"
            + (estrechados == 1 ? "; un cuadro de texto se estrechó para no pisarla" : estrechados > 1 ? "; " + estrechados + " cuadros de texto se estrecharon para no pisarla" : "") + ").";
    }
    // DÓNDE VA UNA IMAGEN EN UNA DIAPOSITIVA (la usan `PpImagen` y `ajustar_imagen`). Su caja, {x, ancho, y, alto}:
    // bajo el título, a 36 pt de los bordes; a un lado, la mitad.
    static double[] Caja(dynamic pres, dynamic s, string pos)
    {
        double W = Convert.ToDouble(pres.PageSetup.SlideWidth), H = Convert.ToDouble(pres.PageSetup.SlideHeight), m = 36, arriba = m;
        try { if (Convert.ToInt32(s.Shapes.HasTitle) != 0) { dynamic t = s.Shapes.Title; arriba = Convert.ToDouble(t.Top) + Convert.ToDouble(t.Height) + 12; } } catch { }
        bool lado = pos.StartsWith("derech") || pos.StartsWith("izq");
        return new double[] { pos.StartsWith("derech") ? W / 2 + m / 2 : m, lado ? W / 2 - 1.5 * m : W - 2 * m, arriba, H - arriba - m };
    }
    // La centra en su caja y, a un lado, estrecha el texto que choque con ella, como lo haría una persona. Con `encoger`, si no
    // cabe en su caja, antes la hace más pequeña (sin deformarla). Devuelve cuántos cuadros de texto se estrecharon.
    static int Colocar(dynamic pres, dynamic s, dynamic f, string pos, bool encoger)
    {
        double[] caja = Caja(pres, s, pos); double m = 36; string titulo = "";
        try { if (Convert.ToInt32(s.Shapes.HasTitle) != 0) titulo = T(s.Shapes.Title.Name); } catch { }
        bool lado = pos.StartsWith("derech") || pos.StartsWith("izq");
        double fw = Convert.ToDouble(f.Width), fh = Convert.ToDouble(f.Height);
        if (encoger && fw > 0 && fh > 0 && (fw > caja[1] + 0.5 || fh > caja[3] + 0.5))
        {
            Medir(f, Math.Min(caja[1], caja[3] * fw / fh)); fw = Convert.ToDouble(f.Width); fh = Convert.ToDouble(f.Height);
        }
        f.Left = (float)(caja[0] + Math.Max(0, (caja[1] - fw) / 2)); f.Top = (float)(caja[2] + Math.Max(0, (caja[3] - fh) / 2));
        int estrechados = 0;
        if (lado)
        {
            double x0 = Convert.ToDouble(f.Left), x1 = x0 + fw, y0 = Convert.ToDouble(f.Top), y1 = y0 + fh;
            foreach (dynamic c in s.Shapes)
            {
                try
                {
                    if (T(c.Name) == T(f.Name) || T(c.Name) == titulo || Convert.ToInt32(c.HasTextFrame) == 0) continue;
                    double cl = Convert.ToDouble(c.Left), cr = cl + Convert.ToDouble(c.Width), ct = Convert.ToDouble(c.Top), cb = ct + Convert.ToDouble(c.Height);
                    if (cr <= x0 || cl >= x1 || cb <= y0 || ct >= y1) continue;
                    if (pos.StartsWith("derech") && x0 - m / 2 - cl > 120) { c.Width = (float)(x0 - m / 2 - cl); estrechados++; }
                    else if (!pos.StartsWith("derech") && cr - (x1 + m / 2) > 120) { c.Left = (float)(x1 + m / 2); c.Width = (float)(cr - x1 - m / 2); estrechados++; }
                }
                catch { }
            }
        }
        return estrechados;
    }
    // De fondo: recortada al centro, en toda la diapositiva y detrás del texto. `f`, a su tamaño de origen y sin recortes.
    static void Fondo(dynamic f, double W, double H)
    {
        double w = Convert.ToDouble(f.Width), h = Convert.ToDouble(f.Height);
        double k = Math.Max(W / w, H / h), cx = (w * k - W) / 2 / k, cy = (h * k - H) / 2 / k;
        dynamic pf = f.PictureFormat; pf.CropLeft = (float)cx; pf.CropRight = (float)cx; pf.CropTop = (float)cy; pf.CropBottom = (float)cy;
        f.LockAspectRatio = 0; f.Left = 0; f.Top = 0; f.Width = (float)W; f.Height = (float)H; f.ZOrder(1);
    }
    // LEER UNA PRESENTACIÓN ENTERA: todo su texto; con `diapositiva`, solo esa. Con `crudo` (COPY), en `datos`.
    static string PpLeer(Dictionary<string, object> o)
    {
        dynamic pres = Presentacion(); int total = Convert.ToInt32(pres.Slides.Count), n = (int)D(o, "diapositiva", 0);
        if (n != 0 && (n < 1 || n > total)) throw new Fallo("No hay diapositiva " + n + ": son " + total + ".");
        var sb = new StringBuilder();
        for (int k = n > 0 ? n : 1; k <= (n > 0 ? n : total) && sb.Length < 200000; k++)
        {
            if (n == 0) sb.Append(sb.Length > 0 ? "\n\n" : "").Append("Diapositiva " + k + ":");
            foreach (dynamic f in pres.Slides[k].Shapes)
            {
                try
                {
                    if (Convert.ToInt32(f.HasTextFrame) == 0) continue;
                    string t = T(f.TextFrame.TextRange.Text).Replace("\r\n", "\n").Replace("\r", "\n").Replace("\v", "\n").Trim();
                    if (t.Length > 0) sb.Append(sb.Length > 0 ? "\n" : "").Append(t);
                }
                catch { }
            }
        }
        string todo = sb.ToString(); string que = n > 0 ? "la diapositiva " + n : "la presentación entera";
        if (B(o, "crudo"))
        {
            Datos = new Dictionary<string, object> { { "texto", todo }, { "diapositiva", n }, { "documento", T(pres.Name) }, { "que", que } };
            return "Leída " + que + " de «" + T(pres.Name) + "» (" + todo.Length + " caracteres).";
        }
        // Con el mismo tope que Word: sin él, una presentación larga serían hasta 200.000 caracteres en un solo turno
        // del modelo. `desde` sigue por donde se quedó.
        double td = D(o, "tope", 12000); if (!(td >= 1)) td = 12000; else if (td > 200000) td = 200000;
        double dd = D(o, "desde", 0); int desde = dd >= 1 && dd < 1e9 ? (int)dd : 0, letras = todo.Length; if (desde > letras) desde = letras;
        int tope = (int)td; string trozo = todo.Substring(desde); bool cortado = trozo.Length > tope; if (cortado) trozo = trozo.Substring(0, tope);
        return "Texto de " + que + " de «" + T(pres.Name) + "»" + (desde > 0 ? " desde el carácter " + (desde + 1) : "") + ":\n"
            + (trozo.Length == 0 ? "(sin texto)" : trozo) + (cortado ? "\n… (sigue: son " + letras + " caracteres; el resto, con `desde`: " + (desde + tope) + ")" : "");
    }
    static string PpEstado(int tope)
    {
        dynamic pres; try { pres = Presentacion(); } catch (Fallo f) { return f.Message; }
        var sb = new StringBuilder(); int total = Convert.ToInt32(pres.Slides.Count); bool sinRuta = T(pres.Path).Length == 0;
        sb.Append("PRESENTACIÓN «" + T(pres.Name) + "» · " + (sinRuta ? "todavía sin guardar en disco" : T(pres.FullName)) + " · " + total + " diapositiva(s)");
        for (int k = 1; k <= total && k <= tope; k++)
        {
            dynamic s = pres.Slides[k]; var trozos = new List<string>(); int imagenes = 0, graficos = 0, tablas = 0; var suyas = new List<string>();
            foreach (dynamic f in s.Shapes)
            {
                try { if (Convert.ToInt32(f.HasTextFrame) != 0) { string t = Una(T(f.TextFrame.TextRange.Text), 110); if (t.Length > 0) trozos.Add(t); } } catch { }
                // LO QUE NO ES TEXTO TAMBIÉN SE VE: una diapositiva con solo una imagen no se da por vacía.
                try
                {
                    if (Convert.ToInt32(f.HasTable) != 0) tablas++;
                    else if (Convert.ToInt32(f.HasChart) != 0) graficos++;
                    else
                    {
                        int tipo = Convert.ToInt32(f.Type);
                        if (tipo == 13 || (tipo == 14 && Convert.ToInt32(f.PlaceholderFormat.ContainedType) == 13))
                        {
                            imagenes++;
                            // Numeradas como las cuenta `ajustar_imagen`.
                            if (suyas.Count < 6) { try { suyas.Add(imagenes + " · " + NombreDeImagen(f) + " · " + Medidas(f)); } catch { } }
                        }
                    }
                }
                catch { }
            }
            string marcas = (imagenes > 0 ? " [imagen" + (imagenes > 1 ? " ×" + imagenes : "") + "]" : "")
                + (graficos > 0 ? " [gráfico" + (graficos > 1 ? " ×" + graficos : "") + "]" : "") + (tablas > 0 ? " [tabla" + (tablas > 1 ? " ×" + tablas : "") + "]" : "");
            sb.Append("\n" + k + ". " + (trozos.Count > 0 ? string.Join(" — ", trozos.GetRange(0, Math.Min(3, trozos.Count))) + marcas
                : marcas.Length > 0 ? marcas.Substring(1) : "(sin texto)"));
            if (suyas.Count > 0) sb.Append("\n   imágenes: " + string.Join("; ", suyas) + (imagenes > suyas.Count ? "; …" : ""));
        }
        if (total > tope) sb.Append("\n… (y " + (total - tope) + " más)");
        return sb.ToString();
    }
    // HECHOS DE DISEÑO DE UNA PRESENTACIÓN: texto que se sale de su caja (`BoundHeight` del texto
    // frente al alto de la caja sin sus márgenes), letra de menos de 14 pt, más de 6 líneas, formas que se salen de la
    // diapositiva, diapositivas sin cuerpo (menos la portada y las de solo título, que son así) y cuadros vacíos. Hasta 60
    // diapositivas, 40 formas en cada una y 20 s. El pie, la fecha y el número de diapositiva no cuentan como letra pequeña.
    static string PpRevisar(Dictionary<string, object> o)
    {
        dynamic pres = Presentacion(); Hasta = DateTime.UtcNow.AddSeconds(20);
        double ancho = 960, alto = 540; try { ancho = Convert.ToDouble(pres.PageSetup.SlideWidth); alto = Convert.ToDouble(pres.PageSetup.SlideHeight); } catch { }
        int total = Convert.ToInt32(pres.Slides.Count), vistas = 0;
        var desbordes = new List<string>(); var pequenas = new List<string>(); var fuera = new List<string>(); var largas = new List<string>();
        var sinCuerpo = new List<string>(); var vacios = new List<string>(); var letras = new Dictionary<string, int>();
        for (int k = 1; k <= total && k <= 60 && !Agotado(); k++)
        {
            vistas = k; dynamic s = pres.Slides[k]; bool cuerpo = false; string titulo = ""; int diseno = 0, nf = 0; double menor = 0;
            try { diseno = Convert.ToInt32(s.Layout); } catch { }
            try { if (Convert.ToInt32(s.Shapes.HasTitle) != 0) titulo = T(s.Shapes.Title.Name); } catch { }
            try { nf = Convert.ToInt32(s.Shapes.Count); } catch { }
            for (int j = 1; j <= nf && j <= 40; j++)
            {
                try
                {
                    dynamic f = s.Shapes[j]; string nombre = T(f.Name); bool esTitulo = titulo.Length > 0 && nombre == titulo;
                    double x = Convert.ToDouble(f.Left), y = Convert.ToDouble(f.Top), w = Convert.ToDouble(f.Width), h = Convert.ToDouble(f.Height);
                    string lado = x < -2 ? "por la izquierda" : y < -2 ? "por arriba" : x + w > ancho + 2 ? "por la derecha" : y + h > alto + 2 ? "por abajo" : "";
                    if (lado.Length > 0) fuera.Add(k + " («" + Una(nombre, 30) + "», " + lado + ")");
                    int marcador = 0; try { if (Convert.ToInt32(f.Type) == 14) marcador = Convert.ToInt32(f.PlaceholderFormat.Type); } catch { }
                    if (marcador == 13 || marcador == 15 || marcador == 16) continue;      // número, pie y fecha
                    if (Convert.ToInt32(f.HasTextFrame) == 0) { if (!esTitulo) cuerpo = true; continue; }
                    dynamic marco = f.TextFrame; dynamic tr = marco.TextRange;
                    if (T(tr.Text).Trim().Length == 0) { if (marcador != 0 && !esTitulo) vacios.Add(k.ToString()); continue; }
                    if (!esTitulo) cuerpo = true;
                    double altoDelTexto = Convert.ToDouble(tr.BoundHeight), caja = h - Convert.ToDouble(marco.MarginTop) - Convert.ToDouble(marco.MarginBottom);
                    if (altoDelTexto > caja + 2) desbordes.Add(k + " («" + Una(nombre, 30) + "»: " + Num(altoDelTexto) + " pt de texto en " + Num(caja) + " pt de caja)");
                    try { int lineas = Convert.ToInt32(tr.Lines().Count); if (!esTitulo && lineas > 6) largas.Add(k + " (" + lineas + " líneas)"); } catch { }
                    int trozos = 0; try { trozos = Convert.ToInt32(tr.Runs().Count); } catch { }
                    for (int q = 1; q <= trozos && q <= 30; q++)
                    {
                        try
                        {
                            dynamic trozo = tr.Runs(q, 1); if (T(trozo.Text).Trim().Length == 0) continue;
                            double t = Convert.ToDouble(trozo.Font.Size); string letra = T(trozo.Font.Name);
                            if (letra.Length > 0) Contar(letras, letra);
                            if (t > 0 && (menor == 0 || t < menor)) menor = t;
                        }
                        catch { }
                    }
                }
                catch { }
            }
            if (menor > 0 && menor < 14) pequenas.Add(k + " (" + Num(menor) + " pt)");
            if (!cuerpo && diseno != 1 && diseno != 11) sinCuerpo.Add(k.ToString());
        }
        var sb = new StringBuilder("HECHOS DE DISEÑO de «" + T(pres.Name) + "» (medidos por dentro de PowerPoint, sin foto; " + (vistas < total ? vistas + " de " + total : total.ToString())
            + " diapositiva(s) de " + Num(ancho) + " × " + Num(alto) + " pt):");
        int antes = sb.Length;
        if (desbordes.Count > 0) sb.Append("\n- Texto que se sale de su caja: " + Lista(desbordes, 6) + ".");
        if (pequenas.Count > 0) sb.Append("\n- Letra de menos de 14 pt: " + Lista(pequenas, 8) + ".");
        if (largas.Count > 0) sb.Append("\n- Más de 6 líneas: " + Lista(largas, 8) + ".");
        if (fuera.Count > 0) sb.Append("\n- Formas que se salen de la diapositiva: " + Lista(fuera, 6) + ".");
        if (sinCuerpo.Count > 0) sb.Append("\n- Sin cuerpo (solo el título, o nada): " + Lista(sinCuerpo, 12) + ".");
        if (vacios.Count > 0) sb.Append("\n- Cuadros vacíos (al editar se ven como «Haga clic para agregar…»): " + Lista(vacios, 12) + ".");
        if (sb.Length == antes) sb.Append("\n- Sin texto que se salga, letra pequeña, formas fuera ni diapositivas sin cuerpo.");
        if (letras.Count > 0) sb.Append("\n- Letras: " + Recuento(letras, 4) + (letras.Count > 2 ? " ← más de dos" : "") + ".");
        if (vistas < total) sb.Append("\n(Se midieron las " + vistas + " primeras" + (Agotado() ? ": se cortó a los 20 s" : "") + ".)");
        return sb.ToString();
    }

    static string Explicar(Exception e)
    {
        while (e.InnerException != null && !(e is Fallo)) e = e.InnerException;
        if (e is Fallo) return e.Message;
        if (Ocupado(e)) return "ocupado";
        var c = e as COMException;
        if (c != null) return "el programa lo rechazó: " + Una(c.Message, 240);
        return e.GetType().Name + ": " + Una(e.Message, 240);
    }

    // ── EL VIGÍA DEL FOCO MIENTRAS TRABAJA ────────────────────────────────────────────────────
    // Si Python lo pide (`vigilar`), un hilo de fondo mira el foco mientras dura la orden: si una ventana de Atlas se pone
    // delante sola mientras el usuario estaba en otra, le devuelve la suya. Como el `Vigia` del ayudante general: con
    // tiento mientras la orden corre (tras 250 ms de robo, cada 900 ms como poco y cinco veces como mucho EN TODA LA
    // ORDEN, no por robo: pelearse por el foco atasca la orden), y al acabar insiste hasta 1,5 s.
    // SOLO LO DE ATLAS. Es un robo la ventana que maneja Atlas (`ventana`) o lo que cuelga de ella (`EsDeElla`); y, si la
    // orden crea o abre un documento (`nuevo`, `abrir`), una ventana de ese Office que no estaba al empezar, salvo que el
    // usuario acabe de abrir algo (`abre`: un clic, o Intro en una carpeta o en el escritorio, en los 3 s de antes). Otra
    // ventana de ese Office es SUYA y se le sigue (`suyo`), sin pelear: Word, Excel y PowerPoint abren todo en un solo
    // proceso, y con Office ocupado un documento abierto con doble clic tarda en salir más de 600 ms.
    // Del teclado, solo cuenta Intro en una carpeta: lo que se escribe en otra ventana no abre nada.
    // NUNCA CONTRA EL USUARIO. No es un robo si la pidió: Alt (sin Ctrl: Ctrl con Alt es AltGr, con el que se escriben
    // la @, la \, las llaves o los corchetes en los teclados español y latinoamericano, y Windows también lo marca como
    // Alt) o la tecla Windows en los 600 ms de antes; un clic en esos 600 ms que cayó en ella o en la barra de tareas
    // (`ClicEn`, con lo que había bajo el ratón AL PULSAR, `bajoElClic`: Office puede tapar después el punto donde se
    // pulsó); o si lo de delante venía de un paso del sistema (la barra de tareas, Inicio, Alt+Tab, la ventana de paso del
    // Explorador: `PasoDelSistema`). Si se pone a usarla en mitad de un robo, se deja: ya es suya. Si al empezar lo de
    // delante es la ventana de Atlas, no se vigila. Se devuelve uniéndose a la cola de entrada de lo de delante (como
    // `Poner`) y SIN pulsar ninguna tecla: no genera entrada que pase por del usuario. Nada de COM en el hilo. Lo que no
    // pudo devolver lo dice (`sin_devolver`, con la hora en que acabó, `fin_ms_utc`) y Python se lo pide al ayudante
    // general (`devolver`, con `si_delante` y `si_nada_suyo_desde`).
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern bool AttachThreadInput(uint a, uint b, bool unir);
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int vk);
    [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint acceso, bool heredar, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool QueryFullProcessImageName(IntPtr p, uint f, StringBuilder s, ref int n);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("user32.dll")] static extern bool GetCursorPos(out POINT p);
    [DllImport("user32.dll")] static extern bool EnumWindows(Enum f, IntPtr l);
    [StructLayout(LayoutKind.Sequential)] struct LASTINPUTINFO { public uint cb, t; }
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO l);
    static uint PidDe(IntPtr h) { uint pid; GetWindowThreadProcessId(h, out pid); return pid; }
    static bool Abajo(int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; }
    // Un reloj que no salta si cambian la hora de la PC (los 600, 900 y 1.500 ms se miden con él).
    static readonly System.Diagnostics.Stopwatch Reloj = System.Diagnostics.Stopwatch.StartNew();
    static long Ms() { return Reloj.ElapsedMilliseconds; }
    // Los programas del sistema, los mismos que `DelSistema` en el ayudante general.
    static readonly string[] DelSistema = { "explorer", "shellexperiencehost", "startmenuexperiencehost", "searchhost",
        "searchapp", "textinputhost", "lockapp", "logonui", "dwm", "taskmgr", "consent" };
    static string ProgramaDe(uint pid)
    {
        IntPtr p = OpenProcess(0x1000, false, pid);         // PROCESS_QUERY_LIMITED_INFORMATION
        if (p == IntPtr.Zero) return "";
        try { var s = new StringBuilder(1024); int n = s.Capacity; return QueryFullProcessImageName(p, 0, s, ref n) ? Path.GetFileNameWithoutExtension(s.ToString()).ToLowerInvariant() : ""; }
        finally { CloseHandle(p); }
    }
    // Un paso del sistema: una ventana de un programa del sistema que no es adonde va el usuario (una carpeta del Explorador o el
    // escritorio sí lo son). La de un programa que no se deja mirar, también: con la duda, no se pelea.
    static bool PasoDelSistema(IntPtr h)
    {
        if (EsCarpeta(h)) return false;
        string prog = ProgramaDe(PidDe(h));
        return prog.Length == 0 || Array.IndexOf(DelSistema, prog) >= 0;
    }
    // Una carpeta del Explorador o el escritorio: adonde va el usuario, y desde donde abre un documento (doble clic o Intro).
    static bool EsCarpeta(IntPtr h)
    {
        if (h == IntPtr.Zero) return false;
        var s = new StringBuilder(64); GetClassName(h, s, 64); string c = s.ToString();
        return c == "CabinetWClass" || c == "ExploreWClass" || c == "Progman" || c == "WorkerW";
    }
    // ¿Es `fg` la ventana `o`, su raíz o una que cuelga de cualquiera de las dos (un diálogo suyo)? Por manejador, como
    // `EsDeElla` del ayudante general.
    static bool EsDeElla(IntPtr fg, IntPtr o)
    {
        if (fg == IntPtr.Zero || o == IntPtr.Zero) return false;
        IntPtr raiz = GetAncestor(o, 2), dueno = GetAncestor(fg, 3);
        return fg == o || fg == raiz || dueno == o || (raiz != IntPtr.Zero && dueno == raiz);
    }
    // La raíz de lo que hay bajo el ratón (cero si no se sabe).
    static IntPtr BajoElRaton()
    {
        POINT p; if (!GetCursorPos(out p)) return IntPtr.Zero;
        IntPtr bajo = WindowFromPoint(p); return bajo == IntPtr.Zero ? IntPtr.Zero : GetAncestor(bajo, 2);
    }
    // ¿Cayó su clic en esa ventana o en un paso del sistema (la barra de tareas)? `bajo`: lo que había bajo el ratón AL
    // PULSAR, porque al ver el robo Office ya puede tapar el punto donde se pulsó. Sin saber qué había debajo, sí: no se
    // pelea.
    static bool ClicEn(IntPtr fg, IntPtr bajo)
    {
        if (bajo == IntPtr.Zero) return true;
        return bajo == fg || bajo == GetAncestor(fg, 2) || PasoDelSistema(bajo);
    }
    // ¿Crea o abre esta orden un documento (`nuevo`, `abrir`)? Entonces una ventana nueva de ese Office puede ser de Atlas.
    static bool CreaOAbre(Dictionary<string, object> d)
    {
        object lista; if (!d.TryGetValue("operaciones", out lista) || !(lista is IEnumerable) || lista is string) return false;
        foreach (object x in (IEnumerable)lista)
        {
            var o = x as Dictionary<string, object>; string op = o != null ? S(o, "op") : null;
            if (op == "nuevo" || op == "abrir") return true;
        }
        return false;
    }
    static VigiaDeOffice ElVigia;
    class VigiaDeOffice
    {
        readonly object cerrojo = new object();
        IntPtr ventana, suyo, previo, delante, bajoElClic; uint pidOffice; bool activo, cedida, trasElSistema, crea, pulsado;
        Thread hilo; volatile bool acabar;
        // `deAntes`: las ventanas de ese Office a la vista al empezar; `deAtlas`, las nuevas que se juzgaron de Atlas; y
        // `juzgadas`, todas las nuevas ya juzgadas (cada una se juzga la primera vez que sale delante).
        readonly HashSet<long> deAntes = new HashSet<long>(), deAtlas = new HashSet<long>(), juzgadas = new HashSet<long>();
        long desde = -1, ultimoIntento = -100000, gesto = -100000, raton = -100000, abre = -100000; int robos, devueltos, intentos;
        public VigiaDeOffice(IntPtr ventana, bool crea)
        {
            this.ventana = ventana; this.crea = crea;
            pidOffice = ventana != IntPtr.Zero && IsWindow(ventana) ? PidDe(ventana) : 0;
            suyo = GetForegroundWindow();
            // Sin su ventana (o con la de Atlas ya delante, o con el usuario en un paso del sistema) no hay nada que devolverle.
            if (pidOffice == 0 || suyo == IntPtr.Zero || EsDeElla(suyo, ventana) || PasoDelSistema(suyo)) return;
            if (PidDe(suyo) != pidOffice) previo = suyo;
            EnumWindows(delegate(IntPtr h, IntPtr l) { if (IsWindowVisible(h) && PidDe(h) == pidOffice) deAntes.Add(h.ToInt64()); return true; }, IntPtr.Zero);
            // Si acaba de tocar la PC con una carpeta o el escritorio delante (un doble clic en un documento, Intro), lo que
            // salga en los 3 s siguientes lo abrió el usuario.
            if (EsCarpeta(suyo))
            {
                var li = new LASTINPUTINFO(); li.cb = 8;
                if (GetLastInputInfo(ref li)) { long hace = unchecked((uint)Environment.TickCount - li.t); if (hace < 3000) abre = Ms() - hace; }
            }
            activo = true;
            hilo = new Thread(Mirando); hilo.IsBackground = true; hilo.Start();
        }
        void Mirando() { while (!acabar) { Mirar(true); Thread.Sleep(20); } }
        // ¿Es de Atlas esa ventana de ese Office? La que maneja o lo que cuelga de ella; o una nueva de una orden que crea o abre
        // un documento, si el usuario no acaba de abrir algo (`abre`, en los 3 s de antes). Cada nueva se juzga la primera vez que sale
        // delante y queda juzgada: un clic suyo después (en la suya, para recuperarla) no la vuelve suya.
        bool DeAtlas(IntPtr fg, long ahora)
        {
            if (EsDeElla(fg, ventana)) return true;
            foreach (long h in deAtlas) if (EsDeElla(fg, new IntPtr(h))) return true;
            long k = fg.ToInt64();
            if (!crea || deAntes.Contains(k) || juzgadas.Contains(k)) return false;
            juzgadas.Add(k);
            if (ahora - abre < 3000) return false;
            deAtlas.Add(k); return true;
        }
        // Una vuelta. `enMarcha`: la orden todavía corre (con tiento); si no, se insiste cada 150 ms.
        void Mirar(bool enMarcha)
        {
            lock (cerrojo)
            {
                if (!activo) return;
                long ahora = Ms(); IntPtr fg = GetForegroundWindow();
                // Alt sin Ctrl (Ctrl con Alt es AltGr) o la tecla Windows: un cambio de ventana suyo.
                if ((Abajo(0x12) && !Abajo(0x11)) || Abajo(0x5B) || Abajo(0x5C)) gesto = ahora;
                // El ratón: lo que había debajo se apunta en la vuelta en que se ve pulsado, no al ver el robo.
                bool ahoraPulsado = Abajo(0x01) || Abajo(0x02) || Abajo(0x04);
                if (ahoraPulsado) { if (!pulsado) bajoElClic = BajoElRaton(); raton = ahora; abre = ahora; }
                pulsado = ahoraPulsado;
                if (Abajo(0x0D) && EsCarpeta(fg)) abre = ahora;      // Intro en una carpeta o en el escritorio: abre lo elegido
                if (fg == IntPtr.Zero) return;                  // el instante entre una ventana y otra
                if (fg == suyo) { if (desde >= 0) { devueltos++; desde = -1; } trasElSistema = false; return; }
                if (PidDe(fg) != pidOffice || !DeAtlas(fg, ahora))
                {   // Otra ventana: el usuario cambió (o su programa), o un documento suyo de ese Office. A un paso del sistema no va: se
                    // apunta y se espera a la siguiente.
                    if (PasoDelSistema(fg)) trasElSistema = true;
                    else { if (IsWindow(suyo) && PidDe(suyo) != pidOffice) previo = suyo; suyo = fg; trasElSistema = false; }
                    desde = -1; return;
                }
                if (desde < 0)
                {   // La de Atlas, delante: ¿la pidió el usuario?
                    if (ahora - gesto < 600 || (ahora - raton < 600 && ClicEn(fg, bajoElClic)) || trasElSistema) { activo = false; cedida = true; return; }
                    desde = ahora; robos++; delante = fg;       // `intentos` cuenta en toda la orden, no por robo
                }
                else if ((gesto > desde && ahora - gesto < 600) || (raton > desde && ahora - raton < 600 && ClicEn(fg, bajoElClic)))
                { activo = false; cedida = true; desde = -1; return; }      // el usuario se puso a usarla
                if (enMarcha && (ahora - desde < 250 || ahora - ultimoIntento < 900 || intentos >= 5)) return;
                if (!enMarcha && ahora - ultimoIntento < 150) return;
                ultimoIntento = ahora; intentos++;
                if (DarleLaSuya(Destino())) { devueltos++; desde = -1; }
            }
        }
        // Adónde se le devuelve: su ventana; si se cerró (un documento suyo de ese Office), la de antes.
        IntPtr Destino()
        {
            if (!IsWindow(suyo) && previo != IntPtr.Zero && IsWindow(previo)) suyo = previo;
            return suyo;
        }
        // Le pone delante su ventana uniéndose a la cola de entrada de lo de delante, como `Poner` del ayudante general, pero sin
        // su último recurso (pulsar Alt): eso sería entrada en su PC, y aquí no se apunta como de Atlas.
        static bool DarleLaSuya(IntPtr h)
        {
            if (!IsWindow(h)) return false;
            uint pid; uint suHilo = GetWindowThreadProcessId(GetForegroundWindow(), out pid), yo = GetCurrentThreadId();
            bool unido = suHilo != 0 && suHilo != yo && AttachThreadInput(yo, suHilo, true);
            try { SetForegroundWindow(h); }
            finally { if (unido) AttachThreadInput(yo, suHilo, false); }
            for (int i = 0; i < 12; i++) { if (GetForegroundWindow() == h) return true; Thread.Sleep(8); }
            return GetForegroundWindow() == h;
        }
        // Al acabar la orden: se para el hilo y, si ese Office sigue delante sin el usuario, se insiste hasta 1,5 s. La cuenta, o null si
        // no se vigiló.
        public Dictionary<string, object> Acabar()
        {
            acabar = true;
            if (hilo != null) hilo.Join(1000);
            if (pidOffice == 0 || suyo == IntPtr.Zero || (!activo && !cedida)) return null;
            long tope = Ms() + 1500;
            while (desde >= 0 && activo && Ms() < tope) { Mirar(false); Thread.Sleep(20); }
            var c = new Dictionary<string, object>();
            lock (cerrojo)
            {
                c["robos"] = robos; c["devueltos"] = devueltos; c["suyo"] = Destino().ToInt64(); c["delante"] = GetForegroundWindow().ToInt64();
                if (delante != IntPtr.Zero) c["de_office"] = delante.ToInt64();
                if (cedida) c["cedida"] = true;
                if (desde >= 0 && activo) c["sin_devolver"] = true;
                // Cuándo acabó (hora UTC, en ms): lo que haga el usuario después ya no se le quita (`si_nada_suyo_desde` de `devolver`).
                c["fin_ms_utc"] = DateTime.UtcNow.Ticks / 10000L;
            }
            return c;
        }
    }

    // ── LA FLECHA DE ATLAS SIGUE A OFFICE POR DENTRO ──────────────────────────────────────────
    // Una orden de Office dura hasta 40 operaciones y 150 s, y el Lienzo del ayudante general se apaga a los 6 s sin
    // escrituras. Este ayudante escribe en el MISMO fichero que lee el Lienzo (`puntero.json`): antes de cada operación,
    // lo que va a hacer (`narrar.rotulos`, de Python); después, el sitio de lo que cambió (`PuntoDelDocumento`). El
    // Lienzo lo arranca el `puntero` que manda Atlas a la vez que esta orden (`ventanas.Escritorio._senalar_el_documento`),
    // y aquí nunca se lanza.
    // SOLO DONDE SE VE (`SeVe`): un punto vale si cae dentro de la ventana del documento y lo que hay en él es esa ventana,
    // no otra encima. Si no, se esconde la flecha (o queda solo su rótulo, junto al último punto bueno); sin ninguno, no
    // se escribe nada. Nunca se señala una zona, y nada de esto activa, selecciona ni pone delante nada.
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(POINT p);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint cual);
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int L, T, R, B; }
    [StructLayout(LayoutKind.Sequential)] struct POINT { public int X, Y; }
    // Lo último que se dejó a la vista (`Asomar` y `Mostrar`; en PowerPoint, `IrALaDiapositiva`): ahí está trabajando.
    static dynamic UltimoRango; static int UltimaDiapo;
    // El último punto bueno. `HayPunto` dice si lo hay: -1 no sirve de «ninguno», porque un monitor a la izquierda del
    // principal tiene coordenadas negativas. Y nunca se escribe un punto que no se haya visto (`Senalar`).
    static int PX = -1, PY = -1; static bool HayPunto;
    static volatile bool Fin;
    static string Puntero; static IntPtr VentanaDeLaFlecha = IntPtr.Zero; static List<string> Rotulos = new List<string>();
    // LO QUE MIRA EL LATIDO, SIN COM. La ventana del documento la apunta el hilo principal al
    // conectar y tras cada operación (`GuardarLaVentana`: `VentanaDelDocumento` usa COM, y el latido no puede usarlo).
    // Lo que escriben en el puntero `Senalar` y el latido va bajo `Cerrojo`: si no, el latido podía tener el fichero
    // abierto (`SetLastWriteTimeUtc`) justo cuando `Senalar` lo leía, y esa lectura fallaba.
    static readonly object Cerrojo = new object();
    static volatile IntPtr VentanaDelDoc = IntPtr.Zero;
    // El mismo fichero que el del ayudante general (`FicheroDelPuntero` en motor.py). Si su carpeta no existe es que el
    // Lienzo no ha corrido nunca: no se crea.
    static string FicheroDelPuntero()
    {
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Atlas", "escritorio", "puntero.json");
    }
    // `narrar` va en la carga (no en una operación): {rotulos: [uno por operación], ventana: <la que maneja Atlas>}. No
    // viene en una orden que solo mira.
    static void Narrar(Dictionary<string, object> d)
    {
        object bruto; var nd = d.TryGetValue("narrar", out bruto) ? bruto as Dictionary<string, object> : null;
        if (nd == null) return;
        object lista;
        if (nd.TryGetValue("rotulos", out lista) && lista is IEnumerable && !(lista is string))
            foreach (object r in (IEnumerable)lista) Rotulos.Add(T(r));
        VentanaDeLaFlecha = new IntPtr((long)D(nd, "ventana", 0));
        try { Puntero = FicheroDelPuntero(); } catch { Puntero = null; }
        if (Rotulos.Count == 0) Puntero = null;
        if (Puntero == null) return;
        var latido = new Thread(Latir); latido.IsBackground = true; latido.Start();
    }
    // EL LATIDO: el Lienzo se apaga a los 6 s sin escrituras, y una operación (un documento largo, un `fotos`) puede tardar
    // más. Un hilo de fondo que NO toca COM renueva la fecha del fichero cada 2 s mientras dura la orden, y como mucho 160 s
    // (el plazo de la orden de Office es de 150): si el hilo principal se queda colgado en COM (Office con un cuadro
    // abierto), la flecha no se queda en su pantalla más allá de eso.
    // SOLO DONDE SE VE TAMBIÉN DURANTE UNA OPERACIÓN: cada latido mira, sin COM, si el punto sigue a la vista (`Vigilar`).
    // Si no, la flecha y su rótulo (que puede llevar trozos del documento) taparían lo que el usuario ponga delante
    // durante una operación larga (`aplicar_diseno`, una imagen, `copiar_de`).
    static void Latir()
    {
        DateTime hasta = DateTime.UtcNow.AddSeconds(160);
        while (true)
        {
            Thread.Sleep(2000);
            if (Fin || DateTime.UtcNow >= hasta) return;
            lock (Cerrojo)
            {
                Vigilar();
                try { if (File.Exists(Puntero)) File.SetLastWriteTimeUtc(Puntero, DateTime.UtcNow); } catch { }
            }
        }
    }
    // Si lo que dice el puntero tiene punto y ese punto ya no se ve (`SeVeSinCom`), se esconde (`oculta`) conservando
    // `clic` y el rótulo. Si no se puede leer entero, en el latido siguiente. Solo desde el latido, con `Cerrojo` cogido.
    static void Vigilar()
    {
        Dictionary<string, object> previo;
        if (!LeerElPuntero(out previo) || B(previo, "oculta") || !Tiene(previo, "x") || !Tiene(previo, "y")) return;
        if (SeVeSinCom((int)D(previo, "x", 0), (int)D(previo, "y", 0))) return;
        var estado = new Dictionary<string, object>();
        estado["texto"] = S(previo, "texto") ?? ""; estado["clic"] = (long)D(previo, "clic", 0); estado["pulsa"] = 0; estado["oculta"] = true;
        try { File.WriteAllText(Puntero, NuevoJson().Serialize(estado), new UTF8Encoding(false)); } catch { }
    }
    static string RotuloDe(int i) { return "Atlas · " + (i >= 0 && i < Rotulos.Count ? Rotulos[i] : "Trabajando en el documento"); }
    // Escribe lo que dice la flecha, CONSERVANDO `clic`: si cambiara, el Lienzo pintaría la onda de un clic que no hubo.
    // Con un punto que se ve: la flecha (o solo su rótulo) ahí. Con un punto que ya no se ve: escondida (`oculta`).
    // SIN PUNTO PROPIO: el rótulo va en el punto que ya dice el puntero (el de `_senalar_el_documento`, que el ayudante
    // general escribe a la vez que empieza esta orden) si se ve, y escondida si no se ve o si ya lo estaba. Un rótulo sin
    // `x` ni `y` que llegue antes de que el Lienzo recién lanzado lea su primer punto no lo sitúa nunca. Un punto viejo
    // de otro programa no pasa `SeVeSinCom` (solo vale la ventana del documento). Sin punto en ningún sitio, solo el
    // rótulo, sin `x` ni `y` (un Lienzo anterior, que no entiende `solo_rotulo`, no salta a una esquina). Nunca se
    // escribe un punto que no se haya visto.
    // Si el puntero no se puede leer entero (`LeerElPuntero`) o no se puede escribir, se reintenta una vez a los 60 ms; si
    // tampoco, esa vez no se escribe. Sin COM: la ventana del documento ya la apuntó el hilo principal.
    static void Senalar(string texto, bool conPunto, int x, int y, bool soloRotulo)
    {
        if (Puntero == null) return;
        lock (Cerrojo)
        {
            for (int intento = 0; intento < 2; intento++)
            {
                if (intento > 0) Thread.Sleep(60);
                Dictionary<string, object> previo;
                if (!LeerElPuntero(out previo)) continue;
                var estado = new Dictionary<string, object>();
                estado["texto"] = texto; estado["clic"] = (long)D(previo, "clic", 0); estado["pulsa"] = 0;
                int px = x, py = y; bool punto = conPunto, solo = soloRotulo;
                if (!punto && Tiene(previo, "x") && Tiene(previo, "y") && !B(previo, "oculta"))
                {   // el punto que ya dice el puntero, con solo el rótulo
                    px = (int)D(previo, "x", 0); py = (int)D(previo, "y", 0); punto = true; solo = true;
                }
                if (punto && SeVeSinCom(px, py)) { estado["x"] = px; estado["y"] = py; estado["solo_rotulo"] = solo; }
                else if (punto || B(previo, "oculta")) estado["oculta"] = true;
                else estado["solo_rotulo"] = true;
                try { File.WriteAllText(Puntero, NuevoJson().Serialize(estado), new UTF8Encoding(false)); return; }
                catch { }
            }
        }
    }
    // Lo que dice ahora el puntero. Falso si no se pudo leer entero: a medio escribir (el ayudante general lo reescribe a la
    // vez al empezar la orden), abierto para escribir, vacío o roto. Dar `clic` 0 ahí haría pintar a un Lienzo vivo la onda
    // de un clic que no hubo. Que no exista sí vale: no hay Lienzo, y `clic` 0 es lo que toca.
    static bool LeerElPuntero(out Dictionary<string, object> previo)
    {
        previo = new Dictionary<string, object>();
        try
        {
            string leido = File.ReadAllText(Puntero, Encoding.UTF8);
            var d = string.IsNullOrWhiteSpace(leido) ? null : NuevoJson().Deserialize<Dictionary<string, object>>(leido);
            if (d == null) return false;
            previo = d;
            return true;
        }
        catch (FileNotFoundException) { return true; }
        catch (DirectoryNotFoundException) { return true; }
        catch { return false; }
    }
    // Tras la operación i: la flecha, a lo que cambió si se ve; si no, su rótulo junto al último punto bueno.
    static void Seguir(int i)
    {
        if (Puntero == null) return;
        GuardarLaVentana();     // para el latido: tras `nuevo` o `abrir` puede ser otra
        int x, y;
        if (PuntoDelDocumento(out x, out y)) { PX = x; PY = y; HayPunto = true; Senalar(RotuloDe(i), true, x, y, false); }
        else if (HayPunto) Senalar(RotuloDe(i), true, PX, PY, true);
    }
    // Dónde está lo último que cambió, en la pantalla. Word: el principio de su último párrafo (`GetPoint`, que lanza si
    // está fuera de la vista). Excel: su primera celda, solo si está a la vista en la hoja activa. PowerPoint: el centro de
    // la diapositiva tocada, solo si es la que tiene a la vista. Todo en try: si algo no se puede saber, no hay punto.
    static bool PuntoDelDocumento(out int x, out int y)
    {
        x = 0; y = 0;
        try
        {
            if (Prog == "word")
            {
                if (UltimoRango == null) return false;
                dynamic r = UltimoRango;
                try { if (Convert.ToInt32(r.Paragraphs.Count) > 1) r = r.Paragraphs.Last.Range; } catch { }
                int l, t, an, al; dynamic suyo = r.Document; bool limpio = Limpio(suyo);
                try { suyo.ActiveWindow.GetPoint(out l, out t, out an, out al, r); }
                finally { DejarLimpio(suyo, limpio); }      // mirar dónde cae no es un cambio (ver `Limpio`)
                x = l + 8; y = t + al / 2;
            }
            else if (Prog == "excel")
            {
                if (UltimoRango == null) return false;
                dynamic c = UltimoRango.Cells[1, 1]; dynamic hoja = c.Worksheet; dynamic wb = hoja.Parent;
                if (T(wb.ActiveSheet.Name) != T(hoja.Name)) return false;
                dynamic pane = wb.Windows[1].ActivePane;
                if (App.Intersect(pane.VisibleRange, c) == null) return false;
                x = Convert.ToInt32(pane.PointsToScreenPixelsX(Convert.ToDouble(c.Left))) + 8;
                y = Convert.ToInt32(pane.PointsToScreenPixelsY(Convert.ToDouble(c.Top) + Convert.ToDouble(c.Height) / 2));
            }
            else
            {
                if (UltimaDiapo <= 0) return false;
                dynamic pres = Presentacion(); dynamic w = pres.Windows[1];
                if (Convert.ToInt32(w.View.Slide.SlideIndex) != UltimaDiapo) return false;
                x = Convert.ToInt32(w.PointsToScreenPixelsX(Convert.ToDouble(pres.PageSetup.SlideWidth) / 2));
                y = Convert.ToInt32(w.PointsToScreenPixelsY(Convert.ToDouble(pres.PageSetup.SlideHeight) / 2));
            }
            return SeVe(x, y);
        }
        catch { return false; }
    }
    // ¿Se ve ese punto? Dentro de la ventana y sin otra encima: la de Atlas (`narrar.ventana`) o la del documento, que tras
    // `nuevo` o `abrir` puede ser otra (`VentanaDelDocumento`). Desde el hilo principal: apunta antes esa ventana (COM).
    static bool SeVe(int x, int y) { GuardarLaVentana(); return SeVeSinCom(x, y); }
    // Lo mismo SIN COM, con la ventana del documento que apuntó el hilo principal: vale también desde el latido.
    static bool SeVeSinCom(int x, int y)
    {
        try
        {
            POINT p; p.X = x; p.Y = y; IntPtr raiz = GetAncestor(WindowFromPoint(p), 2);
            if (raiz == IntPtr.Zero) return false;
            foreach (IntPtr v in new IntPtr[] { VentanaDeLaFlecha, VentanaDelDoc })
            {
                RECT r;
                if (v == IntPtr.Zero || !GetWindowRect(v, out r)) continue;
                if (x >= r.L && x < r.R && y >= r.T && y < r.B && raiz == GetAncestor(v, 2)) return true;
            }
        }
        catch { }
        return false;
    }
    // La ventana del documento, apuntada para `SeVeSinCom`. Solo desde el hilo principal (usa COM). Si ahora no se puede
    // saber (Office ocupado), se queda la última: para que valga, lo que haya bajo el punto tiene que seguir siendo ella.
    static void GuardarLaVentana() { IntPtr v = VentanaDelDocumento(); if (v != IntPtr.Zero) VentanaDelDoc = v; }
    // La ventana del documento, por dentro (Word y Excel la dan desde 2013). PowerPoint no: ahí vale la de Atlas.
    static IntPtr VentanaDelDocumento()
    {
        try
        {
            if (Doc == null) return IntPtr.Zero;
            if (Prog == "word") return new IntPtr(Convert.ToInt64(Doc.ActiveWindow.Hwnd));
            if (Prog == "excel") return new IntPtr(Convert.ToInt64(Doc.Windows[1].Hwnd));
        }
        catch { }
        return IntPtr.Zero;
    }

    // LO QUE SOLO MIRA NO TOCA LA VISTA. `fotos` (ExportAsFixedFormat: una copia en PDF) y `revisar` (rangos, `Value2`,
    // `Text`, `DisplayFormat`, medidas) solo leen por dentro: ni `Selection`, ni `ScrollRow`, ni `GotoSlide`, ni
    // `ScrollIntoView`. No se apunta ni se devuelve la vista: devolverla solo desharía lo que el usuario moviera mientras.

    public static int Main(string[] a)
    {
        // Las coordenadas de la flecha, en píxeles de verdad, como en el ayudante general: sin esto, con la pantalla a más
        // del 100 %, `GetWindowRect` y `WindowFromPoint` hablarían en otra escala que `GetPoint`.
        try { SetProcessDPIAware(); } catch { }
        try { Console.OutputEncoding = new UTF8Encoding(false); } catch { }
        var res = new Dictionary<string, object>(); res["ok"] = false; int i = -1; bool deshacer = false;
        try
        {
            // Las fórmulas y los números viajan en notación invariable (punto decimal, funciones en inglés).
            Thread.CurrentThread.CurrentCulture = CultureInfo.GetCultureInfo("en-US");
            string b64 = a.Length > 1 ? a[1] : (a.Length == 1 ? a[0] : "");
            if (b64 == "-") { using (var r = new StreamReader(Console.OpenStandardInput(), Encoding.ASCII)) b64 = r.ReadToEnd().Trim(); }
            var d = NuevoJson().Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(Convert.FromBase64String(b64)));
            Prog = (S(d, "programa") ?? "").ToLowerInvariant();
            Narrar(d);          // la flecha dice cada operación
            IntPtr ventana = new IntPtr((long)D(d, "ventana", 0));
            if (B(d, "vigilar")) ElVigia = new VigiaDeOffice(ventana, CreaOAbre(d));     // el vigía del foco
            Conectar(ventana);
            if (Puntero != null) GuardarLaVentana();     // la del documento, para el latido
            Esperar(ventana, B(d, "soltar_edicion"));
            if (Prog == "excel") VistaSuya(d);
            // En Word, todo lo de esta orden se deshace de una vez con Ctrl+Z.
            if (Prog == "word") { try { App.UndoRecord.StartCustomRecord("Atlas"); deshacer = true; } catch { } }
            object lista; d.TryGetValue("operaciones", out lista);
            foreach (object bruto in (IEnumerable)(lista ?? new ArrayList()))
            {
                i++; var o = bruto as Dictionary<string, object>; if (o == null) continue;
                // La ruta rehecha es de ESTA operación (`SuPerfil`).
                string op = S(o, "op"); RehechaDe = null;
                // Lo que va a hacer, en la flecha: donde estaba, o solo su rótulo si aún no hay punto.
                Senalar(RotuloDe(i), HayPunto, PX, PY, !HayPunto);
                string hecho = Prog == "excel" ? Excel(o) : Prog == "word" ? Word(o) : Power(o);
                if (!string.IsNullOrEmpty(hecho)) Hechos.Add(hecho);
                // Aparte, para no tocar la frase «… guardado en <ruta>.», de la que Atlas saca lo que guardó.
                if (RehechaDe != null) Hechos.Add(Rehecha(op == "guardar" ? "lo guardé" : "lo busqué"));
                Seguir(i);      // y la flecha, a lo que cambió
            }
            res["ok"] = true;
        }
        catch (Exception e) { res["error"] = Explicar(e); res["fallo_en"] = i; }
        if (deshacer) { try { App.UndoRecord.EndCustomRecord(); } catch { } }
        res["hechos"] = Hechos;
        if (EdicionCancelada) res["edicion_cancelada"] = true;
        // Cuántas páginas tiene el documento cuando `fotos` exportó solo las primeras: el PDF no lo sabe.
        if (PaginasEnTotal > 0) res["paginas_total"] = PaginasEnTotal;
        // Lo leído ENTERO para COPY: ver `XlCrudo`.
        if (Datos != null) res["datos"] = Datos;
        if (App != null)
        {
            try { res["estado"] = Prog == "excel" ? XlEstado() : Prog == "word" ? WdEstado() : PpEstado(40); }
            catch (Exception e) { res["estado"] = "(no se pudo leer el documento: " + Explicar(e) + ")"; }
            try { if (Doc != null) res["documento"] = T(Doc.Name); } catch { }
            if (Prog == "excel") { try { dynamic w = Libro().Windows[1]; res["vista"] = new Dictionary<string, object> { { "fila", Convert.ToInt32(w.ScrollRow) }, { "columna", Convert.ToInt32(w.ScrollColumn) } }; } catch { } }
        }
        if (ElVigia != null) { var foco = ElVigia.Acabar(); if (foco != null) res["foco"] = foco; }
        Fin = true;             // el latido de la flecha se para
        Console.Out.WriteLine(NuevoJson().Serialize(res));
        return (bool)res["ok"] ? 0 : 1;
    }
}
'''
