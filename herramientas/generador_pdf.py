# -*- coding: utf-8 -*-
"""PDF: HTML a PDF con Playwright y edición de textos en PDF existentes.

Un PDF escaneado no se edita. Playwright se importa al convertir.
"""
import argparse
import asyncio
import html
import os
import re
import sys
import threading

# Configurar encoding en Windows para prevenir UnicodeEncodeError en la consola
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


# Crear PDF desde HTML

# Márgenes (mm) cuando el HTML no declara los suyos en `@page`.
# El inferior deja sitio al «Página X de Y».
MARGENES_POR_DEFECTO = {"top": 18, "bottom": 20, "left": 16, "right": 16}

# Solo el `@page` general decide los márgenes. Un `@page :first` con margen propio
# (portada a sangre) no debe quitar los de las demás páginas.
_PAGE_CON_MARGEN = re.compile(r"@page\s*\{[^}]*\bmargin", re.IGNORECASE | re.DOTALL)
_PAGE_GENERAL = re.compile(r"@page\s*\{([^}]*)\}", re.IGNORECASE | re.DOTALL)


def _margen_inferior_nulo(fuente: str) -> bool:
    """Si el `@page` general del HTML deja el margen de abajo a 0 (un diseño a sangre)."""
    for bloque in _PAGE_GENERAL.findall(fuente or ""):
        abajo = None
        for nombre, valor in re.findall(r"\b(margin(?:-bottom)?)\s*:\s*([^;]+)", bloque, re.IGNORECASE):
            partes = valor.strip().split()
            if nombre.lower() == "margin-bottom":
                abajo = partes[0] if partes else None
            elif partes:
                abajo = partes[2] if len(partes) >= 3 else partes[0]
        if abajo is not None and re.fullmatch(r"0+(\.0+)?[a-z%]*", abajo.lower()):
            return True
    return False


def _meta(texto_html: str, nombre: str) -> str:
    m = re.search(r'<meta\s+name=["\']%s["\']\s+content=["\']([^"\']*)["\']' % re.escape(nombre), texto_html, re.IGNORECASE)
    return m.group(1).strip() if m else ""


def _pie_de_pagina(texto: str = "") -> str:
    """La plantilla del pie de Chromium: texto a la izquierda y «Página X de Y» a la derecha."""
    izquierda = html.escape(texto) if texto else ""
    return ('<div style="width:100%; box-sizing:border-box; padding:0 16mm; font-family:Arial, Helvetica, sans-serif;'
            ' font-size:8pt; color:#6b7280; display:flex; justify-content:space-between; align-items:center;'
            ' -webkit-print-color-adjust:exact;">'
            f'<span>{izquierda}</span>'
            '<span>Página <span class="pageNumber"></span> de <span class="totalPages"></span></span></div>')


def _numero_arriba() -> str:
    """Cabecera de Chromium: solo el número, arriba a la derecha y del tamaño del texto."""
    return ('<div style="width:100%; box-sizing:border-box; padding:0 25mm; text-align:right;'
            ' font-family:Times New Roman, Times, serif; font-size:12pt; color:#000;">'
            '<span class="pageNumber"></span></div>')


async def convert_html_to_pdf(input_html: str, output_pdf: str = None, **kwargs):
    """Convierte un HTML local a PDF; devuelve la ruta.

    Opciones: `page_size` (Letter por defecto), `orientation`, `margin_*` (mm; no aplica si el
    `@page` los fija), `zoom`, `no_background`, `page_numbers`.
    """
    from playwright.async_api import async_playwright

    input_html = os.path.abspath(input_html)
    if not os.path.exists(input_html):
        raise FileNotFoundError(f"Archivo HTML no encontrado: {input_html}")

    if output_pdf is None:
        output_pdf = os.path.splitext(input_html)[0] + ".pdf"
    output_pdf = os.path.abspath(output_pdf)

    out_dir = os.path.dirname(output_pdf)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    print(f"Cargando HTML desde: {input_html}")
    print(f"Destino del PDF: {output_pdf}")

    try:
        with open(input_html, "r", encoding="utf-8", errors="ignore") as f:
            fuente = f.read()
    except OSError:
        fuente = ""

    page_size = str(kwargs.get("page_size") or "Letter").title()
    orientation = str(kwargs.get("orientation") or "Portrait").title()
    landscape = (orientation == "Landscape")
    print_background = not kwargs.get("no_background", False)
    scale = kwargs.get("zoom", 1.0)

    numerar = kwargs.get("page_numbers", True)
    donde = _meta(fuente, "pdf-numeros").lower()
    if donde in ("no", "false", "0"):
        numerar = False
    if _margen_inferior_nulo(fuente):
        numerar = False  # Con margen 0 el pie caería sobre el contenido.

    opciones = {
        "path": output_pdf,
        "format": page_size,
        "landscape": landscape,
        "print_background": print_background,
        "scale": scale,
        "prefer_css_page_size": True,
        "outline": True,
    }
    if not _PAGE_CON_MARGEN.search(fuente):
        opciones["margin"] = {lado: f"{kwargs.get('margin_' + lado, valor)}mm"
                              for lado, valor in MARGENES_POR_DEFECTO.items()}
    if numerar and donde in ("arriba", "arriba-derecha", "apa"):
        opciones.update(display_header_footer=True, header_template=_numero_arriba(),
                        footer_template="<div></div>")
    elif numerar:
        opciones.update(display_header_footer=True, header_template="<div></div>",
                        footer_template=_pie_de_pagina(_meta(fuente, "pdf-pie")))

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(viewport={"width": 1200, "height": 800})
            solo = kwargs.get("solo_carpeta")
            origen = ""
            if solo:
                # Origen HTTP ficticio que sirve solo la carpeta (Playwright no intercepta
                # `file://`). Fuera de eso, solo se permiten las fuentes de Google.
                import mimetypes
                from urllib.parse import quote, unquote, urlparse
                raiz_solo = os.path.abspath(solo)
                origen = "http://documento.atlas.invalid"

                async def _servir(route):
                    url = route.request.url
                    if url.startswith("data:"):
                        return await route.continue_()
                    host = (urlparse(url).hostname or "").lower()
                    if url.startswith("https://") and host in ("fonts.googleapis.com", "fonts.gstatic.com"):
                        return await route.continue_()
                    if url.startswith(origen + "/"):
                        rel = unquote(urlparse(url).path).lstrip("/")
                        ruta = os.path.abspath(os.path.join(raiz_solo, *rel.split("/")))
                        if ruta.startswith(raiz_solo + os.sep) and os.path.isfile(ruta):
                            with open(ruta, "rb") as fh:
                                cuerpo = fh.read()
                            tipo = mimetypes.guess_type(ruta)[0] or "application/octet-stream"
                            return await route.fulfill(status=200, body=cuerpo, headers={"Content-Type": tipo})
                        return await route.fulfill(status=404, body=b"")
                    return await route.abort()
                await context.route("**/*", _servir)
            page = await context.new_page()

            file_url = f"file:///{input_html.replace(os.sep, '/')}"
            if origen:
                file_url = origen + "/" + quote(os.path.relpath(input_html, raiz_solo).replace(os.sep, "/"))
            await page.goto(file_url)

            await page.wait_for_load_state("networkidle")
            await page.wait_for_load_state("domcontentloaded")
            try:
                await page.evaluate("document.fonts ? document.fonts.ready.then(() => true) : true")
            except Exception:
                pass
            await asyncio.sleep(0.3)

            try:
                await page.pdf(**opciones)
            except TypeError:  # Playwright antiguo sin el parámetro `outline`.
                opciones.pop("outline", None)
                await page.pdf(**opciones)
        finally:
            await browser.close()

    size = os.path.getsize(output_pdf)
    print(f"[OK] PDF generado: {output_pdf} ({size / 1024:.1f} KB)")
    return output_pdf


def convert(input_html: str, output_pdf: str = None, **kwargs) -> str:
    """Versión síncrona de `convert_html_to_pdf`, para usarla desde scripts Python."""
    return asyncio.run(convert_html_to_pdf(input_html, output_pdf, **kwargs))


# Editar un PDF existente

TOPE_ESTRUCTURA = 11000
MAX_LINEAS_PAGINA = 120
TOPE_LINEA = 200
ACHIQUE_MAX = 0.7
MAX_CAMBIOS = 300  # Mismo tope que `cambios_archivo` de editar_documento.

# PyMuPDF no es seguro entre hilos.
_BLOQUEO_PDF = threading.Lock()


class _CambioInvalido(ValueError):
    """Cambio mal escrito o imposible; el mensaje indica por qué."""


def _corto(texto: str, largo: int = TOPE_LINEA) -> str:
    texto = " ".join((texto or "").split())
    return texto if len(texto) <= largo else texto[:largo - 1].rstrip() + "…"


def _cita(texto: str, largo: int = 60) -> str:
    return f"«{_corto(texto, largo)}»"


def _abrir(ruta: str):
    import fitz
    try:
        doc = fitz.open(ruta)
    except Exception as e:
        raise _CambioInvalido(f"No pude abrir el PDF «{os.path.basename(ruta)}»: parece dañado ({e}).") from None
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise _CambioInvalido("El PDF está protegido con clave: no se puede editar.")
    return doc


def _lineas(pagina) -> list:
    salida = []
    for bloque in pagina.get_text("dict").get("blocks", []):
        for linea in bloque.get("lines", []):
            texto = "".join(s.get("text", "") for s in linea.get("spans", []))
            if texto.strip():
                salida.append(texto)
    return salida


def _tamano_de_pagina(pagina) -> str:
    a, b = sorted((pagina.rect.width / 72 * 2.54, pagina.rect.height / 72 * 2.54))
    for nombre, (x, y) in (("carta", (21.59, 27.94)), ("A4", (21.0, 29.7)), ("oficio", (21.59, 33.02)), ("legal", (21.59, 35.56))):
        if abs(a - x) < 0.3 and abs(b - y) < 0.3:
            return nombre + (" apaisada" if pagina.rect.width > pagina.rect.height else "")
    return f"{a:.1f}×{b:.1f} cm".replace(".", ",")


def inspeccionar_pdf(ruta: str, desde: int = 0) -> str:
    """Líneas de texto de cada página, numeradas, para pedir cambios con `editar_pdf`.

    `desde` es la página (desde 0) por la que seguir si no cupo todo.
    """
    try:
        with _BLOQUEO_PDF:
            doc = _abrir(ruta)
            try:
                paginas = [(_lineas(p), p) for p in doc]
                tamano = _tamano_de_pagina(doc[0]) if doc.page_count else "sin páginas"
                bloques = []
                for i, (lineas, _p) in enumerate(paginas, 1):
                    cabeza = f"Página {i}:" + ("" if lineas else " (sin texto)")
                    filas = [f"  l{k}: {_corto(t)}" for k, t in enumerate(lineas[:MAX_LINEAS_PAGINA], 1)]
                    if len(lineas) > MAX_LINEAS_PAGINA:
                        filas.append(f"  … ({len(lineas) - MAX_LINEAS_PAGINA} líneas más)")
                    bloques.append("\n".join([cabeza] + filas))
                total = doc.page_count
            finally:
                doc.close()
    except _CambioInvalido as e:
        return f"[ERROR] {e}"
    except ImportError:
        return "[ERROR] Falta PyMuPDF (`fitz`) para abrir PDFs."
    if not any(lineas for lineas, _p in paginas):
        return ("[ERROR] Es un PDF escaneado (solo imágenes): no tiene texto que cambiar. Pide el Word o el Excel "
                "del que salió, o rehazlo.")
    cabeza = (f"Documento PDF: {total} páginas, {tamano}. En un PDF solo se cambian textos cortos en su mismo "
              f"sitio («reemplazar», «tachar»); para rehacer el contenido, crea uno nuevo.")
    desde = max(0, int(desde or 0))
    if desde >= len(bloques):
        return cabeza + f"\nNo hay más páginas: tiene {total} (desde=0 a {total - 1})."
    presupuesto = TOPE_ESTRUCTURA - len(cabeza) - 80
    elegidos, usado, siguiente = [], 0, None
    for k in range(desde, len(bloques)):
        if elegidos and usado + len(bloques[k]) + 1 > presupuesto:
            siguiente = k
            break
        elegidos.append(bloques[k])
        usado += len(bloques[k]) + 1
    salida = cabeza + "\n" + "\n".join(elegidos)
    if siguiente is not None:
        salida += f"\n… (sigue: abrir_documento con desde={siguiente})"
    return salida


def _limite_derecho(trozos: list, rect, ancho_pagina: float) -> float:
    """Hasta dónde puede llegar el texto nuevo sin pisar otro de la misma línea."""
    centro_y = (rect.y0 + rect.y1) / 2
    siguientes = []
    for s in trozos:
        x0, y0, x1, y1 = s["bbox"]
        if not (y0 - 0.5 <= centro_y <= y1 + 0.5):
            continue
        if x0 <= rect.x1 - 0.5 and x1 > rect.x1 + 1.0 and str(s.get("text", "")).strip():
            return rect.x1 + rect.width * 0.1 + 2  # Con lo buscado a medio trozo, el resto queda al lado.
        if x0 >= rect.x1 - 0.5:
            siguientes.append(x0)
    return min(siguientes) - 2 if siguientes else ancho_pagina - 30


def _estilo_en(pagina, rect) -> dict:
    """Tamaño, color, letra, línea base y espacio libre del texto que hay en `rect`."""
    centro_y = (rect.y0 + rect.y1) / 2
    lineas = [linea for b in pagina.get_text("dict").get("blocks", []) for linea in b.get("lines", [])]
    trozos = [(s, linea) for linea in lineas for s in linea.get("spans", [])]
    limite = _limite_derecho([s for s, _ in trozos], rect, pagina.rect.width)
    for s, linea in trozos:
        x0, y0, x1, y1 = s["bbox"]
        if not (y0 - 0.5 <= centro_y <= y1 + 0.5 and x1 >= rect.x0 and x0 <= rect.x1):
            continue
        nombre = str(s.get("font", "")).lower()
        banderas = int(s.get("flags", 0))
        serif = bool(banderas & 4) or any(k in nombre for k in ("times", "roman", "serif", "georgia", "garamond",
                                                                  "cambria", "book"))
        negrita = bool(banderas & 16) or "bold" in nombre or "black" in nombre
        fuente = ("tibo" if negrita else "tiro") if serif else ("hebo" if negrita else "helv")
        color = int(s.get("color", 0))
        return {"tamano": float(s.get("size", 11)), "fuente": fuente,
                "color": ((color >> 16 & 255) / 255, (color >> 8 & 255) / 255, (color & 255) / 255),
                "base": float(s.get("origin", (rect.x0, rect.y1))[1]), "limite": limite,
                # Si lo buscado es toda la línea y estaba centrada, el texto nuevo se centra igual
                # (ver `_centrada`).
                "linea": (linea["bbox"][0], linea["bbox"][2]),
                "texto_linea": "".join(t.get("text", "") for t in linea.get("spans", []))}
    return {"tamano": max(rect.height * 0.8, 6), "fuente": "helv", "color": (0, 0, 0),
            "base": rect.y1 - rect.height * 0.2, "limite": limite}


def _centrada(e: dict, buscar: str, ancho_pagina: float) -> bool:
    """Indica si `buscar` es una línea entera centrada en la página (un título de portada).

    Si el texto nuevo es más corto, hay que recentrarlo: escrito desde el inicio viejo, quedaría
    a la izquierda.
    """
    if e.get("texto_linea", "").strip() != buscar.strip():
        return False
    x0, x1 = e.get("linea", (0, 0))
    return abs((x0 + x1) / 2 - ancho_pagina / 2) < ancho_pagina * 0.04 and (x1 - x0) < ancho_pagina * 0.75


def _texto(c: dict, campo: str, vacio: bool = False, maximo: int = 1000) -> str:
    v = c.get(campo)
    if v is None or (not vacio and isinstance(v, str) and not v.strip()):
        raise _CambioInvalido(f"Falta «{campo}».")
    if isinstance(v, (dict, list)):
        raise _CambioInvalido(f"«{campo}» debe ser un texto.")
    v = str(v)
    if len(v) > maximo:
        raise _CambioInvalido(f"«{campo}» es demasiado largo (máximo {maximo} caracteres).")
    return v


def _paginas_de(doc, c: dict):
    if c.get("pagina") in (None, ""):
        return range(1, doc.page_count + 1)
    try:
        n = int(str(c.get("pagina")).strip())
    except ValueError:
        raise _CambioInvalido("«pagina» debe ser un número entero.") from None
    if not 1 <= n <= doc.page_count:
        raise _CambioInvalido(f"«pagina» debe estar entre 1 y {doc.page_count}.")
    return [n]


def _lugares(pagina, buscar: str, cualquier_caja: bool = False) -> list:
    """Lugares de `buscar` en la página.

    `search_for` solo iguala mayúsculas ASCII («Gómez» no halla «GÓMEZ»). Para reemplazar,
    `buscar` va tal cual; con `cualquier_caja` (tachar), cualquier caja.
    """
    if not cualquier_caja:
        candidatos = pagina.search_for(buscar)
        return ([r for r in candidatos if pagina.get_textbox(r).strip() == buscar.strip()]
                or [r for r in candidatos if buscar.strip() in pagina.get_textbox(r)])
    vistos, lugares = set(), []
    for variante in dict.fromkeys((buscar, buscar.upper(), buscar.lower(), buscar.title(), buscar.capitalize())):
        for r in pagina.search_for(variante):
            clave = tuple(round(v, 1) for v in r)
            if clave not in vistos and buscar.casefold() in pagina.get_textbox(r).casefold():
                vistos.add(clave)
                lugares.append(r)
    return lugares


# Letras TrueType para el texto que no cabe en Latin-1 (€, rayas, comillas
# tipográficas): las 14 de serie del PDF lo dibujan como «·».
_LETRAS_UNICODE = {
    "helv": ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"),
    "hebo": ("arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"),
    "tiro": ("times.ttf", "DejaVuSerif.ttf", "LiberationSerif-Regular.ttf"),
    "tibo": ("timesbd.ttf", "DejaVuSerif-Bold.ttf", "LiberationSerif-Bold.ttf"),
}


def _letra_para(texto: str, fuente: str) -> tuple:
    """Devuelve (nombre, fichero) de la letra para `texto`: la estándar si basta Latin-1; si no, una
    TrueType del sistema, o fichero vacío si no hay.
    """
    try:
        texto.encode("latin-1")
        return fuente, ""
    except UnicodeEncodeError:
        pass
    carpetas = [os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts"),
                "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu",
                "/usr/share/fonts/truetype/liberation", "/usr/share/fonts/truetype/liberation2"]
    for nombre in _LETRAS_UNICODE.get(fuente, _LETRAS_UNICODE["helv"]):
        for carpeta in carpetas:
            ruta = os.path.join(carpeta, nombre)
            if os.path.isfile(ruta):
                return "atlas-" + fuente, ruta
    return fuente, ""


def _redactar(pagina, rects, fitz, relleno=None) -> None:
    for r in rects:
        # Un poco más estrecho que lo buscado: la redacción quita todo carácter que
        # toque el recuadro, y el vecino («2024.» -> el punto) no debe irse con él.
        alto, lado = r.height * 0.15, min(1.5, r.width * 0.08)
        pagina.add_redact_annot(fitz.Rect(r.x0 + lado, r.y0 + alto, r.x1 - lado, r.y1 - alto),
                                fill=relleno if relleno is not None else False)
    opciones = {"images": fitz.PDF_REDACT_IMAGE_NONE}
    if hasattr(fitz, "PDF_REDACT_LINE_ART_NONE"):
        opciones["graphics"] = fitz.PDF_REDACT_LINE_ART_NONE
    pagina.apply_redactions(**opciones)


def _reemplazar(doc, c: dict, fitz) -> str:
    buscar = _texto(c, "buscar")
    por = _texto(c, "por", vacio=True, maximo=2000)
    if "\n" in buscar or "\n" in por:
        raise _CambioInvalido("En un PDF solo se cambia texto de una línea (sin saltos de línea).")
    veces = 0
    for n in _paginas_de(doc, c):
        pagina = doc[n - 1]
        lugares = _lugares(pagina, buscar)
        if not lugares:
            continue
        # Se mide todo antes de tocar la página: un texto que no cabe ni achicado no se pinta
        # encima del vecino, y la página queda como estaba.
        planes = []
        for r in lugares:
            e = _estilo_en(pagina, r)
            if not por:
                planes.append((r, e, 0, "", "", r.x0))
                continue
            nombre, fichero = _letra_para(por, e["fuente"])
            medida = (fitz.Font(fontfile=fichero) if fichero else fitz.Font(e["fuente"]))
            tamano = e["tamano"]
            ancho = medida.text_length(por, fontsize=tamano)
            centrada = _centrada(e, buscar, pagina.rect.width)
            disponible = max(e["limite"] - r.x0, r.width)
            if centrada:
                disponible = max(disponible, pagina.rect.width * 0.8)
            if ancho > disponible:
                if ancho * ACHIQUE_MAX > disponible:
                    raise _CambioInvalido(
                        f"{_cita(por)} no cabe en el sitio de {_cita(buscar)} (página {n}) ni achicado un "
                        f"{int((1 - ACHIQUE_MAX) * 100)} %: pintaría encima del texto de al lado. Acórtalo, o "
                        f"cambia el documento de origen (Word) y vuelve a sacar el PDF.")
                tamano = tamano * disponible / ancho
            x = r.x0
            if centrada:
                x0, x1 = e["linea"]
                x = (x0 + x1) / 2 - medida.text_length(por, fontsize=tamano) / 2
            planes.append((r, e, tamano, nombre, fichero, x))
        _redactar(pagina, lugares, fitz)
        for r, e, tamano, nombre, fichero, x in planes:
            if not por:
                continue
            opciones = {"fontsize": tamano, "fontname": nombre, "color": e["color"]}
            if fichero:
                opciones["fontfile"] = fichero
            pagina.insert_text((x, e["base"]), por, **opciones)
        veces += len(lugares)
    if not veces:
        raise _CambioInvalido(f"No encontré {_cita(buscar)}" + (f" en la página {c.get('pagina')}" if c.get("pagina") else "")
                              + ". Copia el texto tal como sale en abrir_documento, de una sola línea.")
    return f"{_cita(buscar)} → {_cita(por)} ({veces} {'vez' if veces == 1 else 'veces'})"


def _tachar(doc, c: dict, fitz) -> str:
    """Redacción real: quita el texto del PDF y pone un recuadro negro encima."""
    buscar = _texto(c, "buscar")
    veces = 0
    quedan = []
    for n in _paginas_de(doc, c):
        pagina = doc[n - 1]
        lugares = _lugares(pagina, buscar, cualquier_caja=True)
        if lugares:
            _redactar(pagina, lugares, fitz, relleno=(0, 0, 0))
            veces += len(lugares)
        # Comprueba el resultado en el texto de la página: un dato sensible que sigue en el PDF no
        # puede darse por borrado.
        if buscar.casefold() in " ".join(pagina.get_text().split()).casefold():
            quedan.append(n)
    if not veces:
        raise _CambioInvalido(f"No encontré {_cita(buscar)}" + (f" en la página {c.get('pagina')}" if c.get("pagina") else "") + ".")
    if quedan:
        raise _CambioInvalido(
            f"Taché {veces} vez/veces {_cita(buscar)}, pero el texto SIGUE en la(s) página(s) "
            f"{', '.join(map(str, quedan))} (partido en varias líneas o con otra letra): NO está quitado del "
            f"todo. Tacha cada trozo por separado y vuelve a comprobarlo.")
    return f"{_cita(buscar)} tachado ({veces} {'vez' if veces == 1 else 'veces'}; comprobado: el texto ya no está en el PDF)"


_ACCIONES = {"reemplazar": _reemplazar, "tachar": _tachar}
_SINONIMOS = {"redactar": "tachar", "ocultar": "tachar", "borrar": "reemplazar"}

# Acciones que admite `editar_pdf`, una por línea.
ACCIONES_PDF = {
    "reemplazar": "Cambia un texto de una línea en su mismo sitio (misma línea base, tamaño y color; letra estándar "
                  "parecida). Con por=\"\" lo borra. Campos: buscar, por, pagina (opcional).",
    "tachar": "Quita un texto del PDF y deja un recuadro negro encima (datos sensibles). Campos: buscar, pagina (opcional).",
}


def editar_pdf(origen: str, destino: str, cambios: list) -> dict:
    """Aplica `cambios` a una COPIA de `origen` y la escribe en `destino` (solo si se aplicó alguno)."""
    informe = {"aplicados": [], "fallidos": [], "guardado": False}
    if os.path.normcase(os.path.abspath(origen)) == os.path.normcase(os.path.abspath(destino)):
        informe["fallidos"].append("El destino no puede ser el mismo fichero que el original: escribe una copia.")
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
        import fitz
    except ImportError:
        informe["fallidos"].append("Falta PyMuPDF (`fitz`) para editar PDFs.")
        return informe
    with _BLOQUEO_PDF:
        try:
            doc = _abrir(origen)
        except _CambioInvalido as e:
            informe["fallidos"].append(str(e))
            return informe
        try:
            if not any(_lineas(p) for p in doc):
                informe["fallidos"].append("Es un PDF escaneado (solo imágenes): no tiene texto que cambiar.")
                return informe
            for i, c in enumerate(cambios, 1):
                c = c if isinstance(c, dict) else {}
                accion = str(c.get("accion") or c.get("action") or c.get("tipo") or "").strip().lower() or (
                    "reemplazar" if "buscar" in c else "")
                accion = _SINONIMOS.get(accion, accion)
                funcion = _ACCIONES.get(accion)
                try:
                    if funcion is None:
                        raise _CambioInvalido(f"Acción desconocida «{accion}». En un PDF valen: {', '.join(ACCIONES_PDF)}.")
                    if accion == "reemplazar" and "por" not in c and str(c.get("accion", "")).lower() == "borrar":
                        c = dict(c, por="")
                    informe["aplicados"].append(f"Cambio {i} ({accion}): {funcion(doc, c, fitz)}")
                except _CambioInvalido as exc:
                    informe["fallidos"].append(f"Cambio {i} ({accion or 'sin acción'}): {exc}")
                except Exception as exc:
                    informe["fallidos"].append(f"Cambio {i} ({accion or 'sin acción'}): no se pudo aplicar ({exc}).")
            if informe["aplicados"]:
                try:
                    os.makedirs(os.path.dirname(os.path.abspath(destino)), exist_ok=True)
                    doc.save(destino, garbage=3, deflate=True)
                    informe["guardado"] = True
                except Exception as exc:
                    informe["fallidos"].append(f"No pude guardar «{destino}»: {exc}.")
        finally:
            doc.close()
    return informe


def main():
    parser = argparse.ArgumentParser(
        description="Convierte HTML a PDF usando Playwright Chromium (interfaz compatible con wkhtmltopdf)",
    )
    parser.add_argument("input_html",           help="Archivo HTML de entrada")
    parser.add_argument("output_pdf", nargs="?", help="Archivo PDF de salida (opcional)")
    parser.add_argument("--page-size",    default="Letter",  help="Tamaño de pagina: Letter (carta), A4, Legal")
    parser.add_argument("--orientation",  default="Portrait", help="Portrait o Landscape")
    parser.add_argument("--margin-top",   default=MARGENES_POR_DEFECTO["top"], type=int)
    parser.add_argument("--margin-bottom", default=MARGENES_POR_DEFECTO["bottom"], type=int)
    parser.add_argument("--margin-left",  default=MARGENES_POR_DEFECTO["left"], type=int)
    parser.add_argument("--margin-right", default=MARGENES_POR_DEFECTO["right"], type=int)
    parser.add_argument("--no-background", action="store_true")
    parser.add_argument("--no-page-numbers", action="store_true")
    parser.add_argument("--zoom",         default=1.0, type=float)

    args = parser.parse_args()

    try:
        pdf_out = convert(
            input_html    = args.input_html,
            output_pdf    = args.output_pdf,
            page_size     = args.page_size,
            orientation   = args.orientation,
            margin_top    = args.margin_top,
            margin_bottom = args.margin_bottom,
            margin_left   = args.margin_left,
            margin_right  = args.margin_right,
            no_background = args.no_background,
            page_numbers  = not args.no_page_numbers,
            zoom          = args.zoom,
        )
        try:
            if sys.platform == "win32":
                try:
                    os.startfile(pdf_out)
                except Exception:
                    import webbrowser
                    webbrowser.open(f"file:///{os.path.abspath(pdf_out).replace(os.sep, '/')}")
            elif sys.platform == "darwin":
                import subprocess
                subprocess.run(["open", pdf_out], check=False)
            else:
                import subprocess
                subprocess.run(["xdg-open", pdf_out], check=False)
        except Exception:
            pass
        sys.exit(0)
    except Exception as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
