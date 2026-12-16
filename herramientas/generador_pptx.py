"""Genera presentaciones PowerPoint (.pptx) desde JSON, Markdown o YAML con diseño y gráficos."""

import os
import re
import sys
import copy
import json
import argparse
from types import SimpleNamespace
from lxml import etree
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.enum.text import PP_ALIGN
from pptx.enum.shapes import MSO_SHAPE
from pptx.dml.color import RGBColor

# Configuración de codificación UTF-8 en consola de Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

def hex_to_rgb(hex_str):
    """Convierte un color en hexadecimal (con o sin #) a RGBColor de python-pptx."""
    if not hex_str or not isinstance(hex_str, str):
        return RGBColor(0x1E, 0x3A, 0x8A)
    hex_str = hex_str.lstrip('#').strip()
    if len(hex_str) > 6:
        hex_str = hex_str[:6]
    elif len(hex_str) == 3:
        hex_str = ''.join([c*2 for c in hex_str])
    elif len(hex_str) < 6:
        hex_str = hex_str.ljust(6, '0')
    try:
        r = int(hex_str[0:2], 16)
        g = int(hex_str[2:4], 16)
        b = int(hex_str[4:6], 16)
        return RGBColor(r, g, b)
    except Exception:
        return RGBColor(0x1E, 0x3A, 0x8A)


def texto_sobre(fondo_hex, oscuro="0F172A", claro="FFFFFF"):
    """Devuelve el color de texto legible sobre `fondo_hex`: oscuro en fondos claros.

    Luminancia relativa de WCAG con corte en 0,2: ahí blanco y oscuro dan el mismo contraste.
    """
    c = hex_to_rgb(fondo_hex)

    def canal(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    luminancia = 0.2126 * canal(c[0]) + 0.7152 * canal(c[1]) + 0.0722 * canal(c[2])
    return oscuro if luminancia > 0.2 else claro

# Temas visuales predefinidos.
TEMAS = {
    "dark_bento": {
        "bg": "0F172A",
        "card_bg": "1E293B",
        "card_border": "334155",
        "text_primary": "F8FAFC",
        "text_muted": "94A3B8",
        "accent_1": "38BDF8",
        "accent_2": "C084FC",
        "accent_3": "34D399",
        "font_family": "Calibri"
    },
    "canva_creative": {
        "bg": "F8FAFC",
        "card_bg": "EEF2FF",
        "card_border": "C7D2FE",
        "text_primary": "0F172A",
        "text_muted": "475569",
        "accent_1": "4F46E5",
        "accent_2": "059669",
        "accent_3": "E11D48",
        "font_family": "Calibri"
    },
    "corporate_executive": {
        "bg": "FFFFFF",
        "card_bg": "F8FAFC",
        "card_border": "E2E8F0",
        "text_primary": "0F172A",
        "text_muted": "64748B",
        "accent_1": "1E3A8A",
        "accent_2": "D97706",
        "accent_3": "2563EB",
        "font_family": "Calibri"
    },
    "neon_cyberpunk": {
        "bg": "0B0F19",
        "card_bg": "131A29",
        "card_border": "EC4899",
        "text_primary": "FFFFFF",
        "text_muted": "9CA3AF",
        "accent_1": "06B6D4",
        "accent_2": "EC4899",
        "accent_3": "FACC15",
        "font_family": "Calibri"
    },
    "minimal_editorial": {
        "bg": "FAF8F5",
        "card_bg": "FFFFFF",
        "card_border": "E5E0D8",
        "text_primary": "1C1917",
        "text_muted": "78716C",
        "accent_1": "B45309",
        "accent_2": "44403C",
        "accent_3": "D97706",
        "font_family": "Georgia"
    },
    "vibrant_roadmap": {
        "bg": "F1F5F9",
        "card_bg": "8B5CF6",
        "card_border": "CBD5E1",
        "text_primary": "0F172A",
        "text_muted": "475569",
        "accent_1": "8B5CF6",
        "accent_2": "EC4899",
        "accent_3": "3B82F6",
        "font_family": "Calibri"
    }
}

from pptx.oxml import parse_xml

# XMLs de Transiciones Nativas de PowerPoint
TRANSICIONES_XML = {
    "fade": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:fade/></p:transition>',
    "push": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:push dir="r"/></p:transition>',
    "wipe": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:wipe dir="l"/></p:transition>',
    "zoom": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:zoom dir="in"/></p:transition>',
    "cover": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:cover dir="r"/></p:transition>',
    "dissolve": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:dissolve/></p:transition>',
    "wheel": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:wheel spoke="4"/></p:transition>',
    "split": '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" spd="med"><p:split dir="in" orient="horz"/></p:transition>'
}

def apply_transition(slide, trans_type="fade"):
    if not trans_type or trans_type == "none":
        return
    trans_type = trans_type.lower()
    xml_str = TRANSICIONES_XML.get(trans_type, TRANSICIONES_XML["fade"])
    try:
        transition_elm = parse_xml(xml_str)
        slide._element.append(transition_elm)
    except Exception:
        pass

def add_solid_bg(slide, prs, color_hex, slide_idx=0, accent_hex=None, accent_sec_hex=None):
    bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    bg.fill.solid()
    bg.fill.fore_color.rgb = hex_to_rgb(color_hex)
    bg.line.fill.background()

    # Fondo y adornos que varían según el índice de la diapositiva.
    if slide_idx == 0:
        # Portada: Gran arco superior de acento
        if accent_hex:
            circ1 = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(10.2), Inches(-2.0), Inches(5.0), Inches(5.0))
            circ1.fill.solid()
            circ1.fill.fore_color.rgb = hex_to_rgb(accent_hex)
            circ1.line.fill.background()
    elif slide_idx % 3 == 1:
        # Trama de puntos halftone en esquina superior derecha
        add_halftone_pattern(slide, start_x=11.2, start_y=0.4, cols=5, rows=4, dot_color=accent_hex or "94A3B8")
    elif slide_idx % 3 == 2:
        # Trama de puntos en esquina inferior izquierda
        add_halftone_pattern(slide, start_x=0.5, start_y=5.2, cols=5, rows=4, dot_color=accent_sec_hex or "38BDF8")

    # Franja superior discreta de acento
    top_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(0.06))
    top_bar.fill.solid()
    top_bar.fill.fore_color.rgb = hex_to_rgb(accent_hex or "38BDF8")
    top_bar.line.fill.background()
    return bg

def add_drop_shadow(shape, offset_x=2, offset_y=2, blur=4, opacity=0.15, color_hex="000000"):
    """Añade una sombra a una forma editando su XML (OpenXML)."""
    try:
        color_clean = color_hex.lstrip('#').strip()
        if len(color_clean) != 6:
            color_clean = "000000"
        dist_val = int((offset_x + offset_y) * 12700 / 2)
        blur_val = int(blur * 12700)
        alpha_val = int(opacity * 100000)

        shadow_xml = f'''
        <a:effectLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
            <a:outerShdw blurRad="{blur_val}" dist="{dist_val}" dir="2700000" algn="tl" rotWithShape="0">
                <a:srgbClr val="{color_clean}">
                    <a:alpha val="{alpha_val}"/>
                </a:srgbClr>
            </a:outerShdw>
        </a:effectLst>
        '''
        shape.element.spPr.append(parse_xml(shadow_xml))
    except Exception:
        pass

def add_footer(slide, prs, current_page, total_pages, title_text="", font_name="Calibri", text_hex="94A3B8"):
    """Añade pie de página con número de página y título."""
    if current_page <= 1:
        return
    txBox = slide.shapes.add_textbox(Inches(1.0), Inches(7.0), Inches(11.333), Inches(0.3))
    tf = txBox.text_frame
    tf.word_wrap = True
    tf.margin_top = tf.margin_bottom = tf.margin_left = tf.margin_right = 0
    p = tf.paragraphs[0]
    p.text = f"{title_text}   •   Diapositiva {current_page} de {total_pages}"
    p.font.size = Pt(9)
    p.font.name = font_name
    p.font.color.rgb = hex_to_rgb(text_hex)

def add_halftone_pattern(slide, start_x, start_y, cols=6, rows=5, dot_size=0.08, spacing=0.25, dot_color="94A3B8"):
    """Dibuja una trama de puntos decorativa.

    `start_x` y `start_y` van en pulgadas, no en EMU.
    """
    for r in range(rows):
        for c in range(cols):
            x = Inches(start_x + c * spacing)
            y = Inches(start_y + r * spacing)
            dot = slide.shapes.add_shape(MSO_SHAPE.OVAL, x, y, Inches(dot_size), Inches(dot_size))
            dot.fill.solid()
            dot.fill.fore_color.rgb = hex_to_rgb(dot_color)
            dot.line.fill.background()

def add_sticky_note(slide, left, top, width, height, title, body, bg_hex="FEF08A", accent_hex="D97706"):
    """Dibuja una nota adhesiva con título y cuerpo."""
    note = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, height)
    note.fill.solid()
    note.fill.fore_color.rgb = hex_to_rgb(bg_hex)
    note.line.color.rgb = hex_to_rgb(accent_hex)
    note.line.width = Pt(1.5)
    add_drop_shadow(note, offset_x=3, offset_y=3, blur=6, opacity=0.2, color_hex="78716C")

    tape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left + width/2 - Inches(0.6), top - Inches(0.12), Inches(1.2), Inches(0.25))
    tape.fill.solid()
    tape.fill.fore_color.rgb = hex_to_rgb("FDE047")
    tape.line.fill.background()

    txBox = slide.shapes.add_textbox(left + Inches(0.15), top + Inches(0.2), width - Inches(0.3), height - Inches(0.3))
    tf = txBox.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = f"📌 {title}"
    p.font.size = Pt(15)
    p.font.bold = True
    p.font.name = "Segoe Print"
    p.font.color.rgb = hex_to_rgb(accent_hex)

    if body:
        p2 = tf.add_paragraph()
        p2.text = body
        p2.font.size = Pt(13)
        p2.font.italic = True
        p2.font.name = "Georgia"
        p2.font.color.rgb = hex_to_rgb("44403C")
        p2.space_before = Pt(8)
    return note

def add_card(slide, left, top, width, height, bg_hex, border_hex=None, border_width=1.5, shadow=True):
    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
    card.fill.solid()
    card.fill.fore_color.rgb = hex_to_rgb(bg_hex)
    if border_hex:
        card.line.color.rgb = hex_to_rgb(border_hex)
        card.line.width = Pt(border_width)
    else:
        card.line.fill.background()
    if shadow:
        add_drop_shadow(card, offset_x=2, offset_y=2, blur=4, opacity=0.12)
    return card

def add_pill(slide, left, top, width, height, text, bg_hex, text_hex, font_name="Calibri"):
    pill = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
    pill.fill.solid()
    pill.fill.fore_color.rgb = hex_to_rgb(bg_hex)
    pill.line.fill.background()
    tf = pill.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    p = tf.paragraphs[0]
    p.text = str(text).upper()
    p.alignment = PP_ALIGN.CENTER
    p.font.size = Pt(10)
    p.font.bold = True
    p.font.color.rgb = hex_to_rgb(text_hex)
    p.font.name = font_name
    return pill

def generar_vector_tematico(categoria="ciberseguridad", subtema="virus", output_path=None):
    """Genera una ilustración temática de 800x800 px con PIL."""
    try:
        from PIL import Image, ImageDraw
        if not output_path:
            out_dir = os.path.abspath("scratch/vectores_generados")
            os.makedirs(out_dir, exist_ok=True)
            clean_cat = "".join([c for c in str(categoria) if c.isalnum()])
            output_path = os.path.join(out_dir, f"vector_{clean_cat or 'tech'}.png")
        
        cat = str(categoria).lower()
        img = Image.new("RGBA", (800, 800), (15, 23, 42, 255))
        draw = ImageDraw.Draw(img)
        
        # Trama de puntos de fondo.
        for x in range(40, 760, 40):
            for y in range(40, 760, 40):
                draw.ellipse([x, y, x+3, y+3], fill=(51, 65, 85, 150))
                
        if any(k in cat for k in ["ciber", "virus", "seguridad", "amenaza", "hack"]):
            # Escudo hexagonal con candado.
            draw.polygon([(400, 100), (650, 220), (650, 520), (400, 700), (150, 520), (150, 220)], fill=(30, 41, 59), outline=(6, 182, 212), width=6)
            draw.polygon([(400, 140), (610, 240), (610, 490), (400, 650), (190, 490), (190, 240)], outline=(236, 72, 153), width=4)
            
            draw.rectangle([340, 360, 460, 480], fill=(236, 72, 153), outline=(255, 255, 255), width=3)
            draw.arc([360, 280, 440, 380], start=180, end=360, fill=(6, 182, 212), width=6)
            
            draw.line([400, 200, 400, 260], fill=(250, 204, 21), width=4)
            draw.line([250, 320, 310, 350], fill=(6, 182, 212), width=3)
            draw.line([550, 320, 490, 350], fill=(6, 182, 212), width=3)
            draw.text((330, 520), "SHIELD ACTIVE", fill=(255, 255, 255))
            
        elif any(k in cat for k in ["negocio", "startup", "finanz", "mercado"]):
            draw.rectangle([100, 600, 200, 700], fill=(79, 70, 229))
            draw.rectangle([250, 450, 350, 700], fill=(6, 182, 212))
            draw.rectangle([400, 300, 500, 700], fill=(16, 185, 129))
            draw.rectangle([550, 150, 650, 700], fill=(236, 72, 153))
            draw.line([150, 550, 300, 400, 450, 250, 600, 100], fill=(250, 204, 21), width=8)
            draw.polygon([(600, 80), (630, 120), (580, 130)], fill=(250, 204, 21))
            draw.text((310, 720), "GROWTH MATRIX", fill=(255, 255, 255))
            
        else:
            draw.ellipse([200, 200, 600, 600], outline=(6, 182, 212), width=6)
            draw.ellipse([280, 280, 520, 520], fill=(30, 41, 59), outline=(236, 72, 153), width=4)
            draw.text((340, 390), "ATLAS VECTOR CORE", fill=(255, 255, 255))
            
        img.save(output_path)
        return output_path
    except Exception:
        return None

def add_image_card(slide, left, top, width, height, image_path=None, label="[🖼️ RECURSO VECTORIAL / MARCA]", border_hex="38BDF8"):
    """Inserta `image_path` si existe; si no, genera un vector temático."""
    target_path = image_path
    if not target_path or not os.path.exists(target_path):
        cat_key = label if label else "ciberseguridad"
        target_path = generar_vector_tematico(categoria=cat_key)

    if target_path and os.path.exists(target_path):
        try:
            pic = slide.shapes.add_picture(target_path, left, top, width=width, height=height)
            return pic
        except Exception:
            pass

    card = add_card(slide, left, top, width, height, "1E293B", border_hex=border_hex, border_width=2.0)
    txBox = slide.shapes.add_textbox(left + Inches(0.2), top + height/2 - Inches(0.6), width - Inches(0.4), Inches(1.2))
    tf = txBox.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "🖼️"
    p.alignment = PP_ALIGN.CENTER
    p.font.size = Pt(36)
    return card

TIPOS_DE_DIAPOSITIVA = {
    "portada": ("portada",),
    "bento_grid": ("bento_grid", "tarjetas"),
    "kpis": ("kpis", "metricas"),
    "timeline": ("timeline", "roadmap", "proceso"),
    "vs_comparativa": ("vs_comparativa", "comparativa", "foda", "pros_cons"),
    "lista_filas": ("lista_filas", "lista_pasos", "puntos_clave"),
    "cita": ("cita", "pull_quote"),
    "nota_adhesiva": ("nota_adhesiva", "post_it", "nota_mano"),
    "cierre": ("cierre", "fin", "cta", "final", "cierre_cta"),
}


def _tipo_de(item):
    return str(item.get("tipo", "portada")).strip().lower()


def build_pptx_from_json(json_data):
    """Construye un .pptx a partir del objeto JSON `json_data`."""
    prs = Presentation()
    prs.slide_width = Inches(13.333) # 16:9 Panorámico
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    nombre_tema = json_data.get("tema", "dark_bento").lower().replace(" ", "_")
    tema = dict(TEMAS.get(nombre_tema, TEMAS["dark_bento"]))

    # Aplica `custom_colors` sobre una copia del tema para no alterar TEMAS.
    # Un valor vacío no sustituye al del tema.
    custom = json_data.get("custom_colors")
    if isinstance(custom, dict):
        for clave in ("bg", "card_bg", "card_border", "text_primary", "accent_1"):
            if custom.get(clave):
                tema[clave] = custom[clave]

    font_family = json_data.get("font_family", tema["font_family"])
    transicion_global = json_data.get("transicion") or json_data.get("metadata", {}).get("transicion") or "fade"

    diapositivas = json_data.get("diapositivas", [])
    desconocidos = [f"la {n} ({item.get('tipo')!r})" for n, item in enumerate(diapositivas, 1)
                    if not any(_tipo_de(item) in alias for alias in TIPOS_DE_DIAPOSITIVA.values())]
    if desconocidos:
        raise ValueError(
            "Tipo de diapositiva desconocido en " + ", ".join(desconocidos) + ". Tipos válidos: "
            + "; ".join(" / ".join(alias) for alias in TIPOS_DE_DIAPOSITIVA.values()) + ".")
    total_slides = len(diapositivas)
    titulo_pres = json_data.get("metadata", {}).get("titulo", "ATLAS Presentation")

    for idx, item in enumerate(diapositivas):
        tipo = _tipo_de(item)
        trans_type = item.get("transicion", transicion_global)
        slide = prs.slides.add_slide(blank_layout)
        add_solid_bg(slide, prs, tema["bg"], slide_idx=idx, accent_hex=tema["card_border"], accent_sec_hex=tema["accent_1"])
        apply_transition(slide, trans_type)
        add_footer(slide, prs, idx + 1, total_slides, titulo_pres, font_family, tema["text_muted"])

        if tipo in TIPOS_DE_DIAPOSITIVA["portada"]:
            tag = item.get("tag", "PRESENTACIÓN EJECUTIVA").upper()
            titulo = item.get("titulo", "Título Principal de Impacto")
            subtitulo = item.get("subtitulo", "Subtítulo o Resumen Ejecutivo del Proyecto")
            img_path = item.get("imagen_path")

            tx_cat = slide.shapes.add_textbox(Inches(0.8), Inches(0.5), Inches(11.733), Inches(0.4))
            p_cat = tx_cat.text_frame.paragraphs[0]
            p_cat.text = f"01. {tag}"
            p_cat.font.size = Pt(11)
            p_cat.font.bold = True
            p_cat.font.name = font_family
            p_cat.font.color.rgb = hex_to_rgb(tema["accent_1"])

            if img_path and os.path.exists(img_path):
                add_card(slide, Inches(0.8), Inches(1.2), Inches(7.5), Inches(5.5), tema["card_bg"], tema["accent_1"], border_width=2.0)
                tx_hero = slide.shapes.add_textbox(Inches(1.1), Inches(1.6), Inches(6.9), Inches(4.7))
                tf_h = tx_hero.text_frame
                tf_h.word_wrap = True
                ph0 = tf_h.paragraphs[0]
                ph0.text = titulo
                ph0.font.size = Pt(32)
                ph0.font.bold = True
                ph0.font.name = font_family
                ph0.font.color.rgb = hex_to_rgb(tema["text_primary"])

                if subtitulo:
                    ph1 = tf_h.add_paragraph()
                    ph1.text = subtitulo
                    ph1.font.size = Pt(14)
                    ph1.font.name = font_family
                    ph1.font.color.rgb = hex_to_rgb(tema["text_muted"])
                    ph1.space_before = Pt(16)

                add_image_card(slide, Inches(8.6), Inches(1.2), Inches(3.933), Inches(5.5), image_path=img_path, border_hex=tema["accent_2"])
            else:
                add_card(slide, Inches(0.8), Inches(1.2), Inches(11.733), Inches(5.5), tema["card_bg"], tema["accent_1"], border_width=2.0)
                tx_hero = slide.shapes.add_textbox(Inches(1.3), Inches(1.8), Inches(10.733), Inches(4.3))
                tf_h = tx_hero.text_frame
                tf_h.word_wrap = True
                ph0 = tf_h.paragraphs[0]
                ph0.text = titulo
                ph0.font.size = Pt(36)
                ph0.font.bold = True
                ph0.font.name = font_family
                ph0.font.color.rgb = hex_to_rgb(tema["text_primary"])

                if subtitulo:
                    ph1 = tf_h.add_paragraph()
                    ph1.text = subtitulo
                    ph1.font.size = Pt(16)
                    ph1.font.name = font_family
                    ph1.font.color.rgb = hex_to_rgb(tema["text_muted"])
                    ph1.space_before = Pt(16)

        elif tipo in TIPOS_DE_DIAPOSITIVA["bento_grid"]:
            tag = item.get("tag", "GRID DE CONTENIDO").upper()
            titulo = item.get("titulo", "Estructura Principal")
            tarjetas = item.get("tarjetas", [])

            add_pill(slide, Inches(1.0), Inches(0.8), Inches(2.8), Inches(0.35), tag, tema["accent_2"], tema["bg"], font_family)
            txBox = slide.shapes.add_textbox(Inches(1.0), Inches(1.3), Inches(11.333), Inches(0.8))
            tf = txBox.text_frame
            p = tf.paragraphs[0]
            p.text = titulo
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            num_cards = min(len(tarjetas), 4)
            if num_cards > 0:
                # Las n tarjetas y sus n-1 huecos de 0,3 in ocupan 11,333 in de ancho útil.
                card_w = Inches((11.333 - 0.3 * (num_cards - 1)) / num_cards)
                spacing = Inches(0.3)
                start_x = Inches(1.0)

                for i in range(num_cards):
                    t = tarjetas[i]
                    x = start_x + i * (card_w + spacing)
                    t_title = t.get("titulo", f"Pilar {i+1}")
                    t_desc = t.get("descripcion", "")
                    accent_color = t.get("color", tema[f"accent_{(i%3)+1}"])

                    add_card(slide, x, Inches(2.4), card_w, Inches(4.3), tema["card_bg"], accent_color)

                    txBox = slide.shapes.add_textbox(x + Inches(0.25), Inches(2.7), card_w - Inches(0.5), Inches(3.7))
                    tf = txBox.text_frame
                    tf.word_wrap = True
                    
                    p = tf.paragraphs[0]
                    p.text = t_title
                    p.font.size = Pt(20)
                    p.font.bold = True
                    p.font.name = font_family
                    p.font.color.rgb = hex_to_rgb(accent_color)

                    if "puntos" in t and isinstance(t["puntos"], list):
                        for p_idx, pt_text in enumerate(t["puntos"]):
                            p_pt = tf.add_paragraph()
                            p_pt.text = f"• {pt_text}"
                            p_pt.font.size = Pt(13)
                            p_pt.font.name = font_family
                            p_pt.font.color.rgb = hex_to_rgb(tema["text_muted"])
                            p_pt.space_before = Pt(6)
                    elif t_desc:
                        p2 = tf.add_paragraph()
                        p2.text = t_desc
                        p2.font.size = Pt(14)
                        p2.font.name = font_family
                        p2.font.color.rgb = hex_to_rgb(tema["text_muted"])
                        p2.space_before = Pt(12)

        elif tipo in TIPOS_DE_DIAPOSITIVA["kpis"]:
            tag = item.get("tag", "MÉTRICAS CLAVE").upper()
            titulo = item.get("titulo", "Resultados Destacados")
            metricas = item.get("metricas", [])

            add_pill(slide, Inches(1.0), Inches(0.8), Inches(2.8), Inches(0.35), tag, tema["accent_3"], tema["bg"], font_family)
            txBox = slide.shapes.add_textbox(Inches(1.0), Inches(1.3), Inches(11.333), Inches(0.8))
            tf = txBox.text_frame
            p = tf.paragraphs[0]
            p.text = titulo
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            num_m = min(len(metricas), 3)
            if num_m > 0:
                card_w = Inches(3.6)
                spacing = Inches(0.3)
                start_x = Inches(1.0)

                for i in range(num_m):
                    m = metricas[i]
                    x = start_x + i * (card_w + spacing)
                    val = m.get("valor", "100%")
                    lbl = m.get("etiqueta", "Métrica")
                    cambio = m.get("cambio", "")
                    color = m.get("color", tema[f"accent_{(i%3)+1}"])

                    add_card(slide, x, Inches(2.4), card_w, Inches(4.2), tema["card_bg"], color, border_width=2.0)

                    txBox = slide.shapes.add_textbox(x + Inches(0.2), Inches(2.8), card_w - Inches(0.4), Inches(3.6))
                    tf = txBox.text_frame
                    tf.word_wrap = True
                    
                    p = tf.paragraphs[0]
                    p.text = str(val)
                    p.alignment = PP_ALIGN.CENTER
                    p.font.size = Pt(48)
                    p.font.bold = True
                    p.font.name = font_family
                    p.font.color.rgb = hex_to_rgb(color)

                    if cambio:
                        p_c = tf.add_paragraph()
                        p_c.text = str(cambio)
                        p_c.alignment = PP_ALIGN.CENTER
                        p_c.font.size = Pt(14)
                        p_c.font.bold = True
                        p_c.font.name = font_family
                        p_c.font.color.rgb = hex_to_rgb(tema["accent_2"])
                        p_c.space_before = Pt(4)

                    p2 = tf.add_paragraph()
                    p2.text = str(lbl)
                    p2.alignment = PP_ALIGN.CENTER
                    p2.font.size = Pt(15)
                    p2.font.name = font_family
                    p2.font.color.rgb = hex_to_rgb(tema["text_primary"])
                    p2.space_before = Pt(12)

        elif tipo in TIPOS_DE_DIAPOSITIVA["timeline"]:
            tag = item.get("tag", "LÍNEA DE TIEMPO").upper()
            titulo = item.get("titulo", "Fases del Proyecto")
            pasos = item.get("pasos", [])

            add_pill(slide, Inches(1.0), Inches(0.8), Inches(2.8), Inches(0.35), tag, tema["accent_1"], tema["bg"], font_family)
            txBox = slide.shapes.add_textbox(Inches(1.0), Inches(1.3), Inches(11.333), Inches(0.8))
            tf = txBox.text_frame
            p = tf.paragraphs[0]
            p.text = titulo
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            conn = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.5), Inches(3.8), Inches(10.3), Inches(0.08))
            conn.fill.solid()
            conn.fill.fore_color.rgb = hex_to_rgb(tema["card_border"])
            conn.line.fill.background()

            num_p = min(len(pasos), 4)
            if num_p > 0:
                card_w = Inches((11.333 - 0.3 * (num_p - 1)) / num_p)
                spacing = Inches(0.3)
                start_x = Inches(1.0)

                for i in range(num_p):
                    paso = pasos[i]
                    x = start_x + i * (card_w + spacing)
                    num_str = paso.get("numero", f"0{i+1}")
                    p_title = paso.get("titulo", f"Fase {i+1}")
                    p_desc = paso.get("descripcion", "")
                    color = paso.get("color", tema[f"accent_{(i%3)+1}"])

                    add_card(slide, x, Inches(2.4), card_w, Inches(4.3), color)
                    # El color del texto se elige según el fondo de la tarjeta (texto_sobre),
                    # para que se lea.
                    tinta = texto_sobre(color)

                    txBox = slide.shapes.add_textbox(x + Inches(0.2), Inches(2.6), card_w - Inches(0.4), Inches(3.8))
                    tf = txBox.text_frame
                    tf.word_wrap = True

                    p = tf.paragraphs[0]
                    p.text = num_str
                    p.font.size = Pt(36)
                    p.font.bold = True
                    p.font.name = font_family
                    p.font.color.rgb = hex_to_rgb(tinta)

                    p2 = tf.add_paragraph()
                    p2.text = p_title
                    p2.font.size = Pt(18)
                    p2.font.bold = True
                    p2.font.name = font_family
                    p2.font.color.rgb = hex_to_rgb(tinta)
                    p2.space_before = Pt(6)

                    p3 = tf.add_paragraph()
                    p3.text = p_desc
                    p3.font.size = Pt(13)
                    p3.font.name = font_family
                    p3.font.color.rgb = hex_to_rgb(tinta)
                    p3.space_before = Pt(6)

        elif tipo in TIPOS_DE_DIAPOSITIVA["vs_comparativa"]:
            tag = item.get("tag", "COMPARATIVA").upper()
            titulo = item.get("titulo", "Análisis Comparativo")
            col_izq = item.get("columna_izq", {})
            col_der = item.get("columna_der", {})

            add_pill(slide, Inches(1.0), Inches(0.8), Inches(2.8), Inches(0.35), tag, tema["accent_1"], tema["bg"], font_family)
            txBox = slide.shapes.add_textbox(Inches(1.0), Inches(1.3), Inches(11.333), Inches(0.8))
            tf = txBox.text_frame
            p = tf.paragraphs[0]
            p.text = titulo
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            w_col = Inches(5.4)
            add_card(slide, Inches(1.0), Inches(2.3), w_col, Inches(4.5), tema["card_bg"], tema["accent_1"], border_width=2.0)
            add_card(slide, Inches(6.933), Inches(2.3), w_col, Inches(4.5), tema["card_bg"], tema["accent_2"], border_width=2.0)

            tx_izq = slide.shapes.add_textbox(Inches(1.2), Inches(2.5), Inches(5.0), Inches(4.1))
            tf_i = tx_izq.text_frame
            tf_i.word_wrap = True
            p_i = tf_i.paragraphs[0]
            p_i.text = col_izq.get("titulo", "Opción A")
            p_i.font.size = Pt(22)
            p_i.font.bold = True
            p_i.font.name = font_family
            p_i.font.color.rgb = hex_to_rgb(tema["accent_1"])

            for item_text in col_izq.get("puntos", [col_izq.get("descripcion", "")]):
                if item_text:
                    pi = tf_i.add_paragraph()
                    pi.text = f"✔  {item_text}"
                    pi.font.size = Pt(14)
                    pi.font.name = font_family
                    pi.font.color.rgb = hex_to_rgb(tema["text_muted"])
                    pi.space_before = Pt(10)

            tx_der = slide.shapes.add_textbox(Inches(7.133), Inches(2.5), Inches(5.0), Inches(4.1))
            tf_d = tx_der.text_frame
            tf_d.word_wrap = True
            p_d = tf_d.paragraphs[0]
            p_d.text = col_der.get("titulo", "Opción B")
            p_d.font.size = Pt(22)
            p_d.font.bold = True
            p_d.font.name = font_family
            p_d.font.color.rgb = hex_to_rgb(tema["accent_2"])

            for item_text in col_der.get("puntos", [col_der.get("descripcion", "")]):
                if item_text:
                    pd = tf_d.add_paragraph()
                    pd.text = f"★  {item_text}"
                    pd.font.size = Pt(14)
                    pd.font.name = font_family
                    pd.font.color.rgb = hex_to_rgb(tema["text_muted"])
                    pd.space_before = Pt(10)

        elif tipo in TIPOS_DE_DIAPOSITIVA["lista_filas"]:
            tag = item.get("tag", "PUNTOS CLAVE").upper()
            titulo = item.get("titulo", "Aspectos Destacados")
            filas = item.get("filas", [])

            add_pill(slide, Inches(1.0), Inches(0.8), Inches(2.8), Inches(0.35), tag, tema["accent_2"], tema["bg"], font_family)
            txBox = slide.shapes.add_textbox(Inches(1.0), Inches(1.3), Inches(11.333), Inches(0.8))
            tf = txBox.text_frame
            p = tf.paragraphs[0]
            p.text = titulo
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            num_f = min(len(filas), 4)
            if num_f > 0:
                row_h = Inches(4.3 / num_f - 0.15)
                start_y = Inches(2.3)

                for i in range(num_f):
                    f_item = filas[i]
                    y = start_y + i * (row_h + Inches(0.15))
                    f_title = f_item.get("titulo", f"Punto {i+1}")
                    f_desc = f_item.get("descripcion", "")
                    color = f_item.get("color", tema[f"accent_{(i%3)+1}"])

                    add_card(slide, Inches(1.0), y, Inches(11.333), row_h, tema["card_bg"], color, border_width=1.5)

                    add_pill(slide, Inches(1.2), y + Inches(0.15), Inches(0.8), row_h - Inches(0.3), f"0{i+1}", color, "FFFFFF", font_family)

                    txBox = slide.shapes.add_textbox(Inches(2.2), y + Inches(0.1), Inches(9.8), row_h - Inches(0.2))
                    tf = txBox.text_frame
                    tf.word_wrap = True
                    p = tf.paragraphs[0]
                    p.text = f_title
                    p.font.size = Pt(17)
                    p.font.bold = True
                    p.font.name = font_family
                    p.font.color.rgb = hex_to_rgb(color)

                    if f_desc:
                        p2 = tf.add_paragraph()
                        p2.text = f_desc
                        p2.font.size = Pt(13)
                        p2.font.name = font_family
                        p2.font.color.rgb = hex_to_rgb(tema["text_muted"])
                        p2.space_before = Pt(4)

        elif tipo in TIPOS_DE_DIAPOSITIVA["cita"]:
            texto_cita = item.get("cita", "“El diseño es el embajador silencioso de tu marca.”")
            autor = item.get("autor", "— Paul Rand")

            add_card(slide, Inches(1.5), Inches(1.5), Inches(10.333), Inches(4.8), tema["card_bg"], tema["card_border"])

            txBox = slide.shapes.add_textbox(Inches(2.0), Inches(2.2), Inches(9.333), Inches(3.4))
            tf = txBox.text_frame
            tf.word_wrap = True
            
            p = tf.paragraphs[0]
            p.text = texto_cita
            p.font.size = Pt(32)
            p.font.italic = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            if autor:
                p2 = tf.add_paragraph()
                p2.text = autor
                p2.font.size = Pt(18)
                p2.font.bold = True
                p2.font.name = font_family
                p2.font.color.rgb = hex_to_rgb(tema["accent_1"])
                p2.space_before = Pt(24)

        elif tipo in TIPOS_DE_DIAPOSITIVA["nota_adhesiva"]:
            tag = item.get("tag", "NOTAS DE TRABAJO").upper()
            titulo = item.get("titulo", "Apuntes y Consideraciones")
            notas = item.get("notas", [])

            add_pill(slide, Inches(1.0), Inches(0.8), Inches(2.8), Inches(0.35), tag, tema["accent_3"], tema["bg"], font_family)
            txBox = slide.shapes.add_textbox(Inches(1.0), Inches(1.3), Inches(11.333), Inches(0.8))
            tf = txBox.text_frame
            p = tf.paragraphs[0]
            p.text = titulo
            p.font.size = Pt(28)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb(tema["text_primary"])

            num_n = min(len(notas), 3)
            if num_n > 0:
                note_w = Inches(3.6)
                spacing = Inches(0.3)
                start_x = Inches(1.0)
                colors_postit = ["FEF08A", "FFEDD5", "E0F2FE"]
                colors_accent = ["D97706", "EA580C", "0284C7"]

                for i in range(num_n):
                    n_item = notas[i]
                    x = start_x + i * (note_w + spacing)
                    n_title = n_item.get("titulo", f"Nota {i+1}")
                    n_body = n_item.get("descripcion", "")
                    c_bg = colors_postit[i % 3]
                    c_acc = colors_accent[i % 3]

                    add_sticky_note(slide, x, Inches(2.3), note_w, Inches(4.3), n_title, n_body, bg_hex=c_bg, accent_hex=c_acc)

        elif tipo in TIPOS_DE_DIAPOSITIVA["cierre"]:
            tag = item.get("tag", "CIERRE").upper()
            titulo = item.get("titulo", "Gracias")
            subtitulo = item.get("subtitulo", "")

            bg_cierre = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
            bg_cierre.fill.solid()
            bg_cierre.fill.fore_color.rgb = hex_to_rgb(tema["accent_1"])
            bg_cierre.line.fill.background()

            franja_top = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(0.15))
            franja_top.fill.solid()
            franja_top.fill.fore_color.rgb = hex_to_rgb("FFFFFF")
            franja_top.line.fill.background()

            franja_bot = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, 0, prs.slide_height - Inches(0.15),
                prs.slide_width, Inches(0.15))
            franja_bot.fill.solid()
            franja_bot.fill.fore_color.rgb = hex_to_rgb("FFFFFF")
            franja_bot.line.fill.background()

            add_pill(slide, Inches(4.9), Inches(1.4), Inches(3.5), Inches(0.42),
                     tag, tema["card_bg"], tema["accent_1"], font_family)

            txBox = slide.shapes.add_textbox(
                Inches(1.0), Inches(2.1), Inches(11.333), Inches(2.4))
            tf = txBox.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.text = titulo
            p.alignment = PP_ALIGN.CENTER
            p.font.size = Pt(48)
            p.font.bold = True
            p.font.name = font_family
            p.font.color.rgb = hex_to_rgb("FFFFFF")

            sep = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE,
                Inches(5.1), Inches(4.6), Inches(3.133), Inches(0.05))
            sep.fill.solid()
            sep.fill.fore_color.rgb = hex_to_rgb("FFFFFF")
            sep.line.fill.background()

            if subtitulo:
                txBox2 = slide.shapes.add_textbox(
                    Inches(1.5), Inches(4.8), Inches(10.333), Inches(1.5))
                tf2 = txBox2.text_frame
                tf2.word_wrap = True
                p3 = tf2.paragraphs[0]
                p3.text = subtitulo
                p3.alignment = PP_ALIGN.CENTER
                p3.font.size = Pt(16)
                p3.font.name = font_family
                p3.font.color.rgb = hex_to_rgb("FFFFFF")

    return prs

def parse_markdown_to_pptx_json(md_text, tema="dark_bento"):
    """Convierte Markdown o un borrador simple en el JSON que espera `build_pptx_from_json`."""
    lines = [l.strip() for l in md_text.splitlines() if l.strip()]
    diapositivas = []
    
    current_slide = None
    title_main = "Presentación Creada por ATLAS"
    subtitle_main = ""

    for line in lines:
        if line.startswith("# "):
            title_main = line.lstrip("# ").strip()
        elif line.startswith("## "):
            if current_slide:
                diapositivas.append(current_slide)
            slide_title = line.lstrip("## ").strip()
            current_slide = {
                "tipo": "bento_grid",
                "tag": "SECCIÓN",
                "titulo": slide_title,
                "tarjetas": []
            }
        elif (line.startswith("- ") or line.startswith("* ")) and current_slide:
            item_text = line[2:].strip()
            parts = item_text.split(":", 1)
            if len(parts) == 2:
                t_head, t_desc = parts[0].strip(), parts[1].strip()
            else:
                t_head, t_desc = "Punto Clave", parts[0].strip()
            
            current_slide["tarjetas"].append({
                "titulo": t_head,
                "descripcion": t_desc
            })

    if current_slide:
        diapositivas.append(current_slide)

    diapositivas.insert(0, {
        "tipo": "portada",
        "tag": "PRESENTACIÓN AUTOMÁTICA",
        "titulo": title_main,
        "subtitulo": subtitle_main or "Generada automáticamente desde documento de texto"
    })

    return {
        "tema": tema,
        "diapositivas": diapositivas
    }

def compile_yaml_to_pptx(yaml_path: str, pptx_path: str = None) -> str:
    """Compila una especificación YAML, JSON o Markdown en un archivo PowerPoint (.pptx)."""
    input_path = os.path.abspath(yaml_path)
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Archivo de especificación no encontrado: {input_path}")

    if not pptx_path:
        pptx_path = os.path.splitext(input_path)[0] + ".pptx"
    output_pptx = os.path.abspath(pptx_path)

    out_dir = os.path.dirname(output_pptx)
    if out_dir and not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".json":
        with open(input_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    elif ext in [".yaml", ".yml"]:
        import yaml
        with open(input_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    else:
        with open(input_path, "r", encoding="utf-8") as f:
            raw_text = f.read()
        data = parse_markdown_to_pptx_json(raw_text)

    if isinstance(data, dict) and "presentacion" in data:
        pres = data["presentacion"]
        meta = pres.get("metadata", {})
        estilos = pres.get("estilos", {})
        slides = pres.get("diapositivas", [])
        
        json_data = {
            "tema": meta.get("tema_visual", "dark_bento"),
            "font_family": estilos.get("font_family", "Calibri"),
            "diapositivas": slides
        }
        if "palette" in estilos:
            pal = estilos["palette"]
            json_data["custom_colors"] = {
                "bg": pal.get("primario"),
                "card_bg": pal.get("secundario"),
                "accent_1": pal.get("acento")
            }
    else:
        json_data = data

    prs = build_pptx_from_json(json_data)
    prs.save(output_pptx)
    return output_pptx


# Ids estables de forma `d<diapositiva>f<id de forma>` para `inspeccionar_pptx`; el texto se cambia
# con `core.documentos`, que conserva el formato.

_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
_NSS = {"a": _NS_A, "p": _NS_P, "r": _NS_R, "p14": _NS_P14}
_XP_TROZOS = etree.XPath("./a:r/a:t | ./a:br | ./a:fld/a:t", namespaces=_NSS)
_XP_PARRAFOS = etree.XPath(".//a:p", namespaces=_NSS)
_XPATHS = {}


def _xp(elemento, expresion):
    """XPath con los prefijos a/p/r/p14 sobre cualquier elemento: `.xpath` de python-pptx no acepta
    `namespaces=` y el de lxml no conoce estos prefijos.
    """
    funcion = _XPATHS.get(expresion)
    if funcion is None:
        funcion = _XPATHS[expresion] = etree.XPath(expresion, namespaces=_NSS)
    return funcion(elemento)


_FORMA_ID = re.compile(r"^d(\d{1,4})f(\d{1,9})$")
_DIAPO_ID = re.compile(r"^d?(\d{1,4})$")

# Tope de caracteres de cada resultado de inspeccionar_pptx.
TOPE_INSPECCION = 11000

EMU_POR_CM = 360000

# Relaciones que la copia comparte con el original. El resto se clona: si no, editar un gráfico
# cambiaría el de la copia.
_RELACIONES_COMPARTIDAS = {"slideLayout", "image", "media", "video", "audio", "slide", "hdphoto", "font"}
# No se heredan: las notas se crean nuevas (compartirlas dejaría dos
# diapositivas con un mismo cuaderno) y los comentarios no se duplican.
_RELACIONES_QUE_NO_SE_COPIAN = {"notesSlide", "comments", "commentAuthors"}


class _CambioInvalido(ValueError):
    """Un cambio mal pedido: el mensaje se le enseña tal cual al modelo."""


def _documentos():
    """Importa `core.documentos`; también funciona al ejecutar el fichero suelto desde
    herramientas/.
    """
    try:
        from core import documentos
    except ImportError:
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if raiz not in sys.path:
            sys.path.insert(0, raiz)
        from core import documentos
    return documentos


def _q(etiqueta):
    """'a:p' -> '{ns}p'."""
    prefijo, nombre = etiqueta.split(":")
    return "{%s}%s" % (_NSS[prefijo], nombre)


def _cm(emu):
    return ("%.1f" % ((emu or 0) / EMU_POR_CM)).replace(".", ",")


def _visible(texto, largo=300):
    """Texto como se escribe en `buscar`: tabulador ⇥ y salto dentro del párrafo ↵ (a:br).
    En `cambiar_texto` un "\\n" es otro párrafo: copiar el ↵ partiría el párrafo.
    """
    texto = (texto or "").replace("\t", "⇥").replace("\n", "↵")
    return texto if len(texto) <= largo else texto[:largo - 1].rstrip() + "…"


def _cita(texto, largo=60):
    return "«%s»" % _visible(texto, largo)


def _texto_parrafo(p):
    return _documentos().texto_de_trozos(_XP_TROZOS(p))


def _paginar(cabecera, bloques, desde, siguiente):
    """Cabecera y bloques desde `desde` que caben en TOPE_INSPECCION.

    `bloques`: [(clave_para_seguir, texto)]. Si no caben todos, la última línea indica desde
    dónde seguir.
    """
    # La cabecera tiene como tope la mitad de TOPE_INSPECCION, para que quepa algún bloque.
    if len(cabecera) > TOPE_INSPECCION // 2:
        cabecera = cabecera[:TOPE_INSPECCION // 2 - 60].rstrip() + "\n   … (cabecera recortada)"
    salida, total = [cabecera], len(cabecera)
    for i, (clave, texto) in enumerate(bloques):
        if total + len(texto) + 1 > TOPE_INSPECCION:
            if len(salida) == 1:
                salida.append(texto[:max(200, TOPE_INSPECCION - total - 80)].rstrip()
                              + "\n   … (recortado: no cabe entero)")
                if i + 1 < len(bloques):
                    salida.append(siguiente(bloques[i + 1][0]))
                return "\n".join(salida)
            salida.append(siguiente(clave))
            return "\n".join(salida)
        salida.append(texto)
        total += len(texto) + 1
    return "\n".join(salida)


def _formas_de(contenedor):
    """Todas las formas, también las de dentro de los grupos."""
    fuera = []
    for s in contenedor.shapes:
        fuera.append(s)
        if s._element.tag == _q("p:grpSp"):
            fuera.extend(_formas_de(s))
    return fuera


def _grafico_de(forma):
    try:
        return forma.chart if forma.has_chart else None
    except Exception:
        return None


def _uri_de(forma):
    return " ".join(_xp(forma._element, ".//a:graphicData/@uri")) \
        if hasattr(forma._element, "xpath") else ""


_NOMBRES_MARCADOR = {
    "TITLE": "título", "CENTER_TITLE": "título", "VERTICAL_TITLE": "título", "SUBTITLE": "subtítulo",
    "BODY": "cuerpo", "VERTICAL_BODY": "cuerpo", "OBJECT": "contenido", "VERTICAL_OBJECT": "contenido",
    "PICTURE": "hueco de imagen", "BITMAP": "hueco de imagen", "CHART": "hueco de gráfico",
    "TABLE": "hueco de tabla", "DIAGRAM": "hueco de SmartArt", "MEDIA_CLIP": "hueco de vídeo",
    "CLIP_ART": "hueco de imagen", "ORG_CHART": "hueco de organigrama", "DATE": "fecha",
    "FOOTER": "pie", "SLIDE_NUMBER": "número", "HEADER": "encabezado", "SLIDE_IMAGE": "miniatura",
}
# Marcadores de pie que casi nunca se rellenan a mano: no se listan ni se avisan
# si están vacíos.
_MARCADORES_DE_PIE = {"DATE", "FOOTER", "SLIDE_NUMBER", "HEADER"}


def _tipo_marcador(forma):
    try:
        return forma.placeholder_format.type.name
    except Exception:
        return "OBJECT"


def _describir_tipo(forma):
    """Tipo de una forma, en palabras."""
    etiqueta = forma._element.tag
    if etiqueta == _q("p:grpSp"):
        return "grupo"
    if etiqueta == _q("p:cxnSp"):
        return "conector"
    if etiqueta == _q("p:graphicFrame"):
        uri = _uri_de(forma)
        if getattr(forma, "has_table", False) and forma.has_table:
            return "tabla %d×%d" % (len(forma.table.rows), len(forma.table.columns))
        if _grafico_de(forma) is not None:
            return "gráfico"
        if "diagram" in uri:
            return "SmartArt"
        if "ole" in uri.lower():
            return "objeto incrustado"
        return "marco"
    if etiqueta == _q("p:pic"):
        if _xp(forma._element, "./p:nvPicPr/p:nvPr/a:videoFile | ./p:nvPicPr/p:nvPr/a:audioFile"):
            return "vídeo o audio"
        return "imagen"
    if forma.is_placeholder:
        tipo = _tipo_marcador(forma)
        try:
            idx = forma.placeholder_format.idx
        except Exception:
            idx = "?"
        return "%s [idx %s]" % (_NOMBRES_MARCADOR.get(tipo, "marcador"), idx)
    if _xp(forma._element, "./p:nvSpPr/p:cNvSpPr[@txBox='1']"):
        return "cuadro de texto"
    return "forma"


def _sz(el):
    """Tamaño en pt de un a:rPr / a:defRPr / a:endParaRPr, o None."""
    if el is None:
        return None
    v = el.get("sz")
    return int(v) / 100 if v and v.isdigit() else None


def _sz_de_lista(lista, nivel=1):
    if lista is None:
        return None
    return _sz(lista.find("%s/%s" % (_q("a:lvl%dpPr" % nivel), _q("a:defRPr"))))


def _tamano_letra(forma, prs):
    """Devuelve (pt, propio) del texto de una forma: el tamaño del primer trozo que lo indique o el
    heredado (diseño, patrón o estilo por defecto). None si no se sabe.
    """
    try:
        cuerpo = forma.text_frame._txBody
    except Exception:
        return None, False
    for rpr in cuerpo.iter(_q("a:rPr")):
        if _sz(rpr):
            return _sz(rpr), True
    # El tamaño de párrafo (a:pPr/a:defRPr) tiene prioridad sobre el heredado, que
    # python-pptx y PowerPoint suelen escribir ahí.
    for defecto in cuerpo.iter(_q("a:defRPr")):
        if defecto.getparent() is not None and defecto.getparent().tag == _q("a:pPr") and _sz(defecto):
            return _sz(defecto), True
    for fin in cuerpo.iter(_q("a:endParaRPr")):
        if _sz(fin):
            return _sz(fin), True
    v = _sz_de_lista(cuerpo.find(_q("a:lstStyle")))
    if v:
        return v, True
    if forma.is_placeholder:
        base = forma
        for _ in range(2):  # Primero el diseño y luego el patrón.
            try:
                base = base._base_placeholder
            except Exception:
                base = None
            if base is None:
                break
            try:
                v = _sz_de_lista(base.text_frame._txBody.find(_q("a:lstStyle")))
            except Exception:
                v = None
            if v:
                return v, False
        tipo = _tipo_marcador(forma)
        estilo = ("titleStyle" if "TITLE" in tipo and tipo != "SUBTITLE"
                  else "bodyStyle" if tipo in ("BODY", "SUBTITLE", "OBJECT", "VERTICAL_BODY", "VERTICAL_OBJECT")
                  else "otherStyle")
        try:
            patron = forma.part.slide_layout.slide_master._element
            v = _sz_de_lista(patron.find("%s/%s" % (_q("p:txStyles"), _q("p:" + estilo))))
        except Exception:
            v = None
        if v:
            return v, False
    try:
        v = _sz_de_lista(prs.part._element.find(_q("p:defaultTextStyle")))
    except Exception:
        v = None
    return (v or 18.0), False


def _escala_autoajuste(cuerpo):
    """`fontScale` de `a:normAutofit` (1.0 si no lo hay): el factor que PowerPoint ya aplicó al
    encoger el texto.
    """
    caja = cuerpo.find(_q("a:bodyPr"))
    ajuste = caja.find(_q("a:normAutofit")) if caja is not None else None
    if ajuste is None:
        return 1.0
    try:
        return int(ajuste.get("fontScale", "100000")) / 100000
    except ValueError:
        return 1.0


def _aviso_no_cabe(forma, prs, caja=None, holgura=1.15):
    """Frase si el texto probablemente no cabe en su caja; cadena vacía si cabe.

    Estima caracteres por renglón (0,5 em de ancho medio). Solo avisa; `_ajustar_letra` usa una
    holgura menor, porque decide la letra.
    """
    try:
        cuerpo = forma.text_frame._txBody
    except Exception:
        return ""
    x, y, ancho, alto = caja or (forma.left or 0, forma.top or 0, forma.width or 0, forma.height or 0)
    if not ancho or not alto:
        return ""
    base, _propio = _tamano_letra(forma, prs)
    escala = _escala_autoajuste(cuerpo)
    props = cuerpo.find(_q("a:bodyPr"))
    props = props if props is not None else etree.Element(_q("a:bodyPr"))
    ajusta = props.get("wrap") != "none"
    crece = props.find(_q("a:spAutoFit")) is not None
    util_ancho = (ancho - int(props.get("lIns", 91440)) - int(props.get("rIns", 91440))) / 12700
    util_alto = (alto - int(props.get("tIns", 45720)) - int(props.get("bIns", 45720))) / 12700
    if util_ancho <= 0:
        return ""
    necesario, caracteres, mayor = 0.0, 0, 0.0
    for p in cuerpo.findall(_q("a:p")):
        texto = _texto_parrafo(p)
        tamanos = [_sz(r) for r in p.iter(_q("a:rPr")) if _sz(r)]
        pt = (tamanos[0] if tamanos else base) * escala
        mayor = max(mayor, pt)
        caracteres += len(texto)
        for linea in texto.split("\n"):
            ancho_texto = len(linea) * pt * (0.6 if linea.isupper() else 0.5)
            renglones = max(1, -(-ancho_texto // util_ancho)) if ajusta else 1
            if not ajusta and ancho_texto > util_ancho * 1.1:
                return "probablemente se sale por los lados (una línea de %d caracteres a %.0f pt sin ajuste de línea)" % (len(linea), pt)
            necesario += renglones * pt * 1.2
    if not caracteres:
        return ""
    if crece:
        if y + necesario * 12700 > (prs.slide_height or 0) * 1.02:
            return "probablemente se sale por abajo de la diapositiva (la caja crece con el texto: ~%d caracteres a %.0f pt)" % (caracteres, mayor)
        return ""
    if necesario > util_alto * holgura + 4:
        return "probablemente no cabe (~%d caracteres a %.0f pt en %s×%s cm)" % (caracteres, mayor, _cm(ancho), _cm(alto))
    return ""


def _mapa_grupo(grupo, mapa):
    """Coordenadas de los hijos de un grupo -> coordenadas de la diapositiva."""
    ax, bx, ay, by = mapa
    xfrm = grupo._element.find("%s/%s" % (_q("p:grpSpPr"), _q("a:xfrm")))
    if xfrm is None:
        return mapa
    try:
        off, ext = xfrm.find(_q("a:off")), xfrm.find(_q("a:ext"))
        choff, chext = xfrm.find(_q("a:chOff")), xfrm.find(_q("a:chExt"))
        ex, ey = int(ext.get("cx")) / max(int(chext.get("cx")), 1), int(ext.get("cy")) / max(int(chext.get("cy")), 1)
        nx = ax + bx * (int(off.get("x")) - int(choff.get("x")) * ex)
        ny = ay + by * (int(off.get("y")) - int(choff.get("y")) * ey)
        return (nx, bx * ex, ny, by * ey)
    except Exception:
        return mapa


def _caja_real(forma, mapa):
    ax, bx, ay, by = mapa
    return (int(ax + bx * (forma.left or 0)), int(ay + by * (forma.top or 0)),
            int(bx * (forma.width or 0)), int(by * (forma.height or 0)))


def _describir_forma(forma, n, prs, mapa, sangria, avisos):
    """Describe una forma en líneas de texto (y las de dentro si es un grupo)."""
    lineas = []
    fid = "d%df%s" % (n, forma.shape_id)
    x, y, ancho, alto = _caja_real(forma, mapa)
    if _es_tabla(forma):
        ancho = max(ancho, _ancho_de_tabla(forma))  # Ancho que pinta PowerPoint, no el del marco.
    tipo = _describir_tipo(forma)
    partes = ["%s%s  %s" % (sangria, fid, tipo)]
    if tipo in ("grupo", "imagen", "gráfico", "vídeo o audio") and forma.name:
        partes.append("«%s»" % _visible(forma.name, 40))
    descr = _xp(forma._element, "./*/p:cNvPr/@descr") if tipo == "imagen" else []
    if descr and descr[0].strip():
        partes.append("(texto alternativo: %s)" % _cita(descr[0], 60))
    partes.append("· (%s; %s) %s×%s cm" % (_cm(x), _cm(y), _cm(ancho), _cm(alto)))
    ancho_d, alto_d = prs.slide_width or 0, prs.slide_height or 0
    if ancho_d and (x < -EMU_POR_CM // 10 or y < -EMU_POR_CM // 10
                    or x + ancho > ancho_d * 1.01 or y + alto > alto_d * 1.01) and tipo != "grupo":
        avisos.append("%s se sale de la diapositiva" % fid)

    con_texto = bool(getattr(forma, "has_text_frame", False) and forma.has_text_frame)
    parrafos = forma.text_frame._txBody.findall(_q("a:p")) if con_texto else []
    textos = [_texto_parrafo(p) for p in parrafos]
    if con_texto and any(t.strip() for t in textos):
        pt, propio = _tamano_letra(forma, prs)
        escala = _escala_autoajuste(forma.text_frame._txBody)
        if pt:
            partes.append("· %.0f pt%s" % (pt, "" if propio else " (heredado)"))
        if escala < 0.99:
            partes.append("· PowerPoint lo encogió al %d %% (autoajuste)" % round(escala * 100))
    lineas.append(" ".join(partes))

    if con_texto:
        if any(t.strip() for t in textos):
            for i, (p, t) in enumerate(zip(parrafos, textos), 1):
                nivel = p.find(_q("a:pPr"))
                nivel = int(nivel.get("lvl", "0")) if nivel is not None and (nivel.get("lvl") or "0").isdigit() else 0
                lineas.append("%s   ¶%d%s %s" % (sangria, i, " ·" * nivel, _cita(t, 300) if t else "(vacío)"))
            aviso = _aviso_no_cabe(forma, prs, (x, y, ancho, alto))
            if aviso:
                avisos.append("%s: %s" % (fid, aviso))
        elif forma.is_placeholder and _tipo_marcador(forma) not in _MARCADORES_DE_PIE:
            lineas[-1] += " · VACÍO (al editar se ve el texto de ayuda del diseño; rellénalo con cambiar_texto o quítalo con borrar_forma)"
            avisos.append("%s es un marcador vacío" % fid)

    if getattr(forma, "has_table", False) and forma.has_table:
        filas = list(forma.table.rows)
        for f, fila in enumerate(filas[:15], 1):
            celdas = []
            for k, celda in enumerate(fila.cells, 1):
                if getattr(celda, "is_spanned", False):
                    # Las celdas combinadas dejan su hueco, para que cada valor siga en su columna
                    # (cambiar_celda cuenta columnas reales).
                    celdas.append("(combinada)")
                    continue
                texto = "\n".join(_texto_parrafo(p) for p in celda.text_frame._txBody.findall(_q("a:p")))
                celdas.append(_cita(texto, 60) if texto.strip() else "—")
            lineas.append("%s   fila %d: %s" % (sangria, f, " | ".join(celdas)))
        if len(filas) > 15:
            lineas.append("%s   (+%d filas)" % (sangria, len(filas) - 15))

    grafico = _grafico_de(forma)
    if grafico is not None:
        try:
            datos = ["%s" % grafico.chart_type.name]
            if grafico.has_title and grafico.chart_title.has_text_frame:
                titulo = grafico.chart_title.text_frame.text
                if titulo.strip():
                    datos.append("título %s" % _cita(titulo, 60))
            plot = grafico.plots[0] if len(grafico.plots) else None
            if plot is not None:
                cats = [str(c) for c in plot.categories]
                if cats:
                    datos.append("categorías: " + ", ".join(_visible(c, 25) for c in cats[:12])
                                 + (" (+%d)" % (len(cats) - 12) if len(cats) > 12 else ""))
            series = [s for p_ in grafico.plots for s in p_.series]
            if series:
                datos.append("series: " + "; ".join(
                    "%s = %s" % (_visible(s.name or "?", 30),
                                 ", ".join(("%g" % v) if isinstance(v, (int, float)) else "—" for v in list(s.values)[:12]))
                    for s in series[:6]))
            lineas.append("%s   %s" % (sangria, " · ".join(datos)))
        except Exception:
            pass

    if tipo == "SmartArt":
        try:
            textos_sa = []
            for rId in _xp(forma._element, ".//@r:dm"):
                datos = forma.part.related_part(rId)
                raiz = etree.fromstring(datos.blob)
                textos_sa += [t for t in (_texto_parrafo(p) for p in _XP_PARRAFOS(raiz)) if t.strip()]
            if textos_sa:
                lineas.append("%s   textos: %s" % (sangria, " | ".join(_cita(t, 50) for t in textos_sa[:15])))
                lineas.append("%s   (se cambian con reemplazar)" % sangria)
        except Exception:
            pass

    if tipo == "grupo":
        hijo_mapa = _mapa_grupo(forma, mapa)
        for hijo in forma.shapes:
            lineas += _describir_forma(hijo, n, prs, hijo_mapa, sangria + "   ", avisos)
    return lineas


def _proporcion(ancho, alto):
    if not ancho or not alto:
        return ""
    r = ancho / alto
    for nombre, valor in (("16:9", 16 / 9), ("4:3", 4 / 3), ("16:10", 16 / 10), ("A4", 297 / 210)):
        if abs(r - valor) < 0.02:
            return " (%s)" % nombre
    return ""


def _fondo_de(contenedor):
    """«imagen», «degradado», «color», «del tema» o "" (no tiene: hereda el de arriba)."""
    bg = contenedor._element.find("%s/%s" % (_q("p:cSld"), _q("p:bg")))
    relleno = _relleno_de_fondo(bg)
    if relleno is None:
        return ""
    nombre = etree.QName(relleno).localname
    if nombre == "bgRef":
        return "del tema"
    return {"blipFill": "imagen", "gradFill": "degradado", "pattFill": "trama"}.get(nombre, "color")


def _fondos_e_imagenes_del_patron(prs):
    """Lista fondos e imágenes del patrón y de los diseños (logo, bandas, marca de agua), que
    `layout.shapes` de python-pptx no muestra.
    """
    lineas = []
    for m, patron in enumerate(prs.slide_masters, 1):
        sufijo = (" %d" % m) if len(prs.slide_masters) > 1 else ""
        # Solo cuentan las imágenes de fondo: un color liso no es donde suele estar un logo.
        patron_con_imagen = _fondo_de(patron) == "imagen"
        con_imagen, heredan, imagenes, ocultan = [], [], [], []
        for donde, contenedor in [("patrón" + sufijo, patron)] + [("«%s»" % d.name, d) for d in patron.slide_layouts]:
            if contenedor is not patron:
                fondo = _fondo_de(contenedor)
                if fondo == "imagen":
                    con_imagen.append(donde)
                elif not fondo:
                    heredan.append(donde)
                # Si el diseño oculta los gráficos de fondo (showMasterSp), sus imágenes del
                # patrón no salen; la imagen de fondo sí.
                if contenedor._element.get("showMasterSp") in ("0", "false"):
                    ocultan.append(donde)
            for s in _formas_de(contenedor):
                if s._element.tag == _q("p:pic") and not s.is_placeholder:
                    imagenes.append("%s en %s (%s; %s) %s×%s cm" % (
                        _cita(s.name or "imagen", 30), donde, _cm(s.left), _cm(s.top), _cm(s.width), _cm(s.height)))
        partes = []
        if patron_con_imagen:
            partes.append("el patrón%s tiene una imagen de fondo" % sufijo
                          + ((" (la usan %s)" % ", ".join(heredan)) if heredan and len(heredan) <= 6 else
                             (" (la usan los demás diseños)" if heredan else "")))
        if con_imagen:
            partes.append("imagen de fondo propia en %s" % ", ".join(con_imagen))
        if partes:
            lineas.append("Fondos con imagen — ahí suelen ir el logo, las bandas y la marca de agua, y salen solos en "
                          "toda diapositiva con ese diseño (no hay que copiarlos ni buscarlos): "
                          + "; ".join(partes) + ".")
        if imagenes:
            del_patron = any((" en patrón" + sufijo + " (") in i for i in imagenes)
            lineas.append("Imágenes del patrón y los diseños (salen solas con su diseño): " + "; ".join(imagenes[:8])
                          + (" …" if len(imagenes) > 8 else "") + "."
                          + ((" Las del patrón NO salen en %s (ocultan sus gráficos)." % ", ".join(ocultan))
                             if del_patron and ocultan else ""))
    return lineas


def _cabecera_pptx(prs, ruta):
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    lineas = ["Presentación «%s»: %d diapositivas de %s × %s cm%s." % (
        os.path.basename(ruta), len(prs.slides), _cm(prs.slide_width), _cm(prs.slide_height),
        _proporcion(prs.slide_width, prs.slide_height))]
    try:
        tema = prs.slide_master.part.part_related_by(RT.THEME)
        raiz = etree.fromstring(tema.blob)
        titulo = _xp(raiz, "string(.//a:fontScheme/a:majorFont/a:latin/@typeface)")
        texto = _xp(raiz, "string(.//a:fontScheme/a:minorFont/a:latin/@typeface)")
        colores = []
        for nombre in ("dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6"):
            v = _xp(raiz, "string(.//a:clrScheme/a:%s/*/@val | .//a:clrScheme/a:%s/*/@lastClr)" % (nombre, nombre))
            if v:
                colores.append("%s %s" % (nombre, v))
        lineas.append("Tema «%s»: letra %s (títulos) / %s (texto); colores %s." % (
            raiz.get("name") or "?", titulo or "?", texto or "?", ", ".join(colores) or "?"))
    except Exception:
        pass
    lineas.append("Diseños (layouts) para crear diapositivas con este estilo — nombre: marcadores (tipo idx):")
    fijos = {}
    for m, patron in enumerate(prs.slide_masters, 1):
        for disenio in patron.slide_layouts:
            marcadores = []
            for ph in disenio.placeholders:
                tipo = _tipo_marcador(ph)
                if tipo in _MARCADORES_DE_PIE:
                    continue
                marcadores.append("%s %s" % (_NOMBRES_MARCADOR.get(tipo, "marcador"), ph.placeholder_format.idx))
            lineas.append("  · «%s»%s: %s" % (disenio.name, (" (patrón %d)" % m) if len(prs.slide_masters) > 1 else "",
                                             ", ".join(marcadores) or "sin marcadores"))
        for donde, contenedor in [("patrón", patron)] + [("diseño «%s»" % d.name, d) for d in patron.slide_layouts]:
            for s in _formas_de(contenedor):
                # Solo el pie y el encabezado llevan texto propio;
                # fecha y número son campos automáticos.
                if s.is_placeholder and _tipo_marcador(s) not in ("FOOTER", "HEADER"):
                    continue
                if getattr(s, "has_text_frame", False) and s.has_text_frame and s.text_frame.text.strip():
                    fijos.setdefault(s.text_frame.text.strip(), []).append(donde)
    if fijos:
        piezas = []
        for texto, donde in list(fijos.items())[:10]:
            donde = list(dict.fromkeys(donde))
            piezas.append("%s (%s%s)" % (_cita(texto, 60), donde[0],
                                        (" y %d más" % (len(donde) - 1)) if len(donde) > 1 else ""))
        lineas.append("Texto fijo del patrón y los diseños (se cambia con reemplazar en=\"patron\"): "
                      + "; ".join(piezas) + (" …" if len(fijos) > 10 else ""))
    lineas += _fondos_e_imagenes_del_patron(prs)
    lineas.append("Ids: d<diapositiva>f<forma>. Los números de diapositiva son los de esta lista, aunque en "
                  "la misma llamada a editar_documento muevas, dupliques o borres alguna.")
    return "\n".join(lineas)


def inspeccionar_pptx(ruta: str, desde: int = 0) -> str:
    """Resumen de una presentación para pedir cambios: diseños, formas con id, texto, tablas,
    gráficos, notas y avisos.

    `desde` es la diapositiva por la que seguir (0 = desde el principio).
    """
    try:
        prs = Presentation(ruta)
    except Exception as e:
        return "[ERROR] No pude abrir «%s» como presentación (¿dañada, con contraseña o no es .pptx?): %s" % (
            os.path.basename(ruta), e)
    try:
        desde = max(int(desde or 0), 1)
    except (TypeError, ValueError):
        desde = 1
    cabecera = _cabecera_pptx(prs, ruta) if desde <= 1 else "Presentación «%s» (%d diapositivas), desde la %d:" % (
        os.path.basename(ruta), len(prs.slides), desde)
    bloques = []
    for n, slide in enumerate(prs.slides, 1):
        if n < desde:
            continue
        avisos = []
        oculta = " · OCULTA" if slide._element.get("show") in ("0", "false") else ""
        fondo = _fondo_de(slide)
        if fondo:
            oculta += " · fondo propio: %s" % fondo
        lineas = ["", "Diapositiva %d — diseño «%s»%s" % (n, slide.slide_layout.name, oculta)]
        for forma in slide.shapes:
            try:
                lineas += _describir_forma(forma, n, prs, (0, 1, 0, 1), "  ", avisos)
            except Exception as e:
                lineas.append("  d%df%s  (no la pude leer: %s)" % (n, getattr(forma, "shape_id", "?"), e))
        if len(lineas) == 2:
            lineas.append("  (sin formas propias: solo lo que pone el diseño)")
        try:
            if slide.has_notes_slide:
                notas = slide.notes_slide.notes_text_frame
                if notas is not None and notas.text.strip():
                    lineas.append("  notas: %s" % _cita(notas.text, 400))
        except Exception:
            pass
        for aviso in avisos:
            lineas.append("  ⚠ " + aviso)
        bloques.append((n, "\n".join(lineas)))
    if not bloques:
        return cabecera + "\n(no hay diapositivas desde la %d)" % desde
    return _paginar(cabecera, bloques, desde,
                    lambda n: "… (sigue: abrir_documento con desde=%d; para hacer otra con su diseño no hace "
                              "falta: basta la cabecera de arriba)" % n)


class _EdicionPptx:
    """Presentación abierta y numeración de sus diapositivas."""

    def __init__(self, prs):
        self.prs = prs
        self.originales = list(prs.slides)
        self.borradas = set()
        # Secciones (p14:sectionLst): al abrir se anota la sección de cada diapositiva; al guardar
        # se rehacen según el orden nuevo (`_rehacer_secciones`).
        self.seccion_de = {}
        for seccion in prs.part._element.iter(_q("p14:section")):
            for sld in seccion.iter(_q("p14:sldId")):
                self.seccion_de[sld.get("id")] = seccion
        self.movidas = set()
        self.copias = {}  # parte de la diapositiva copiada -> número de la original
        self.nuevas = {}  # Parte de la diapositiva nueva -> nombre de su diseño.

    @property
    def lista(self):
        return self.prs.slides._sldIdLst

    def diapositiva(self, valor, campo="diapositiva"):
        m = _DIAPO_ID.match(str(valor if valor is not None else "").strip().lower())
        if not m:
            raise _CambioInvalido("falta «%s» (el número de diapositiva, p. ej. 3)" % campo)
        n = int(m.group(1))
        if not 1 <= n <= len(self.originales):
            raise _CambioInvalido("no existe la diapositiva %d (hay %d)" % (n, len(self.originales)))
        if n in self.borradas:
            raise _CambioInvalido("la diapositiva %d ya se borró en un cambio anterior" % n)
        return n, self.originales[n - 1]

    def forma(self, valor):
        m = _FORMA_ID.match(str(valor or "").strip().lower())
        if not m:
            raise _CambioInvalido("«%s» no es una forma (se escribe d3f5: diapositiva 3, forma 5)" % valor)
        n, slide = self.diapositiva(m.group(1))
        for s in _formas_de(slide):
            if str(s.shape_id) == m.group(2):
                return n, slide, s
        raise _CambioInvalido("no existe la forma %s (mira los ids con abrir_documento)" % valor)

    def sld_id(self, slide):
        for sld in self.lista:
            if self.prs.part.related_part(sld.rId) is slide.part:
                return sld
        raise _CambioInvalido("la diapositiva ya no está en la presentación")

    def posicion(self, slide):
        return list(self.lista).index(self.sld_id(slide)) + 1

    def vivas(self):
        return [(n, s) for n, s in enumerate(self.originales, 1) if n not in self.borradas]

    def todas(self):
        """[(etiqueta, diapositiva)] en el orden actual, con las copias hechas en esta llamada."""
        por_parte = {s.part: n for n, s in self.vivas()}
        fuera = []
        for s in self.prs.slides:
            if s.part in por_parte:
                fuera.append(("diapositiva %d" % por_parte[s.part], s))
            elif s.part in self.copias:
                fuera.append(("copia de la %d" % self.copias[s.part], s))
            elif s.part in self.nuevas:
                fuera.append(("diapositiva nueva «%s»" % self.nuevas[s.part], s))
        return fuera


def _texto_del_cambio(c, campo, vacio=False):
    v = c.get(campo)
    if v is None or (not vacio and isinstance(v, str) and not v.strip()):
        raise _CambioInvalido("falta «%s»" % campo)
    if isinstance(v, (dict, list)):
        raise _CambioInvalido("«%s» tiene que ser un texto" % campo)
    return str(v)


def _de_vista(texto):
    """Convierte ⇥ y ↵ (como los muestra `abrir_documento`) en tabulador y salto dentro del párrafo.
    """
    return (texto or "").replace("⇥", "\t").replace("↵", "\n")


def _saltos_a_br(p):
    """Convierte ↵ dentro de un `a:t` en `a:br`, con el formato de su trozo: PowerPoint no pinta un
    salto dentro de `a:t`.
    """
    for r in list(p.findall(_q("a:r"))):
        t = r.find(_q("a:t"))
        if t is None or "\n" not in (t.text or ""):
            continue
        piezas = t.text.split("\n")
        formato = r.find(_q("a:rPr"))
        t.text = piezas[0]
        ancla = r
        for pieza in piezas[1:]:
            salto = p.makeelement(_q("a:br"), {})
            if formato is not None:
                salto.append(copy.deepcopy(formato))
            ancla.addnext(salto)
            nuevo = copy.deepcopy(r)
            nuevo.find(_q("a:t")).text = pieza
            salto.addnext(nuevo)
            ancla = nuevo


def _poner_parrafo(p, texto):
    """Texto nuevo de un párrafo, con el formato de sus palabras.

    Solo cambia lo que difiere (`reemplazar_en_trozos`). Con un campo o sin texto, la línea
    entera va en el primer trozo.
    """
    texto = _de_vista(texto)
    viejo = _texto_parrafo(p)
    if viejo and p.find(_q("a:fld")) is None and p.find(_q("a:r")) is not None:
        _documentos().reemplazar_en_trozos(_XP_TROZOS(p), viejo, texto, max_veces=1)
        trozos = p.findall(_q("a:r"))
        vacios = [r for r in trozos if not (r.findtext(_q("a:t")) or "")]
        for r in (vacios[1:] if len(vacios) == len(trozos) else vacios):
            p.remove(r)
        _saltos_a_br(p)
        return
    trozos = p.findall(_q("a:r"))
    campos = p.findall(_q("a:fld"))
    for fijo in p.findall(_q("a:br")) + campos:
        p.remove(fijo)
    if trozos:
        t = trozos[0].find(_q("a:t"))
        if t is None:
            t = etree.SubElement(trozos[0], _q("a:t"))
        t.text = texto
        for r in trozos[1:]:
            p.remove(r)
        _saltos_a_br(p)
        return
    trozo = p.makeelement(_q("a:r"), {})  # con el analizador de python-pptx
    molde = campos[0].find(_q("a:rPr")) if campos else None
    fin = p.find(_q("a:endParaRPr"))
    if molde is None and fin is not None:
        molde = fin
    if molde is not None:
        rpr = copy.deepcopy(molde)
        rpr.tag = _q("a:rPr")
        trozo.append(rpr)
    etree.SubElement(trozo, _q("a:t")).text = texto
    if fin is not None:
        fin.addprevious(trozo)
    else:
        p.append(trozo)
    _saltos_a_br(p)


def _poner_texto(cuerpo, texto):
    """Una línea por párrafo: el n hereda el formato del n viejo; los sobrantes copian el último.

    Los párrafos vacíos del final son maquetación: quitarlos puede pisar el rótulo de debajo.
    """
    lineas = texto.split("\n")
    parrafos = cuerpo.findall(_q("a:p"))
    if not parrafos:
        parrafos = [etree.SubElement(cuerpo, _q("a:p"))]
    colchon = 0
    while colchon < len(parrafos) - 1 and not _texto_parrafo(parrafos[-1 - colchon]).strip():
        colchon += 1
    if colchon and lineas[-1].strip() and len(lineas) <= len(parrafos) - colchon:
        utiles = parrafos[:len(parrafos) - colchon]
        for p, linea in zip(utiles, lineas):
            _poner_parrafo(p, linea)
        for p in utiles[len(lineas):]:
            cuerpo.remove(p)
        return
    for i, linea in enumerate(lineas):
        if i < len(parrafos):
            _poner_parrafo(parrafos[i], linea)
        else:
            nuevo = copy.deepcopy(parrafos[-1])
            parrafos[-1].addnext(nuevo)
            _poner_parrafo(nuevo, linea)
            parrafos.append(nuevo)
    for p in parrafos[len(lineas):]:
        cuerpo.remove(p)


def _mas_largo(antes, despues):
    if len(antes) >= 20 and len(despues) > len(antes) * 1.3:
        return " (ojo: %d %% más largo que el original; mira en la foto que quepa)" % round(
            (len(despues) / len(antes) - 1) * 100)
    return ""


def _reemplazar_en_elemento(raiz, buscar, por):
    D = _documentos()
    return sum(D.reemplazar_en_trozos(_XP_TROZOS(p), buscar, por) for p in _XP_PARRAFOS(raiz))


def _partes_con_texto(parte):
    """Gráficos y SmartArt de una diapositiva: [(parte, cuenta)]. El dibujo del SmartArt es una
    copia del texto: se cambia igual, pero no se cuenta dos veces.
    """
    fuera = []
    for rel in parte.rels.values():
        if rel.is_external:
            continue
        tipo = rel.reltype.rsplit("/", 1)[-1]
        if tipo in ("chart", "diagramData"):
            fuera.append((rel.target_part, True))
        elif tipo == "diagramDrawing":
            fuera.append((rel.target_part, False))
    return fuera


def _dibujo_del_smartart(parte_diapositiva, parte_datos):
    """Dibujo de un SmartArt a partir de sus datos: `dsp:dataModelExt/@relId` lo nombra como
    relación de la diapositiva.
    """
    if not str(parte_datos.partname).startswith("/ppt/diagrams/data"):
        return []
    elemento = getattr(parte_datos, "_element", None)
    try:
        raiz = elemento if elemento is not None else etree.fromstring(parte_datos.blob)
    except Exception:
        return []
    fuera = []
    for rid in raiz.xpath(".//*[local-name()='dataModelExt']/@relId"):
        try:
            fuera.append(parte_diapositiva.related_part(rid))
        except KeyError:
            continue
    return fuera


def _reemplazar_en_parte_xml(parte, buscar, por):
    """Reemplaza en una parte XML que no es la de la diapositiva (gráfico, SmartArt)."""
    elemento = getattr(parte, "_element", None)
    if elemento is not None:
        return _reemplazar_en_elemento(elemento, buscar, por)
    raiz = etree.fromstring(parte.blob)
    veces = _reemplazar_en_elemento(raiz, buscar, por)
    if veces:
        parte.blob = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", standalone=True)
    return veces


def _accion_reemplazar(e, c):
    buscar = _de_vista(_texto_del_cambio(c, "buscar"))
    por = _de_vista(_texto_del_cambio(c, "por", vacio=True))
    if buscar == por:  # no es un cambio: no se cuenta como avance
        raise _CambioInvalido("«%s» → «%s» no cambia nada: «por» es igual que «buscar»." % (buscar[:80], por[:80]))
    en = str(c.get("en") or c.get("diapositiva") or "").strip().lower()
    donde = {}

    def sumar(clave, veces):
        if veces:
            donde[clave] = donde.get(clave, 0) + veces

    def en_diapositiva(etiqueta, slide):
        sumar(etiqueta, _reemplazar_en_elemento(slide._element, buscar, por))
        for parte, cuenta in _partes_con_texto(slide.part):
            veces = _reemplazar_en_parte_xml(parte, buscar, por)
            if cuenta:
                sumar(etiqueta, veces)

    def en_notas():
        for etiqueta, slide in e.todas():
            if slide.has_notes_slide:
                sumar("notas de la " + etiqueta, _reemplazar_en_elemento(slide.notes_slide._element, buscar, por))

    def en_patron():
        for patron in e.prs.slide_masters:
            sumar("patrón", _reemplazar_en_elemento(patron._element, buscar, por))
            for disenio in patron.slide_layouts:
                sumar("diseño «%s»" % disenio.name, _reemplazar_en_elemento(disenio._element, buscar, por))

    if en in ("", "diapositivas", "todas", "todo"):
        for etiqueta, slide in e.todas():
            en_diapositiva(etiqueta, slide)
        if en == "todo":
            en_notas()
            en_patron()
    elif en in ("notas",):
        en_notas()
    elif en in ("patron", "patrón", "diseños", "disenos", "plantilla"):
        en_patron()
    elif _FORMA_ID.match(en):
        n, slide, forma = e.forma(en)
        sumar("forma %s" % en, _reemplazar_en_elemento(forma._element, buscar, por))
        for rId in _xp(forma._element, ".//@r:id | .//@r:dm"):
            try:
                parte = slide.part.related_part(rId)
            except KeyError:
                continue
            if parte.partname.startswith(("/ppt/charts/", "/ppt/diagrams/")):
                sumar("forma %s" % en, _reemplazar_en_parte_xml(parte, buscar, por))
                for dibujo in _dibujo_del_smartart(slide.part, parte):
                    _reemplazar_en_parte_xml(dibujo, buscar, por)  # la copia visible no se cuenta
    else:
        n, slide = e.diapositiva(en, "en")
        en_diapositiva("diapositiva %d" % n, slide)
    total = sum(donde.values())
    if not total:
        pista = ""
        textos = []
        for _n, slide in e.vivas():
            textos += [_texto_parrafo(p) for p in _XP_PARRAFOS(slide._element)]
        bajo = buscar.lower()
        parecido = next((t for t in textos if bajo in t.lower()), "")
        if parecido:
            i = parecido.lower().index(bajo)
            pista = "; con otras mayúsculas sí está: %s" % _cita(parecido[i:i + len(buscar)])
        raise _CambioInvalido("no encontré %s%s%s" % (
            _cita(buscar), (" en «%s»" % en) if en else "", pista))
    return "%s → %s (%d %s: %s)" % (_cita(buscar), _cita(por), total, "vez" if total == 1 else "veces",
                                    ", ".join("%s ×%d" % (k, v) if v > 1 else k for k, v in donde.items()))


def _accion_cambiar_texto(e, c):
    n, slide, forma = e.forma(c.get("forma"))
    if not (getattr(forma, "has_text_frame", False) and forma.has_text_frame):
        tipo = _describir_tipo(forma)
        pista = ("su texto se cambia con reemplazar (en: \"%s\")" % c.get("forma") if tipo in ("SmartArt", "gráfico")
                 else "una tabla va con cambiar_celda" if tipo.startswith("tabla") else "no lleva texto")
        raise _CambioInvalido("la forma %s es %s: %s" % (c.get("forma"), tipo, pista))
    texto = _texto_del_cambio(c, "texto", vacio=True)
    antes = forma.text_frame.text
    cuerpo = forma.text_frame._txBody
    # Si el texto nuevo no cabe, baja la letra lo justo, solo si la forma usa una sola. Con tamaños
    # mezclados igualarlos estropearía el diseño: se avisa.
    cabia = not _aviso_no_cabe(forma, e.prs, holgura=_HOLGURA_AL_AJUSTAR)
    _poner_texto(cuerpo, texto)
    nota = ""
    opciones = _opciones_de_texto(c)
    if opciones:
        _poner_negritas(cuerpo)
        formato = _formato_de_parrafos(cuerpo, opciones)
        if formato:
            nota = " (" + ", ".join(formato) + ")"
        if opciones.get("tamano") is not None:
            _pedido(e, slide, forma.shape_id)
    # Solo se igualan las letras con un único nivel: con viñetas y
    # subviñetas, igualarlas aplanaría la jerarquía.
    niveles = {(p.find(_q("a:pPr")).get("lvl") if p.find(_q("a:pPr")) is not None else None) or "0"
               for p in cuerpo.findall(_q("a:p"))}
    if cabia and not opciones.get("tamano") and len(niveles) <= 1 \
            and len({r.get("sz") for r in cuerpo.iter(_q("a:rPr")) if r.get("sz")}) <= 1:
        es_titulo = forma.is_placeholder and _tipo_marcador(forma) in ("TITLE", "CENTER_TITLE", "VERTICAL_TITLE")
        de, a, _cabe, _alargada = _ajustar_letra(forma, e.prs, _LETRA_MINIMA["titulo" if es_titulo else "cuerpo"],
                                                 alargar=False)
        if de and a != de:
            nota = " (letra bajada a %g pt para que quepa; era %g)" % (a, de)
    aviso = _aviso_no_cabe(forma, e.prs)
    # Los párrafos se separan con ¶; ↵ es el salto dentro del párrafo.
    return "forma %s: %s%s%s%s" % (c.get("forma"), _cita(texto.replace("\n", " ¶ ")),
                                   "" if nota else _mas_largo(antes, texto), nota, (" ⚠ " + aviso) if aviso else "")


def _entero(c, campo, minimo, maximo):
    try:
        v = int(str(c.get(campo)).strip())
    except (TypeError, ValueError):
        raise _CambioInvalido("«%s» tiene que ser un número entero" % campo) from None
    if not minimo <= v <= maximo:
        raise _CambioInvalido("«%s» tiene que estar entre %d y %d" % (campo, minimo, maximo))
    return v


def _accion_cambiar_celda(e, c):
    n, slide, forma = e.forma(c.get("forma"))
    if not (getattr(forma, "has_table", False) and forma.has_table):
        raise _CambioInvalido("la forma %s no es una tabla" % c.get("forma"))
    tabla = forma.table
    f = _entero(c, "fila", 1, len(tabla.rows))
    k = _entero(c, "columna", 1, len(tabla.columns))
    celda = tabla.cell(f - 1, k - 1)
    if getattr(celda, "is_spanned", False):
        raise _CambioInvalido("la celda fila %d, columna %d está combinada con otra: escribe en la primera "
                              "celda de la combinación (arriba a la izquierda)" % (f, k))
    texto = _texto_del_cambio(c, "texto", vacio=True)
    antes = celda.text_frame.text
    _poner_texto(celda.text_frame._txBody, texto)
    return "tabla %s, fila %d, columna %d: %s%s" % (c.get("forma"), f, k, _cita(texto), _mas_largo(antes, texto))


def _accion_cambiar_notas(e, c):
    n, slide = e.diapositiva(c.get("diapositiva"))
    texto = _texto_del_cambio(c, "texto", vacio=True)
    marco = slide.notes_slide.notes_text_frame
    if marco is None:
        raise _CambioInvalido("la página de notas de la diapositiva %d no tiene dónde escribir" % n)
    _poner_texto(marco._txBody, texto)
    return "notas de la diapositiva %d: %s" % (n, _cita(texto))


def _relacion_con_id(parte, rId, tipo, destino, externa=False):
    """Añade a `parte` la relación `rId` tal cual (el XML copiado ya la nombra así)."""
    from pptx.opc.package import _Relationship
    from pptx.opc.constants import RELATIONSHIP_TARGET_MODE as RTM
    rels = parte.rels
    rels._rels[rId] = _Relationship(rels._base_uri, rId, tipo, RTM.EXTERNAL if externa else RTM.INTERNAL, destino)


def _clonar_parte(original, padre, rId, tipo, memo):
    """Copia `original` y lo que cuelga de ella como parte nueva relacionada desde `padre`.

    Crear la relación antes que los hijos: si no, `next_partname` no ve las partes y dos clones
    pueden tener el mismo nombre.
    """
    from pptx.opc.package import PartFactory
    if original in memo:
        _relacion_con_id(padre, rId, tipo, memo[original])
        return
    paquete = padre.package
    plantilla = re.sub(r"(\d*)(\.[^./]+)$", r"%d\2", str(original.partname).replace("%", "%%"))
    if "%d" not in plantilla:
        plantilla += "%d"
    clon = PartFactory(paquete.next_partname(plantilla), original.content_type, paquete, original.blob)
    memo[original] = clon
    _relacion_con_id(padre, rId, tipo, clon)
    for sub_rId, rel in list(original.rels.items()):
        sub_tipo = rel.reltype.rsplit("/", 1)[-1]
        if rel.is_external:
            _relacion_con_id(clon, sub_rId, rel.reltype, rel.target_ref, True)
        elif sub_tipo in _RELACIONES_COMPARTIDAS:
            _relacion_con_id(clon, sub_rId, rel.reltype, rel.target_part)
        else:
            _clonar_parte(rel.target_part, clon, sub_rId, rel.reltype, memo)


def _accion_duplicar(e, c):
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.parts.slide import SlidePart
    n, origen = e.diapositiva(c.get("diapositiva"))
    # Valida la posición antes de crear nada: si falla después, la copia
    # queda relacionada desde presentation.xml fuera de la lista y el zip no abre.
    pedida = _entero(c, "a_posicion", 1, len(e.lista) + 1) if c.get("a_posicion") is not None else None
    prs = e.prs
    paquete = prs.part.package
    elemento = copy.deepcopy(origen._element)
    parte = SlidePart(paquete.next_partname("/ppt/slides/slide%d.xml"), origen.part.content_type, paquete, elemento)
    rId_pres = prs.part.relate_to(parte, RT.SLIDE)
    nuevo = e.lista.add_sldId(rId_pres)
    saltadas, memo = set(), {}
    for rId, rel in list(origen.part.rels.items()):
        tipo = rel.reltype.rsplit("/", 1)[-1]
        if tipo in _RELACIONES_QUE_NO_SE_COPIAN:
            saltadas.add(rId)
        elif rel.is_external:
            _relacion_con_id(parte, rId, rel.reltype, rel.target_ref, True)
        elif tipo in _RELACIONES_COMPARTIDAS:
            _relacion_con_id(parte, rId, rel.reltype, rel.target_part)
        else:
            _clonar_parte(rel.target_part, parte, rId, rel.reltype, memo)
    # Quita lo que apunta a una relación que no se copia (p. ej. comentarios
    # modernos nombrados desde un p:ext): un r:id sin relación obliga a reparar.
    for el in list(elemento.iter()):
        if any(k.startswith("{%s}" % _NS_R) and v in saltadas for k, v in el.attrib.items()):
            quitar = next((a for a in el.iterancestors() if a.tag == _q("p:ext")), el)
            if quitar.getparent() is not None:
                quitar.getparent().remove(quitar)
    e.lista.remove(nuevo)
    if pedida is not None:
        posicion = pedida
        e.movidas.add(str(nuevo.id))
    else:
        posicion = e.posicion(origen) + 1
    e.seccion_de[str(nuevo.id)] = e.seccion_de.get(str(e.sld_id(origen).id))
    e.copias[parte] = n
    e.lista.insert(posicion - 1, nuevo)
    notas = ""
    try:
        if origen.has_notes_slide and origen.notes_slide.notes_text_frame.text.strip():
            parte.slide.notes_slide.notes_text_frame.text = origen.notes_slide.notes_text_frame.text
            notas = ", con una copia propia de sus notas"
    except Exception:
        pass
    nombres = {"charts": "gráficos", "embeddings": "datos incrustados", "diagrams": "SmartArt", "tags": "etiquetas"}
    clonadas = sorted({nombres.get(str(p.partname).rsplit("/", 2)[-2], "otras partes") for p in memo})
    return ("diapositiva %d duplicada: la copia queda en la posición %d%s%s. Para cambiar su texto, "
            "vuelve a abrir el resultado: la copia tiene sus propios ids" % (
                n, posicion, notas, (" (con %s propios)" % ", ".join(clonadas)) if clonadas else ""))


def _numeros_de_diapositiva(valor):
    """Convierte 3, "d3", [1, 2, 5], "1-13", "1–13" o "1, 2, 5" en piezas que entiende
    `diapositiva`.

    Un rango dentro de una lista (["1-3", 7]) también se abre.
    """
    if isinstance(valor, (list, tuple)):
        fuera = []
        for v in valor:
            fuera += _numeros_de_diapositiva(v) if isinstance(v, str) else [v]
        return fuera
    texto = re.sub("[‐‑‒–—−]", "-", str(valor if valor is not None else "").strip().lower())
    texto = re.sub(r"\s*-\s*", "-", texto)
    piezas = []
    for trozo in re.split(r"[,;\s]+", texto):
        rango = re.match(r"^d?(\d{1,4})-d?(\d{1,4})$", trozo)
        if rango:
            a, b = sorted((int(rango.group(1)), int(rango.group(2))))
            piezas += list(range(a, b + 1))
        elif trozo:
            piezas.append(trozo)
    return piezas or [valor]


def _tramos(numeros):
    """[1, 2, 3, 7] -> «1-3, 7»."""
    fuera, inicio = [], None
    numeros = sorted(numeros)
    for i, n in enumerate(numeros):
        if inicio is None:
            inicio = n
        if i + 1 == len(numeros) or numeros[i + 1] != n + 1:
            fuera.append(str(inicio) if inicio == n else "%d-%d" % (inicio, n))
            inicio = None
    return ", ".join(fuera)


def _accion_borrar(e, c):
    """Borra diapositivas (3, [1, 2] o "1-13"); todas se comprueban antes de tocar nada.

    Puede quedar vacía a mitad de la llamada, hasta una `nueva_diapositiva`; al guardar, una
    vacía no se escribe.
    """
    pedidas = _numeros_de_diapositiva(c.get("diapositiva", c.get("diapositivas")))
    if not pedidas:
        raise _CambioInvalido("falta «diapositiva» (una, p. ej. 3, o varias: [1, 2] o \"1-13\")")
    vistas = {}
    for v in pedidas:
        n, slide = e.diapositiva(v)
        vistas.setdefault(n, slide)
    for n, slide in vistas.items():
        _borrar_una(e, n, slide)
    if len(vistas) == 1:
        return "diapositiva %d borrada" % next(iter(vistas))
    return "diapositivas %s borradas (%d)" % (_tramos(vistas), len(vistas))


def _borrar_una(e, n, slide):
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    sld = e.sld_id(slide)
    rId, num = sld.rId, str(sld.id)
    presentacion = e.prs.part._element
    # Secciones (p14:sectionLst): un id de diapositiva inexistente hace que
    # PowerPoint pida reparar.
    for x in list(presentacion.iter(_q("p14:sldId"))):
        if x.get("id") == num:
            x.getparent().remove(x)
    # Las presentaciones personalizadas nombran la diapositiva por su r:id.
    quitadas = set()
    for x in list(presentacion.iter(_q("p:sld"))):
        if x.get(_q("r:id")) == rId:
            lista = x.getparent()
            lista.remove(x)
            if len(lista) == 0:
                show = lista.getparent()
                quitadas.add(show.get("id"))
                show.getparent().remove(show)
    for lst in list(presentacion.iter(_q("p:custShowLst"))):
        if len(lst) == 0:
            lst.getparent().remove(lst)
    if quitadas:
        try:
            props = e.prs.part.part_related_by(RT.PRES_PROPS)
            for x in list(props._element.iter(_q("p:custShow"))):
                if x.get("id") in quitadas:
                    x.getparent().remove(x)
        except Exception:
            pass
    for otra in list(e.prs.slides):
        if otra.part is slide.part:
            continue
        for rid2, rel in list(otra.part.rels.items()):
            if not rel.is_external and rel.target_part is slide.part:
                for el in list(otra._element.iter()):
                    if el.get(_q("r:id")) == rid2 and el.getparent() is not None:
                        el.getparent().remove(el)
                otra.part.rels.pop(rid2)
    e.lista.remove(sld)
    e.prs.part.drop_rel(rId)
    e.borradas.add(n)


def _normal(texto):
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFD", str("" if texto is None else texto).strip().lower())
                   if unicodedata.category(ch) != "Mn")


def _diseno_por_nombre(prs, nombre, patron=None):
    """Devuelve (diseño, aviso). `nombre` admite «Title and Content (patrón 2)» o `patron` = 2.
    Con un nombre repetido sin `patron`, elige el primero y el aviso indica cómo pedir el otro.
    """
    varios = len(prs.slide_masters) > 1
    sufijo = re.match(r"^(.*?)\s*\(\s*patr[oó]n\s*(\d+)\s*\)\s*$", nombre, re.I)
    if sufijo:
        nombre, patron = sufijo.group(1).strip(), sufijo.group(2)
    disenos = [(m, d) for m, p in enumerate(prs.slide_masters, 1) for d in p.slide_layouts]
    if patron not in (None, ""):
        try:
            patron = int(patron)
        except (TypeError, ValueError):
            raise _CambioInvalido("«patron» es un número (1, 2…), no «%s»" % patron)
        if not 1 <= patron <= len(prs.slide_masters):
            raise _CambioInvalido("no hay patrón %d (hay %d)" % (patron, len(prs.slide_masters)))
        disenos = [(m, d) for m, d in disenos if m == patron]
    iguales = [(m, d) for m, d in disenos if d.name == nombre] or \
              [(m, d) for m, d in disenos if _normal(d.name) == _normal(nombre)]
    if not iguales:
        raise _CambioInvalido("no hay ningún diseño «%s»; los de esta presentación: %s" % (
            nombre, ", ".join("«%s»%s" % (d.name, (" (patrón %d)" % m) if varios else "") for m, d in disenos)))
    aviso = ""
    if len({m for m, _d in iguales}) > 1:
        aviso = ("hay un «%s» en los patrones %s y usé el del %d: si querías otro, pon «%s (patrón N)»" % (
            iguales[0][1].name, ", ".join(str(m) for m, _d in iguales), iguales[0][0], iguales[0][1].name))
    return iguales[0][1], aviso


def _idx_de_clave(clave, marcadores):
    """«0», 0, «titulo», «subtitulo» -> el idx de un marcador de `marcadores` ({idx: tipo}), o None."""
    texto = _normal(clave)
    if re.fullmatch(r"\d{1,6}", texto):
        return int(texto) if int(texto) in marcadores else None
    por_nombre = {"titulo": ("TITLE", "CENTER_TITLE", "VERTICAL_TITLE"), "title": ("TITLE", "CENTER_TITLE"),
                  "subtitulo": ("SUBTITLE",), "subtitle": ("SUBTITLE",)}
    for idx, tipo in sorted(marcadores.items()):
        if tipo in por_nombre.get(texto, ()):
            return idx
    return None


# Letra mínima a la que `_ajustar_letra` deja un marcador: 14 pt el
# cuerpo y 24 pt el título.
_LETRA_MINIMA = {"titulo": 24, "cuerpo": 14}
# Viñeta escrita a mano al principio de la línea: «• », «· », «- », «– », «* ».
_VINETA_A_MANO = re.compile(r"^(\s*)[•·\-–*]\s+")
# Holgura del texto frente a su caja al ajustar la letra: algo menos que la caja,
# porque el espacio entre párrafos no se cuenta.
_HOLGURA_AL_AJUSTAR = 0.95


# Hijos de a:pPr que van después de la viñeta (el orden del XML importa
# en PowerPoint).
_TRAS_LA_VINETA = ("a:tabLst", "a:defRPr", "a:extLst")


_ANCLAJES = {"arriba": "t", "centro": "ctr", "medio": "ctr", "abajo": "b", "t": "t", "ctr": "ctr", "b": "b"}


def _pedido(e, slide, shape_id):
    """Marca que la letra, el tamaño o la posición de la forma los pidió la persona, para no
    tratarlos como automáticos. Se guarda por parte de diapositiva, porque su número cambia al
    borrar.
    """
    e.__dict__.setdefault("pedidos_por_parte", set()).add((slide.part, shape_id))


def _opciones_de_texto(c, claves=("vinetas", "sangria_francesa", "sangria", "alinear", "alineacion", "tamano",
                                   "tamaño", "pt", "anclar", "anclaje")):
    """Las opciones de párrafo que vengan en un cambio o en un texto de nueva_diapositiva."""
    op = {}
    for k in claves:
        if c.get(k) is not None:
            op[{"sangria": "sangria_francesa", "alineacion": "alinear", "tamaño": "tamano", "pt": "tamano",
                "anclaje": "anclar"}.get(k, k)] = c[k]
    if op.get("alinear") is not None and _normal(str(op["alinear"])) not in _ALINEACIONES:
        raise _CambioInvalido("«alinear» es izquierda, centro, derecha o justificado")
    if op.get("anclar") is not None and _normal(str(op["anclar"])) not in _ANCLAJES:
        raise _CambioInvalido("«anclar» es arriba, centro o abajo")
    return op


def _formato_de_parrafos(cuerpo, op):
    """Aplica a todos los párrafos de un cuerpo: sin viñetas, sangría francesa, alineación y tamaño.
    Devuelve las notas.
    """
    if not op:
        return []
    notas = []
    sin = op.get("vinetas") is not None and not _si_no(op["vinetas"])
    francesa = op.get("sangria_francesa") is not None and _si_no(op["sangria_francesa"])
    for p in cuerpo.findall(_q("a:p")):
        ppr = p.find(_q("a:pPr"))
        if ppr is None:
            ppr = p.makeelement(_q("a:pPr"), {})
            p.insert(0, ppr)
        if sin or francesa:
            for hijo in list(ppr):
                if etree.QName(hijo).localname.startswith("bu"):
                    ppr.remove(hijo)
            bu = ppr.makeelement(_q("a:buNone"), {})
            despues = next((h for h in ppr if etree.QName(h).localname in ("tabLst", "defRPr", "extLst")), None)
            if despues is not None:
                despues.addprevious(bu)
            else:
                ppr.append(bu)
            ppr.set("marL", "457200" if francesa else "0")
            ppr.set("indent", "-457200" if francesa else "0")
            ppr.set("lvl", "0")
        if op.get("alinear") is not None:
            ppr.set("algn", _ALINEACIONES[_normal(str(op["alinear"]))])
    if francesa:
        notas.append("párrafos con sangría francesa, sin viñetas")
    elif sin:
        notas.append("sin viñetas")
    if op.get("alinear") is not None:
        notas.append("alineado a %s" % _normal(str(op["alinear"])))
    if op.get("tamano") is not None:
        _poner_tamano(cuerpo, float(op["tamano"]))
        notas.append("%g pt" % float(op["tamano"]))
    anclar = op.get("anclar")
    if anclar is None and sin and not francesa and len(cuerpo.findall(_q("a:p"))) <= 3:
        anclar = "centro"  # idea o cifra suelta, sin viñetas: centrada en su caja
    if anclar is not None:
        props = cuerpo.find(_q("a:bodyPr"))
        if props is None:
            props = cuerpo.makeelement(_q("a:bodyPr"), {})
            cuerpo.insert(0, props)
        props.set("anchor", _ANCLAJES[_normal(str(anclar))])
        if op.get("anclar") is not None:
            notas.append("anclado %s" % _normal(str(anclar)))
    return notas


def _es_cifra(texto):
    t = str(texto).strip().replace(".", "").replace(",", "").replace("%", "").replace("$", "").replace(" ", "")
    return bool(t) and t.lstrip("+-").isdigit()


def _poner_tabla(slide, spec, caja, prs):
    """Pone una tabla en su caja con el estilo del tema: cabecera coloreada y filas alternas.
    Letra 14 pt, o 12 con muchas filas. Cifras a la derecha. Devuelve el marco.
    """
    encabezado = spec.get("encabezado", spec.get("cabecera", spec.get("columnas")))
    filas = spec.get("filas", spec.get("datos")) or []
    if encabezado is not None and not isinstance(encabezado, list):
        raise _CambioInvalido("«encabezado» es una lista de textos, uno por columna")
    if not isinstance(filas, list) or not all(isinstance(f, list) for f in filas):
        raise _CambioInvalido("una tabla va como {\"encabezado\": [\"A\", \"B\"], \"filas\": [[\"x\", 1], [\"y\", 2]]}")
    datos = ([[str(v) for v in encabezado]] if encabezado else []) + [[("" if v is None else str(v)) for v in f] for f in filas]
    if not datos or not any(datos):
        raise _CambioInvalido("la tabla no tiene filas")
    ncol = max(len(f) for f in datos)
    datos = [f + [""] * (ncol - len(f)) for f in datos]
    x, y, w, h = caja
    letra = Pt(14 if len(datos) <= 7 and ncol <= 4 else 12)
    alto_fila = int((letra.pt * 2.2) * 12700)                       # ~2,2 líneas por fila
    marco = slide.shapes.add_table(len(datos), ncol, x, y, w, min(h, alto_fila * len(datos)))
    tabla = marco.table
    tabla.first_row = bool(encabezado)
    tabla.horz_banding = False
    pesos = [min(40, max(6, max(len(f[j]) for f in datos) + 2)) for j in range(ncol)]
    total = float(sum(pesos))
    minimo = int(2.2 * EMU_POR_CM)
    anchos = [max(minimo, int(w * pj / total)) for pj in pesos]
    sobra = sum(anchos) - w
    if sobra > 0:  # el exceso sale de las columnas más anchas
        for j in sorted(range(ncol), key=lambda j: -anchos[j]):
            quitar = min(sobra, anchos[j] - minimo)
            anchos[j] -= quitar
            sobra -= quitar
            if sobra <= 0:
                break
    for j, col in enumerate(tabla.columns):
        col.width = anchos[j]
    colores = _colores_del_tema(prs)
    cabecera = colores.get("accent1") or colores.get("dk2") or "1F3864"
    tinte = colores.get("lt2") or "F2F2F2"
    _titulo_tema, texto_tema = _letras_del_tema(prs)
    for i, fila in enumerate(datos):
        for j, valor in enumerate(fila):
            celda = tabla.cell(i, j)
            celda.text = valor
            celda.margin_left = celda.margin_right = int(0.2 * EMU_POR_CM)
            celda.margin_top = celda.margin_bottom = int(0.1 * EMU_POR_CM)
            es_cabecera = bool(encabezado) and i == 0
            for parrafo in celda.text_frame.paragraphs:
                if not es_cabecera and j > 0 and _es_cifra(valor):
                    parrafo.alignment = PP_ALIGN.RIGHT
                for r in parrafo.runs:
                    r.font.size = letra
                    if texto_tema:
                        r.font.name = texto_tema
                    if es_cabecera:
                        r.font.bold = True
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            if es_cabecera:
                celda.fill.solid()
                celda.fill.fore_color.rgb = RGBColor.from_string(cabecera)
            elif (i - (1 if encabezado else 0)) % 2 == 1:
                celda.fill.solid()
                celda.fill.fore_color.rgb = RGBColor.from_string(tinte)
            else:
                celda.fill.background()
    return marco


def _accion_poner_tabla(e, c):
    """Pone una tabla en una diapositiva existente. Sin x, y, ancho ni alto, busca el sitio
    (columna libre, banda de abajo o cuerpo estrechado).
    """
    n, slide = e.diapositiva(c.get("diapositiva"))
    medidas = {k: _medida_cm(c, k) for k in ("x", "y", "ancho", "alto")}
    if all(v is not None for v in medidas.values()):
        caja = tuple(int(medidas[k] * EMU_POR_CM) for k in ("x", "y", "ancho", "alto"))
        nota = "en (%s; %s)" % (_cm(caja[0]), _cm(caja[1]))
    else:
        filas = c.get("filas", c.get("datos")) or []
        sitio = _sitio_para_imagen(slide, e.prs, 1.8 if len(filas) <= 4 else 1.2)
        if sitio is None:
            raise _CambioInvalido("en la diapositiva %d no hay sitio libre para una tabla: quita algo con borrar_forma "
                                  "o dale x, y, ancho y alto" % n)
        caja, nota = sitio
    marco = _poner_tabla(slide, c, caja, e.prs)
    return "tabla de %d×%d puesta en la diapositiva %d como d%df%s, %s" % (
        len(marco.table.rows), len(marco.table.columns), n, n, marco.shape_id, nota.replace("d?f", "d%df" % n))


def _banda_tras(slide, prs, forma, detras_de):
    """Pone un rectángulo oscuro al 60 % detrás de `forma` (un título sobre una foto),
    justo encima de `detras_de` en el orden de capas.
    """
    x, y, w, h = _caja_de_forma(forma)
    if None in (x, y, w, h):
        return None
    aire = int(0.35 * EMU_POR_CM)
    banda = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, max(0, x - aire), max(0, y - aire),
                                   min((prs.slide_width or 0) - max(0, x - aire), w + 2 * aire), h + 2 * aire)
    banda.fill.solid()
    banda.fill.fore_color.rgb = RGBColor(0x10, 0x1A, 0x2B)
    banda.line.fill.background()
    banda.shadow.inherit = False
    color = banda.fill.fore_color._xFill.find(_q("a:srgbClr")) if hasattr(banda.fill.fore_color, "_xFill") else None
    if color is None:
        color = banda._element.find(".//" + _q("a:solidFill") + "/" + _q("a:srgbClr"))
    if color is not None:
        etree.SubElement(color, _q("a:alpha")).set("val", "60000")
    banda.name = "Banda del título"
    el = banda._element
    el.getparent().remove(el)
    detras_de._element.addnext(el)
    return banda


def _subir_titulo(e, slide, disenio, con_texto, puestas, opciones, formatos):
    """Sube el título a la cabecera, con el cuerpo y las piezas, si hay hueco encima.
    No toca portadas, secciones centradas, imágenes completas ni títulos sin nada debajo.
    """
    titulos = [ph for ph in con_texto if _tipo_marcador(ph) == "TITLE"]
    if len(titulos) != 1:
        return
    t = titulos[0]
    if _normal(str((opciones.get(t.placeholder_format.idx) or {}).get("anclar") or "")) in ("centro", "medio", "ctr", "abajo", "b"):
        return
    if any(getattr(f, "name", "") == "Banda del título" for f in slide.shapes):
        return
    ancho_d, alto_d = e.prs.slide_width or 0, e.prs.slide_height or 0
    x, y, w, h = _caja_de_forma(t)
    if None in (x, y, w, h) or not alto_d or y <= alto_d * 0.15 or w <= 0 or h <= 0:
        return
    debajo = []
    for ph in con_texto:
        if ph is not t:
            c_ = _caja_de_forma(ph)
            if None not in c_ and c_[1] >= y + h * 0.5:
                debajo.append((ph, c_, True))
    for f in puestas:
        c_ = (f.left, f.top, f.width, f.height)
        if None not in c_ and c_[1] >= y + h * 0.5:
            debajo.append((f, c_, False))
    if not debajo:
        return
    fijas = []
    for d_ in (disenio, disenio.slide_master):
        for f in _formas_de(d_):
            if not f.is_placeholder:
                c_ = _caja_de_forma(f)
                if None not in c_ and c_[2] * c_[3] < ancho_d * alto_d * 0.5:
                    fijas.append(c_)
    ruta = getattr(e, "ruta", None)
    if ruta:
        logo = _region_del_logo_de_fondo(ruta, e.prs, disenio)
        if logo:
            fijas.append(logo)
    margen = int(1.0 * EMU_POR_CM)
    nx, ny, nw = x, margen, w
    for f in sorted(fijas, key=lambda c_: c_[0]):
        if _solape((nx, ny, nw, h), f) <= 0.1:
            continue
        borde = f[0] + f[2] + int(0.8 * EMU_POR_CM)
        if borde < x + w and (x + w - borde) >= ancho_d * 0.5:
            nx, nw = borde, x + w - borde          # a la derecha del logo
        else:
            ny = max(ny, f[1] + f[3] + int(0.3 * EMU_POR_CM))   # bajo una banda de arriba
    if any(_solape((nx, ny, nw, h), f) > 0.1 for f in fijas):
        return
    delta = y - ny
    if delta < alto_d * 0.08:
        return
    _colocar(t, x=nx / EMU_POR_CM, y=ny / EMU_POR_CM, ancho=nw / EMU_POR_CM)
    _pedido(e, slide, t.shape_id)
    for f, c_, es_texto in debajo:
        if es_texto:
            _colocar(f, y=(c_[1] - delta) / EMU_POR_CM, alto=(c_[3] + delta) / EMU_POR_CM)
        else:
            _colocar(f, y=(c_[1] - delta) / EMU_POR_CM)
    formatos.append("título subido a la cabecera (%s cm más arriba) y el cuerpo con él" % _cm(delta))


def _imagen_completa(slide, prs, ruta):
    """La imagen a toda la diapositiva, recortada para llenarla, detrás de todo lo demás."""
    imagen, _como = _poner_imagen(slide, ruta, (0, 0, prs.slide_width or 0, prs.slide_height or 0), True)
    el = imagen._element
    arbol = el.getparent()
    arbol.remove(el)
    primera = next((h for h in arbol if h.tag in (_q("p:sp"), _q("p:pic"), _q("p:grpSp"), _q("p:graphicFrame"),
                                                   _q("p:cxnSp"))), None)
    if primera is not None:
        primera.addprevious(el)
    else:
        arbol.append(el)
    return imagen


def _poner_tamano(cuerpo, pt):
    """Pone `pt` a todos los trozos de un cuerpo, también a los que no la tenían.
    El segundo nivel va 2 pt por debajo, sin bajar de 14 si el primero no baja.
    El nivel relativo cuenta: un cuerpo de nivel 1 va a `pt`.
    """
    parrafos = cuerpo.findall(_q("a:p"))

    def nivel(p):
        ppr = p.find(_q("a:pPr"))
        try:
            return int(ppr.get("lvl", "0")) if ppr is not None else 0
        except ValueError:
            return 0

    primero = min((nivel(p) for p in parrafos), default=0)
    for p in parrafos:
        extra = nivel(p) - primero
        tam = pt if extra <= 0 else max(pt - 2 * extra, min(pt, 14))
        for r in p.iter(_q("a:r")):
            rpr = r.find(_q("a:rPr"))
            if rpr is None:
                rpr = r.makeelement(_q("a:rPr"), {})
                r.insert(0, rpr)
            rpr.set("sz", str(int(round(tam * 100))))
        for otro in p.iter(_q("a:endParaRPr")):
            otro.set("sz", str(int(round(tam * 100))))


def _anclaje_de(forma):
    """«t», «ctr» o «b»: el anclaje vertical del texto, el suyo o el heredado del diseño y del patrón."""
    base = forma
    for _ in range(3):
        try:
            props = base.text_frame._txBody.find(_q("a:bodyPr"))
        except Exception:
            props = None
        if props is not None and props.get("anchor"):
            return props.get("anchor")
        base = getattr(base, "_base_placeholder", None) if getattr(base, "is_placeholder", False) else None
        if base is None:
            break
    return "t"


def _techo_de_abajo(forma, prs, otras):
    """Límite inferior de `forma` en EMU: el 92 % del alto de la diapositiva, o antes el borde
    superior de la primera de `otras` que quede debajo y se solape, con 0,13 cm de aire.
    """
    limite = int((prs.slide_height or 0) * 0.92)
    x0, x1, y0 = forma.left, forma.left + forma.width, forma.top
    for otra in otras:
        try:
            ox, oy, ow = otra.left, otra.top, otra.width
        except Exception:
            continue
        if None in (ox, oy, ow) or oy <= y0 or min(x1, ox + ow) - max(x0, ox) <= 0:
            continue
        limite = min(limite, oy - 45720)
    return limite


def _ajustar_letra(forma, prs, minimo, otras=(), alargar=True):
    """Baja la letra de 2 en 2 pt sin bajar de `minimo` hasta que quepa.
    Si no cabe, alarga la caja hasta `_techo_de_abajo` (solo anclada arriba) o la deja igual.
    Devuelve (pt antes, pt ahora, cabe, alturas o None).
    """
    base, _propio = _tamano_letra(forma, prs)
    if not base or not _aviso_no_cabe(forma, prs, holgura=_HOLGURA_AL_AJUSTAR):
        return base, base, True, None
    # Quita el autoajuste de PowerPoint (normAutofit): con él, la letra visible es sz × fontScale,
    # no la calculada. Nunca sube la letra.
    minimo = min(minimo, base)
    cuerpo = forma.text_frame._txBody
    props_texto = cuerpo.find(_q("a:bodyPr"))
    ajuste = props_texto.find(_q("a:normAutofit")) if props_texto is not None else None
    if ajuste is not None:
        for atributo in ("fontScale", "lnSpcReduction"):
            ajuste.attrib.pop(atributo, None)
    pt = base
    while pt > minimo:
        pt = max(minimo, pt - 2)
        _poner_tamano(cuerpo, pt)
        if not _aviso_no_cabe(forma, prs, holgura=_HOLGURA_AL_AJUSTAR):
            return base, pt, True, None
    try:
        x, y, ancho, alto = forma.left, forma.top, forma.width, forma.height
        if not alargar or None in (x, y) or not ancho or not alto or _anclaje_de(forma) != "t":
            return base, pt, False, None
        techo = _techo_de_abajo(forma, prs, otras) - y
        if techo <= alto:
            return base, pt, False, None
        props = forma._element.spPr
        propio = props.find(_q("a:xfrm"))
        tenia = copy.deepcopy(propio) if propio is not None else None
        forma.left, forma.top, forma.width = x, y, ancho
        # Elige la letra mayor que quepa en el hueco y, para ella, la caja más baja.
        # Un subtítulo con espacio libre debajo no tiene por qué reducirse.
        tamanos, prueba = [], base
        while prueba > minimo:
            tamanos.append(prueba)
            prueba -= 2
        for prueba in tamanos + [minimo]:
            _poner_tamano(cuerpo, prueba)
            forma.height = techo
            if _aviso_no_cabe(forma, prs, holgura=_HOLGURA_AL_AJUSTAR):
                continue  # Ni con todo el sitio: letra siguiente, sin probar altos.
            nuevo = alto
            while nuevo < techo:
                nuevo = min(techo, nuevo + 180000)    # de 0,5 cm en 0,5 cm
                forma.height = nuevo
                if not _aviso_no_cabe(forma, prs, holgura=_HOLGURA_AL_AJUSTAR):
                    return base, prueba, True, (alto, nuevo)
        # Si ni así cabe: caja del diseño (o la anterior) y letra mínima.
        _poner_tamano(cuerpo, minimo)
        puesta = props.find(_q("a:xfrm"))
        if puesta is not None:
            props.remove(puesta)
        if tenia is not None:
            props.insert(0, tenia)
    except Exception:
        pass
    return base, pt, False, None


def _vineta_del_diseno(ph, disenio):
    """Indica si el diseño pone viñeta en el primer nivel del marcador.
    Mira el primer `a:lvl1pPr` que defina algo; sin ninguno, no hay viñeta.
    """
    cadena, base = [], ph
    for _ in range(3):
        try:
            cadena.append(base.text_frame._txBody.find(_q("a:lstStyle")))
        except Exception:
            pass
        base = getattr(base, "_base_placeholder", None)
        if base is None:
            break
    try:
        cadena.append(disenio.slide_master._element.find(".//" + _q("p:bodyStyle")))
    except Exception:
        pass
    for estilo in cadena:
        nivel = estilo.find(_q("a:lvl1pPr")) if estilo is not None else None
        if nivel is None:
            continue
        for hijo in nivel:
            nombre = etree.QName(hijo).localname
            if nombre == "buNone":
                return False
            if nombre in ("buChar", "buAutoNum", "buBlip"):
                return True
    return False


# Extensiones aceptadas como imagen. python-pptx no lee WEBP: se convierte a PNG al insertarla.
_EXT_IMAGEN = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")
# Huecos donde cabe una imagen o un gráfico: los de pieza y los de texto sin texto.
_HUECOS_DE_PIEZA = ("PICTURE", "BITMAP", "CLIP_ART", "OBJECT", "BODY", "CHART", "TABLE", "MEDIA_CLIP")
# La imagen se recorta para llenar el hueco si sus proporciones difieren hasta un 20 %.
# Si no, va entera: recortarla le quita lo que dice.
_RECORTE_TOLERADO = 0.20
# Reparto al compartir el cuerpo con una pieza: qué parte del ancho es para el texto
# (a la izquierda) y cuánto aire queda entre los dos.
_PARTE_DEL_TEXTO, _AIRE_ENTRE_PIEZAS = 0.55, 0.04
_TIPOS_DE_GRAFICO = {
    "barras": "BAR_CLUSTERED", "barra": "BAR_CLUSTERED", "bar": "BAR_CLUSTERED",
    "columnas": "COLUMN_CLUSTERED", "columna": "COLUMN_CLUSTERED", "column": "COLUMN_CLUSTERED",
    "lineas": "LINE_MARKERS", "linea": "LINE_MARKERS", "line": "LINE_MARKERS",
    "area": "AREA", "areas": "AREA",
    "circular": "PIE", "tarta": "PIE", "pastel": "PIE", "pie": "PIE",
    "anillo": "DOUGHNUT", "dona": "DOUGHNUT", "doughnut": "DOUGHNUT",
}


def _datos_de_grafico(categorias, series):
    """Construye CategoryChartData validando categorías, series de igual longitud y números."""
    from pptx.chart.data import CategoryChartData
    if not isinstance(categorias, list) or not categorias:
        raise _CambioInvalido("falta «categorias» (lista de etiquetas del eje)")
    if not isinstance(series, list) or not series:
        raise _CambioInvalido("falta «series»: [{\"nombre\": \"Ventas\", \"valores\": [1, 2, 3]}]")
    datos = CategoryChartData()
    datos.categories = [str(x) if not isinstance(x, (int, float)) else x for x in categorias]
    for i, s in enumerate(series, 1):
        if not isinstance(s, dict) or not isinstance(s.get("valores"), list):
            raise _CambioInvalido("la serie %d tiene que ser {\"nombre\": ..., \"valores\": [...]}" % i)
        valores = s["valores"]
        if len(valores) != len(categorias):
            raise _CambioInvalido("la serie %d trae %d valores y hay %d categorías" % (i, len(valores), len(categorias)))
        if not all(v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)) for v in valores):
            raise _CambioInvalido("los valores de la serie %d tienen que ser números (o null)" % i)
        datos.add_series(str(s.get("nombre") or "Serie %d" % i), valores)
    return datos


def _piezas_pedidas(c):
    """[(«imagen» o «grafico», spec)] de `imagen`, `imagenes` y `grafico`, en ese orden."""
    piezas = []
    for clave in ("imagen", "imagenes", "imágenes"):
        valor = c.get(clave)
        if valor in (None, "", [], {}):
            continue
        for v in (valor if isinstance(valor, list) else [valor]):
            if not isinstance(v, (dict, str)):
                raise _CambioInvalido("cada imagen es una ruta o {\"ruta\": .., \"marcador\": 2, \"recortar\": true}")
            piezas.append(("imagen", v if isinstance(v, dict) else {"ruta": v}))
    for clave in ("tabla", "tablas"):
        valor = c.get(clave)
        if valor in (None, "", {}, []):
            continue
        for tabla in (valor if isinstance(valor, list) else [valor]):
            if not isinstance(tabla, dict):
                raise _CambioInvalido("«tabla» va como {\"encabezado\": [..], \"filas\": [[..], ..]}")
            piezas.append(("tabla", tabla))
    for clave in ("grafico", "gráfico", "graficos", "gráficos"):
        valor = c.get(clave)
        if valor in (None, "", {}, []):
            continue
        for grafico in (valor if isinstance(valor, list) else [valor]):
            if not isinstance(grafico, dict):
                raise _CambioInvalido("«grafico» va como {\"tipo\": \"barras\", \"categorias\": [..], \"series\": "
                                      "[{\"nombre\": .., \"valores\": [..]}]} (y «graficos», una lista de esos: dos "
                                      "circulares lado a lado en un diseño de dos cuerpos)")
            piezas.append(("grafico", grafico))
    return piezas


def _ruta_de_imagen(e, valor):
    ruta = str(valor or "").strip().strip('"')
    if not ruta:
        raise _CambioInvalido("una imagen sin «ruta»")
    if not os.path.isabs(ruta):
        ruta = os.path.join(os.path.dirname(os.path.abspath(getattr(e, "origen", "") or ".")), ruta)
    if not os.path.isfile(ruta):
        raise _CambioInvalido("no encuentro la imagen «%s» (junto a la presentación o con su ruta)" % valor)
    if os.path.splitext(ruta)[1].lower() not in _EXT_IMAGEN:
        raise _CambioInvalido("«%s» no es una imagen que PowerPoint lea (png, jpg, gif, bmp, tif o webp)" % valor)
    return ruta


def _caja_de_forma(forma):
    return forma.left, forma.top, forma.width, forma.height


def con_texto_cuerpos(con_texto):
    """Dice si algún cuerpo (no título) tiene texto."""
    return any(_tipo_marcador(ph) in ("BODY", "OBJECT", "VERTICAL_BODY", "VERTICAL_OBJECT") for ph in con_texto)


def _huecos_para_piezas(disenio, del_diseno, elegidos, con_texto, piezas, prs, fijas=()):
    """Devuelve [(clase, spec, (x, y, ancho, alto))] por pieza. Va en el `marcador` que nombre,
    si no en el hueco libre más grande; sin hueco, a la derecha del cuerpo. Solo título: debajo.
    """
    libres = [(ph.placeholder_format.idx, ph) for ph in disenio.placeholders
              if del_diseno.get(ph.placeholder_format.idx) in _HUECOS_DE_PIEZA
              and ph.placeholder_format.idx not in elegidos and None not in _caja_de_forma(ph)]
    usados, salida, sin_hueco = set(), [], []
    for clase, spec in piezas:
        pedido = spec.get("marcador", spec.get("idx"))
        if pedido is None:
            sin_hueco.append((clase, spec))
            continue
        idx = _idx_de_clave(pedido, del_diseno)
        hueco = next((ph for i, ph in libres if i == idx), None)
        if hueco is None or idx in usados:
            raise _CambioInvalido("el marcador «%s» de «%s» no está libre para la %s; libres: %s" % (
                pedido, disenio.name, "imagen" if clase == "imagen" else "gráfico",
                ", ".join(str(i) for i, _ph in libres if i not in usados) or "ninguno"))
        usados.add(idx)
        salida.append((clase, spec, _caja_de_forma(hueco)))
    resto = []
    for clase, spec in sin_hueco:
        libre = [(i, ph) for i, ph in libres if i not in usados]
        if libre:
            i, ph = max(libre, key=lambda t: t[1].width * t[1].height)
            usados.add(i)
            caja_p = _caja_de_forma(ph)
            if len(sin_hueco) == 1 and not con_texto_cuerpos(con_texto):
                # Con una sola pieza y la otra columna libre y sin texto, la pieza ocupa las dos.
                for j, otro in libre:
                    if j == i or j in usados:
                        continue
                    c_o = _caja_de_forma(otro)
                    if None in c_o or None in caja_p:
                        continue
                    if abs(c_o[1] - caja_p[1]) < caja_p[3] * 0.2 and abs(c_o[3] - caja_p[3]) < caja_p[3] * 0.35:
                        x0 = min(caja_p[0], c_o[0])
                        x1 = max(caja_p[0] + caja_p[2], c_o[0] + c_o[2])
                        caja_p = (x0, caja_p[1], x1 - x0, caja_p[3])
                        usados.add(j)
                        spec["_nota"] = spec.get("_nota", "") + " (a lo ancho de las dos columnas)"
            salida.append((clase, spec, caja_p))
        else:
            resto.append((clase, spec))
    if not resto:
        return salida
    cuerpos = [ph for ph in con_texto if _tipo_marcador(ph) in ("BODY", "OBJECT")]
    titulos = [ph for ph in con_texto if "TITLE" in _tipo_marcador(ph) and _tipo_marcador(ph) != "SUBTITLE"]
    if len(cuerpos) >= 2 and elegidos is not None:
        # Si hay dos cuerpos con texto lado a lado y una pieza sin hueco, el texto se junta
        # en la columna izquierda y la pieza va a la derecha.
        izq, der = sorted(cuerpos, key=lambda ph: ph.left)[:2]
        if abs(izq.top - der.top) < (prs.slide_height or 1) * 0.1:
            i_izq, i_der = izq.placeholder_format.idx, der.placeholder_format.idx
            elegidos[i_izq] = "\n".join(t for t in (elegidos.get(i_izq, ""), elegidos.get(i_der, "")) if t)
            elegidos.pop(i_der, None)
            con_texto.remove(der)
            cuerpos.remove(der)
            caja_der = _caja_de_forma(der)
            der._element.getparent().remove(der._element)
            alto_pieza = int((caja_der[3] - int(caja_der[2] * _AIRE_ENTRE_PIEZAS) * (len(resto) - 1)) / len(resto))
            for k, (clase, spec) in enumerate(resto):
                spec["_nota"] = (" (los dos cuerpos llevaban texto: lo junté en el de la izquierda y %s ocupa el de "
                                 "la derecha)" % ("la imagen" if clase == "imagen" else "el gráfico"))
                salida.append((clase, spec, (caja_der[0], caja_der[1] + k * (alto_pieza + int(caja_der[2] * _AIRE_ENTRE_PIEZAS)),
                                             caja_der[2], alto_pieza)))
            return salida
    if cuerpos:
        cuerpo = max(cuerpos, key=lambda ph: ph.width * ph.height)
        x, y, ancho, alto = _caja_de_forma(cuerpo)
        texto = int(ancho * _PARTE_DEL_TEXTO)
        aire = int(ancho * _AIRE_ENTRE_PIEZAS)
        cuerpo.left, cuerpo.top, cuerpo.width, cuerpo.height = x, y, texto, alto
        columna_x, columna_ancho = x + texto + aire, ancho - texto - aire
        alto = max(alto, _techo_de_abajo(cuerpo, prs, fijas) - y)
        if _anclaje_de(cuerpo) == "t":
            cuerpo.height = alto  # El texto tiene la altura de su pieza y no se encoge.
    elif titulos:
        titulo = titulos[0]
        aire = int((prs.slide_width or 0) * 0.015)
        columna_x, columna_ancho = titulo.left, titulo.width
        y = titulo.top + titulo.height + aire
        alto = _techo_de_abajo(titulo, prs, fijas) - y
    else:
        alto = 0
    if alto <= 0 or (not cuerpos and not titulos):
        raise _CambioInvalido("el diseño «%s» no tiene hueco libre, ni cuerpo con el que compartir sitio, ni sitio bajo "
                              "el título para %s: usa uno con dos columnas o con hueco de imagen" % (
                                  disenio.name, "la imagen" if resto[0][0] == "imagen" else "el gráfico"))
    alto_pieza = int((alto - aire * (len(resto) - 1)) / len(resto))
    for n, (clase, spec) in enumerate(resto):
        if clase != "imagen" and columna_ancho < _GRAFICO_MINIMO_CM * EMU_POR_CM:
            spec["_nota"] = (" ⚠ en %s cm de ancho no se lee (mínimo %g): usa un diseño con hueco libre o de un "
                             "solo cuerpo" % (_cm(columna_ancho), _GRAFICO_MINIMO_CM))
        salida.append((clase, spec, (columna_x, y + n * (alto_pieza + aire), columna_ancho, alto_pieza)))
    return salida


# Ancho mínimo de un gráfico: por debajo, sus ejes y etiquetas no se leen.
_GRAFICO_MINIMO_CM = 9.0


def _poner_imagen(slide, ruta, caja, recortar=None):
    """Pone la imagen en su caja sin deformarla. Devuelve (imagen, «recortada» o «entera»). Recorta
    si las proporciones se parecen o se pide `recortar`; si no, va entera y pegada arriba.
    """
    import io
    from PIL import Image
    x, y, ancho, alto = caja
    with Image.open(ruta) as im:
        iw, ih = im.size
        fuente = ruta
        if (im.format or "").upper() not in ("PNG", "JPEG", "GIF", "BMP", "TIFF"):
            fuente = io.BytesIO()
            im.save(fuente, "PNG")
            fuente.seek(0)
    if not iw or not ih or not ancho or not alto:
        raise _CambioInvalido("la imagen «%s» o su hueco no tienen tamaño" % os.path.basename(ruta))
    p_img, p_caja = iw / ih, ancho / alto
    llenar = (abs(p_img - p_caja) / max(p_img, p_caja) <= _RECORTE_TOLERADO) if recortar is None else bool(recortar)
    if llenar:
        imagen = slide.shapes.add_picture(fuente, x, y, ancho, alto)
        if p_img > p_caja:
            imagen.crop_left = imagen.crop_right = (1 - p_caja / p_img) / 2
        elif p_img < p_caja:
            imagen.crop_top = imagen.crop_bottom = (1 - p_img / p_caja) / 2
        return imagen, "recortada para llenar su hueco"
    escala = min(ancho / iw, alto / ih)
    pw, ph = int(iw * escala), int(ih * escala)
    imagen = slide.shapes.add_picture(fuente, x + (ancho - pw) // 2, y, pw, ph)
    return imagen, "entera"


def _poner_grafico(slide, spec, caja):
    """Gráfico de categorías en su caja: letra del tema, etiquetas de datos y sin rejilla."""
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    tipo = _normal(spec.get("tipo") or "columnas")
    nombre = _TIPOS_DE_GRAFICO.get(tipo)
    if nombre is None:
        raise _CambioInvalido("tipo de gráfico «%s»: barras, columnas, lineas, area, circular o anillo" % spec.get("tipo"))
    categorias = spec.get("categorias", spec.get("categorías"))
    series = spec.get("series")
    datos = _datos_de_grafico(categorias, series)
    marco = slide.shapes.add_chart(getattr(XL_CHART_TYPE, nombre), *caja, datos)
    grafico = marco.chart
    letra = Pt(14 if len(categorias) <= 6 else 12)
    grafico.font.size = letra
    circular = nombre in ("PIE", "DOUGHNUT")
    grafico.has_legend = circular or len(series) > 1
    if grafico.has_legend:
        grafico.legend.position = XL_LEGEND_POSITION.BOTTOM
        grafico.legend.include_in_layout = False
        grafico.legend.font.size = letra
    titulo = str(spec.get("titulo", spec.get("título")) or "").strip()
    grafico.has_title = bool(titulo)
    if titulo:
        grafico.chart_title.text_frame.text = titulo
        for parrafo in grafico.chart_title.text_frame.paragraphs:
            parrafo.font.size, parrafo.font.bold = Pt(letra.pt + 2), True
    plot = grafico.plots[0]
    plot.vary_by_categories = circular
    plot.has_data_labels = True
    etiquetas = plot.data_labels
    etiquetas.font.size = letra
    etiquetas.number_format_is_linked = False
    if circular:
        etiquetas.show_percentage, etiquetas.show_value = True, False
        etiquetas.number_format = "0%"
    else:
        enteros = all(float(v).is_integer() for s in series for v in s["valores"] if v is not None)
        etiquetas.number_format = "#,##0" if enteros else "#,##0.0"
        if nombre in ("BAR_CLUSTERED", "COLUMN_CLUSTERED"):
            plot.gap_width = 60
            grafico.value_axis.visible = False      # el valor ya va en cada barra
        grafico.value_axis.has_major_gridlines = False
        grafico.value_axis.tick_labels.font.size = letra
        grafico.category_axis.tick_labels.font.size = letra
        grafico.category_axis.has_major_gridlines = False
    return marco


def _niveles_de(texto):
    """Devuelve (texto sin sangría, [nivel de cada línea]).
    La sangría de tabulador, ⇥ o dos espacios marca el segundo nivel.
    """
    lineas, niveles = [], []
    for linea in texto.split("\n"):
        sangria = re.match(r"^(?:\t|⇥| {2,})+", linea)
        niveles.append(1 if sangria else 0)
        lineas.append(linea[sangria.end():] if sangria else linea)
    return "\n".join(lineas), niveles


def _poner_niveles(cuerpo, niveles):
    for p, nivel in zip(cuerpo.findall(_q("a:p")), niveles):
        if not nivel:
            continue
        ppr = p.find(_q("a:pPr"))
        if ppr is None:
            ppr = p.makeelement(_q("a:pPr"), {})
            p.insert(0, ppr)
        ppr.set("lvl", str(nivel))


def _poner_negritas(cuerpo):
    """Convierte `**así**` en negrita y `*así*` en cursiva.
    Una marca sin pareja queda como texto.
    """
    return _marcar_trozos(cuerpo, "**", "b") + _marcar_trozos(cuerpo, "*", "i")


def _marcar_trozos(cuerpo, marca, atributo):
    puestas = 0
    for p in cuerpo.findall(_q("a:p")):
        for r in list(p.findall(_q("a:r"))):
            t = r.find(_q("a:t"))
            texto = (t.text or "") if t is not None else ""
            if marca == "*" and "**" in texto:
                continue                     # un ** suelto no es dos cursivas
            if texto.count(marca) < 2:
                continue
            trozos = texto.split(marca)
            if len(trozos) % 2 == 0:
                trozos[-2:] = [trozos[-2] + marca + trozos[-1]]
            ancla = r
            for i, trozo in enumerate(trozos):
                if not trozo:
                    continue
                nuevo = copy.deepcopy(r)
                nuevo.find(_q("a:t")).text = trozo
                if i % 2:
                    rpr = nuevo.find(_q("a:rPr"))
                    if rpr is None:
                        rpr = nuevo.makeelement(_q("a:rPr"), {})
                        nuevo.insert(0, rpr)
                    rpr.set(atributo, "1")
                    puestas += 1
                ancla.addnext(nuevo)
                ancla = nuevo
            p.remove(r)
    return puestas


def _modelo_de(e, disenio):
    """La primera diapositiva de la base (aún sin borrar) hecha con ese mismo diseño, o None."""
    for n, slide in enumerate(e.originales, 1):
        if n not in e.borradas and slide.slide_layout.part is disenio.part:
            return n, slide
    return None


# Atributos que no se copian de la base: idioma y marcas de revisión de PowerPoint.
_SIN_COPIAR_DEL_MODELO = ("lang", "altLang", "dirty", "err", "noProof", "smtClean")


def _formato_del_modelo(cuerpo, del_modelo):
    """Da al texto nuevo el formato de la base, por párrafo y nivel: letra, negrita, color,
    alineación. Devuelve los tipos de letra puestos.
    """
    modelos = {}
    for p in del_modelo.findall(_q("a:p")):
        ppr = p.find(_q("a:pPr"))
        nivel = ppr.get("lvl", "0") if ppr is not None else "0"
        trozo = next((r for r in p.findall(_q("a:r")) if (r.findtext(_q("a:t")) or "").strip()), None)
        if trozo is not None and nivel not in modelos:
            modelos[nivel] = (trozo.find(_q("a:rPr")), ppr)
    if not modelos:
        return set()
    puestas = set()
    for p in cuerpo.findall(_q("a:p")):
        ppr = p.find(_q("a:pPr"))
        nivel = ppr.get("lvl", "0") if ppr is not None else "0"
        rpr_modelo, ppr_modelo = modelos.get(nivel) or modelos.get("0") or next(iter(modelos.values()))
        if ppr_modelo is not None and ppr_modelo.get("algn"):
            if ppr is None:
                ppr = p.makeelement(_q("a:pPr"), {})
                p.insert(0, ppr)
            ppr.set("algn", ppr_modelo.get("algn"))
        if rpr_modelo is None:
            continue
        for r in p.findall(_q("a:r")):
            viejo = r.find(_q("a:rPr"))
            nuevo = copy.deepcopy(rpr_modelo)
            for atributo in _SIN_COPIAR_DEL_MODELO:
                nuevo.attrib.pop(atributo, None)
            if viejo is not None:
                if viejo.get("lang"):
                    nuevo.set("lang", viejo.get("lang"))
                r.remove(viejo)
            r.insert(0, nuevo)
            puestas |= {t for t in _xp(nuevo, "./a:latin/@typeface") if t and not t.startswith("+")}
    return puestas


def _accion_nueva_diapositiva(e, c):
    """Añade una diapositiva con un diseño de esta presentación y rellena sus marcadores por `idx`.
    El diseño aporta fondo, logo, bandas y viñetas. Ver `abrir_documento` para los `idx`.
    """
    nombre = c.get("diseno", c.get("diseño", c.get("layout")))
    if not str(nombre or "").strip():
        raise _CambioInvalido("falta «diseno»: el nombre de uno de los diseños que lista abrir_documento")
    disenio, aviso_patron = _diseno_por_nombre(e.prs, str(nombre).strip(), c.get("patron", c.get("patrón")))
    textos = c.get("textos") or {}
    if not isinstance(textos, dict):
        raise _CambioInvalido("«textos» va como {\"0\": \"Título\", \"1\": \"Primer párrafo\\nSegundo\"}: cada "
                              "número es el idx de un marcador del diseño (abrir_documento los da)")
    del_diseno = {ph.placeholder_format.idx: _tipo_marcador(ph) for ph in disenio.placeholders
                  if _tipo_marcador(ph) not in _MARCADORES_DE_PIE}
    elegidos, opciones = {}, {}
    for clave, valor in textos.items():
        idx = _idx_de_clave(clave, del_diseno)
        if isinstance(valor, dict):
            # {"texto": "...", "vinetas": false, "sangria_francesa": true, "alinear": "izquierda", "tamano": 16}
            opciones[idx] = _opciones_de_texto(valor)
            valor = valor.get("texto", valor.get("text"))
        if idx is None:
            raise _CambioInvalido("el diseño «%s» no tiene el marcador «%s»; tiene: %s" % (
                disenio.name, clave, ", ".join("%s %d" % (_NOMBRES_MARCADOR.get(t, "marcador"), i)
                                               for i, t in sorted(del_diseno.items())) or "ninguno"))
        if del_diseno[idx] in ("PICTURE", "BITMAP", "CLIP_ART", "CHART", "TABLE", "DIAGRAM", "MEDIA_CLIP"):
            raise _CambioInvalido("el marcador %d de «%s» es un %s: no lleva texto" % (
                idx, disenio.name, _NOMBRES_MARCADOR.get(del_diseno[idx], "hueco")))
        if valor is None:
            continue
        texto = ("\n".join(str(v) for v in valor if v is not None) if isinstance(valor, (list, tuple))
                 else str(valor))
        if not texto.strip():
            continue  # Vacío significa sin texto: el marcador se quita.
        if idx in elegidos:
            raise _CambioInvalido("dos claves de «textos» van al mismo marcador (%d): «titulo» y «0» son el "
                                  "mismo; deja una" % idx)
        elegidos[idx] = texto
    sin_vinetas_pedido = c.get("sin_vinetas", c.get("sin_viñetas"))
    if sin_vinetas_pedido is not None:
        cuales = ([_idx_de_clave(k, del_diseno) for k in sin_vinetas_pedido] if isinstance(sin_vinetas_pedido, list)
                  else list(elegidos) if _si_no(sin_vinetas_pedido) else [])
        for idx in cuales:
            if idx in elegidos and "TITLE" not in del_diseno.get(idx, ""):
                opciones.setdefault(idx, {})["vinetas"] = False
    # Imágenes y gráfico se colocan en la misma llamada que el resto de la diapositiva.
    piezas = _piezas_pedidas(c)
    for clase, spec in piezas:
        if clase == "imagen":
            spec["_ruta"] = _ruta_de_imagen(e, spec.get("ruta", spec.get("path")))
    # Una diapositiva sin textos vale: suele ser el fondo de cierre.
    # Valida la posición antes de añadirla: si falla después, queda al final y se guarda.
    pedida = _entero(c, "a_posicion", 1, len(e.lista) + 1) if c.get("a_posicion") is not None else None
    modelo = _modelo_de(e, disenio)
    slide = e.prs.slides.add_slide(disenio)
    sld = e.lista[-1]
    try:
        # add_slide nombra la parte por el número de diapositivas (slide14.xml); tras borrar
        # alguna, el nombre puede estar ocupado.
        paquete = e.prs.part.package
        if any(p is not slide.part and p.partname == slide.part.partname for p in paquete.iter_parts()):
            slide.part.partname = paquete.next_partname("/ppt/slides/slide%d.xml")
        avisos, quitados, notas_letra, sin_vinetas, cuerpos, igualadas, alargadas = [], [], [], [], [], [], []
        formatos = []
        # Los marcadores vacíos se quitan antes de medir: solo cuenta lo que queda.
        con_texto = []
        for ph in list(slide.placeholders):
            if ph.placeholder_format.idx in elegidos and ph.has_text_frame:
                con_texto.append(ph)
            else:
                quitados.append("%s %d" % (_NOMBRES_MARCADOR.get(_tipo_marcador(ph), "marcador"),
                                           ph.placeholder_format.idx))
                ph._element.getparent().remove(ph._element)
        del_diseno_fijas = [s_ for d_ in (disenio, disenio.slide_master) for s_ in _formas_de(d_)
                            if not s_.is_placeholder]
        # Las piezas van antes que el texto: si comparten el cuerpo, la letra se ajusta a su ancho.
        puestas, sobre_piezas, letras_del_modelo = [], [], set()
        cuerpos_con_texto = [ph for ph in con_texto if _tipo_marcador(ph) in ("BODY", "OBJECT")]
        if len(cuerpos_con_texto) == 1 and not piezas:
            # Con texto en una sola columna de «Dos objetos» y la otra vacía, el cuerpo ocupa las
            # dos.
            usado = cuerpos_con_texto[0]
            caja_u = _caja_de_forma(usado)
            ancho_d = e.prs.slide_width or 1
            vecinas = [_caja_de_forma(ph) for ph in disenio.placeholders
                       if _tipo_marcador(ph) in ("BODY", "OBJECT") and ph.placeholder_format.idx != usado.placeholder_format.idx
                       and None not in _caja_de_forma(ph)]
            # Columna vecina válida: a la misma altura, de alto parecido y ancha;
            # no una leyenda ni un pie.
            vecinas = [v for v in vecinas if None not in caja_u
                       and abs(v[1] - caja_u[1]) < (e.prs.slide_height or 1) * 0.1
                       and abs(v[3] - caja_u[3]) < caja_u[3] * 0.35 and v[2] >= ancho_d * 0.3
                       and caja_u[2] >= ancho_d * 0.3 and caja_u[2] < ancho_d * 0.6]
            if vecinas:
                x0 = min([caja_u[0]] + [v[0] for v in vecinas])
                x1 = max([caja_u[0] + caja_u[2]] + [v[0] + v[2] for v in vecinas])
                usado.left, usado.top, usado.width, usado.height = x0, caja_u[1], x1 - x0, caja_u[3]
                formatos.append("el cuerpo %d a lo ancho de las dos columnas (la otra iba vacía)"
                                % usado.placeholder_format.idx)
        completas = [(cl, sp) for cl, sp in piezas if cl == "imagen" and (sp.get("completa") or sp.get("fondo"))]
        titulos_en_blanco = set()
        for _cl, sp in completas:
            # Imagen a toda la diapositiva, bajo el texto. Banda translúcida tras el título.
            imagen_c = _imagen_completa(slide, e.prs, sp["_ruta"])
            puestas.append(imagen_c)
            tapa = _fondo_de_imagen_que_hereda(slide)
            for ph in con_texto:
                if "TITLE" in _tipo_marcador(ph) or _tipo_marcador(ph) == "SUBTITLE":
                    _banda_tras(slide, e.prs, ph, imagen_c)
                    titulos_en_blanco.add(ph.placeholder_format.idx)
            sobre_piezas.append("imagen «%s» a toda la diapositiva, detrás del texto%s%s" % (
                os.path.basename(sp["_ruta"]), " (con una banda oscura tras el título)" if titulos_en_blanco else "",
                (" ⚠ tapa el logo que %s pinta en el fondo" % tapa) if tapa else ""))
        piezas = [pz for pz in piezas if pz not in completas]
        for clase, spec, caja in _huecos_para_piezas(disenio, del_diseno, elegidos, con_texto, piezas, e.prs,
                                                     del_diseno_fijas):
            if clase == "imagen":
                pieza, como = _poner_imagen(slide, spec["_ruta"], caja, spec.get("recortar"))
                sobre_piezas.append("imagen «%s» %s%s" % (os.path.basename(spec["_ruta"]), como, spec.get("_nota", "")))
            elif clase == "tabla":
                pieza = _poner_tabla(slide, spec, caja, e.prs)
                sobre_piezas.append("tabla de %d×%d%s" % (len(pieza.table.rows), len(pieza.table.columns), spec.get("_nota", "")))
            else:
                pieza = _poner_grafico(slide, spec, caja)
                sobre_piezas.append("gráfico de %s%s" % (_normal(spec.get("tipo") or "columnas"), spec.get("_nota", "")))
            puestas.append(pieza)
        try:
            _subir_titulo(e, slide, disenio, con_texto, puestas, opciones, formatos)
        except Exception:
            pass  # Un fallo al subir el título no tumba la diapositiva.
        for ph in con_texto:
            idx = ph.placeholder_format.idx
            tipo = _tipo_marcador(ph)
            es_titulo = tipo in ("TITLE", "CENTER_TITLE", "VERTICAL_TITLE")
            texto = elegidos[idx]
            if tipo in ("BODY", "OBJECT", "VERTICAL_BODY", "VERTICAL_OBJECT") and _vineta_del_diseno(ph, disenio) \
                    and (opciones.get(idx) or {}).get("vinetas") is None:
                # Se quita la «•» escrita a mano solo si el diseño pone viñeta: con `a:buNone`
                # (una leyenda o un encabezado) la lista se quedaría sin marcas.
                limpio = "\n".join(_VINETA_A_MANO.sub(r"\1", l) for l in texto.split("\n"))
                if limpio != texto:
                    sin_vinetas.append(str(idx))
                    texto = limpio
            niveles = []
            if tipo in ("BODY", "OBJECT", "VERTICAL_BODY", "VERTICAL_OBJECT"):
                texto, niveles = _niveles_de(texto)
            _poner_texto(ph.text_frame._txBody, texto)
            _poner_niveles(ph.text_frame._txBody, niveles)
            if modelo is not None:
                del_modelo = next((m for m in modelo[1].placeholders if m.placeholder_format.idx == idx
                                   and m.has_text_frame and m.text_frame.text.strip()), None)
                if del_modelo is not None:
                    letras_del_modelo |= _formato_del_modelo(ph.text_frame._txBody, del_modelo.text_frame._txBody)
            _poner_negritas(ph.text_frame._txBody)
            if idx in titulos_en_blanco:
                for parrafo in ph.text_frame.paragraphs:
                    for r in parrafo.runs:
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            if opciones.get(idx):
                formato = _formato_de_parrafos(ph.text_frame._txBody, opciones[idx])
                if formato:
                    formatos.append("%d: %s" % (idx, ", ".join(formato)))
                if opciones[idx].get("tamano") is not None:
                    _pedido(e, slide, ph.shape_id)
            otras = [o for o in con_texto if o is not ph] + del_diseno_fijas + puestas
            antes, ahora, cabe, alargada = _ajustar_letra(
                ph, e.prs, _LETRA_MINIMA["titulo" if es_titulo else "cuerpo"], otras)
            if alargada:
                alargadas.append("%d de %s a %s cm de alto" % (idx, _cm(alargada[0]), _cm(alargada[1])))
            if not es_titulo and tipo != "SUBTITLE" and ahora:
                cuerpos.append([idx, ph, antes, ahora, tipo])
            elif antes and ahora != antes:
                notas_letra.append("%d a %g pt (era %g)" % (idx, ahora, antes))
            if not cabe:
                avisos.append("el marcador %d no cabe ni a %g pt: acórtalo con cambiar_texto sobre esta versión "
                              "(su id va en la línea de las nuevas) o pártelo en dos diapositivas" % (idx, ahora))
        solo_titulo = [ph for ph in con_texto if "TITLE" in _tipo_marcador(ph) and _tipo_marcador(ph) != "SUBTITLE"]
        if solo_titulo and len(con_texto) == len(solo_titulo) and not piezas and not puestas:
            ph_t = solo_titulo[0]
            if _normal(str((opciones.get(ph_t.placeholder_format.idx) or {}).get("anclar") or "")) in ("centro", "medio", "ctr"):
                # Diapositiva de sección: el título va centrado en vertical, en una caja de al
                # menos 5 cm.
                alto_d = e.prs.slide_height or 0
                x_t, y_t, w_t, h_t = _caja_de_forma(ph_t)
                if None not in (x_t, y_t, w_t, h_t) and alto_d:
                    alto_nuevo = max(h_t, int(5 * EMU_POR_CM))
                    _colocar(ph_t, y=((alto_d - alto_nuevo) / 2) / EMU_POR_CM, alto=alto_nuevo / EMU_POR_CM)
                    formatos.append("título en medio de la diapositiva (sección)")
                    _pedido(e, slide, ph_t.shape_id)
        # Las columnas con letras distintas se igualan a la menor, solo entre marcadores del mismo
        # tipo y diseño. Una leyenda no rebaja el contenido grande.
        grupos = {}
        for c_ in cuerpos:
            grupos.setdefault((c_[4], c_[2]), []).append(c_)
        for grupo in grupos.values():
            if len(grupo) > 1 and len({c_[3] for c_ in grupo}) > 1:
                menor = min(c_[3] for c_ in grupo)
                for c_ in grupo:
                    if c_[3] != menor:
                        _poner_tamano(c_[1].text_frame._txBody, menor)
                        if c_[3] == c_[2]:
                            igualadas.append("%d a %g pt" % (c_[0], menor))
                        c_[3] = menor
        for idx_, _ph, antes_, ahora_, _tipo in cuerpos:
            if antes_ and ahora_ != antes_ and not any(x.startswith("%d a " % idx_) for x in igualadas):
                notas_letra.append("%d a %g pt (era %g)" % (idx_, ahora_, antes_))
        if str(c.get("notas") or "").strip():
            notas = slide.notes_slide.notes_text_frame
            if notas is None:
                avisos.append("el patrón de notas de esta presentación no tiene cuerpo: las notas no se pusieron")
            else:
                _poner_texto(notas._txBody, str(c["notas"]))
    except BaseException:
        # Si falla a medias, la diapositiva se quita de la lista y de las relaciones.
        e.lista.remove(sld)
        e.prs.part.drop_rel(sld.rId)
        raise
    posicion = len(e.lista)
    if pedida is not None:
        posicion = pedida
        e.lista.remove(sld)
        e.lista.insert(posicion - 1, sld)
    e.movidas.add(str(sld.id))
    e.nuevas[slide.part] = disenio.name
    if aviso_patron:
        avisos.append(aviso_patron)
    if not elegidos and not piezas and _fondo_de(disenio) != "imagen" and not any(
            not f.is_placeholder for f in _formas_de(disenio)):
        avisos.append("sin textos y con un diseño que no trae nada propio (ni imagen de fondo ni formas), queda en "
                      "blanco: un cierre sin texto es para un diseño que ya lo trae (logo, «Gracias»)")
    # Al final no se informa la posición: contarla antes de los borrados
    # posteriores despistaría.
    return ("diapositiva nueva con el diseño «%s» %s (%s)%s%s%s%s%s%s%s%s%s" % (
        disenio.name, ("en la posición %d" % posicion) if pedida is not None else "al final",
        ", ".join("%s %d" % (_NOMBRES_MARCADOR.get(del_diseno[i], "marcador"), i)
                  for i in sorted(elegidos)) or ("sin texto" if piezas else "solo el diseño, sin texto"),
        ("; con %s" % ", ".join(sobre_piezas)) if sobre_piezas else "",
        ("; con la letra de la diapositiva %d de la base, que usa ese diseño%s" % (
            modelo[0], (" (%s)" % ", ".join(sorted(letras_del_modelo))) if letras_del_modelo else ""))
        if modelo is not None and elegidos else "",
        ("; quitados los marcadores sin texto: %s" % ", ".join(quitados)) if quitados else "",
        ("; forma: %s" % ", ".join(formatos)) if formatos else "",
        ("; letra bajada para que quepa: %s" % ", ".join(notas_letra)) if notas_letra else "",
        ("; letra igualada a la de su pareja: %s" % ", ".join(igualadas)) if igualadas else "",
        ("; caja alargada para que quepa: %s" % ", ".join(alargadas)) if alargadas else "",
        ("; quitada la «•» escrita a mano en %s (la viñeta la pone el diseño)" % ", ".join(sin_vinetas))
        if sin_vinetas else "",
        "".join(" ⚠ " + a for a in avisos)))


def _accion_mover(e, c):
    n, slide = e.diapositiva(c.get("diapositiva"))
    destino = _entero(c, "a_posicion", 1, len(e.lista))
    sld = e.sld_id(slide)
    e.lista.remove(sld)
    e.lista.insert(destino - 1, sld)
    e.movidas.add(str(sld.id))
    return "diapositiva %d movida a la posición %d" % (n, destino)


def _rehacer_secciones(e):
    """Reordena las secciones según el nuevo orden: son tramos seguidos, como espera PowerPoint.
    Una diapositiva movida o duplicada pasa a la sección de la que queda delante.
    """
    secciones = list(e.prs.part._element.iter(_q("p14:section")))
    if not secciones:
        return
    orden = {id(s): i for i, s in enumerate(secciones)}
    reparto = {id(s): [] for s in secciones}
    previa = None
    for sld in e.lista:
        sid = str(sld.id)
        seccion = None if sid in e.movidas else e.seccion_de.get(sid)
        if seccion is None or id(seccion) not in orden:
            seccion = previa if previa is not None else secciones[0]
        if previa is not None and orden[id(seccion)] < orden[id(previa)]:
            seccion = previa
        reparto[id(seccion)].append(sid)
        previa = seccion
    for seccion in secciones:
        lista = seccion.find(_q("p14:sldIdLst"))
        if lista is None:
            lista = seccion.makeelement(_q("p14:sldIdLst"), {})
            seccion.insert(0, lista)
        for hijo in list(lista):
            lista.remove(hijo)
        for sid in reparto[id(seccion)]:
            etree.SubElement(lista, _q("p14:sldId")).set("id", sid)


def _accion_ocultar(e, c):
    n, slide = e.diapositiva(c.get("diapositiva"))
    ocultar = c.get("ocultar", True)
    if isinstance(ocultar, str):
        ocultar = ocultar.strip().lower() not in ("false", "no", "0", "mostrar")
    if ocultar:
        slide._element.set("show", "0")
        return "diapositiva %d oculta en la presentación (sigue en el fichero)" % n
    if "show" in slide._element.attrib:
        del slide._element.attrib["show"]
    return "diapositiva %d visible otra vez" % n


def _quitar_forma(slide, elemento):
    """Quita una forma y las relaciones (imágenes, enlaces) que ya nadie use.
    Lo comparten borrar_forma y cambiar_imagen.
    """
    usados = {v for el in elemento.iter() for k, v in el.attrib.items() if k.startswith("{%s}" % _NS_R)}
    elemento.getparent().remove(elemento)
    quedan = {v for el in slide._element.iter() for k, v in el.attrib.items() if k.startswith("{%s}" % _NS_R)}
    for rId in usados - quedan:
        if rId in slide.part.rels:
            slide.part.rels.pop(rId)


def _accion_borrar_forma(e, c):
    n, slide, forma = e.forma(c.get("forma"))
    _quitar_forma(slide, forma._element)
    return "forma %s quitada (%s)" % (c.get("forma"), _describir_tipo(forma))


def _mapa_de(elemento):
    """Coordenadas propias de una forma -> coordenadas de la diapositiva, por los grupos que la contienen."""
    mapa = (0, 1, 0, 1)
    for grupo in reversed(list(elemento.iterancestors(_q("p:grpSp")))):
        mapa = _mapa_grupo(SimpleNamespace(_element=grupo), mapa)
    return mapa


def _medida_cm(c, campo):
    """Un campo en cm (vale «2,5» con coma) o None si no viene."""
    valor = c.get(campo)
    if valor is None or valor == "":
        return None
    try:
        cm = float(str(valor).replace(",", ".").replace("cm", "").strip())
    except ValueError:
        raise _CambioInvalido("«%s» tiene que ser un número en cm (p. ej. 2,5), no «%s»" % (campo, valor))
    if not -100 < cm < 300:
        raise _CambioInvalido("«%s» = %s cm no cabe en ninguna diapositiva" % (campo, valor))
    return cm


def _es_tabla(forma):
    try:
        return bool(forma.has_table)
    except Exception:
        return False


def _ancho_de_tabla(forma):
    """Ancho real de una tabla: la suma de sus columnas.
    PowerPoint pinta las columnas, no el marco.
    """
    try:
        return sum(int(c.get("w") or 0) for c in forma._element.iter(_q("a:gridCol"))) or forma.width
    except Exception:
        return forma.width


def _escalar_tabla(forma, ancho_nuevo=None, alto_nuevo=None):
    """Reparte el ancho y el alto nuevos entre columnas y filas, en proporción.
    Solo el marco no basta: PowerPoint pinta las columnas con su ancho.
    """
    columnas = list(forma._element.iter(_q("a:gridCol")))
    if ancho_nuevo and columnas:
        total = sum(int(c.get("w") or 0) for c in columnas) or 1
        for c in columnas:
            c.set("w", str(max(1, int(round(int(c.get("w") or 0) * ancho_nuevo / total)))))
    filas = list(forma._element.iter(_q("a:tr")))
    if alto_nuevo and filas:
        total = sum(int(f.get("h") or 0) for f in filas) or 1
        for f in filas:
            f.set("h", str(max(1, int(round(int(f.get("h") or 0) * alto_nuevo / total)))))


def _colocar(forma, x=None, y=None, ancho=None, alto=None):
    """Pone la forma en (x; y) y ancho×alto, en cm, aunque esté dentro de un grupo.
    Una tabla se escala por columnas y filas.
    """
    if getattr(forma, "is_placeholder", False) and forma._element.find(_q("p:spPr") + "/" + _q("a:xfrm")) is None:
        # Un marcador hereda su caja del diseño. Si se le pone solo x o ancho, el xfrm
        # queda con y y alto a cero: primero se copia la caja heredada entera.
        caja_h = (forma.left, forma.top, forma.width, forma.height)
        if None not in caja_h:
            forma.left, forma.top, forma.width, forma.height = caja_h
    ax, bx, ay, by = _mapa_de(forma._element)
    if x is not None:
        forma.left = int(round((x * EMU_POR_CM - ax) / (bx or 1)))
    if y is not None:
        forma.top = int(round((y * EMU_POR_CM - ay) / (by or 1)))
    if ancho is not None:
        forma.width = max(1, int(round(ancho * EMU_POR_CM / (bx or 1))))
    if alto is not None:
        forma.height = max(1, int(round(alto * EMU_POR_CM / (by or 1))))
    if _es_tabla(forma) and (ancho is not None or alto is not None):
        _escalar_tabla(forma, forma.width if ancho is not None else None, forma.height if alto is not None else None)
    return _caja_real(forma, (ax, bx, ay, by))


def _accion_mover_forma(e, c):
    n, slide, forma = e.forma(c.get("forma"))
    medidas = {k: _medida_cm(c, k) for k in ("x", "y", "ancho", "alto")}
    if all(v is None for v in medidas.values()):
        raise _CambioInvalido("di al menos uno de x, y, ancho, alto (en cm, como los enseña abrir_documento)")
    if (medidas["ancho"] is not None and medidas["ancho"] <= 0) or (medidas["alto"] is not None and medidas["alto"] <= 0):
        raise _CambioInvalido("ancho y alto tienen que ser mayores que 0")
    nota = ""
    if forma._element.tag == _q("p:pic") and (medidas["ancho"] is not None or medidas["alto"] is not None):
        # Una imagen no se estira: con una sola medida, la otra sigue la proporción;
        # con las dos, se recorta para llenar la caja.
        caja = _caja_real(forma, _mapa_de(forma._element))
        prop = (caja[2] / caja[3]) if caja[3] else 1.0
        if medidas["ancho"] is None:
            medidas["ancho"] = medidas["alto"] * prop
            nota = " (ancho por proporción)"
        elif medidas["alto"] is None:
            medidas["alto"] = medidas["ancho"] / prop
            nota = " (alto por proporción)"
        else:
            nueva = medidas["ancho"] / medidas["alto"]
            if abs(nueva - prop) / max(prop, nueva) > 0.02:
                _recortar_para_llenar(forma, prop, nueva)
                nota = " (recortada para llenar sin deformarse)"
    x, y, ancho, alto = _colocar(forma, **medidas)
    return "forma %s en (%s; %s) %s×%s cm%s" % (c.get("forma"), _cm(x), _cm(y), _cm(ancho), _cm(alto), nota)


def _recortar_para_llenar(imagen, prop_vista, prop_caja):
    """Recorte simétrico de una imagen para llenar una caja de otra proporción.
    `prop_vista` es la proporción de lo que se ve, ya con su recorte previo.
    """
    visible = (1 - imagen.crop_left - imagen.crop_right, 1 - imagen.crop_top - imagen.crop_bottom)
    if prop_caja < prop_vista:        # la caja es más alta: sobra ancho
        quitar = visible[0] * (1 - prop_caja / prop_vista) / 2
        imagen.crop_left += quitar
        imagen.crop_right += quitar
    else:                              # la caja es más ancha: sobra alto
        quitar = visible[1] * (1 - prop_vista / prop_caja) / 2
        imagen.crop_top += quitar
        imagen.crop_bottom += quitar


# Elemento c:chart de un marco de gráfico (el prefijo «c» no está en _NSS).
_C_CHART = "{http://schemas.openxmlformats.org/drawingml/2006/chart}chart"


def _marcos_de_grafico(slide_el):
    """[(marco p:graphicFrame, rId del gráfico)] de una diapositiva, en orden."""
    salida = []
    for marco in slide_el.iter(_q("p:graphicFrame")):
        ch = marco.find(".//" + _C_CHART)
        rid = ch.get("{%s}id" % _NS_R) if ch is not None else None
        if rid:
            salida.append((marco, rid))
    return salida


def _grafico_propio(slide, marco):
    """Da a `marco` (p:graphicFrame) una copia propia de su parte de gráfico y su libro de datos.
    Devuelve el rId nuevo. Dos marcos sobre la misma parte: PowerPoint no abre el fichero.
    """
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.opc.package import Part
    from pptx.parts.chart import ChartPart
    ch = marco.find(".//" + _C_CHART)
    rid = ch.get("{%s}id" % _NS_R)
    vieja = slide.part.related_part(rid)
    paquete = slide.part.package
    nueva = ChartPart.load(paquete.next_partname("/ppt/charts/chart%d.xml"), vieja.content_type, paquete, vieja.blob)
    for rel in list(vieja.rels.values()):
        if rel.is_external:
            continue
        destino = rel.target_part
        copia = Part.load(paquete.next_partname("/ppt/embeddings/Microsoft_Excel_Sheet%d.xlsx"),
                          destino.content_type, paquete, destino.blob)
        nueva.relate_to(copia, rel.reltype)
    nuevo_rid = slide.part.relate_to(nueva, RT.CHART)
    ch.set("{%s}id" % _NS_R, nuevo_rid)
    return nuevo_rid


def _reparar_estructura(prs):
    """Da id nuevo a cada forma con id repetido: PowerPoint pide reparar el fichero.
    Devuelve las notas.
    """
    notas = []
    for n, slide in enumerate(prs.slides, 1):
        vistos = set()
        ids = [int(v) for v in (el.get("id") for el in slide._element.iter(_q("p:cNvPr"))) if v and v.isdigit()]
        siguiente = max(ids or [1]) + 1
        for el in slide._element.iter(_q("p:cNvPr")):
            v = el.get("id")
            if v in vistos:
                el.set("id", str(siguiente))
                notas.append("d%d: dos formas con el id %s (PowerPoint pediría reparar): la segunda pasa a d%df%d"
                             % (n, v, n, siguiente))
                siguiente += 1
            vistos.add(v)
    return notas


def _problemas_de_estructura(prs):
    """Detecta ids de forma repetidos y relaciones rotas, que PowerPoint no tolera.
    Devuelve ["d3: …", …].
    """
    problemas = []
    atributos = ("{%s}embed" % _NS_R, "{%s}id" % _NS_R, "{%s}link" % _NS_R)
    for n, slide in enumerate(prs.slides, 1):
        ids = [el.get("id") for el in slide._element.iter(_q("p:cNvPr"))]
        repetidos = sorted({v for v in ids if ids.count(v) > 1})
        if repetidos:
            problemas.append("d%d: ids de forma repetidos (%s): PowerPoint pide reparar el fichero"
                             % (n, ", ".join(repetidos)))
        rels = set(slide.part.rels.keys()) if hasattr(slide.part.rels, "keys") else set(slide.part.rels)
        rotas = set()
        for el in slide._element.iter():
            for atributo in atributos:
                rid = el.get(atributo)
                if rid and rid not in rels:
                    rotas.add(rid)
        if rotas:
            problemas.append("d%d: una imagen o gráfico apunta a una parte que no existe (%s): PowerPoint no abre "
                             "el fichero" % (n, ", ".join(sorted(rotas))))
    return problemas


def _separar_graficos_compartidos(prs):
    """Da parte propia a cada marco de gráfico que comparte parte con otro, en su diapositiva.
    Devuelve ["d3: d3f5 y d3f6 …", …].
    """
    notas = []
    for n, slide in enumerate(prs.slides, 1):
        vistos = {}
        for marco, rid in _marcos_de_grafico(slide._element):
            cnv = marco.find(".//" + _q("p:cNvPr"))
            fid = cnv.get("id") if cnv is not None else "?"
            if rid in vistos:
                _grafico_propio(slide, marco)
                notas.append("d%d: d%df%s era el MISMO gráfico que d%df%s (una copia con deepcopy): ahora tiene datos "
                             "propios" % (n, n, fid, n, vistos[rid]))
            else:
                vistos[rid] = fid
    return notas


def _accion_duplicar_forma(e, c):
    """Duplica una forma en su diapositiva, con ids nuevos.
    Un gráfico se duplica con su propia parte y libro de datos.
    """
    n, slide, forma = e.forma(c.get("forma"))
    copia = copy.deepcopy(forma._element)
    ids = [int(v) for v in (el.get("id") for el in slide._element.iter(_q("p:cNvPr"))) if v and v.isdigit()]
    siguiente = max(ids or [1]) + 1
    for el in copia.iter(_q("p:cNvPr")):
        el.set("id", str(siguiente))
        siguiente += 1
    forma._element.addnext(copia)
    for marco, _rid in _marcos_de_grafico(copia) if copia.tag != _q("p:graphicFrame") else [(copia, None)]:
        if marco.find(".//" + _C_CHART) is not None:
            _grafico_propio(slide, marco)
    nueva = next(s for s in _formas_de(slide) if s._element is copia)
    caja = _caja_real(forma, _mapa_de(forma._element))
    x, y = _medida_cm(c, "x"), _medida_cm(c, "y")
    if x is None and y is None:
        # Sin posición, la copia va justo debajo de la original.
        y = (caja[1] + caja[3]) / EMU_POR_CM + 0.3
    x, y, ancho, alto = _colocar(nueva, x=x, y=y)
    return "forma d%df%s copiada de %s en (%s; %s) %s×%s cm" % (
        n, nueva.shape_id, c.get("forma"), _cm(x), _cm(y), _cm(ancho), _cm(alto))


# Ancho mínimo (cm) de una imagen en diapositiva existente; menos es un sello.
_IMAGEN_MINIMA_CM = 6.0
# Factor al que se estrecha un bloque ancho (una tabla) para abrir columna a la
# imagen.
_PARTE_DEL_BLOQUE = 0.62
# Ancho (cm) de la columna que se abre a la derecha al estrechar el cuerpo entero.
_COLUMNA_PARA_IMAGEN_CM = 7.5


def _ocupado_en(slide, prs):
    """Cajas de contenido (texto, tablas, imágenes que no son iconos, gráficos) y de título.
    Todo en EMU de la diapositiva.
    """
    icono = _LADO_DE_ICONO_CM * EMU_POR_CM
    alto_d = prs.slide_height or 0
    ocupadas, titulo = [], None
    for f in _formas_de(slide):
        try:
            caja = _caja_real(f, _mapa_de(f._element))
        except Exception:
            continue
        if None in caja or caja[2] <= 0 or caja[3] <= 0:
            continue
        if _es_tabla(f):
            caja = (caja[0], caja[1], max(caja[2], _ancho_de_tabla(f)), caja[3])
        elif f._element.tag == _q("p:pic"):
            if caja[2] < icono and caja[3] < icono:
                continue
            if caja[2] * caja[3] > (prs.slide_width or 1) * alto_d * 0.8:
                continue      # un fondo
        elif f._element.tag == _q("p:grpSp"):
            continue          # sus hijos ya se recorren
        elif getattr(f, "has_text_frame", False):
            if not f.text_frame.text.strip():
                continue
            es_titulo = (f.is_placeholder and "TITLE" in _tipo_marcador(f)) or (
                caja[1] < alto_d * 0.22 and len(f.text_frame.text.strip()) < 90 and titulo is None)
            if es_titulo:
                titulo = caja if titulo is None or caja[1] < titulo[1] else titulo
                continue
        elif f._element.tag not in (_q("p:graphicFrame"),):
            # Un rectángulo de panel sin texto cuenta como ocupado.
            pass
        ocupadas.append((f, caja))
    return ocupadas, titulo


def _sitio_para_imagen(slide, prs, relacion):
    """Caja y nota para una imagen de proporción `relacion`, o None si no cabe (harán falta x e y).
    Usa la columna libre de la derecha o la banda de abajo; si no hay, estrecha la tabla más
    ancha.
    """
    ancho_d, alto_d = prs.slide_width or 0, prs.slide_height or 0
    margen, aire = int(0.6 * EMU_POR_CM), int(0.5 * EMU_POR_CM)
    ocupadas, titulo = _ocupado_en(slide, prs)
    y0 = max(int(alto_d * 0.18), (titulo[1] + titulo[3] + aire) if titulo else 0)
    y1 = int(alto_d * 0.92)
    minimo = int(_IMAGEN_MINIMA_CM * EMU_POR_CM)

    def encaja(region):
        x, y, w, h = region
        if w <= 0 or h <= 0:
            return None
        aw, ah = w, int(w / relacion)
        if ah > h:
            ah, aw = h, int(h * relacion)
        if aw < minimo and ah < minimo:
            return None
        return (x + (w - aw) // 2, y, aw, ah)

    def candidatos(cajas):
        en_banda = [c for _f, c in cajas if c[1] < y1 and c[1] + c[3] > y0]
        derecha = max([c[0] + c[2] for c in en_banda], default=margen)
        abajo = max([c[1] + c[3] for c in en_banda], default=y0)
        return [("en la columna libre de la derecha", (derecha + aire, y0, ancho_d - margen - derecha - aire, y1 - y0)),
                ("en la banda libre de abajo", (margen, abajo + aire, ancho_d - 2 * margen, y1 - abajo - aire))]

    mejor = None
    for nota, region in candidatos(ocupadas):
        caja = encaja(region)
        if caja and (mejor is None or caja[2] * caja[3] > mejor[0][2] * mejor[0][3]):
            mejor = (caja, nota)
    if mejor:
        return mejor
    tablas = [(f, c) for f, c in ocupadas if _es_tabla(f) and c[2] > ancho_d * 0.5]
    if tablas:
        f, c = max(tablas, key=lambda t: t[1][2])
        nuevo_ancho = int(c[2] * _PARTE_DEL_BLOQUE)
        _colocar(f, ancho=nuevo_ancho / EMU_POR_CM)
        region = (c[0] + nuevo_ancho + aire, c[1], c[0] + c[2] - (c[0] + nuevo_ancho + aire), max(c[3], minimo))
        caja = encaja(region)
        if caja:
            return caja, "a la derecha de la tabla d?f%s, que se estrechó de %s a %s cm para hacerle sitio" % (
                f.shape_id, _cm(c[2]), _cm(nuevo_ancho))
    # Sin tabla: el cuerpo, sin el título, se estrecha en proporción hacia la izquierda; la imagen
    # va a la columna que queda.
    columna = int(_COLUMNA_PARA_IMAGEN_CM * EMU_POR_CM)
    util = ancho_d - 2 * margen
    k = (util - columna - aire) / util
    if k < 0.5:
        return None
    region = _abrir_columna(slide, prs, y0, y1, margen, k)
    caja = encaja((region[0] + aire, y0, region[2] - aire, y1 - y0))
    if caja:
        return caja, "en una columna abierta a la derecha (el contenido se estrechó al %d %% para hacerle sitio)" % round(k * 100)
    return None


def _abrir_columna(slide, prs, y0, y1, margen, k):
    """Estrecha hacia la izquierda, en proporción `k`, lo que hay entre y0 e y1.
    Devuelve la región libre a la derecha: (x, y0, ancho, alto).
    """
    ancho_d = prs.slide_width or 0
    alto_d = prs.slide_height or 0
    for f in list(slide.shapes):
        try:
            caja = _caja_real(f, _mapa_de(f._element))
        except Exception:
            continue
        if None in caja or caja[2] <= 0:
            continue
        x, y, w, h = caja
        if y + h <= y0 or y >= y1:
            continue                      # el título (acaba antes de y0) y el pie se quedan
        if f._element.tag == _q("p:pic") and w * h > ancho_d * alto_d * 0.8:
            continue                      # un fondo
        nuevo_x = margen + (x - margen) * k
        if f._element.tag == _q("p:pic"):
            # Una imagen se encoge entera: solo de ancho quedaría deformada.
            _colocar(f, x=nuevo_x / EMU_POR_CM, ancho=(w * k) / EMU_POR_CM, alto=(h * k) / EMU_POR_CM)
        else:
            _colocar(f, x=nuevo_x / EMU_POR_CM, ancho=(w * k) / EMU_POR_CM)
    borde = margen + (ancho_d - 2 * margen) * k
    return (int(borde), y0, int(ancho_d - margen - borde), y1 - y0)


def _apartar_de(slide, prs, caja, n, aplicar=True):
    """Aparta de `caja` (EMU) lo que pisaría una imagen: textos y tablas se estrechan
    si les quedan al menos 6 cm y el 40 %. Lo que no se aparta se avisa. Devuelve las notas.
    """
    aire = int(0.4 * EMU_POR_CM)
    minimo = int(_IMAGEN_MINIMA_CM * EMU_POR_CM)
    notas = []
    ocupadas, _titulo = _ocupado_en(slide, prs)
    for f, c in ocupadas:
        if f._element.tag == _q("p:pic") or _solape(caja, c) <= 0.15:
            continue
        nombre = "d%df%s" % (n, f.shape_id)
        que = "la tabla" if _es_tabla(f) else "el texto"
        if c[0] + minimo <= caja[0]:                       # vive a la izquierda: se estrecha por la derecha
            nuevo = caja[0] - aire - c[0]
            if nuevo >= max(minimo, c[2] * 0.4):
                if aplicar:
                    _colocar(f, ancho=nuevo / EMU_POR_CM)
                notas.append("%s %s se estrechó de %s a %s cm para no pisarla" % (que, nombre, _cm(c[2]), _cm(nuevo)))
                continue
        elif c[0] + c[2] - minimo >= caja[0] + caja[2]:   # vive a la derecha: se estrecha por la izquierda
            x = caja[0] + caja[2] + aire
            nuevo = c[0] + c[2] - x
            if nuevo >= max(minimo, c[2] * 0.4):
                if aplicar:
                    _colocar(f, x=x / EMU_POR_CM, ancho=nuevo / EMU_POR_CM)
                notas.append("%s %s se corrió a su derecha (%s cm) para no pisarla" % (que, nombre, _cm(nuevo)))
                continue
        notas.append("⚠ pisa %s %s: dala sin x/y para que el editor le haga sitio, o muévela con mover_forma"
                     % (que, nombre))
    return notas


def _accion_poner_imagen(e, c):
    """Pone una imagen en una diapositiva existente, en el sitio indicado (cm).
    Con `ancho` o `alto` solo se guarda la proporción; con los dos, recorta para llenar.
    """
    n, slide = e.diapositiva(c.get("diapositiva"))
    ruta = _ruta_de_imagen(e, c.get("ruta", c.get("imagen", c.get("path"))))
    x, y = _medida_cm(c, "x"), _medida_cm(c, "y")
    ancho, alto = _medida_cm(c, "ancho"), _medida_cm(c, "alto")
    from PIL import Image
    with Image.open(ruta) as im:
        iw, ih = im.size
    if c.get("completa") or c.get("fondo"):
        imagen = _imagen_completa(slide, e.prs, ruta)
        return "imagen «%s» puesta en la diapositiva %d como d%df%s, a toda la diapositiva y detrás de todo lo demás" % (
            os.path.basename(ruta), n, n, imagen.shape_id)
    if x is None and y is None and ancho is None and alto is None:
        # Sin coordenadas, el editor busca el sitio: el modelo mide mal en cm.
        sitio = _sitio_para_imagen(slide, e.prs, iw / max(ih, 1))
        if sitio is None:
            raise _CambioInvalido("en la diapositiva %d no hay sitio libre para una imagen de al menos %g cm ni una "
                                  "tabla que estrechar: haz sitio con mover_forma (o borra lo que sobre) y pon x, y y "
                                  "ancho" % (n, _IMAGEN_MINIMA_CM))
        caja, nota = sitio
        imagen, como = _poner_imagen(slide, ruta, caja, False)
        return "imagen «%s» puesta en la diapositiva %d como d%df%s, %s: (%s; %s) %s×%s cm, %s" % (
            os.path.basename(ruta), n, n, imagen.shape_id, nota.replace("d?f", "d%df" % n), _cm(imagen.left),
            _cm(imagen.top), _cm(imagen.width), _cm(imagen.height), como)
    if x is None or y is None:
        raise _CambioInvalido("poner_imagen va con diapositiva y ruta solos (el editor le busca sitio) o con x e y "
                              "(cm, como los enseña abrir_documento) y, si se quiere, ancho o alto")
    if ancho is None and alto is None:
        # Solo la esquina: el editor pone el tamaño, como al soltar la imagen a mano:
        # hasta un tercio del ancho, sin salirse por la derecha ni por abajo.
        ancho_d, alto_d = (e.prs.slide_width or 0) / EMU_POR_CM, (e.prs.slide_height or 0) / EMU_POR_CM
        c = dict(c, recortar=False)
        ancho = max(_IMAGEN_MINIMA_CM, min(ancho_d / 3, ancho_d - x - 1.0))
        alto = ancho * ih / max(iw, 1)
        if alto > alto_d - y - 1.0 > 0:
            alto = alto_d - y - 1.0
            ancho = alto * iw / max(ih, 1)
    if ancho is None:
        ancho = alto * iw / max(ih, 1)
    if alto is None:
        alto = ancho * ih / max(iw, 1)
    recortar = c.get("recortar")
    if isinstance(recortar, str):
        recortar = recortar.strip().lower() not in ("false", "no", "0")
    caja = (int(x * EMU_POR_CM), int(y * EMU_POR_CM), max(1, int(ancho * EMU_POR_CM)), max(1, int(alto * EMU_POR_CM)))
    pisados = [a for a in _apartar_de(slide, e.prs, caja, n, aplicar=False) if a.startswith("⚠")]
    if pisados:
        # Si con las coordenadas dadas la imagen pisaría texto que no se puede apartar,
        # el editor busca otro sitio como si no se hubieran dado.
        sitio = _sitio_para_imagen(slide, e.prs, iw / max(ih, 1))
        if sitio is not None:
            caja2, nota = sitio
            imagen, como = _poner_imagen(slide, ruta, caja2, False)
            return "imagen «%s» puesta en la diapositiva %d como d%df%s, %s: (%s; %s) %s×%s cm, %s (en (%s; %s) habría pisado %s)" % (
                os.path.basename(ruta), n, n, imagen.shape_id, nota.replace("d?f", "d%df" % n), _cm(imagen.left),
                _cm(imagen.top), _cm(imagen.width), _cm(imagen.height), como, _cm(caja[0]), _cm(caja[1]),
                ", ".join(dict.fromkeys(a.split()[4].rstrip(":") for a in pisados)))
    apartados = _apartar_de(slide, e.prs, caja, n)
    if recortar is None:
        # Con las dos medidas se recorta para llenar; con una sola la caja ya tiene su proporción.
        recortar = c.get("ancho") is not None and c.get("alto") is not None
    imagen, como = _poner_imagen(slide, ruta, caja, recortar)
    return "imagen «%s» puesta en la diapositiva %d como d%df%s, en (%s; %s) %s×%s cm, %s%s" % (
        os.path.basename(ruta), n, n, imagen.shape_id, _cm(imagen.left), _cm(imagen.top), _cm(imagen.width),
        _cm(imagen.height), como, "".join("; " + a for a in apartados))


def _accion_cambiar_imagen(e, c):
    """Sustituye una imagen por otra en la misma caja, con el mismo orden de capas."""
    n, slide, forma = e.forma(c.get("forma"))
    if forma._element.tag != _q("p:pic"):
        raise _CambioInvalido("la forma %s no es una imagen (%s)" % (c.get("forma"), _describir_tipo(forma)))
    ruta = _ruta_de_imagen(e, c.get("ruta", c.get("imagen", c.get("path"))))
    recortar = c.get("recortar", True)
    if isinstance(recortar, str):
        recortar = recortar.strip().lower() not in ("false", "no", "0")
    caja = _caja_real(forma, _mapa_de(forma._element))
    nueva, como = _poner_imagen(slide, ruta, caja, recortar)
    # La nueva va justo antes de la vieja; la vieja se quita, con su relación si nadie
    # más la usa.
    forma._element.addprevious(nueva._element)
    _quitar_forma(slide, forma._element)
    return "imagen %s sustituida por «%s» en su misma caja (%s×%s cm), %s; su id nuevo es d%df%s" % (
        c.get("forma"), os.path.basename(ruta), _cm(caja[2]), _cm(caja[3]), como, n, nueva.shape_id)


_ALINEACIONES = {"izquierda": "l", "centro": "ctr", "derecha": "r", "justificado": "just", "l": "l", "ctr": "ctr",
                 "r": "r", "just": "just", "left": "l", "center": "ctr", "right": "r"}


def _si_no(valor):
    if isinstance(valor, str):
        return valor.strip().lower() not in ("false", "no", "0", "")
    return bool(valor)


def _accion_estilo_texto(e, c):
    """Aplica estilo de letra a todos los trozos de una forma, o a un párrafo con `parrafo`."""
    n, slide, forma = e.forma(c.get("forma"))
    if not getattr(forma, "has_text_frame", False):
        raise _CambioInvalido("la forma %s no tiene texto" % c.get("forma"))
    cuerpo = forma.text_frame._txBody
    parrafos = cuerpo.findall(_q("a:p"))
    if c.get("parrafo") is not None:
        k = _entero(c, "parrafo", 1, len(parrafos))
        parrafos = [parrafos[k - 1]]
    cambios = []
    tam = c.get("tamano", c.get("tamaño", c.get("pt")))
    color = str(c.get("color") or "").strip().lstrip("#").upper()
    if color and not re.fullmatch(r"[0-9A-F]{6}", color):
        raise _CambioInvalido("«color» va en hex de seis cifras, como 1E2761")
    letra = str(c.get("letra", c.get("fuente")) or "").strip()
    alinear = c.get("alinear", c.get("alineacion", c.get("alineación")))
    if alinear is not None and _normal(str(alinear)) not in _ALINEACIONES:
        raise _CambioInvalido("«alinear» es izquierda, centro, derecha o justificado")
    for p in parrafos:
        if alinear is not None:
            ppr = p.find(_q("a:pPr"))
            if ppr is None:
                ppr = p.makeelement(_q("a:pPr"), {})
                p.insert(0, ppr)
            ppr.set("algn", _ALINEACIONES[_normal(str(alinear))])
        trozos = p.findall(_q("a:r")) + p.findall(_q("a:endParaRPr"))
        for r in trozos:
            rpr = r if r.tag == _q("a:endParaRPr") else r.find(_q("a:rPr"))
            if rpr is None:
                rpr = r.makeelement(_q("a:rPr"), {})
                r.insert(0, rpr)
            if tam is not None:
                rpr.set("sz", str(int(round(float(str(tam).replace(",", ".")) * 100))))
            for clave, atributo in (("negrita", "b"), ("cursiva", "i"), ("subrayado", "u")):
                if c.get(clave) is not None:
                    if atributo == "u":
                        rpr.set("u", "sng" if _si_no(c[clave]) else "none")
                    else:
                        rpr.set(atributo, "1" if _si_no(c[clave]) else "0")
            if color:
                for viejo in rpr.findall(_q("a:solidFill")):
                    rpr.remove(viejo)
                relleno = rpr.makeelement(_q("a:solidFill"), {})
                etree.SubElement(relleno, _q("a:srgbClr")).set("val", color)
                # Delante de la letra (a:latin): el orden del XML importa en PowerPoint.
                primero = rpr.find(_q("a:latin"))
                if primero is not None:
                    primero.addprevious(relleno)
                else:
                    rpr.append(relleno)
            if letra:
                for viejo in rpr.findall(_q("a:latin")):
                    rpr.remove(viejo)
                etree.SubElement(rpr, _q("a:latin")).set("typeface", letra)
    if tam is not None:
        cambios.append("%s pt" % tam)
    for clave in ("negrita", "cursiva", "subrayado"):
        if c.get(clave) is not None:
            cambios.append(("" if _si_no(c[clave]) else "sin ") + clave)
    if color:
        cambios.append("color %s" % color)
    if letra:
        cambios.append("letra «%s»" % letra)
    if alinear is not None:
        cambios.append("alineado a %s" % _normal(str(alinear)))
    if not cambios:
        raise _CambioInvalido("di qué cambiar: tamano, negrita, cursiva, subrayado, color, letra o alinear")
    if tam is not None or letra:
        # Una letra o tamaño pedidos a propósito no cuentan como fallo de revisión: lo que
        # pide la persona es lo correcto.
        _pedido(e, slide, forma.shape_id)
    aviso = _aviso_no_cabe(forma, e.prs)
    return "letra de %s: %s%s" % (c.get("forma"), ", ".join(cambios), (" ⚠ " + aviso) if aviso else "")


def _accion_poner_texto(e, c):
    """Crea un cuadro de texto en una diapositiva. Con `como` (id de una forma) copia
    su formato; sin él, usa la letra del tema y 18 pt. Sitio en cm (x, y, ancho);
    sin ellos, el editor busca hueco.
    """
    n, slide = e.diapositiva(c.get("diapositiva"))
    texto = c.get("texto")
    if texto is None or not str(texto).strip():
        raise _CambioInvalido("falta «texto»")
    texto = "\n".join(str(v) for v in texto) if isinstance(texto, (list, tuple)) else str(texto)
    x, y = _medida_cm(c, "x"), _medida_cm(c, "y")
    ancho, alto = _medida_cm(c, "ancho"), _medida_cm(c, "alto")
    tam = float(str(c.get("tamano", c.get("tamaño", 18))).replace(",", "."))
    lineas = max(1, texto.count("\n") + 1)
    if x is None or y is None or ancho is None:
        sitio = _sitio_para_imagen(slide, e.prs, 3.0)
        if sitio is None:
            raise _CambioInvalido("en la diapositiva %d no hay hueco para otro texto: dale x, y y ancho (cm) o haz "
                                  "sitio con mover_forma" % n)
        (sx, sy, sw, sh), _nota = sitio
        x, y, ancho = x if x is not None else sx / EMU_POR_CM, y if y is not None else sy / EMU_POR_CM, \
            ancho if ancho is not None else sw / EMU_POR_CM
    if alto is None:
        por_renglon = max(1, int(ancho * EMU_POR_CM / 12700 / (tam * 0.5)))
        renglones = sum(max(1, -(-len(l) // por_renglon)) for l in texto.split("\n"))
        alto = max(0.8, renglones * tam * 1.3 / 72 * 2.54 + 0.3)
    como = c.get("como")
    if como:
        _n2, _s2, modelo = e.forma(como)
        if not getattr(modelo, "has_text_frame", False):
            raise _CambioInvalido("«como» tiene que ser una forma con texto")
        nuevo = copy.deepcopy(modelo._element)
        ids = [int(v) for v in (el.get("id") for el in slide._element.iter(_q("p:cNvPr"))) if v and v.isdigit()]
        siguiente = max(ids or [1]) + 1
        for el in nuevo.iter(_q("p:cNvPr")):
            el.set("id", str(siguiente))
            siguiente += 1
        slide.shapes._spTree.append(nuevo)
        forma = next(f for f in _formas_de(slide) if f._element is nuevo)
        _poner_texto(forma.text_frame._txBody, texto)
        _colocar(forma, x=x, y=y, ancho=ancho, alto=alto)
        origen = "con el formato de %s" % como
    else:
        from pptx.util import Pt
        forma = slide.shapes.add_textbox(int(x * EMU_POR_CM), int(y * EMU_POR_CM), int(ancho * EMU_POR_CM),
                                         int(alto * EMU_POR_CM))
        tf = forma.text_frame
        tf.word_wrap = True
        for i, linea in enumerate(texto.split("\n")):
            par = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            r = par.add_run()
            r.text = linea
            r.font.size = Pt(tam)
        origen = "cuadro limpio a %g pt con la letra del tema" % tam
    _poner_negritas(forma.text_frame._txBody)
    aviso = _aviso_no_cabe(forma, e.prs)
    return "texto nuevo en la diapositiva %d como d%df%s (%s) en (%s; %s) %s×%s cm, %d línea%s%s" % (
        n, n, forma.shape_id, origen, _cm(forma.left), _cm(forma.top), _cm(forma.width), _cm(forma.height), lineas,
        "" if lineas == 1 else "s", (" ⚠ " + aviso) if aviso else "")


def _accion_cambiar_diseno(e, c):
    """Aplica otro diseño a una diapositiva existente. Los marcadores se fijan en su
    sitio antes del cambio para que el contenido no se mueva.
    """
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    n, slide = e.diapositiva(c.get("diapositiva"))
    nombre = c.get("diseno", c.get("diseño", c.get("layout")))
    if not str(nombre or "").strip():
        raise _CambioInvalido("falta «diseno»: el nombre de uno de los diseños que lista abrir_documento")
    disenio, aviso = _diseno_por_nombre(e.prs, str(nombre).strip(), c.get("patron", c.get("patrón")))
    anterior = slide.slide_layout.name
    if disenio.part is slide.slide_layout.part:
        return "la diapositiva %d ya tenía el diseño «%s»" % (n, anterior)
    fijados = 0
    for ph in list(slide.placeholders):
        if ph._element.spPr.find(_q("a:xfrm")) is None and None not in (ph.left, ph.top, ph.width, ph.height):
            x, y, w, h = ph.left, ph.top, ph.width, ph.height
            ph.left, ph.top, ph.width, ph.height = x, y, w, h
            fijados += 1
    for rId, rel in list(slide.part.rels.items()):
        if rel.reltype == RT.SLIDE_LAYOUT:
            slide.part.drop_rel(rId)
    slide.part.relate_to(disenio.part, RT.SLIDE_LAYOUT)
    return "diapositiva %d: diseño «%s» → «%s»%s%s" % (
        n, anterior, disenio.name, ("; %d marcador(es) fijados en su sitio" % fijados) if fijados else "",
        (" ⚠ " + aviso) if aviso else "")


def _fondo_de_imagen_que_hereda(slide):
    """Devuelve de dónde hereda la imagen de fondo: el diseño «X», el patrón o "".
    Ahí viven el logo, las bandas y la marca de agua de una plantilla.
    """
    def con_imagen(contenedor):
        bg = contenedor._element.find(_q("p:cSld") + "/" + _q("p:bg"))
        return bg is not None and bg.find(".//" + _q("a:blipFill")) is not None
    if con_imagen(slide):
        return ""
    disenio = slide.slide_layout
    if con_imagen(disenio):
        return "el diseño «%s»" % disenio.name
    if disenio._element.get("showMasterSp") not in ("0", "false") and con_imagen(disenio.slide_master):
        return "el patrón"
    return ""


def _accion_cambiar_fondo(e, c):
    """Fondo de una diapositiva: un color (hex) o una imagen que la llena.

    Un fondo propio tapa el logo y las bandas del diseño, como en PowerPoint; se avisa.
    """
    n, slide = e.diapositiva(c.get("diapositiva"))
    color = str(c.get("color") or "").strip().lstrip("#").upper()
    ruta = c.get("imagen", c.get("ruta"))
    if color:
        if not re.fullmatch(r"[0-9A-F]{6}", color):
            raise _CambioInvalido("«color» va en hex de seis cifras, como 1E2761")
        from pptx.dml.color import RGBColor
        tapa = _fondo_de_imagen_que_hereda(slide)
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor.from_string(color)
        return "fondo de la diapositiva %d: color %s" % (n, color) + (
            "; ⚠ %s pintaba en el fondo el logo, las bandas o la marca de agua y el color los tapa en esta "
            "diapositiva: dilo al entregar, o ponle el logo con poner_imagen" % tapa if tapa else "")
    if ruta:
        ruta = _ruta_de_imagen(e, ruta)
        _parte, rid = slide.part.get_or_add_image_part(ruta)
        csld = slide._element.find(_q("p:cSld"))
        viejo = csld.find(_q("p:bg"))
        if viejo is not None:
            csld.remove(viejo)
        csld.insert(0, etree.fromstring(
            '<p:bg xmlns:p="%s" xmlns:a="%s" xmlns:r="%s"><p:bgPr><a:blipFill><a:blip r:embed="%s"/>'
            '<a:stretch><a:fillRect/></a:stretch></a:blipFill><a:effectLst/></p:bgPr></p:bg>'
            % (_NSS["p"], _NSS["a"], _NS_R, rid)))
        return "fondo de la diapositiva %d: imagen «%s»" % (n, os.path.basename(ruta))
    raise _CambioInvalido("cambiar_fondo necesita «color» (hex) o «imagen» (ruta)")


def _accion_ordenar_forma(e, c):
    """Capas: una forma al frente, atrás, un paso adelante o un paso atrás."""
    n, slide, forma = e.forma(c.get("forma"))
    orden = _normal(str(c.get("orden", c.get("capa", "frente"))))
    el = forma._element
    padre = el.getparent()
    hermanos = [h for h in padre if h.tag in (_q("p:sp"), _q("p:pic"), _q("p:grpSp"), _q("p:graphicFrame"),
                                              _q("p:cxnSp"))]
    i = hermanos.index(el)
    if orden in ("frente", "delante", "front"):
        padre.remove(el)
        padre.append(el)
    elif orden in ("atras", "fondo", "back"):
        padre.remove(el)
        hermanos[0].addprevious(el)
    elif orden in ("adelante", "subir") and i < len(hermanos) - 1:
        hermanos[i + 1].addnext(el)
    elif orden in ("detras", "bajar") and i > 0:
        hermanos[i - 1].addprevious(el)
    else:
        raise _CambioInvalido("«orden» es frente, atras, adelante o detras")
    return "forma %s: %s" % (c.get("forma"), orden)


def _accion_datos_grafico(e, c):
    n, slide, forma = e.forma(c.get("forma"))
    grafico = _grafico_de(forma)
    if grafico is None:
        raise _CambioInvalido("la forma %s no es un gráfico" % c.get("forma"))
    if any(k in grafico.chart_type.name for k in ("XY", "BUBBLE", "SCATTER")):
        raise _CambioInvalido("solo sé cambiar datos de gráficos de categorías (barras, columnas, líneas, "
                              "áreas, tarta); este es %s" % grafico.chart_type.name)
    categorias = c.get("categorias")
    series = c.get("series")
    grafico.replace_data(_datos_de_grafico(categorias, series))
    return "gráfico %s: %d categorías, %d serie%s" % (c.get("forma"), len(categorias), len(series), "" if len(series) == 1 else "s")


# Se construye sobre la presentación de diseño: cada diapositiva se copia allí
# y al final se quitan las originales.

# Relaciones que no viajan: el diseño es el de allí y las notas se crean nuevas.
# Los comentarios viajan con sus autores (`_autores_de_b`).
_RELACIONES_QUE_NO_VIAJAN = {"slideLayout", "slideMaster", "notesSlide", "notesMaster", "handoutMaster",
                             "commentAuthors", "authors", "presentation", "theme"}
# Los marcadores de pie (número, fecha, pie) pasan al del mismo tipo del diseño de A, con
# su campo. Si no, se perderían al cambiar de diseño.
_PIES_QUE_VIAJAN = ("sldNum", "dt", "ftr")
_PALABRAS_DE_DISENO = {"only": "solo", "title": "titulo", "titles": "titulo", "content": "contenido",
                       "objects": "contenido", "object": "contenido", "objetos": "contenido", "section": "seccion",
                       "header": "encabezado", "blank": "blanco", "two": "dos", "comparison": "comparacion",
                       "picture": "imagen", "caption": "descripcion", "text": "texto", "and": "", "with": "",
                       "y": "", "el": "", "la": "", "de": "", "del": "", "con": "", "diapositiva": "", "slide": ""}
# Letras que no se cambian al cambiar de diseño: código y símbolos.
_LETRAS_FIJAS = ("consolas", "courier", "lucida console", "cascadia", "menlo", "monaco", "source code",
                 "symbol", "wingdings", "webdings", "marlett", "segoe ui symbol", "segoe mdl2", "cambria math")
_ROL_DE_MARCADOR = {"title": "titulo", "ctrTitle": "titulo", "subTitle": "subtitulo", "body": "cuerpo",
                    "obj": "cuerpo", "tbl": "cuerpo", "chart": "cuerpo", "dgm": "cuerpo", "media": "cuerpo",
                    "pic": "imagen", "clipArt": "imagen", "dt": "pie", "ftr": "pie", "sldNum": "pie", "hdr": "pie",
                    "vertTitle": "titulo", "vertBody": "cuerpo", "vertObj": "cuerpo", "sldImg": "pie"}
_EXT_DE_IMAGEN = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


def _letra_fija(nombre):
    nombre = (nombre or "").strip().lower()
    return any(nombre.startswith(f) for f in _LETRAS_FIJAS)


def _rol_por_area(rol, caja, area):
    """Un cuerpo de una línea (menos del 10 % del área de la diapositiva) hace de subtítulo."""
    if rol == "cuerpo" and caja and caja[2] and caja[3] and caja[2] * caja[3] < 0.10 * area:
        return "subtitulo"
    return rol


def _palabras_de_diseno(nombre):
    """Devuelve el nombre de un diseño sin tildes y con las palabras inglesas en
    español («Title Only» = «Sólo título»).
    """
    import unicodedata
    plano = "".join(ch for ch in unicodedata.normalize("NFKD", str(nombre or "").lower())
                    if not unicodedata.combining(ch))
    return {_PALABRAS_DE_DISENO.get(w, w) for w in re.findall(r"[a-z]+", plano)} - {""}


def _hls_de(hexa):
    import colorsys
    return colorsys.rgb_to_hls(*(int(hexa[i:i + 2], 16) / 255 for i in (0, 2, 4)))


def _hex_de_hls(h, luz, s):
    import colorsys
    return "%02X%02X%02X" % tuple(int(round(max(0.0, min(1.0, v)) * 255)) for v in colorsys.hls_to_rgb(h, luz, s))


def _croma(hexa):
    _h, luz, s = _hls_de(hexa)
    return s * (1 - abs(2 * luz - 1))


def _es_neutro(hexa):
    """Grises, casi blancos y casi negros: no tienen tono que cambiar."""
    _h, luz, s = _hls_de(hexa)
    return s < 0.2 or luz > 0.97 or luz < 0.06


def _luz_relativa(hexa):
    def canal(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hexa[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * canal(r) + 0.7152 * canal(g) + 0.0722 * canal(b)


def _contraste_entre(a, b):
    la, lb = sorted((_luz_relativa(a), _luz_relativa(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def paleta_de_imagen(ruta, n=6):
    """Colores que dominan una imagen: [{"hex", "peso", "luz"}], del más al menos
    presente (peso en %, luz de 0 negro a 1 blanco), y el del borde como `fondo`.
    """
    from PIL import Image
    with Image.open(ruta) as original:
        if original.mode in ("RGBA", "LA", "P"):
            # Lo transparente (el fondo de un logo) se aplana sobre blanco, no sobre negro.
            rgba = original.convert("RGBA")
            imagen = Image.new("RGB", rgba.size, (255, 255, 255))
            imagen.paste(rgba, mask=rgba.split()[3])
        else:
            imagen = original.convert("RGB")
    imagen.thumbnail((240, 240))
    reducida = imagen.quantize(colors=max(2, min(int(n or 6) * 2, 24)), method=Image.Quantize.MEDIANCUT)
    paleta, total = reducida.getpalette(), imagen.width * imagen.height
    colores = []
    for cuenta, i in sorted(reducida.getcolors() or [], reverse=True):
        hexa = "%02X%02X%02X" % tuple(paleta[i * 3:i * 3 + 3])
        # Dos colores casi iguales (por ejemplo, el antialias de un borde) cuentan como uno.
        igual = next((c for c in colores if sum(abs(int(c["hex"][k:k + 2], 16) - int(hexa[k:k + 2], 16))
                                                for k in (0, 2, 4)) < 40), None)
        if igual:
            igual["peso"] += cuenta
        else:
            colores.append({"hex": hexa, "peso": cuenta, "luz": round(_hls_de(hexa)[1], 2)})
    for c in colores:
        c["peso"] = round(100 * c["peso"] / total, 1)
    colores = sorted(colores, key=lambda c: -c["peso"])[:max(1, int(n or 6))]
    ancho, alto = imagen.size
    borde = [imagen.getpixel((x, y)) for x in range(0, ancho, max(1, ancho // 20)) for y in (0, alto - 1)] + \
            [imagen.getpixel((x, y)) for y in range(0, alto, max(1, alto // 20)) for x in (0, ancho - 1)]
    fondo = "%02X%02X%02X" % tuple(sorted(c[k] for c in borde)[len(borde) // 2] for k in range(3))
    return {"colores": colores, "fondo": fondo}


def _distancia_de_tono(a, b):
    d = abs(a - b)
    return min(d, 1 - d)


def _grupos_de_tono(pesos):
    """Agrupa {hex: peso} por tono (±25°) y devuelve los grupos del más pesado al
    menos pesado.

    El peso va por croma: un fondo casi blanco muy usado no es el color de la marca.
    """
    puntos = {c: pesos[c] * (_croma(c) + 0.02) for c in pesos if not _es_neutro(c)}
    grupos = []
    for c in sorted(puntos, key=lambda x: -puntos[x]):
        tono = _hls_de(c)[0]
        grupo = next((g for g in grupos if _distancia_de_tono(tono, g["tono"]) <= 25 / 360), None)
        if grupo is None:
            grupos.append({"tono": tono, "rep": c, "miembros": [c], "peso": puntos[c]})
        else:
            grupo["miembros"].append(c)
            grupo["peso"] += puntos[c]
    return sorted(grupos, key=lambda g: -g["peso"])


def _papel_de_color(hexa):
    """Un color con tono hace de fondo oscuro, de tinte claro o de color vivo (el de la marca)."""
    luz = _hls_de(hexa)[1]
    return "oscuro" if luz < 0.2 else "claro" if luz > 0.82 else "vivo"


def _hacia(color, destino):
    """Devuelve el tono y la saturación de `destino` con la luz de `color`; un fondo
    oscuro sigue oscuro. Si la luz ya se parece, devuelve `destino` tal cual.
    """
    h, luz_d, s = _hls_de(destino)
    _h, luz, sb = _hls_de(color)
    return destino if abs(luz_d - luz) <= 0.12 else _hex_de_hls(h, luz, (s + sb) / 2)


def _mapa_de_colores(pesos_origen, pesos_destino, acentos=()):
    """Mapea cada color propio al de la paleta de diseño con su mismo papel.
    Los vivos por puesto (si faltan, acentos del tema de destino); los oscuros, al
    oscuro de destino; un tinte claro, al de su pariente vivo.
    """
    def por_papel(pesos):
        cubos = {"vivo": {}, "oscuro": {}, "claro": {}}
        for c, p in pesos.items():
            if not _es_neutro(c):
                cubos[_papel_de_color(c)][c] = p
        return cubos
    origen, destino = por_papel(pesos_origen), por_papel(pesos_destino)
    vivos = _grupos_de_tono(destino["vivo"])
    for c in acentos:
        if c and not _es_neutro(c) and _papel_de_color(c) == "vivo" and \
                all(_distancia_de_tono(_hls_de(c)[0], g["tono"]) > 25 / 360 for g in vivos):
            vivos.append({"tono": _hls_de(c)[0], "rep": c, "miembros": [c], "peso": 0})
    vivos = vivos or _grupos_de_tono(destino["oscuro"]) or _grupos_de_tono(destino["claro"])
    if not vivos:
        return {}
    mapa, parientes = {}, []
    for i, grupo in enumerate(_grupos_de_tono(origen["vivo"])):
        otro = vivos[i % len(vivos)]
        parientes.append((grupo["tono"], otro["rep"]))
        for c in grupo["miembros"]:
            mapa[c] = _hacia(c, min(otro["miembros"], key=lambda m: abs(_hls_de(m)[1] - _hls_de(c)[1])))
    for papel in ("oscuro", "claro"):
        propios = sorted(destino[papel], key=lambda c: -destino[papel][c] * (_croma(c) + 0.02))
        for c in origen[papel]:
            tono = _hls_de(c)[0]
            pariente = next((rep for t, rep in parientes if _distancia_de_tono(t, tono) <= 25 / 360), None)
            if papel == "claro" and pariente:
                mapa[c] = _hacia(c, pariente)
            else:
                mapa[c] = _hacia(c, propios[0] if propios else (pariente or vivos[0]["rep"]))
    return mapa


def _colores_del_tema(prs):
    """{dk1, lt1, accent1… y tx1/bg1/tx2/bg2 según el clrMap del patrón: hex}."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    colores = {}
    try:
        raiz = etree.fromstring(prs.slide_master.part.part_related_by(RT.THEME).blob)
        for hijo in _xp(raiz, ".//a:clrScheme/*"):
            valor = (hijo[0].get("val") or hijo[0].get("lastClr") or "") if len(hijo) else ""
            if re.fullmatch(r"[0-9A-Fa-f]{6}", valor):
                colores[etree.QName(hijo).localname] = valor.upper()
    except Exception:
        pass
    mapa = prs.slide_master._element.find(_q("p:clrMap"))
    for alias, defecto in (("tx1", "dk1"), ("bg1", "lt1"), ("tx2", "dk2"), ("bg2", "lt2")):
        real = mapa.get(alias, defecto) if mapa is not None else defecto
        if real in colores:
            colores[alias] = colores[real]
    return colores


def _letras_del_tema(prs):
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    try:
        raiz = etree.fromstring(prs.slide_master.part.part_related_by(RT.THEME).blob)
        return (_xp(raiz, "string(.//a:fontScheme/a:majorFont/a:latin/@typeface)") or None,
                _xp(raiz, "string(.//a:fontScheme/a:minorFont/a:latin/@typeface)") or None)
    except Exception:
        return None, None


def _hex_de_color(c, colores):
    """Un a:srgbClr / a:schemeClr / a:sysClr / a:prstClr -> hex aproximado (con lumMod/lumOff/tint/shade)."""
    nombre = etree.QName(c).localname
    if nombre == "srgbClr":
        base = (c.get("val") or "").upper()
    elif nombre == "schemeClr":
        base = colores.get(c.get("val"), "")
    elif nombre == "sysClr":
        base = (c.get("lastClr") or "").upper()
    elif nombre == "prstClr":
        base = {"white": "FFFFFF", "black": "000000"}.get(c.get("val"), "")
    else:
        base = ""
    if not re.fullmatch(r"[0-9A-F]{6}", base):
        return None
    h, luz, s = _hls_de(base)
    for m in c:
        try:
            v = int(m.get("val", "0")) / 100000
        except ValueError:
            continue
        etiqueta = etree.QName(m).localname
        if etiqueta == "lumMod":
            luz *= v
        elif etiqueta == "lumOff":
            luz += v
        elif etiqueta == "tint":
            luz = luz + (1 - luz) * (1 - v)
        elif etiqueta == "shade":
            luz *= v
    return _hex_de_hls(h, min(1.0, max(0.0, luz)), s)


def _hex_de_relleno(relleno, colores, parte=None):
    """El color que pinta un relleno: liso, degradado (sus paradas), imagen (su media) o el de un bgRef."""
    if relleno is None:
        return None
    nombre = etree.QName(relleno).localname
    if nombre in ("solidFill", "bgRef"):
        hijo = next((h for h in relleno if etree.QName(h).localname.endswith("Clr")), None)
        return _hex_de_color(hijo, colores) if hijo is not None else None
    if nombre == "gradFill":
        tonos = [_hex_de_color(h, colores) for h in _xp(relleno, "./a:gsLst/a:gs/*")]
        tonos = [t for t in tonos if t]
        if not tonos:
            return None
        return "%02X%02X%02X" % tuple(sum(int(t[k:k + 2], 16) for t in tonos) // len(tonos) for k in (0, 2, 4))
    if nombre == "blipFill" and parte is not None:
        try:
            from PIL import Image
            import io
            rid = _xp(relleno, "string(./a:blip/@r:embed)")
            with Image.open(io.BytesIO(parte.related_part(rid).blob)) as im:
                media = im.convert("RGB").resize((1, 1)).getpixel((0, 0))
            return "%02X%02X%02X" % media
        except Exception:
            return None
    return None


def _relleno_de_fondo(bg):
    """El relleno de un p:bg (lo de dentro de bgPr, o el bgRef)."""
    if bg is None:
        return None
    pr = bg.find(_q("p:bgPr"))
    if pr is not None:
        return next((h for h in pr if etree.QName(h).localname.endswith("Fill")), None)
    return bg.find(_q("p:bgRef"))


def _texto_de_forma(el):
    return "".join(t.text or "" for t in el.iter(_q("a:t")))


def _marcador_de(el):
    ph = _xp(el, "./*/p:nvPr/p:ph")
    return ph[0] if ph else None


def _caja_de(el):
    """(x, y, ancho, alto) en EMU de la forma de primer nivel, o None si hereda su sitio."""
    xfrm = _xp(el, "./p:spPr/a:xfrm | ./p:grpSpPr/a:xfrm | ./p:xfrm")
    if not xfrm:
        return None
    off, ext = xfrm[0].find(_q("a:off")), xfrm[0].find(_q("a:ext"))
    try:
        return int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy"))
    except (AttributeError, TypeError, ValueError):
        return None


def _solape(a, b):
    """Parte de la menor de las dos cajas que queda debajo de la otra (0 a 1)."""
    if not a or not b:
        return 0.0
    ancho = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    alto = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if ancho <= 0 or alto <= 0:
        return 0.0
    return ancho * alto / max(1, min(a[2] * a[3], b[2] * b[3]))


def _formas_de_primer_nivel(slide_el):
    arbol = slide_el.find("%s/%s" % (_q("p:cSld"), _q("p:spTree")))
    return [h for h in arbol if h.tag in (_q("p:sp"), _q("p:pic"), _q("p:grpSp"), _q("p:graphicFrame"),
                                          _q("p:cxnSp"), _q("p:contentPart"))] if arbol is not None else []


_HUELLAS = {}


def _clave_de_forma(el, parte):
    """Clave de una forma sin lo que cambia entre diapositivas (ids, nombre, idioma,
    rId) y con la posición redondeada. Dos piezas con la misma clave son la misma.
    """
    import hashlib
    copia = copy.deepcopy(el)
    # Quita los extLst de cNvPr, filas y columnas: su a16:creationId es único.
    # Se recogen antes y se borran después, porque borrar al recorrer salta nodos.
    for lista in [x for x in copia.iter(_q("a:extLst")) if x.getparent() is not None
                  and x.getparent().tag in (_q("p:cNvPr"), _q("a:tr"), _q("a:gridCol"))]:
        lista.getparent().remove(lista)
    for c in copia.iter():
        if not isinstance(c.tag, str):
            continue
        if c.tag == _q("p:cNvPr"):
            for a in ("id", "name", "descr", "title"):
                c.attrib.pop(a, None)
        elif c.tag in (_q("a:rPr"), _q("a:endParaRPr")):
            for a in ("lang", "altLang", "dirty", "err", "smtClean", "noProof"):
                c.attrib.pop(a, None)
        elif c.tag in (_q("a:off"), _q("a:ext"), _q("a:chOff"), _q("a:chExt")):
            for a in ("x", "y", "cx", "cy"):
                if (c.get(a) or "").lstrip("-").isdigit():
                    c.set(a, str(int(round(int(c.get(a)) / 30000))))
        for k, v in list(c.attrib.items()):
            if k.startswith("{%s}" % _NS_R):
                try:
                    rel = parte.rels[v]
                    if rel.is_external:
                        huella = rel.target_ref
                    else:
                        destino = rel.target_part
                        huella = _HUELLAS.get(id(destino))
                        if huella is None or huella[0] is not destino:
                            huella = _HUELLAS[id(destino)] = (destino, hashlib.sha1(destino.blob).hexdigest()[:16])
                        huella = huella[1]
                except Exception:
                    huella = "?"
                c.set(k, huella)
    return etree.tostring(copia)


def _parece_marca_de_agua(el):
    """Texto corto semitransparente o girado en mayúsculas («CONFIDENCIAL»), o imagen
    semitransparente o desvaída.
    """
    texto = _texto_de_forma(el).strip()
    if not texto:
        amt = _xp(el, "string(.//a:blip/a:alphaModFix/@amt)")
        if amt.isdigit() and int(amt) < 70000:
            return True
        brillo = _xp(el, "string(.//a:blip/a:lum/@bright)")
        return brillo.isdigit() and int(brillo) >= 50000
    if len(texto) > 40:
        return False
    alfa = [int(v) for v in _xp(el, ".//a:rPr//a:alpha/@val | ./p:spPr/a:solidFill//a:alpha/@val") if v.isdigit()]
    if alfa and min(alfa) < 70000:
        return True
    giro = _xp(el, "string(./p:spPr/a:xfrm/@rot)")
    return bool(giro) and giro != "0" and texto.upper() == texto and len(texto) <= 30 \
        and any(ch.isalpha() for ch in texto)


_REFERENCIAS_DE_ESTILO = {_q("a:fillRef"), _q("a:lnRef"), _q("a:effectRef"), _q("a:fontRef")}


def _acento_que_se_ve(c):
    """Un a:schemeClr accentN que de verdad pinta algo. El accent1 del estilo (p:style)
    de una forma no cuenta, aunque su relleno y su línea sean otros colores.
    """
    if not (c.get("val") or "").startswith("accent"):
        return False
    ref = c.getparent()
    if ref is None or ref.tag not in _REFERENCIAS_DE_ESTILO:
        return True
    if ref.tag == _q("a:effectRef"):
        return False
    forma = ref.getparent().getparent() if ref.getparent() is not None else None
    spPr = forma.find(_q("p:spPr")) if forma is not None else None
    if spPr is None:
        return True
    if ref.tag == _q("a:fillRef"):
        return not any(etree.QName(h).localname.endswith("Fill") for h in spPr) and ref.get("idx") != "0"
    if ref.tag == _q("a:lnRef"):
        linea = spPr.find(_q("a:ln"))
        return ref.get("idx") != "0" and not (linea is not None and any(
            etree.QName(h).localname.endswith("Fill") for h in linea))
    return True


def _pesos_de_color(raices, colores, factor=1.0, pesos=None, temas=True):
    """Cuánto se usa cada color (hex) en estos XML: rellenos y líneas pesan 3 y el texto 1."""
    from collections import Counter
    pesos = pesos if pesos is not None else Counter()
    etiquetas = (_q("a:srgbClr"), _q("a:schemeClr")) if temas else (_q("a:srgbClr"),)
    texto = (_q("a:rPr"), _q("a:defRPr"), _q("a:endParaRPr"))
    for raiz in raices:
        for c in raiz.iter(*etiquetas):
            if c.tag == _q("a:schemeClr") and not _acento_que_se_ve(c):
                continue
            hexa = _hex_de_color(c, colores) if c.tag == _q("a:schemeClr") else (c.get("val") or "").upper()
            if not hexa or not re.fullmatch(r"[0-9A-F]{6}", hexa):
                continue
            padre = c.getparent()
            if padre is not None and padre.tag in _REFERENCIAS_DE_ESTILO:
                continue
            abuelo = padre.getparent() if padre is not None else None
            pesos[hexa] += (1 if abuelo is not None and abuelo.tag in texto else 3) * factor
    return pesos


def _abrir_pptx_o_potx(ruta):
    """python-pptx rechaza una .potx tal cual: solo cambia su tipo de contenido."""
    if not str(ruta).lower().endswith(".potx"):
        return Presentation(ruta)
    import io
    import zipfile
    salida = io.BytesIO()
    with zipfile.ZipFile(ruta) as entrada, zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for info in entrada.infolist():
            datos = entrada.read(info)
            if info.filename == "[Content_Types].xml":
                datos = datos.replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
            z.writestr(info, datos)
    return Presentation(io.BytesIO(salida.getvalue()))


def _tam_de_texto(el):
    """El tamaño (centésimas de pt) que escribe la forma, o 0."""
    for rpr in el.iter(_q("a:rPr"), _q("a:defRPr"), _q("a:endParaRPr")):
        if (rpr.get("sz") or "").isdigit():
            return int(rpr.get("sz"))
    return 0


class _DisenoDe:
    """Lo que se lleva de la presentación de diseño: piezas repetidas, fondos, cómo escribe y su paleta."""

    def __init__(self, prs):
        from collections import Counter
        self.prs = prs
        self.diapos = list(prs.slides)
        n = len(self.diapos)
        self.colores = _colores_del_tema(prs)
        self.letras_tema = _letras_del_tema(prs)
        self.claves = []
        for s in self.diapos:
            orden = []
            for el in _formas_de_primer_nivel(s._element):
                if _marcador_de(el) is None:
                    orden.append((_clave_de_forma(el, s.part), el))
            self.claves.append(orden)
        cuenta = Counter(k for orden in self.claves for k in {k for k, _ in orden})
        self.contenido = list(range(1, n)) if n >= 3 else list(range(n))
        umbral = max(2, -(-len(self.contenido) // 2)) if len(self.contenido) >= 2 else n + 99
        self.adornos = {}
        # Un texto repetido solo cuenta como diseño si es marca de agua o pie. Los títulos
        # de muestra no se copian: se pegarían sobre cada título.
        self.textos_no_copiados = []
        for i, orden in enumerate(self.claves):
            for k, el in orden:
                marca = _parece_marca_de_agua(el)
                if cuenta[k] >= 2 or (marca and n <= 2):
                    texto = _texto_de_forma(el).strip()
                    if texto and not marca and not self._es_pie(el, i):
                        if _visible(texto, 40) not in self.textos_no_copiados:
                            self.textos_no_copiados.append(_visible(texto, 40))
                        continue
                    info = self.adornos.setdefault(k, {"el": el, "parte": self.diapos[i].part, "en": set(),
                                                       "marca": marca, "detras": True, "i": i})
                    info["en"].add(i)
        for k, info in self.adornos.items():
            antes = [k2 for k2, _ in self.claves[info["i"]]]
            info["detras"] = all(k2 in self.adornos for k2 in antes[:antes.index(k)])
        self.de_contenido = [k for k, v in self.adornos.items()
                             if len(v["en"] & set(self.contenido)) >= umbral or (v["marca"] and n <= 2)]
        self.de_portada = [k for k, v in self.adornos.items() if 0 in v["en"] and (cuenta[k] >= 2 or v["marca"])]
        fondos = []
        for s in self.diapos:
            bg = s._element.find("%s/%s" % (_q("p:cSld"), _q("p:bg")))
            fondos.append((_clave_de_forma(bg, s.part), bg, s.part) if bg is not None else None)
        de_contenido = Counter(fondos[i][0] for i in self.contenido if fondos[i])
        self.fondo = {"portada": fondos[0] if n and fondos[0] else None, "contenido": None}
        if de_contenido:
            clave, veces = de_contenido.most_common(1)[0]
            if veces >= min(umbral, len(self.contenido)):
                self.fondo["contenido"] = next(f for f in fondos if f and f[0] == clave)
        # Diseños (layouts) y si las diapositivas de A usan marcadores de verdad.
        self.disenos = []
        area = (prs.slide_width or 1) * (prs.slide_height or 1)
        for patron in prs.slide_masters:
            for d in patron.slide_layouts:
                # Los pies (número, fecha, pie) solo del diseño: un marcador hereda su sitio del
                # diseño, no del patrón; sin pareja allí se quedaría sin sitio.
                marcadores, pies = [], {}
                for ph in d.placeholders:
                    tipo = ph._element.ph.get("type", "obj") if ph._element.ph is not None else "obj"
                    caja = (ph.left or 0, ph.top or 0, ph.width or 0, ph.height or 0)
                    rol = _rol_por_area(_ROL_DE_MARCADOR.get(tipo, "cuerpo"), caja, area)
                    if rol != "pie":
                        marcadores.append({"rol": rol, "tipo": tipo, "ph": ph._element.ph, "caja": caja})
                    elif tipo in _PIES_QUE_VIAJAN:
                        pies[tipo] = ph._element.ph
                self.disenos.append({"diseno": d, "tipo": d._element.get("type") or "cust",
                                     "marcadores": marcadores, "pies": pies,
                                     "palabras": _palabras_de_diseno(d.name)})
        self.usa_marcadores = n == 0 or any(_texto_de_forma(el).strip() for s in self.diapos
                                            for el in _formas_de_primer_nivel(s._element)
                                            if _marcador_de(el) is not None
                                            and _ROL_DE_MARCADOR.get(_marcador_de(el).get("type", "obj")) != "pie")
        usados = Counter(id(s.slide_layout) for i, s in enumerate(self.diapos) if i in self.contenido)
        por_id = {id(d["diseno"]): d["diseno"] for d in self.disenos}
        self.diseno_de = {"portada": self.diapos[0].slide_layout if n else prs.slide_layouts[0],
                          "contenido": por_id.get(usados.most_common(1)[0][0]) if usados else
                          (prs.slide_layouts[0] if n == 0 else self.diapos[0].slide_layout)}
        # Muestras de A si sus títulos son cajas de texto, no marcadores.
        self.muestras = {"portada": self._muestras([0], portada=True) if n else {},
                         "contenido": self._muestras(self.contenido) if n else {}}
        pies = Counter()
        primero = {}
        for i in self.contenido:
            for el in _formas_de_primer_nivel(self.diapos[i]._element):
                ph = _marcador_de(el)
                if ph is not None and _ROL_DE_MARCADOR.get(ph.get("type", "obj")) == "pie":
                    pies[ph.get("type")] += 1
                    primero.setdefault(ph.get("type"), (el, self.diapos[i]))
        self.pies = [primero[t] for t, v in pies.items() if v >= min(umbral, len(self.contenido))]
        # Letras: las de sus títulos y textos si las escribe a mano; si no, las del tema.
        mayor, menor = self.letras_tema
        titulo = (self.muestras["contenido"].get("titulo") or self.muestras["portada"].get("titulo") or {})
        cuerpo = (self.muestras["contenido"].get("cuerpo") or self.muestras["portada"].get("subtitulo") or {})
        self.letra_titulos = titulo.get("letra") if titulo.get("letra") not in (None, mayor) else "+mj-lt"
        self.letra_texto = cuerpo.get("letra") if cuerpo.get("letra") not in (None, menor) else "+mn-lt"
        # Paleta: lo que usan sus diapositivas pesa más que el patrón y los diseños.
        pesos = _pesos_de_color([s._element for s in self.diapos], self.colores)
        _pesos_de_color([m._element for m in prs.slide_masters] + [d["diseno"]._element for d in self.disenos],
                        self.colores, 0.5, pesos)
        if not pesos:
            for k in ("accent1", "accent2", "accent3"):
                if k in self.colores:
                    pesos[self.colores[k]] += 1
        self.pesos = pesos
        self.fondo_hex = {kind: self._hex_del_fondo(kind) for kind in ("portada", "contenido")}

    def _es_pie(self, el, i):
        """Texto repetido que sí es diseño: corto (hasta 40 caracteres), de 14 pt o menos
        y en la franja del 12 % superior o inferior. Nunca el texto principal.
        """
        texto, caja, tam = _texto_de_forma(el).strip(), _caja_de(el), _tam_de_texto(el)
        alto = self.prs.slide_height or 6858000
        if len(texto) > 40 or not caja or not tam or tam > 1400:
            return False
        centro = caja[1] + caja[3] / 2
        if alto * 0.12 < centro < alto * 0.88:
            return False
        otros = [_tam_de_texto(x) for x in _formas_de_primer_nivel(self.diapos[i]._element)
                 if x is not el and _texto_de_forma(x).strip()]
        otros = [t for t in otros if t]  # un marcador sin tamaño propio hereda el suyo: no cuenta
        return not otros or max(otros) >= tam

    def _muestras(self, indices, portada=False):
        """{"titulo", "cuerpo"/"subtitulo"}: la caja con que A escribe cada cosa en estas diapositivas."""
        from collections import Counter
        alto = self.prs.slide_height or 6858000
        titulos, otros = [], []
        for i in indices:
            textos = [el for k, el in self.claves[i] if k not in self.adornos and el.tag == _q("p:sp")
                      and _texto_de_forma(el).strip() and _caja_de(el)]
            if not textos:
                continue
            arriba = [el for el in textos if _caja_de(el)[1] < alto * 0.45] or textos
            t = max(arriba, key=lambda el: (_tam_de_texto(el), -_caja_de(el)[1]))
            titulos.append((t, self.diapos[i]))
            resto = [el for el in textos if el is not t]
            if resto:
                if portada:
                    otros.append((max(resto, key=_tam_de_texto), self.diapos[i]))
                else:
                    otros.append((max(resto, key=lambda el: len(_texto_de_forma(el))), self.diapos[i]))

        def muestra(lista):
            if not lista:
                return None
            datos = []
            for el, s in lista:
                rpr = next((r for r in el.iter(_q("a:rPr")) if r.getparent().tag == _q("a:r")), None)
                letra = _xp(rpr, "string(./a:latin/@typeface)") if rpr is not None else ""
                relleno = rpr.find(_q("a:solidFill")) if rpr is not None else None
                datos.append({"el": el, "parte": s.part, "letra": letra or None, "tam": _tam_de_texto(el) or None,
                              "negrita": rpr.get("b") if rpr is not None else None,
                              "relleno": relleno,
                              "color": _hex_de_relleno(relleno, self.colores) if relleno is not None else None,
                              "caja": _caja_de(el)})
            comun = Counter((d["letra"], d["tam"], d["color"]) for d in datos).most_common(1)[0][0]
            return next(d for d in datos if (d["letra"], d["tam"], d["color"]) == comun)

        fuera = {"titulo": muestra(titulos)}
        fuera["subtitulo" if portada else "cuerpo"] = muestra(otros)
        return {k: v for k, v in fuera.items() if v}

    def _hex_del_fondo(self, kind, diseno=None):
        """Color aprox. del fondo de A para ese tipo: el de sus diapositivas, o el del
        diseño (o su patrón) que lleve la diapositiva.
        """
        propio = self.fondo.get(kind)
        if propio:
            return _hex_de_relleno(_relleno_de_fondo(propio[1]), self.colores, propio[2])
        diseno = diseno if diseno is not None else self.diseno_de.get(kind)
        for parte in ([diseno, diseno.slide_master] if diseno is not None else []):
            bg = parte._element.find("%s/%s" % (_q("p:cSld"), _q("p:bg")))
            if bg is not None:
                return _hex_de_relleno(_relleno_de_fondo(bg), self.colores, parte.part)
        return self.colores.get("bg1", "FFFFFF")

    def color_para(self, kind, rol, fondo=None):
        """(relleno a:solidFill para copiar o None, hex) con que A escribe ese rol sobre ese fondo."""
        m = self.muestras.get(kind, {}).get("titulo" if rol == "titulo" else "cuerpo") or \
            self.muestras.get(kind, {}).get("subtitulo" if rol != "titulo" else "titulo")
        if m and m.get("relleno") is not None and m.get("color"):
            return m["relleno"], m["color"]
        fondo = fondo or self.fondo_hex.get(kind) or "FFFFFF"
        texto = self.colores.get("tx1", "000000")
        if _contraste_entre(texto, fondo) >= 3:
            return None, texto
        claro = self.colores.get("bg1", "FFFFFF")
        return None, (claro if _contraste_entre(claro, fondo) >= 3 else
                      ("FFFFFF" if _contraste_entre("FFFFFF", fondo) > _contraste_entre("000000", fondo) else "000000"))


def _clonar_entre(original, padre, rId, tipo, memo):
    """Como `_clonar_parte`, pero hacia otra presentación: aquí se copia todo (imágenes
    incluidas), una vez por parte gracias a `memo`.
    """
    from pptx.opc.package import PartFactory
    if original in memo:
        _relacion_con_id(padre, rId, tipo, memo[original])
        return
    paquete = padre.package
    plantilla = re.sub(r"(\d*)(\.[^./]+)$", r"%d\2", str(original.partname).replace("%", "%%"))
    if "%d" not in plantilla:
        plantilla += "%d"
    clon = PartFactory(paquete.next_partname(plantilla), original.content_type, paquete, original.blob)
    memo[original] = clon
    _relacion_con_id(padre, rId, tipo, clon)
    for sub_rId, rel in list(original.rels.items()):
        if rel.is_external:
            _relacion_con_id(clon, sub_rId, rel.reltype, rel.target_ref, True)
        elif rel.reltype.rsplit("/", 1)[-1] not in _RELACIONES_QUE_NO_VIAJAN:
            _clonar_entre(rel.target_part, clon, sub_rId, rel.reltype, memo)


def _poner_color(rpr, hexa=None, relleno=None):
    """Cambia el relleno del texto de un a:rPr (o a:defRPr/a:endParaRPr) en su sitio del XML."""
    for viejo in list(rpr):
        if etree.QName(viejo).localname in ("solidFill", "gradFill", "noFill", "pattFill", "blipFill", "grpFill"):
            rpr.remove(viejo)
    if relleno is not None:
        nuevo = copy.deepcopy(relleno)
    elif hexa:
        nuevo = rpr.makeelement(_q("a:solidFill"), {})
        etree.SubElement(nuevo, _q("a:srgbClr")).set("val", hexa)
    else:
        return
    rpr.insert_element_before(nuevo, "a:effectLst", "a:effectDag", "a:highlight", "a:uLnTx", "a:uLn",
                              "a:uFillTx", "a:uFill", "a:latin", "a:ea", "a:cs", "a:sym", "a:hlinkClick",
                              "a:hlinkMouseOver", "a:rtl", "a:extLst")


def _poner_letra(rpr, letra):
    actual = rpr.find(_q("a:latin"))
    if actual is not None and _letra_fija(actual.get("typeface")):
        return
    if actual is None:
        actual = rpr.makeelement(_q("a:latin"), {})
        rpr.insert_element_before(actual, "a:ea", "a:cs", "a:sym", "a:hlinkClick", "a:hlinkMouseOver",
                                  "a:rtl", "a:extLst")
    actual.set("typeface", letra)
    for otra in ("a:ea", "a:cs"):
        x = rpr.find(_q(otra))
        if x is not None and not _letra_fija(x.get("typeface")):
            rpr.remove(x)


def _rpr_de(r):
    """El a:rPr de un a:r / a:fld, creándolo si falta (va el primero)."""
    rpr = r.find(_q("a:rPr"))
    if rpr is None:
        rpr = r.makeelement(_q("a:rPr"), {"lang": "es-CO"})
        r.insert(0, rpr)
    return rpr


def _hex_de_texto(rpr, colores):
    relleno = rpr.find(_q("a:solidFill")) if rpr is not None else None
    if relleno is None or not len(relleno):
        return None
    return _hex_de_color(relleno[0], colores)


class _Rediseno:
    """Una pasada: la presentación de diseño (A), la que se rediseña (B) y lo que se va contando."""

    def __init__(self, a, b_prs):
        from collections import Counter
        self.a, self.b = a, b_prs
        self.colores_b = _colores_del_tema(b_prs)
        self.memo, self.nuevas, self.enlaces = {}, {}, []
        self.avisos, self.quitados = [], Counter()
        self.disenos_usados = {}
        self.marcas, self.piezas = 0, 0
        self.notas = 0
        self.pies_b = Counter()  # Pies de B; los sueltos cuentan como «sldNum_suelto»
        self.comentarios = []  # Comentarios copiados; su sldId se corrige al final
        self.fondo_actual = None
        self.adornos_puestos = set()
        sx = (a.prs.slide_width or 1) / (b_prs.slide_width or 1)
        sy = (a.prs.slide_height or 1) / (b_prs.slide_height or 1)
        self.escala = (sx, sy) if abs(sx - 1) > 0.01 or abs(sy - 1) > 0.01 else None
        # Piezas sin texto que B repite en cada diapositiva (logo, banda):
        # son de su diseño viejo y se quitan. El texto repetido se conserva y se avisa.
        claves = []
        for s in b_prs.slides:
            claves.append({_clave_de_forma(el, s.part): el for el in _formas_de_primer_nivel(s._element)
                           if _marcador_de(el) is None})
        cuenta = Counter(k for d in claves for k in d)
        nb = len(claves)
        umbral = max(2, -(-nb // 2))
        ancho_b, alto_b = b_prs.slide_width or 9144000, b_prs.slide_height or 6858000
        self.adornos_b, self.texto_repetido_b = set(), set()
        self.nombres_b, self.grandes_b = {}, {}
        for d in claves:
            for k, el in d.items():
                marca = _parece_marca_de_agua(el)
                texto = _texto_de_forma(el).strip()
                if marca and (cuenta[k] >= umbral or nb <= 2):
                    self.adornos_b.add(k)
                    self.nombres_b[k] = "marca de agua «%s»" % _visible(texto, 30) if texto else "marca de agua (imagen)"
                elif cuenta[k] >= umbral and nb >= 2 and not texto:
                    # Solo es diseño lo pequeño o pegado a un borde (logo, banda, filete); una
                    # imagen de contenido repetida se conserva.
                    if _pieza_de_diseno(el, ancho_b, alto_b):
                        self.adornos_b.add(k)
                        self.nombres_b[k] = _describir_pieza(el, ancho_b, alto_b)
                    else:
                        self.grandes_b[k] = (_describir_pieza(el, ancho_b, alto_b), cuenta[k])
                elif cuenta[k] >= max(3, umbral) and texto:
                    if len(texto) <= 40 and _pieza_de_diseno(el, ancho_b, alto_b):
                        # Un texto corto, pegado a un borde y repetido en casi todas las
                        # diapositivas es un pie de diseño: se quita con el diseño viejo.
                        self.adornos_b.add(k)
                        self.nombres_b[k] = "pie «%s»" % _visible(texto, 30)
                    else:
                        self.texto_repetido_b.add(texto[:40])
        pesos_b = _pesos_de_color([s._element for s in b_prs.slides], self.colores_b, temas=False)
        self.mapa = _mapa_de_colores(pesos_b, a.pesos, [a.colores.get("accent%d" % i) for i in range(1, 7)])

    # Colores y letras del contenido.
    def recolorear(self, raiz):
        """Los srgbClr con tono pasan a la paleta de A (rellenos, líneas, texto, degradados)."""
        for c in raiz.iter(_q("a:srgbClr")):
            v = (c.get("val") or "").upper()
            if v in self.mapa:
                c.set("val", self.mapa[v])

    def letra_para(self, rpr, titulo):
        return self.a.letra_titulos if titulo else self.a.letra_texto

    def restilar_texto(self, cuerpo, kind, con_relleno, titulo_forma=False):
        """Letras de A y colores legibles sobre lo que hay debajo, en un a:txBody de una forma libre."""
        fondo = self.fondo_actual or self.a.fondo_hex.get(kind) or "FFFFFF"
        for p in cuerpo.findall(_q("a:p")):
            for r in p.findall(_q("a:r")) + p.findall(_q("a:fld")):
                rpr = _rpr_de(r)
                tam = int(rpr.get("sz")) if (rpr.get("sz") or "").isdigit() else 1800
                titulo = titulo_forma or tam >= 2800 or (rpr.get("b") == "1" and tam >= 2400)
                letra = self.letra_para(rpr, titulo)
                if rpr.find(_q("a:latin")) is not None or not letra.startswith("+"):
                    _poner_letra(rpr, letra)
                elif titulo:
                    _poner_letra(rpr, letra)
                actual = _hex_de_texto(rpr, self.colores_b)
                if con_relleno:
                    continue  # El color ya lo cambió recolorear(); la luz se conserva.
                relleno_rol, hex_rol = self.a.color_para(kind, "titulo" if titulo else "cuerpo", fondo)
                # Los neutros (negro, gris, blanco y «casi negro» 1E293B) toman el color que A usa
                # sobre ese fondo; un color con tono toma el de la paleta.
                if actual is None or _es_neutro(actual) or _hls_de(actual)[1] < 0.22 or \
                        _contraste_entre(actual, fondo) < 3:
                    if actual is None and _contraste_entre(self.a.colores.get("tx1", "000000"), fondo) >= 3 \
                            and relleno_rol is None:
                        continue  # hereda el del tema de A, que ya se lee
                    _poner_color(rpr, hex_rol, relleno_rol)

    # Marcadores.
    def a_marcador(self, el, destino):
        """El marcador de B pasa al de A: su sitio, su letra y su estilo; se queda el texto y el énfasis."""
        ph = _marcador_de(el)
        for k in list(ph.attrib):
            del ph.attrib[k]
        for k, v in destino["ph"].attrib.items():
            if k != "hasCustomPrompt":
                ph.set(k, v)
        spPr = el.find(_q("p:spPr"))
        if spPr is not None:
            for h in list(spPr):
                spPr.remove(h)
        cuerpo = el.find(_q("p:txBody"))
        if cuerpo is None:
            return
        pr = cuerpo.find(_q("a:bodyPr"))
        if pr is not None:
            for k in list(pr.attrib):
                del pr.attrib[k]
            for h in list(pr):
                pr.remove(h)
        lista = cuerpo.find(_q("a:lstStyle"))
        if lista is not None:
            for h in list(lista):
                lista.remove(h)
        self.quitar_estilo_uniforme(cuerpo)
        for p in cuerpo.findall(_q("a:p")):
            ppr = p.find(_q("a:pPr"))
            if ppr is not None:
                nivel = ppr.get("lvl")
                sin_vineta = ppr.find(_q("a:buNone")) is not None
                for k in list(ppr.attrib):
                    del ppr.attrib[k]
                for h in list(ppr):
                    ppr.remove(h)
                if nivel and nivel != "0":
                    ppr.set("lvl", nivel)
                if sin_vineta:
                    etree.SubElement(ppr, _q("a:buNone"))

    def quitar_estilo_uniforme(self, cuerpo):
        """Quita el estilo que todo el texto comparte (negrita del título, color, letra,
        tamaño). El énfasis que distingue unas palabras se conserva.
        """
        from collections import Counter
        trozos = [r for r in cuerpo.iter(_q("a:r"), _q("a:fld")) if (_texto_de_forma(r) or "").strip()]
        rprs = [r.find(_q("a:rPr")) for r in trozos]
        for atributo in ("b", "i", "u", "strike", "cap", "spc", "kern", "baseline"):
            if len({(x.get(atributo) if x is not None else None) for x in rprs}) <= 1:
                for x in rprs:
                    if x is not None:
                        x.attrib.pop(atributo, None)
        colores = [_hex_de_texto(x, self.colores_b) if x is not None else None for x in rprs]
        comun = Counter(colores).most_common(1)[0][0] if colores else None
        for x, c in zip(rprs, colores):
            if x is None:
                continue
            x.attrib.pop("sz", None)
            for etiqueta in ("a:latin", "a:ea", "a:cs"):
                f = x.find(_q(etiqueta))
                if f is not None and not _letra_fija(f.get("typeface")):
                    x.remove(f)
            if c is not None and (c == comun or _es_neutro(c)):
                _poner_color(x)
            elif c is not None:
                self.recolorear(x)
        for x in cuerpo.iter(_q("a:endParaRPr"), _q("a:defRPr")):
            x.attrib.pop("sz", None)
            _poner_color(x)
            for etiqueta in ("a:latin", "a:ea", "a:cs"):
                f = x.find(_q(etiqueta))
                if f is not None and not _letra_fija(f.get("typeface")):
                    x.remove(f)

    def soltar_marcador(self, el, forma_b, rol, kind, n):
        """Marcador sin pareja en A pasa a forma libre: donde A lo escribe (si lo escribe
        en cajas), con su letra y color; si no da pista, donde estaba en B.
        """
        nvpr = el.find("./*/" + _q("p:nvPr"))
        ph = nvpr.find(_q("p:ph"))
        tipo = ph.get("type", "obj")
        nvpr.remove(ph)
        try:
            caja = (int(forma_b.left or 0), int(forma_b.top or 0), int(forma_b.width or 0), int(forma_b.height or 0))
        except Exception:
            caja = None
        if el.tag != _q("p:sp"):
            # Imagen, tabla o gráfico en un marcador: forma libre donde estaba (luego se escala con las demás).
            if el.tag == _q("p:pic") and _caja_de(el) is None and caja:
                self.poner_caja(el, caja)
            return
        muestra = self.a.muestras.get(kind, {}).get(rol) or \
            (self.a.muestras.get(kind, {}).get("cuerpo" if rol == "subtitulo" else "subtitulo"))
        cnv = el.find("%s/%s" % (_q("p:nvSpPr"), _q("p:cNvSpPr")))
        if cnv is not None:
            cnv.set("txBox", "1")
            for h in list(cnv):
                cnv.remove(h)
        tam_b, _propio = _tamano_letra(forma_b, self.b) if forma_b is not None else (18.0, False)
        cuerpo = el.find(_q("p:txBody"))
        con_vinetas = tipo in ("body", "obj") and rol == "cuerpo" and _con_vinetas_en_b(forma_b)
        spPr = el.find(_q("p:spPr"))
        if muestra:
            self.poner_caja(el, muestra["caja"])
            pr_a = muestra["el"].find("%s/%s" % (_q("p:txBody"), _q("a:bodyPr")))
            pr_b = cuerpo.find(_q("a:bodyPr"))
            if pr_a is not None and pr_b is not None:
                pr_b.addprevious(copy.deepcopy(pr_a))
                cuerpo.remove(pr_b)
            self.quitar_estilo_uniforme(cuerpo)
            p_a = muestra["el"].find("%s/%s" % (_q("p:txBody"), _q("a:p")))
            alinear = _xp(p_a, "string(./a:pPr/@algn)") if p_a is not None else ""
            for r in cuerpo.iter(_q("a:r"), _q("a:fld")):
                rpr = _rpr_de(r)
                if muestra.get("tam"):
                    rpr.set("sz", str(muestra["tam"]))
                if muestra.get("negrita") is not None and rpr.get("b") is None:
                    rpr.set("b", muestra["negrita"])
                if muestra.get("letra"):
                    _poner_letra(rpr, muestra["letra"])
                if muestra.get("relleno") is not None and _hex_de_texto(rpr, self.colores_b) is None:
                    _poner_color(rpr, relleno=muestra["relleno"])
            if alinear:
                for p in cuerpo.findall(_q("a:p")):
                    p.get_or_add_pPr().set("algn", alinear)
        else:
            if caja:
                self.poner_caja(el, self.escalar_caja(caja, el.tag) if self.escala else caja)
            pr = cuerpo.find(_q("a:bodyPr"))
            if pr is not None:
                pr.set("wrap", "square")
            for r in cuerpo.iter(_q("a:r"), _q("a:fld")):
                rpr = _rpr_de(r)
                if not (rpr.get("sz") or "").isdigit():
                    rpr.set("sz", str(int(round(tam_b * 100))))
            self.restilar_texto(cuerpo, kind, False, titulo_forma=(rol == "titulo"))
        if spPr is not None and spPr.find(_q("a:prstGeom")) is None:
            geo = spPr.makeelement(_q("a:prstGeom"), {"prst": "rect"})
            etree.SubElement(geo, _q("a:avLst"))
            xfrm = spPr.find(_q("a:xfrm"))
            (xfrm.addnext(geo) if xfrm is not None else spPr.insert(0, geo))
        if con_vinetas:
            for p in cuerpo.findall(_q("a:p")):
                if not _texto_parrafo(p).strip():
                    continue
                ppr = p.get_or_add_pPr()
                if ppr.find(_q("a:buNone")) is not None or ppr.find(_q("a:buChar")) is not None:
                    continue
                nivel = int(ppr.get("lvl") or 0)
                ppr.set("marL", str(285750 * (nivel + 1)))
                ppr.set("indent", "-285750")
                ppr.insert_element_before(ppr.makeelement(_q("a:buChar"), {"char": "•" if nivel == 0 else "–"}),
                                          "a:tabLst", "a:defRPr", "a:extLst")
        if muestra is None and caja is None:
            self.avisos.append("diapositiva %d: «%s» no tenía sitio propio; míralo en la foto" % (
                n, _visible(_texto_de_forma(el), 40)))

    def soltar_pie(self, el, forma_b, kind):
        """Número, fecha o pie de B sin marcador igual en A: caja de texto donde estaba en B,
        con su tamaño y un color legible sobre el fondo de A. El «‹#›» sigue numerando.
        """
        nvpr = el.find("./*/" + _q("p:nvPr"))
        ph = nvpr.find(_q("p:ph")) if nvpr is not None else None
        if ph is not None:
            nvpr.remove(ph)
        cnv = el.find("%s/%s" % (_q("p:nvSpPr"), _q("p:cNvSpPr")))
        if cnv is not None:
            cnv.set("txBox", "1")
        try:
            caja = (int(forma_b.left or 0), int(forma_b.top or 0), int(forma_b.width or 0), int(forma_b.height or 0))
            tam_b = _tamano_letra(forma_b, self.b)[0]
        except Exception:
            caja, tam_b = None, 12.0
        if caja and caja[2] and caja[3]:
            self.poner_caja(el, self.escalar_caja(caja, el.tag) if self.escala else caja)
        spPr = el.find(_q("p:spPr"))
        if spPr is not None and spPr.find(_q("a:xfrm")) is not None and spPr.find(_q("a:prstGeom")) is None:
            geo = spPr.makeelement(_q("a:prstGeom"), {"prst": "rect"})
            etree.SubElement(geo, _q("a:avLst"))
            spPr.find(_q("a:xfrm")).addnext(geo)
        cuerpo = el.find(_q("p:txBody"))
        if cuerpo is not None:
            for r in cuerpo.iter(_q("a:r"), _q("a:fld")):
                rpr = _rpr_de(r)
                if not (rpr.get("sz") or "").isdigit():
                    rpr.set("sz", str(int(round(tam_b * 100))))
            self.restilar_texto(cuerpo, kind, False)

    def poner_caja(self, el, caja):
        spPr = el.find(_q("p:spPr"))
        if spPr is None:
            return
        xfrm = spPr.find(_q("a:xfrm"))
        if xfrm is None:
            xfrm = spPr.makeelement(_q("a:xfrm"), {})
            spPr.insert(0, xfrm)
        for h in list(xfrm):
            xfrm.remove(h)
        etree.SubElement(xfrm, _q("a:off"), {"x": str(int(caja[0])), "y": str(int(caja[1]))})
        etree.SubElement(xfrm, _q("a:ext"), {"cx": str(max(1, int(caja[2]))), "cy": str(max(1, int(caja[3])))})

    def escalar_caja(self, caja, etiqueta):
        """La caja de B en el tamaño de diapositiva de A; imágenes, tablas y gráficos sin deformarse."""
        sx, sy = self.escala
        x, y, w, h = caja
        if etiqueta in (_q("p:pic"), _q("p:graphicFrame")):
            s = min(sx, sy)
            return (int(x * sx + (w * sx - w * s) / 2), int(y * sy + (h * sy - h * s) / 2), int(w * s), int(h * s))
        return (int(x * sx), int(y * sy), int(w * sx), int(h * sy))

    def escalar(self, el):
        xfrm = _xp(el, "./p:spPr/a:xfrm | ./p:grpSpPr/a:xfrm | ./p:xfrm")
        caja = _caja_de(el)
        if not xfrm or not caja:
            return
        x, y, w, h = self.escalar_caja(caja, el.tag)
        off, ext = xfrm[0].find(_q("a:off")), xfrm[0].find(_q("a:ext"))
        off.set("x", str(x))
        off.set("y", str(y))
        ext.set("cx", str(max(1, w)))
        ext.set("cy", str(max(1, h)))


def _con_vinetas_en_b(forma_b):
    """Si el texto de un marcador de B llevaba viñetas heredadas, su diseño no las quita
    con buNone; el de sección y el de portada sí.
    """
    try:
        base = forma_b._base_placeholder
        lista = base._element.find("%s/%s" % (_q("p:txBody"), _q("a:lstStyle"))) if base is not None else None
        if lista is not None and _xp(lista, "./a:lvl1pPr/a:buNone"):
            return False
    except Exception:
        pass
    return True


def _pieza_de_diseno(el, ancho, alto):
    """Pieza sin texto repetida en B: es diseño (se quita) si mide menos del 8 % de la
    diapositiva o la cubre entera; formas y líneas también si van pegadas a un borde.
    """
    caja = _caja_de(el)
    if not caja:
        return False
    x, y, w, h = caja
    parte = w * h / float(max(1, ancho * alto))
    if el.tag in (_q("p:pic"), _q("p:graphicFrame")) or _xp(el, ".//p:pic | .//p:graphicFrame"):
        return parte < 0.08 or parte >= 0.9
    al_borde = x <= 0.02 * ancho or y <= 0.02 * alto or x + w >= 0.98 * ancho or y + h >= 0.98 * alto
    return parte < 0.08 or al_borde


def _describir_pieza(el, ancho, alto):
    """«imagen 1,8×1,8 cm arriba a la derecha»: lo que se quita de B, dicho para reconocerlo."""
    tipo = {_q("p:pic"): "imagen", _q("p:cxnSp"): "línea", _q("p:grpSp"): "grupo",
            _q("p:graphicFrame"): "gráfico o tabla"}.get(el.tag, "forma")
    caja = _caja_de(el)
    if not caja:
        return tipo
    x, y, w, h = caja
    cx, cy = (x + w / 2) / float(ancho), (y + h / 2) / float(alto)
    vertical = "arriba" if cy < 1 / 3 else ("abajo" if cy > 2 / 3 else "")
    lado = "a la izquierda" if cx < 1 / 3 else ("a la derecha" if cx > 2 / 3 else "")
    sitio = " ".join(p for p in (vertical, lado) if p) or "en el centro"
    if not vertical and lado:
        sitio = "en medio " + lado
    elif vertical and not lado:
        sitio = vertical + " al centro"
    return "%s %s×%s cm %s" % (tipo, _cm(w), _cm(h), sitio)


def _nombre_de_pieza(info):
    el = info["el"]
    texto = _texto_de_forma(el).strip()
    if texto:
        return "«%s»" % _visible(texto, 30)
    if el.tag == _q("p:pic"):
        return "imagen o logo"
    return "forma"


def _elegir_diseno(rd, tipo_b, roles_b, kind, nombre_b=""):
    """Diseño de A más parecido a la diapositiva de B: mismo tipo y marcadores (un
    cuerpo de una línea es subtítulo). El mismo nombre suma hasta 2; en Office todos son «cust».
    """
    from collections import Counter
    a = rd.a
    if not a.usa_marcadores:
        # Sin marcadores para el contenido, pero su diseño puede tener sitio para el número, la fecha y el pie.
        pies = next((d["pies"] for d in a.disenos if d["diseno"].part is a.diseno_de[kind].part), {})
        return {"diseno": a.diseno_de[kind], "marcadores": [], "tipo": "cust", "pies": pies}
    roles = Counter(roles_b)
    palabras_b = _palabras_de_diseno(nombre_b)
    mejor = None
    for d in a.disenos:
        roles_a = Counter(m["rol"] for m in d["marcadores"])
        puntos = 0.0
        if tipo_b != "cust" and d["tipo"] == tipo_b:
            puntos += 6
        palabras_a = d.get("palabras") or set()
        if palabras_b and palabras_a:
            puntos += 2.0 * len(palabras_b & palabras_a) / len(palabras_b | palabras_a)
        if kind == "portada" and d["tipo"] == "title":
            puntos += 8  # Cajas sueltas: a la portada de A, no a su «en blanco».
        for rol in ("titulo", "subtitulo", "cuerpo", "imagen"):
            nb, na = roles[rol], roles_a[rol]
            if nb and na:
                puntos += 3 + min(nb, na)
            elif nb:
                puntos -= 1 if (rol == "subtitulo" and roles_a["cuerpo"]) else 4
            puntos -= max(0, na - nb)
        if mejor is None or puntos > mejor[0]:
            mejor = (puntos, d)
    return mejor[1]


def _emparejar(marcadores_b, diseno):
    """{id de la forma de B: marcador de A}: título con título, subtítulo con subtítulo
    (o cuerpo) y los cuerpos por orden de lectura.
    """
    libres = sorted(diseno["marcadores"], key=lambda m: (m["caja"][0] // 914400, m["caja"][1]))
    pares = {}
    for rol in ("titulo", "subtitulo", "cuerpo", "imagen"):
        for mb in sorted((m for m in marcadores_b if m["rol"] == rol), key=lambda m: (m["caja"][0] // 914400,
                                                                                       m["caja"][1])):
            candidatos = [m for m in libres if m["rol"] == rol]
            if rol == "titulo":
                candidatos.sort(key=lambda m: m["tipo"] != mb["tipo"])
            if not candidatos and rol == "subtitulo":
                candidatos = [m for m in libres if m["rol"] == "cuerpo"]
            if candidatos:
                pares[mb["id"]] = candidatos[0]
                libres.remove(candidatos[0])
    return pares


def _nuevas_relaciones(parte_a, el, parte_nueva):
    """Las r:id de una pieza copiada de una diapositiva de A, relacionadas desde la diapositiva nueva."""
    for c in el.iter():
        if not isinstance(c.tag, str):
            continue
        for k, v in list(c.attrib.items()):
            if k.startswith("{%s}" % _NS_R) and v:
                try:
                    rel = parte_a.rels[v]
                except KeyError:
                    continue
                nuevo = (parte_nueva.relate_to(rel.target_ref, rel.reltype, is_external=True) if rel.is_external
                         else parte_nueva.relate_to(rel.target_part, rel.reltype))
                c.set(k, nuevo)


def _copiar_notas(notas_b, notas_n, memo):
    """Párrafos de las notas de B (negritas, colores, enlaces) en el cuerpo de la página
    de notas nueva. Un enlace a otra diapositiva queda como texto, sin el salto.
    """
    cuerpo_b = notas_b.notes_placeholder._element.find(_q("p:txBody"))
    cuerpo_n = notas_n.notes_placeholder._element.get_or_add_txBody()
    for p in cuerpo_n.findall(_q("a:p")):
        cuerpo_n.remove(p)
    for p in cuerpo_b.findall(_q("a:p")):
        copia = copy.deepcopy(p)
        for c in list(copia.iter()):
            if not isinstance(c.tag, str):
                continue
            for k, v in list(c.attrib.items()):
                if not k.startswith("{%s}" % _NS_R) or v not in notas_b.part.rels:
                    continue
                rel = notas_b.part.rels[v]
                if rel.is_external:
                    c.set(k, notas_n.part.relate_to(rel.target_ref, rel.reltype, is_external=True))
                elif rel.reltype.rsplit("/", 1)[-1] in ("slide",) + tuple(_RELACIONES_QUE_NO_VIAJAN):
                    if c.getparent() is not None:
                        c.getparent().remove(c)
                    break
                else:
                    nuevo = notas_n.part.rels._next_rId
                    _clonar_entre(rel.target_part, notas_n.part, nuevo, rel.reltype, memo)
                    c.set(k, nuevo)
        cuerpo_n.append(copia)


def _rehacer_diapositiva(rd, slide_b, posicion, prs_b):
    """La diapositiva `slide_b` de B, rehecha en la presentación de A. Devuelve su parte nueva."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.parts.slide import SlidePart
    a = rd.a
    prs = a.prs
    el = copy.deepcopy(slide_b._element)
    cSld = el.find(_q("p:cSld"))
    arbol = cSld.find(_q("p:spTree"))
    for bg in cSld.findall(_q("p:bg")):
        cSld.remove(bg)
        rd.quitados["fondos propios"] += 1
    ovr = el.find(_q("p:clrMapOvr"))
    if ovr is not None:
        for h in list(ovr):
            ovr.remove(h)
        etree.SubElement(ovr, _q("a:masterClrMapping"))
    for hijo in _formas_de_primer_nivel(el):
        if _marcador_de(hijo) is None:
            clave = _clave_de_forma(hijo, slide_b.part)
            if clave in rd.adornos_b:
                arbol.remove(hijo)
                rd.quitados["pieza repetida de B: %s" % rd.nombres_b.get(clave, "forma")] += 1
    formas_b = {str(s.shape_id): s for s in slide_b.shapes}
    area_b = (prs_b.slide_width or 1) * (prs_b.slide_height or 1)
    marcadores, pies_b = [], []
    for hijo in _formas_de_primer_nivel(el):
        ph = _marcador_de(hijo)
        if ph is None:
            continue
        tipo = ph.get("type", "obj")
        rol = _ROL_DE_MARCADOR.get(tipo, "cuerpo")
        fid = _xp(hijo, "string(./*/p:cNvPr/@id)")
        if rol == "pie":
            # El número, la fecha y el pie con texto se conservan y pasan al marcador del mismo
            # tipo de A.
            if tipo in _PIES_QUE_VIAJAN and _texto_de_forma(hijo).strip():
                pies_b.append((hijo, tipo, formas_b.get(fid)))
            else:
                arbol.remove(hijo)
            continue
        if hijo.tag == _q("p:sp") and not _texto_de_forma(hijo).strip():
            arbol.remove(hijo)
            continue
        forma_b = formas_b.get(fid)
        try:
            caja = (int(forma_b.left or 0), int(forma_b.top or 0), int(forma_b.width or 0), int(forma_b.height or 0))
        except Exception:
            caja = (0, 0, 0, 0)
        marcadores.append({"el": hijo, "id": fid, "rol": _rol_por_area(rol, caja, area_b), "tipo": tipo,
                           "caja": caja, "forma": forma_b})
    tipo_b = slide_b.slide_layout._element.get("type") or "cust"
    tipos = {m["tipo"] for m in marcadores}
    kind = "portada" if (tipo_b == "title" or tipos & {"ctrTitle", "subTitle"} or
                         (posicion == 1 and not marcadores and rd.portada_distinta)) else "contenido"
    diseno = _elegir_diseno(rd, tipo_b, [m["rol"] for m in marcadores if m["el"].tag == _q("p:sp")], kind,
                            slide_b.slide_layout.name)
    pares = _emparejar([m for m in marcadores if m["el"].tag == _q("p:sp")], diseno)
    rd.fondo_actual = a._hex_del_fondo(kind, diseno["diseno"])
    hechos = set()
    for m in marcadores:
        destino = pares.get(m["id"])
        if destino is not None:
            rd.a_marcador(m["el"], destino)
        else:
            rd.soltar_marcador(m["el"], m["forma"], m["rol"], kind, posicion)
        if m["el"].tag == _q("p:sp"):
            hechos.add(id(m["el"]))
    for hijo, tipo, forma_b in pies_b:
        ph_a = (diseno.get("pies") or {}).get(tipo)
        if ph_a is not None:
            rd.a_marcador(hijo, {"ph": ph_a})
            rd.pies_b[tipo] += 1
        else:
            rd.soltar_pie(hijo, forma_b, kind)
            rd.pies_b[tipo + "_suelto"] += 1
        hechos.add(id(hijo))
    el.attrib.pop("showMasterSp", None)  # Así se ve el patrón de A.
    for hijo in _formas_de_primer_nivel(el):
        if id(hijo) in hechos:
            continue
        if rd.escala:
            rd.escalar(hijo)
        rd.recolorear(hijo)
        for sp in hijo.iter(_q("p:sp")):
            if sp.find(_q("p:txBody")) is None:
                continue
            spPr = sp.find(_q("p:spPr"))
            rellenos = [h for h in (spPr if spPr is not None else []) if etree.QName(h).localname in
                        ("solidFill", "gradFill", "blipFill", "pattFill")]
            estilo = _xp(sp, "string(./p:style/a:fillRef/@idx)")
            con_relleno = bool(rellenos) or (not _xp(sp, "./p:spPr/a:noFill") and estilo not in ("", "0"))
            rd.restilar_texto(sp.find(_q("p:txBody")), kind, con_relleno)
        for celda in hijo.iter(_q("a:tc")):
            cuerpo = celda.find(_q("a:txBody"))
            if cuerpo is not None:
                rd.restilar_texto(cuerpo, kind, True)
    # Animaciones que apuntaban a una pieza quitada: PowerPoint pediría reparar.
    vivos = {v for v in _xp(el, ".//p:cNvPr/@id")}
    tiempo = el.find(_q("p:timing"))
    if tiempo is not None and any(v not in vivos for v in _xp(tiempo, ".//p:spTgt/@spid")):
        el.remove(tiempo)
        rd.quitados["animaciones que movían piezas quitadas"] += 1
    # Parte nueva: las relaciones de B con sus mismos rId.
    paquete = prs.part.package
    parte = SlidePart(paquete.next_partname("/ppt/slides/slide%d.xml"), slide_b.part.content_type, paquete, el)
    rid_pres = prs.part.relate_to(parte, RT.SLIDE)
    prs.slides._sldIdLst.add_sldId(rid_pres)
    saltadas = set()
    for rid, rel in list(slide_b.part.rels.items()):
        tipo = rel.reltype.rsplit("/", 1)[-1]
        if rel.is_external:
            _relacion_con_id(parte, rid, rel.reltype, rel.target_ref, True)
        elif tipo == "slide":
            nuevo = "rIdEnlace%d_%s" % (posicion, rid)
            for c in el.iter():
                for k, v in list(c.attrib.items()) if isinstance(c.tag, str) else []:
                    if k.startswith("{%s}" % _NS_R) and v == rid:
                        c.set(k, nuevo)
            rd.enlaces.append((parte, nuevo, rel.reltype, rel.target_part, el))
        elif tipo in _RELACIONES_QUE_NO_VIAJAN:
            saltadas.add(rid)
        else:
            _clonar_entre(rel.target_part, parte, rid, rel.reltype, rd.memo)
            if tipo == "comments":
                rd.comentarios.append(rd.memo[rel.target_part])
    for c in list(el.iter()):
        if isinstance(c.tag, str) and any(k.startswith("{%s}" % _NS_R) and v in saltadas for k, v in c.attrib.items()):
            quitar = next((x for x in c.iterancestors() if x.tag == _q("p:ext")), c)
            if quitar.getparent() is not None:
                quitar.getparent().remove(quitar)
    parte.relate_to(diseno["diseno"].part, RT.SLIDE_LAYOUT)
    rd.disenos_usados.setdefault(diseno["diseno"].name, []).append(posicion)
    # Fondo, piezas repetidas y pies de A.
    fondo = a.fondo.get(kind)
    if fondo:
        bg = copy.deepcopy(fondo[1])
        _nuevas_relaciones(fondo[2], bg, parte)
        cSld.insert(0, bg)
    ids_b = set(_xp(el, ".//p:cNvPr/@id"))
    libres_b = {_xp(h, "string(./*/p:cNvPr/@id)") for h in _formas_de_primer_nivel(el) if id(h) not in hechos}
    siguiente = max([int(v) for v in ids_b if v.isdigit()] or [1]) + 1
    detras = 2
    claves = a.de_portada if kind == "portada" else a.de_contenido
    cajas_a = []
    for k in sorted(claves, key=lambda k: (a.adornos[k]["i"], [x for x, _ in a.claves[a.adornos[k]["i"]]].index(k))):
        info = a.adornos[k]
        nuevo = copy.deepcopy(info["el"])
        _nuevas_relaciones(info["parte"], nuevo, parte)
        for c in nuevo.iter(_q("p:cNvPr")):
            c.set("id", str(siguiente))
            siguiente += 1
        if info["detras"]:
            arbol.insert(detras, nuevo)
            detras += 1
        else:
            arbol.append(nuevo)
        rd.adornos_puestos.add(k)
        if info["marca"]:
            rd.marcas += 1
        else:
            rd.piezas += 1
            caja = _caja_de(nuevo)
            if caja and caja[2] * caja[3] < 0.6 * (prs.slide_width or 1) * (prs.slide_height or 1):
                cajas_a.append((caja, _nombre_de_pieza(info)))
    traidos = {t for _h, t, _f in pies_b}
    for pie, slide_a in a.pies:
        if (_marcador_de(pie) is not None and _marcador_de(pie).get("type") in traidos):
            continue  # B ya trae el suyo (su número, su pie) en el sitio de A
        nuevo = copy.deepcopy(pie)
        forma_a = next((s for s in slide_a.shapes if s._element is pie), None)
        if forma_a is not None and _caja_de(nuevo) is None:
            rd.poner_caja(nuevo, (forma_a.left or 0, forma_a.top or 0, forma_a.width or 0, forma_a.height or 0))
        _nuevas_relaciones(slide_a.part, nuevo, parte)
        for c in nuevo.iter(_q("p:cNvPr")):
            c.set("id", str(siguiente))
            siguiente += 1
        arbol.append(nuevo)
    # Notas: una página propia (del patrón de notas de A) con los párrafos de B tal cual:
    # negrita, colores y enlaces.
    try:
        if slide_b.has_notes_slide and slide_b.notes_slide.notes_text_frame.text.strip():
            try:
                _copiar_notas(slide_b.notes_slide, parte.slide.notes_slide, rd.memo)
            except Exception:
                parte.slide.notes_slide.notes_text_frame.text = slide_b.notes_slide.notes_text_frame.text
            rd.notas += 1
    except Exception:
        pass
    # Avisos: lo que probablemente no cabe y lo que queda encima del logo o de la banda de A.
    for forma in parte.slide.shapes:
        if str(forma.shape_id) not in ids_b:
            continue
        try:
            if forma.has_text_frame and forma.text_frame.text.strip():
                aviso = _aviso_no_cabe(forma, prs)
                if aviso:
                    rd.avisos.append("d%df%s «%s»: %s" % (posicion, forma.shape_id,
                                                          _visible(forma.text_frame.text, 30), aviso))
            caja = (int(forma.left or 0), int(forma.top or 0), int(forma.width or 0), int(forma.height or 0))
        except Exception:
            continue
        if str(forma.shape_id) not in libres_b:
            continue
        # Un texto que cae donde A escribe sus títulos ya está en su sitio y no se mueve.
        titulo_a = (a.muestras.get(kind, {}).get("titulo") or {}).get("caja")
        if titulo_a and getattr(forma, "has_text_frame", False) and forma.has_text_frame and \
                _solape(caja, titulo_a) >= 0.5:
            continue
        for caja_a, nombre in list(cajas_a) + _logo_de_fondo_de(a, slide_b, parte):
            if _solape(caja, caja_a) > 0.15:
                if _corrido_junto_a(forma, caja, caja_a, prs):
                    rd.avisos.append("d%df%s «%s» caía sobre el %s de A: lo corrí a su derecha (%s cm)" % (
                        posicion, forma.shape_id, _visible(forma.text_frame.text, 30), nombre,
                        _cm(forma.left)))
                else:
                    rd.avisos.append("d%df%s (%s) queda sobre una pieza de A (%s): recolócala con mover_forma" % (
                        posicion, forma.shape_id, _describir_tipo(forma), nombre))
                break
    rd.nuevas[slide_b.part] = parte
    return parte


def _acentos_de_la_paleta(a):
    """Si el tema de A no tiene los colores que A pinta a mano, sus acentos pasan a ser
    su paleta, para que lo que B toma del tema use esos colores.
    """
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    contenedores = [s._element for s in a.diapos] + [p._element.find(_q("p:cSld")) for p in a.prs.slide_masters] + \
        [d["diseno"]._element.find(_q("p:cSld")) for d in a.disenos]
    if any(_acento_que_se_ve(c) for x in contenedores if x is not None for c in x.iter(_q("a:schemeClr"))):
        return []
    grupos = _grupos_de_tono(_pesos_de_color([s._element for s in a.diapos], a.colores, temas=False))
    if not grupos:
        return []
    parte = a.prs.slide_master.part.part_related_by(RT.THEME)
    raiz = etree.fromstring(parte.blob)
    puestos = []
    for i, grupo in enumerate(grupos[:6], 1):
        nodo = _xp(raiz, ".//a:clrScheme/a:accent%d" % i)
        if not nodo:
            continue
        for h in list(nodo[0]):
            nodo[0].remove(h)
        etree.SubElement(nodo[0], _q("a:srgbClr")).set("val", grupo["rep"])
        puestos.append(grupo["rep"])
    parte._blob = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", standalone=True)
    a.colores = _colores_del_tema(a.prs)
    return puestos


def _bbox_del_logo(imagen, ancho_emu, alto_emu, umbral=40):
    """Caja (EMU) del logo arriba a la izquierda de una diapositiva vacía, o None.

    Fondo: color más común del centro. Cuenta píxeles del cuadrante superior
    izquierdo que se apartan más de `umbral`.
    """
    im = imagen.convert("RGB")
    w, h = im.size
    if not w or not h:
        return None
    centro = im.crop((int(w * 0.4), int(h * 0.4), int(w * 0.6), int(h * 0.6))).resize((20, 20))
    fondo = max(centro.getcolors(400) or [(1, (255, 255, 255))])[1]
    zona = im.crop((0, 0, int(w * 0.5), int(h * 0.35)))
    px = zona.load()
    xs, ys = [], []
    zw, zh = zona.size
    for y in range(0, zh, 2):
        for x in range(0, zw, 2):
            r, g, b = px[x, y]
            if abs(r - fondo[0]) + abs(g - fondo[1]) + abs(b - fondo[2]) > umbral:
                xs.append(x)
                ys.append(y)
    if len(xs) < 40:
        return None
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    if (x1 - x0) * (y1 - y0) < zw * zh * 0.01:
        return None
    return (int(x0 * ancho_emu / w), int(y0 * alto_emu / h), int((x1 - x0) * ancho_emu / w),
            int((y1 - y0) * alto_emu / h))


_LOGOS_DE_FONDO = {}


def _region_del_logo_de_fondo(ruta_a, prs_a, disenio):
    """Logo del patrón de A: renderiza una diapositiva vacía con ese diseño, sobre una
    copia temporal. Se guarda por (plantilla, diseño); None si no hay logo.
    """
    import tempfile
    clave = (os.path.normcase(os.path.abspath(ruta_a)), disenio.name)
    if clave in _LOGOS_DE_FONDO:
        return _LOGOS_DE_FONDO[clave]
    caja = None
    try:
        carpeta = tempfile.mkdtemp(prefix="atlas_logo_")
        copia = Presentation(ruta_a)
        d = next((l for l in copia.slide_layouts if l.name == disenio.name), None)
        if d is not None:
            copia.slides.add_slide(d)
            temporal = os.path.join(carpeta, "logo.pptx")
            copia.save(temporal)
            fotos = _documentos().fotos_de_documento(temporal, paginas=[len(copia.slides)], carpeta=carpeta)
            if fotos.get("ok") and fotos.get("imagenes"):
                from PIL import Image
                with Image.open(fotos["imagenes"][0]) as im:
                    caja = _bbox_del_logo(im, prs_a.slide_width or 0, prs_a.slide_height or 0)
    except Exception:
        caja = None
    _LOGOS_DE_FONDO[clave] = caja
    return caja


def _logo_de_fondo_de(a, slide_b, parte):
    """[(caja, «logo del fondo»)] si el patrón de A pinta un logo en su imagen de fondo
    bajo el diseño de esta diapositiva; [] si no, o sin Office/LibreOffice para mirarlo.
    """
    ruta = getattr(a, "ruta", None)
    if not ruta:
        return []
    try:
        caja = _region_del_logo_de_fondo(ruta, a.prs, parte.slide.slide_layout)
    except Exception:
        caja = None
    return [(caja, "logo del fondo")] if caja else []


def _corrido_junto_a(forma, caja, pieza, prs):
    """Corre a la derecha un texto de B que cae sobre una pieza fija de A (logo),
    estrechándolo. Solo textos, y solo si la pieza está a la izquierda y deja al menos
    40 % de ancho. Devuelve True si se movió.
    """
    try:
        if not (getattr(forma, "has_text_frame", False) and forma.text_frame.text.strip()):
            return False
        ancho_d = prs.slide_width or 0
        borde = pieza[0] + pieza[2]
        if not ancho_d or borde > ancho_d * 0.5:
            return False
        aire = int(0.4 * EMU_POR_CM)
        nuevo_x = borde + aire
        derecha = caja[0] + caja[2]
        nuevo_ancho = derecha - nuevo_x
        if nuevo_ancho < ancho_d * 0.4:
            nuevo_ancho = int(ancho_d - nuevo_x - 0.6 * EMU_POR_CM)
            if nuevo_ancho < ancho_d * 0.4:
                return False
        forma.left, forma.width = int(nuevo_x), int(nuevo_ancho)
        return True
    except Exception:
        return False


def _accion_aplicar_diseno(e, c):
    try:
        return _aplicar_diseno(e, c)
    finally:
        _HUELLAS.clear()


def _aplicar_diseno(e, c):
    valor = next((c.get(k) for k in ("plantilla", "de", "desde", "ruta", "base", "archivo", "diseno")
                  if isinstance(c.get(k), str) and c.get(k).strip()), None)
    if not valor:
        raise _CambioInvalido("falta «plantilla»: la presentación (.pptx o .potx) cuyo diseño se aplica")
    ruta = _ruta_junto_a(getattr(e, "origen", ""), valor)
    ext = os.path.splitext(ruta)[1].lower()
    if ext in _EXT_DE_IMAGEN or ext == ".pdf":
        raise _CambioInvalido("«%s» es una imagen o un PDF: su diseño no se copia tal cual. Míralo, saca la paleta "
                              "(paleta_de_imagen) y hazlo con un script (§5.2 de la habilidad)" % valor)
    if ext not in (".pptx", ".potx"):
        raise _CambioInvalido("«%s» no es una presentación (.pptx o .potx)" % valor)
    try:
        prs_a = _abrir_pptx_o_potx(ruta)
    except Exception as ex:
        raise _CambioInvalido("no pude abrir «%s» como presentación: %s" % (valor, ex))
    prs_b = e.prs
    actuales = list(e.todas())
    if not actuales:
        raise _CambioInvalido("la presentación no tiene diapositivas a las que aplicar el diseño")
    a = _DisenoDe(prs_a)
    a.ruta = ruta  # Ruta de A: se renderiza para hallar el logo del fondo
    acentos = _acentos_de_la_paleta(a)
    rd = _Rediseno(a, prs_b)
    rd.acentos = acentos
    fondo_c = a.fondo["contenido"][0] if a.fondo["contenido"] else None
    fondo_p = a.fondo["portada"][0] if a.fondo["portada"] else None
    rd.portada_distinta = len(a.diapos) >= 2 and (fondo_c != fondo_p or set(a.de_portada) != set(a.de_contenido))
    if a.usa_marcadores and not rd.portada_distinta:
        # Una plantilla con portada propia (su diseño de título con otro fondo): la primera diapositiva de B,
        # aunque esté hecha de cajas sueltas, es su portada.
        de_portada = next((d["diseno"] for d in a.disenos if d["tipo"] == "title"), None)
        de_contenido = next((d["diseno"] for d in a.disenos if d["tipo"] == "obj"), a.diseno_de["contenido"])
        rd.portada_distinta = de_portada is not None and \
            a._hex_del_fondo("", de_portada) != a._hex_del_fondo("", de_contenido)
    de_a = list(prs_a.slides._sldIdLst)
    viejas = {}
    for posicion, (etiqueta, slide) in enumerate(actuales, 1):
        viejas[slide.part] = _rehacer_diapositiva(rd, slide, posicion, prs_b)
    for parte, rid, tipo, destino, el in rd.enlaces:
        if destino in rd.nuevas:
            _relacion_con_id(parte, rid, tipo, rd.nuevas[destino])
        else:
            for x in list(el.iter()):
                if isinstance(x.tag, str) and rid in x.attrib.values() and x.getparent() is not None:
                    x.getparent().remove(x)
    try:
        from pptx.opc.constants import RELATIONSHIP_TYPE as RT
        estilos_a = prs_a.part.part_related_by(RT.TABLE_STYLES)
        estilos_b = prs_b.part.part_related_by(RT.TABLE_STYLES)
        raiz_a, raiz_b = estilos_a._element, estilos_b._element
        tiene = {x.get("styleId") for x in raiz_a.findall(_q("a:tblStyle"))}
        usados = {t.text for parte in rd.nuevas.values() for t in parte._element.iter(_q("a:tableStyleId"))}
        for x in raiz_b.findall(_q("a:tblStyle")):
            if x.get("styleId") in usados and x.get("styleId") not in tiene:
                raiz_a.append(copy.deepcopy(x))
    except Exception:
        pass
    for clon in rd.memo.values():
        if str(clon.content_type).endswith("drawingml.chart+xml"):
            try:
                rd.recolorear(clon._element)
            except Exception:
                pass
    lista = prs_a.slides._sldIdLst
    raiz = prs_a.part._element
    for sld in de_a:
        prs_a.part.drop_rel(sld.rId)
        lista.remove(sld)
    for x in list(raiz.iter(_q("p:custShowLst"))):
        x.getparent().remove(x)
    for x in list(raiz.iter(_q("p14:sectionLst"))):
        x.getparent().getparent().remove(x.getparent())
    personalizadas = _personalizadas_de_b(prs_a, prs_b, viejas)
    if rd.comentarios:
        _autores_de_b(prs_a, prs_b, rd.memo)
    nuevo_id = {}
    for sld_b in e.lista:
        parte_b = prs_b.part.related_part(sld_b.rId)
        parte_n = viejas.get(parte_b)
        sld_n = next((s for s in lista if prs_a.part.related_part(s.rId) is parte_n), None)
        if sld_n is not None:
            nuevo_id[str(sld_b.id)] = str(sld_n.id)
    _reapuntar_comentarios(rd.comentarios, nuevo_id)
    secciones_b = list(prs_b.part._element.iter(_q("p14:sectionLst")))
    if secciones_b:
        ext = copy.deepcopy(secciones_b[0].getparent())
        for sld in list(ext.iter(_q("p14:sldId"))):
            if sld.get("id") in nuevo_id:
                sld.set("id", nuevo_id[sld.get("id")])
            else:
                sld.getparent().remove(sld)
        lista_ext = raiz.find(_q("p:extLst"))
        if lista_ext is None:
            lista_ext = raiz.makeelement(_q("p:extLst"), {})
            raiz.append(lista_ext)
        lista_ext.insert(0, ext)
    # La edición usa la presentación nueva; los ids de forma no cambian.
    por_parte = {s.part: s for s in prs_a.slides}
    _propiedades_de_b(prs_a, prs_b)
    e.prs = prs_a
    e.originales = [por_parte.get(viejas.get(s.part), s) for s in e.originales]
    e.copias = {viejas[p]: n for p, n in e.copias.items() if p in viejas}
    # Remapea también las de nueva_diapositiva; sin ello, `todas()` no las vería.
    e.nuevas = {viejas[p]: n for p, n in e.nuevas.items() if p in viejas}
    e.movidas = set()
    e.seccion_de = {}
    for seccion in raiz.iter(_q("p14:section")):
        for sld in seccion.iter(_q("p14:sldId")):
            e.seccion_de[sld.get("id")] = seccion
    rd.personalizadas = personalizadas
    return _informe_de_diseno(rd, a, _nombre_de_plantilla(getattr(e, "origen", ""), ruta), len(actuales))


def _personalizadas_de_b(prs_a, prs_b, viejas):
    """custShowLst de B en la presentación nueva, cada p:sld con el r:id de su
    diapositiva rehecha. Devuelve los nombres que se conservaron.
    """
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    lista_b = prs_b.part._element.find(_q("p:custShowLst"))
    if lista_b is None:
        return []
    copia = copy.deepcopy(lista_b)
    for sld in list(copia.iter(_q("p:sld"))):
        rid = sld.get("{%s}id" % _NS_R)
        try:
            parte_n = viejas.get(prs_b.part.related_part(rid))
        except KeyError:
            parte_n = None
        if parte_n is None:
            sld.getparent().remove(sld)
        else:
            sld.set("{%s}id" % _NS_R, prs_a.part.relate_to(parte_n, RT.SLIDE))
    prs_a.part._element.insert_element_before(copia, "p:photoAlbum", "p:custDataLst", "p:kinsoku",
                                              "p:defaultTextStyle", "p:modifyVerifier", "p:extLst")
    return [x.get("name") or "?" for x in copia.findall(_q("p:custShow"))]


def _autores_de_b(prs_a, prs_b, memo):
    """Autores de los comentarios de B (authors.xml o commentAuthors.xml) en la
    presentación nueva. Los de A se van con sus diapositivas.
    """
    for rel in list(prs_b.part.rels.values()):
        if rel.is_external or rel.reltype.rsplit("/", 1)[-1] not in ("authors", "commentAuthors"):
            continue
        for rid_a, rel_a in list(prs_a.part.rels.items()):
            if rel_a.reltype == rel.reltype:
                prs_a.part.rels.pop(rid_a)
        _clonar_entre(rel.target_part, prs_a.part, prs_a.part.rels._next_rId, rel.reltype, memo)


def _reapuntar_comentarios(partes, nuevo_id):
    """Un comentario moderno nombra su diapositiva por el id del sldIdLst (pc:sldMk sldId); la nueva tiene otro."""
    for parte in partes:
        try:
            raiz = parte._element if getattr(parte, "_element", None) is not None else etree.fromstring(parte.blob)
            cambiado = False
            for mk in raiz.iter():
                if isinstance(mk.tag, str) and etree.QName(mk).localname == "sldMk" and mk.get("sldId") in nuevo_id:
                    mk.set("sldId", nuevo_id[mk.get("sldId")])
                    cambiado = True
            if cambiado and getattr(parte, "_element", None) is None:
                parte._blob = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", standalone=True)
        except Exception:
            continue


def _propiedades_de_b(prs_a, prs_b):
    """Devuelve las propiedades del documento de B (autor, título y fechas de core.xml) y el resumen
    de app.xml.
    """
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    try:
        core_a, core_b = prs_a.core_properties._element, prs_b.core_properties._element
        for h in list(core_a):
            core_a.remove(h)
        for h in core_b:
            core_a.append(copy.deepcopy(h))
    except Exception:
        pass
    try:
        app_b = prs_b.part.package.part_related_by(RT.EXTENDED_PROPERTIES)
        app_a = prs_a.part.package.part_related_by(RT.EXTENDED_PROPERTIES)
        if getattr(app_a, "_element", None) is None:
            app_a._blob = app_b.blob
    except Exception:
        pass


def _nombre_de_plantilla(origen, ruta):
    """Devuelve el nombre de la plantilla: el suyo si está junto al fichero editado, o la ruta
    entera si no, para distinguir homónimos.
    """
    try:
        junto = bool(origen) and os.path.normcase(os.path.dirname(os.path.abspath(origen))) == \
            os.path.normcase(os.path.dirname(os.path.abspath(ruta)))
    except Exception:
        junto = False
    return os.path.basename(ruta) if junto else os.path.abspath(ruta)


def _informe_de_diseno(rd, a, nombre, total):
    """`nombre`: el de la plantilla, o su ruta entera si no estaba junto a esta (`_nombre_de_plantilla`)."""
    mayor, menor = a.letras_tema
    letra_t = mayor if a.letra_titulos == "+mj-lt" else a.letra_titulos
    letra_c = menor if a.letra_texto == "+mn-lt" else a.letra_texto
    partes = ["diseño de «%s» aplicado a %d diapositiva%s: tema, patrón y diseños de A; letra %s (títulos) / %s "
              "(texto)" % (nombre, total, "" if total == 1 else "s", letra_t or "?", letra_c or "?")]
    if rd.escala:
        partes.append("tamaño de A (%s × %s cm): el contenido se reescaló" % (_cm(a.prs.slide_width),
                                                                             _cm(a.prs.slide_height)))
    if rd.mapa:
        partes.append("colores propios → paleta de A: " + ", ".join(
            "%s→%s" % (k, v) for k, v in list(rd.mapa.items())[:5]))
    if getattr(rd, "acentos", None):
        partes.append("A pinta sus colores a mano: los acentos de su tema pasan a %s (gráficos y tablas los "
                      "toman)" % ", ".join(rd.acentos[:4]))
    if a.usa_marcadores:
        partes.append("diseños: " + "; ".join("«%s» %s" % (n, ",".join(map(str, d)))
                                              for n, d in rd.disenos_usados.items()))
    else:
        partes.append("A no usa marcadores: títulos y textos van en las cajas, letras y colores con que A escribe "
                      "los suyos")
    marcas_patron = []
    for patron in a.prs.slide_masters:
        for contenedor in [patron] + list(patron.slide_layouts):
            for el in _formas_de_primer_nivel(contenedor._element):
                if _marcador_de(el) is None and _parece_marca_de_agua(el):
                    texto = _texto_de_forma(el).strip()
                    marcas_patron.append("«%s»" % texto if texto else "una imagen")
    if marcas_patron:
        partes.append("marca de agua de A en su patrón/diseños (%s): se hereda" % ", ".join(sorted(set(marcas_patron))[:3]))
    if rd.marcas:
        textos = sorted({_texto_de_forma(a.adornos[k]["el"]).strip() or "imagen" for k in a.adornos
                         if a.adornos[k]["marca"]})
        partes.append("marca de agua pintada en las diapositivas de A (%s): puesta en %d" % (
            ", ".join("«%s»" % t for t in textos[:2]), rd.marcas))
    piezas = [_nombre_de_pieza(a.adornos[k]) for k in rd.adornos_puestos if not a.adornos[k]["marca"]]
    if piezas:
        partes.append("piezas que A repite en sus diapositivas, puestas igual: %s" % ", ".join(piezas[:6]))
    if a.textos_no_copiados:
        partes.append("textos que A repite y NO copié (parecen su contenido de muestra; si eran diseño, ponlos con "
                      "un script): " + ", ".join("«%s»" % t for t in a.textos_no_copiados[:4]))
    pies = {"sldNum": "número de diapositiva", "dt": "fecha", "ftr": "pie"}
    en_a = ["%s (%d)" % (pies[t], rd.pies_b[t]) for t in _PIES_QUE_VIAJAN if rd.pies_b[t]]
    sueltos = ["%s (%d)" % (pies[t], rd.pies_b[t + "_suelto"]) for t in _PIES_QUE_VIAJAN if rd.pies_b[t + "_suelto"]]
    if en_a:
        partes.append("de B se quedan en el sitio que A les da: " + ", ".join(en_a))
    if sueltos:
        partes.append("A no tiene sitio para estos pies de B y quedan donde estaban, como cajas sueltas: "
                      + ", ".join(sueltos))
    if rd.comentarios:
        partes.append("comentarios de B conservados (%d diapositiva%s)" % (
            len(rd.comentarios), "" if len(rd.comentarios) == 1 else "s"))
    if getattr(rd, "personalizadas", None):
        partes.append("presentaciones personalizadas de B conservadas: " + ", ".join(
            "«%s»" % n for n in rd.personalizadas[:3]))
    if a.fondo["contenido"] or a.fondo["portada"]:
        partes.append("fondos de A: %s" % ", ".join(
            "%s %s" % (k, a.fondo_hex.get(k) or "") for k in ("portada", "contenido") if a.fondo[k]))
    if rd.quitados:
        partes.append("quité de B: " + ", ".join("%s (%d)" % (k, v) for k, v in rd.quitados.items()))
    if rd.texto_repetido_b:
        partes.append("B repite estos textos en varias diapositivas y los dejé (si eran su pie, bórralos con "
                      "borrar_forma): " + ", ".join("«%s»" % t for t in sorted(rd.texto_repetido_b)[:3]))
    if rd.grandes_b:
        partes.append("B repite en el mismo sitio y lo dejé por ser grande (contenido; si era su diseño, bórralo con "
                      "borrar_forma): " + ", ".join("%s en %d" % v for v in list(rd.grandes_b.values())[:3]))
    if rd.notas:
        partes.append("notas conservadas en %d" % rd.notas)
    texto = "; ".join(partes)
    if rd.avisos:
        texto += ". ⚠ " + " | ⚠ ".join(rd.avisos[:10]) + (" | y %d aviso(s) más" % (len(rd.avisos) - 10)
                                                          if len(rd.avisos) > 10 else "")
    return texto


def _ruta_junto_a(origen, valor):
    """Resuelve una ruta del agente: absoluta, junto a la presentación, o relativa a la carpeta de
    trabajo. Fuera de una carpeta de trabajo no sube; el error pide la ruta.
    """
    ruta = os.path.expanduser(str(valor).strip().strip('"'))
    if os.path.isabs(ruta):
        if os.path.isfile(ruta):
            return ruta
        raise _CambioInvalido("no existe «%s»" % valor)
    base = os.path.dirname(os.path.abspath(origen)) if origen else os.getcwd()
    activa = os.environ.get("ATLAS_WORKSPACE_DIR") or ""
    raices = [os.path.normcase(os.path.abspath(activa))] if activa.strip() else []
    candidatos, actual, techo = [os.path.join(base, ruta)], base, None
    while True:
        if os.path.normcase(actual) in raices or os.path.basename(actual).lower() in ("workspace", "missions"):
            techo = actual
            break
        arriba = os.path.dirname(actual)
        if arriba == actual:
            break
        actual = arriba
    if techo:
        actual = base
        while os.path.normcase(actual) != os.path.normcase(techo):
            actual = os.path.dirname(actual)
            candidatos.append(os.path.join(actual, ruta))
    if activa.strip():
        candidatos.append(os.path.join(os.path.abspath(activa), ruta))
    for candidato in candidatos:
        if os.path.isfile(candidato):
            return os.path.abspath(candidato)
    raise _CambioInvalido("no encuentro «%s» junto al fichero que se edita%s: dame su ruta (relativa a la carpeta de "
                          "ese fichero, o absoluta)" % (valor, " ni en las carpetas de arriba hasta «%s»" % techo
                                                         if techo else ""))


ACCIONES_PPTX = {
    "reemplazar": "buscar, por, en (opcional: \"d3\" una diapositiva, \"d3f5\" una forma, \"notas\", \"patron\" = "
                  "patrón y diseños, \"todo\"; sin `en`, todas las diapositivas con sus tablas, grupos, SmartArt "
                  "y títulos de gráfico). Conserva el formato de cada palabra.",
    "cambiar_texto": "forma (\"d3f5\"), texto: TODO el texto de la forma, un párrafo por línea (\\n); el párrafo n "
                     "conserva el formato del n que había y los nuevos copian el último.",
    "cambiar_celda": "forma (la tabla), fila, columna (desde 1), texto.",
    "cambiar_notas": "diapositiva, texto: las notas del orador (las crea si no había).",
    "duplicar_diapositiva": "diapositiva, a_posicion (opcional; por defecto justo detrás). Copia todo: fondo, "
                            "imágenes, enlaces, gráficos y SmartArt propios, y sus notas sin compartirlas.",
    "borrar_diapositiva": "diapositiva: una (3) o varias ([1, 2] o \"1-13\"). Limpia secciones, presentaciones "
                          "personalizadas y enlaces que saltaban a ella.",
    "nueva_diapositiva": "diseno (el nombre de uno de los diseños de abrir_documento); opcionales: textos "
                         "{\"0\": \"Título\", \"1\": \"Punto\\n  subpunto\\nOtro punto\"} por idx de marcador "
                         "(dos espacios delante = segundo nivel; **así** = negrita; sin textos, solo el diseño: un "
                         "cierre que su diseño ya trae), imagen (ruta, o {\"ruta\", \"marcador\", \"recortar\"}; "
                         "imagenes: lista), grafico {\"tipo\": barras|columnas|lineas|circular, \"categorias\", "
                         "\"series\": [{\"nombre\", \"valores\"}]}, a_posicion y notas. El diseño pone fondo, "
                         "logo, bandas, marca de agua, letras y viñetas; la imagen o el gráfico van a su hueco libre "
                         "o, si no hay, a la derecha del cuerpo (que se estrecha), sin deformarse; los marcadores sin "
                         "texto se quitan; la letra baja hasta que quepa (cuerpo ≥ 14, título ≥ 24) y se iguala "
                         "entre columnas. La respuesta da los ids de las nuevas. Con borrar_diapositiva de las de la "
                         "base: una presentación NUEVA con el diseño de esta, en la misma llamada.",
    "mover_diapositiva": "diapositiva, a_posicion (posición final, desde 1).",
    "ocultar_diapositiva": "diapositiva, ocultar (true por defecto; false la vuelve a mostrar).",
    "borrar_forma": "forma (\"d3f5\"; un grupo se quita entero). Para huecos de plantilla que sobran.",
    "mover_forma": "forma, y uno o varios de x, y, ancho, alto (cm de la diapositiva, como los enseña "
                   "abrir_documento). Para recolocar lo que queda al quitar o añadir piezas.",
    "duplicar_forma": "forma, x e y opcionales (cm; sin ellos va justo debajo). Otra pieza igual en la misma "
                      "diapositiva (tarjeta, círculo, cuadro de texto); su id nuevo sale en la respuesta.",
    "poner_tabla": "diapositiva, encabezado [..], filas [[..], ..]; opcionales x, y, ancho, alto (cm). Una tabla con la "
                   "cabecera del color del tema, letra del tema y anchos según el contenido; sin medidas, el editor le "
                   "busca sitio. En nueva_diapositiva va como «tabla» (o «tablas»).",
    "poner_imagen": "diapositiva, ruta (junto a la presentación o con su ruta). Sin más, el editor le busca sitio "
                    "en esa diapositiva (la columna libre de la derecha o la banda de abajo; si no hay, estrecha la "
                    "tabla y la pone al lado). Con x, y (cm) y ancho o alto, donde digas (los dos recortan para "
                    "llenar, salvo recortar false). La respuesta da su id y dónde quedó.",
    "cambiar_imagen": "forma (una imagen, \"d3f7\"), ruta: otra imagen en su misma caja y capa, sin deformarla "
                      "(recortada para llenar; recortar false la mete entera). Para rellenar una diapositiva "
                      "duplicada de Canva o Google Slides.",
    "poner_texto": "diapositiva, texto (párrafos con \\n; **negrita**); opcionales como (\"d3f5\": copia el formato de "
                   "esa forma), tamano (pt), x, y, ancho, alto (cm; sin ellos busca hueco). Un cuadro de texto NUEVO; "
                   "la respuesta da su id.",
    "estilo_texto": "forma; y lo que cambie: tamano (pt), negrita, cursiva, subrayado (true/false), color (hex), "
                    "letra (tipo), alinear (izquierda|centro|derecha|justificado); parrafo (opcional) para uno solo.",
    "cambiar_diseno": "diapositiva, diseno (nombre de abrir_documento): otro diseño para una diapositiva que ya "
                      "existe; su contenido se queda donde está.",
    "cambiar_fondo": "diapositiva y color (hex) o imagen (ruta): el fondo de esa diapositiva.",
    "ordenar_forma": "forma, orden (frente|atras|adelante|detras): capas.",
    "cambiar_datos_grafico": "forma (el gráfico), categorias [..], series [{\"nombre\": .., \"valores\": [..]}] "
                             "(mismo número de valores que de categorías). Rehace también su libro de datos.",
    "aplicar_diseno_de": "plantilla (la .pptx o .potx cuyo diseño se aplica; junto a esta o con su ruta). Esta "
                         "conserva textos, tablas, imágenes, gráficos, notas, ocultas e ids de forma, y toma de la "
                         "otra tema, patrón y diseños, fondos, letras, paleta, y su marca de agua y logo (del patrón "
                         "o pintados en cada diapositiva). Ponlo el primero; avisa de lo que no cabe o queda encima "
                         "de una pieza de la otra.",
}

_FUNCIONES_PPTX = {
    "reemplazar": _accion_reemplazar,
    "cambiar_texto": _accion_cambiar_texto,
    "cambiar_celda": _accion_cambiar_celda,
    "cambiar_notas": _accion_cambiar_notas,
    "duplicar_diapositiva": _accion_duplicar,
    "borrar_diapositiva": _accion_borrar,
    "nueva_diapositiva": _accion_nueva_diapositiva,
    "mover_diapositiva": _accion_mover,
    "ocultar_diapositiva": _accion_ocultar,
    "borrar_forma": _accion_borrar_forma,
    "mover_forma": _accion_mover_forma,
    "duplicar_forma": _accion_duplicar_forma,
    "poner_imagen": _accion_poner_imagen,
    "poner_tabla": _accion_poner_tabla,
    "poner_texto": _accion_poner_texto,
    "estilo_texto": _accion_estilo_texto,
    "cambiar_diseno": _accion_cambiar_diseno,
    "cambiar_fondo": _accion_cambiar_fondo,
    "ordenar_forma": _accion_ordenar_forma,
    "cambiar_imagen": _accion_cambiar_imagen,
    "cambiar_datos_grafico": _accion_datos_grafico,
    "aplicar_diseno_de": _accion_aplicar_diseno,
}
_ALIAS_PPTX = {"duplicar": "duplicar_diapositiva", "borrar": "borrar_diapositiva", "mover": "mover_diapositiva",
               "ocultar": "ocultar_diapositiva", "notas": "cambiar_notas", "cambiar_parrafo": "cambiar_texto",
               "quitar_forma": "borrar_forma", "eliminar_diapositiva": "borrar_diapositiva",
               "datos_grafico": "cambiar_datos_grafico", "redimensionar_forma": "mover_forma",
               "copiar_forma": "duplicar_forma", "aplicar_diseño_de": "aplicar_diseno_de",
               "aplicar_diseno": "aplicar_diseno_de", "aplicar_plantilla": "aplicar_diseno_de",
               "redisenar": "aplicar_diseno_de",
               "nueva": "nueva_diapositiva", "anadir_diapositiva": "nueva_diapositiva",
               "anadir_texto": "poner_texto", "añadir_texto": "poner_texto", "agregar_texto": "poner_texto",
               "nuevo_texto": "poner_texto", "cuadro_de_texto": "poner_texto", "formato_texto": "estilo_texto",
               "cambiar_letra": "estilo_texto", "letra": "estilo_texto", "cambiar_layout": "cambiar_diseno",
               "cambiar_diseño": "cambiar_diseno", "fondo": "cambiar_fondo", "traer_al_frente": "ordenar_forma",
               "enviar_atras": "ordenar_forma", "capa": "ordenar_forma",
               "insertar_imagen": "poner_imagen", "anadir_imagen": "poner_imagen", "añadir_imagen": "poner_imagen",
               "insertar_tabla": "poner_tabla", "anadir_tabla": "poner_tabla", "añadir_tabla": "poner_tabla",
               "nueva_tabla": "poner_tabla", "crear_tabla": "poner_tabla",
               "agregar_imagen": "poner_imagen", "reemplazar_imagen": "cambiar_imagen",
               "sustituir_imagen": "cambiar_imagen",
               "añadir_diapositiva": "nueva_diapositiva", "agregar_diapositiva": "nueva_diapositiva",
               "crear_diapositiva": "nueva_diapositiva", "borrar_diapositivas": "borrar_diapositiva"}


def _accion_deducida(c):
    """La acción que piden los campos de un cambio que no la dice, o "" si es ambiguo."""
    claves = set(c)
    if "forma" in claves and claves & {"x", "y", "ancho", "alto"} and "texto" not in claves and "ruta" not in claves:
        return "mover_forma"
    if "forma" in claves and "texto" in claves and "fila" not in claves:
        return "cambiar_texto"
    if "forma" in claves and claves & {"tamano", "tamaño", "negrita", "cursiva", "color", "letra", "alinear"}:
        return "estilo_texto"
    if "forma" in claves and "orden" in claves:
        return "ordenar_forma"
    if "diapositiva" in claves and "texto" in claves:
        return "poner_texto"
    if "diapositiva" in claves and ("filas" in claves or "encabezado" in claves) and "forma" not in claves:
        return "poner_tabla"
    if "diapositiva" in claves and ("diseno" in claves or "diseño" in claves):
        return "cambiar_diseno"
    if "diapositiva" in claves and "color" in claves:
        return "cambiar_fondo"
    if "forma" in claves and {"fila", "columna", "texto"} <= claves:
        return "cambiar_celda"
    if "forma" in claves and "ruta" in claves:
        return "cambiar_imagen"
    if "diapositiva" in claves and "ruta" in claves:
        return "poner_imagen"
    if "diseno" in claves or "diseño" in claves:
        return "nueva_diapositiva"
    if "plantilla" in claves:
        return "aplicar_diseno_de"
    if {"buscar", "por"} <= claves:
        return "reemplazar"
    return ""


def _guardar_aparte(guardar, destino):
    """Escribe en un temporal junto a `destino` y lo renombra: un fallo a medias no deja un fichero
    roto.
    """
    carpeta = os.path.dirname(os.path.abspath(destino))
    os.makedirs(carpeta, exist_ok=True)
    temporal = os.path.join(carpeta, ".~%s.tmp" % os.path.basename(destino))
    try:
        guardar(temporal)
        os.replace(temporal, destino)
    finally:
        if os.path.exists(temporal):
            os.remove(temporal)


# Revisión del acabado: la exportación a imagen no pinta los marcadores vacíos.
# PowerPoint sí los muestra encima del contenido.

_TOPE_DE_HALLAZGOS = 14
# Por debajo de este tamaño un texto de diapositiva no se lee en pantalla.
_LETRA_ILEGIBLE = 12
# Un texto de cuerpo (40 caracteres o más) no baja de esta letra: la misma regla que
# `_LETRA_MINIMA`.
_LETRA_DE_CUERPO, _LARGO_DE_CUERPO = 14, 40
# Una caja de texto más estrecha que esto (cm) pinta el texto en columna, letra a letra.
_ANCHO_MINIMO_CM = 1.5
# Cuánto puede moverse el título de donde lo pone el diseño (cm) antes de avisar.
_TITULO_MOVIDO_CM = 2.0
# Una imagen con los dos lados por debajo de esto (cm) es un icono del diseño y no cuenta como
# imagen pisada.
_LADO_DE_ICONO_CM = 2.0


def _marcador_vacio(forma):
    """Marcador sin contenido (PowerPoint muestra «Haga clic para agregar…»)."""
    if not getattr(forma, "is_placeholder", False) or _tipo_marcador(forma) in _MARCADORES_DE_PIE:
        return False
    if forma._element.tag != _q("p:sp"):
        return False          # una imagen, tabla o gráfico ya puestos en su hueco
    try:
        return not forma.text_frame.text.strip()
    except Exception:
        return True


def _letras_puestas(elemento):
    """Tipos de letra puestos a mano en una forma, sin los del tema («+mj-lt»)."""
    return {t for t in _xp(elemento, ".//a:rPr/a:latin/@typeface | .//a:defRPr/a:latin/@typeface"
                                      " | .//a:endParaRPr/a:latin/@typeface") if t and not t.startswith("+")}


def _menor_letra(elemento):
    tamanos = [int(v) / 100 for v in _xp(elemento, ".//a:rPr/@sz | .//a:pPr/a:defRPr/@sz") if str(v).isdigit()]
    return min(tamanos) if tamanos else None


def presentacion_sin_marcadores(ruta: str, solo=None) -> bool:
    """Indica si el diseño no tiene marcadores de texto con contenido (Canva, Gamma, Google Slides,
    `aplicar_diseno_de`): hay que editar con mover_forma, cambiar_texto, poner_imagen y
    borrar_forma. Nunca lanza.
    """
    de_texto = ("TITLE", "CENTER_TITLE", "VERTICAL_TITLE", "SUBTITLE", "BODY", "OBJECT", "VERTICAL_BODY",
                "VERTICAL_OBJECT")
    try:
        prs = Presentation(ruta)
        sueltas = miradas = 0
        for n, slide in enumerate(prs.slides, 1):
            if solo is not None and n not in solo:
                continue
            miradas += 1
            if not any(_tipo_marcador(ph) in de_texto for ph in slide.slide_layout.placeholders):
                sueltas += 1
        return miradas > 0 and sueltas * 2 > miradas
    except Exception:
        return False


def _hallazgos_del_acabado(prs, solo=None):
    """Devuelve los hallazgos como dicts: n, f (id de forma o None), tipo, msg y los datos para
    compararlos con el original.
    """
    hallazgos = []

    def anotar(tipo, n, f, msg, **extra):
        d = {"tipo": tipo, "n": n, "f": f, "msg": msg}
        d.update(extra)
        hallazgos.append(d)

    titulo_tema, texto_tema = _letras_del_tema(prs)
    del_tema = {t for t in (titulo_tema, texto_tema) if t}
    try:
        cuerpo_del_diseno = _sz_de_lista(prs.slide_master._element.find(
            "%s/%s" % (_q("p:txStyles"), _q("p:bodyStyle"))))
    except Exception:
        cuerpo_del_diseno = None
    ancho_d, alto_d = prs.slide_width or 0, prs.slide_height or 0
    for n, slide in enumerate(prs.slides, 1):
        if solo is not None and n not in solo:
            continue
        formas = list(slide.shapes)
        vacios = [f for f in formas if _marcador_vacio(f)]
        cuadros = [f for f in formas if not f.is_placeholder and getattr(f, "has_text_frame", False)
                   and f.text_frame.text.strip()]
        titulo_vacio = [f for f in vacios if "TITLE" in _tipo_marcador(f) and _tipo_marcador(f) != "SUBTITLE"]
        con_titulo = any("TITLE" in _tipo_marcador(f) and _tipo_marcador(f) != "SUBTITLE" and not _marcador_vacio(f)
                         for f in formas if f.is_placeholder)
        tenia_titulo = any("TITLE" in _tipo_marcador(ph) and _tipo_marcador(ph) != "SUBTITLE"
                           for ph in slide.slide_layout.placeholders)
        if cuadros and not con_titulo and tenia_titulo:
            anotar("titulo_fuera", n, cuadros[0].shape_id,
                   "d%d: el título no va en el marcador del título del diseño%s sino en un cuadro propio "
                   "(d%df%s): no toma la letra, el tamaño ni el sitio del diseño" % (
                       n, " (que quedó VACÍO: en PowerPoint se ve «Haga clic para agregar título»)"
                       if titulo_vacio else "", n, cuadros[0].shape_id),
                   texto=cuadros[0].text_frame.text.strip())
            vacios = [f for f in vacios if f not in titulo_vacio]
        for f in vacios:
            anotar("vacio", n, f.shape_id, "d%df%s: %s vacío; en PowerPoint se ve «Haga clic para agregar…» encima "
                   "de lo demás" % (n, f.shape_id, _NOMBRES_MARCADOR.get(_tipo_marcador(f), "marcador")))
        menor, donde, ajenas, de_cuerpo = None, None, set(), None
        for f in formas:
            if not getattr(f, "has_text_frame", False) or len(f.text_frame.text.strip()) < 8:
                continue
            texto = f.text_frame.text.strip()
            caja = (f.width, f.height)
            if f.width is not None and f.width < _ANCHO_MINIMO_CM * EMU_POR_CM:
                anotar("caja_estrecha", n, f.shape_id, "d%df%s: caja de %s cm de ancho: el texto sale en columna, "
                       "letra a letra" % (n, f.shape_id, _cm(f.width)), texto=texto, caja=caja)
            if len(texto) < 15:
                continue
            letra = _menor_letra(f._element)
            if letra is not None and (menor is None or letra < menor):
                menor, donde = letra, f.shape_id
            if (letra is not None and letra < _LETRA_DE_CUERPO and len(texto) >= _LARGO_DE_CUERPO
                    and (de_cuerpo is None or letra < de_cuerpo[0])):
                de_cuerpo = (letra, f.shape_id)
            # La letra ajena al diseño solo cuenta si el diseño tiene marcadores; una presentación
            # sin base la elige a propósito.
            if del_tema and tenia_titulo:
                ajenas |= _letras_puestas(f._element) - del_tema
            aviso = _aviso_no_cabe(f, prs)
            if aviso:
                anotar("no_cabe", n, f.shape_id, "d%df%s: %s" % (n, f.shape_id, aviso), texto=texto, caja=caja)
        if menor is not None and menor < _LETRA_ILEGIBLE:
            anotar("letra_pequena", n, donde, "d%d: letra de %g pt (d%df%s): en pantalla no se lee; el cuerpo no "
                   "baja de 14" % (n, menor, n, donde), letra=menor)
        elif de_cuerpo is not None:
            anotar("letra_pequena", n, de_cuerpo[1], "d%d: el texto de cuerpo va a %g pt (d%df%s); no baja de 14%s" % (
                n, de_cuerpo[0], n, de_cuerpo[1],
                (" y en el diseño va a %g" % cuerpo_del_diseno) if cuerpo_del_diseno else ""), letra=de_cuerpo[0])
        for f in formas:
            if not f.is_placeholder or "TITLE" not in _tipo_marcador(f) or _tipo_marcador(f) == "SUBTITLE" \
                    or _marcador_vacio(f) or f._element.spPr.find(_q("a:xfrm")) is None:
                continue
            base = next((ph for ph in slide.slide_layout.placeholders
                         if ph.placeholder_format.idx == f.placeholder_format.idx), None)
            if base is None or None in (base.left, base.top, base.width, f.left, f.top, f.width):
                continue
            tope = _TITULO_MOVIDO_CM * EMU_POR_CM
            if f.top < base.top and f.top <= alto_d * 0.15 and f.width >= base.width * 0.6:
                continue  # subido a la cabecera a propósito, no es un fallo
            if abs(f.left - base.left) > tope or abs(f.top - base.top) > tope or f.width < base.width * 0.6:
                anotar("titulo_movido", n, f.shape_id,
                       "d%d: el título no está donde lo pone el diseño: de (%s; %s) %s cm de ancho a (%s; %s) %s cm" % (
                           n, _cm(base.left), _cm(base.top), _cm(base.width), _cm(f.left), _cm(f.top), _cm(f.width)),
                       sitio=(f.left, f.top, f.width))
        if ajenas:
            anotar("ajena", n, None, "", fuentes=ajenas, tema=(titulo_tema, texto_tema))
        cajas = []
        for f in formas:
            if None in (f.left, f.top, f.width, f.height):
                continue
            ancho_f = _ancho_de_tabla(f) if _es_tabla(f) else f.width
            caja = (f.left, f.top, ancho_f, f.height)
            if ancho_d and alto_d and (f.left < -ancho_d * 0.01 or f.top < -alto_d * 0.01
                                       or f.left + ancho_f > ancho_d * 1.01 or f.top + f.height > alto_d * 1.01):
                anotar("se_sale", n, f.shape_id, "d%df%s: se sale de la diapositiva" % (n, f.shape_id), caja=caja)
            cajas.append((f, caja))
        icono = _LADO_DE_ICONO_CM * EMU_POR_CM
        imagenes = [(f, c_) for f, c_ in cajas if f._element.tag == _q("p:pic")
                    and c_[2] * c_[3] < ancho_d * alto_d * 0.8          # una imagen de fondo no cuenta
                    and not (c_[2] < icono and c_[3] < icono)]            # ni un icono
        vistos = {}
        for marco, rid in _marcos_de_grafico(slide._element):
            cnv = marco.find(".//" + _q("p:cNvPr"))
            fid = cnv.get("id") if cnv is not None else "?"
            if rid in vistos:
                anotar("grafico_compartido", n, fid, "d%d: los gráficos d%df%s y d%df%s son el MISMO gráfico (una copia "
                       "hecha con deepcopy): PowerPoint no abre el fichero y cambiar uno cambia el otro; hazlos con "
                       "nueva_diapositiva («graficos») o duplicar_forma del editor" % (n, n, vistos[rid], n, fid))
            else:
                vistos[rid] = fid
        for f in formas:
            if getattr(f, "has_chart", False) and f.has_chart and 0 < f.width < _GRAFICO_MINIMO_CM * EMU_POR_CM:
                anotar("grafico_estrecho", n, f.shape_id, "d%d: el gráfico d%df%s mide %s cm de ancho: no se lee "
                       "(mínimo %g); dale un hueco libre del diseño" % (n, n, f.shape_id, _cm(f.width), _GRAFICO_MINIMO_CM),
                       caja=(f.left, f.top, f.width, f.height))
        for f, c_ in cajas:
            con_texto = getattr(f, "has_text_frame", False) and f.text_frame.text.strip()
            es_tabla = getattr(f, "has_table", False) and f.has_table
            if not con_texto and not es_tabla:
                continue
            for im, ci in imagenes:
                if _solape(c_, ci) > 0.15:
                    anotar("pisa", n, f.shape_id, "d%d: %s d%df%s y la imagen d%df%s se pisan" % (
                        n, "la tabla" if es_tabla else "el texto", n, f.shape_id, n, im.shape_id),
                           caja=c_, otra=im.shape_id)
                    break
    return hallazgos


def _lo_que_traia_el_original(prs):
    """Estado de partida por diapositiva: si su diseño tiene marcador de título y, por forma, texto,
    letra menor, caja, posición y letras a mano.
    """
    datos = {}
    for n, slide in enumerate(prs.slides, 1):
        formas = {}
        for f in slide.shapes:
            try:
                formas[f.shape_id] = {
                    "texto": f.text_frame.text.strip() if getattr(f, "has_text_frame", False) else "",
                    "letra": _menor_letra(f._element) if getattr(f, "has_text_frame", False) else None,
                    "caja": (f.width, f.height), "sitio": (f.left, f.top, f.width),
                    "fuentes": _letras_puestas(f._element) if getattr(f, "has_text_frame", False) else set(),
                    "caja4": (f.left, f.top, f.width, f.height),
                }
            except Exception:
                continue
        datos[n] = {"titulo_en_diseno": any("TITLE" in _tipo_marcador(ph) and _tipo_marcador(ph) != "SUBTITLE"
                                            for ph in slide.slide_layout.placeholders), "formas": formas}
    return datos


def _es_del_original(h, original):
    """Indica si un hallazgo ya estaba en el original."""
    d = original.get(h["n"])
    if d is None:
        return False
    f = d["formas"].get(h["f"]) if h.get("f") is not None else None
    tipo = h["tipo"]
    if tipo == "titulo_fuera":
        # Sin marcador de título en el diseño (Canva, Gamma), el título en cuadro es del original.
        return not d["titulo_en_diseno"] or (f is not None and f["texto"] == h.get("texto"))
    if tipo == "letra_pequena":
        return f is not None and f["letra"] is not None and f["letra"] <= h.get("letra", 0)
    if tipo in ("caja_estrecha", "no_cabe"):
        return f is not None and f["texto"] == h.get("texto") and f["caja"] == h.get("caja")
    if tipo == "se_sale":
        return f is not None and f["caja4"] == h.get("caja")
    if tipo == "pisa":
        otra = d["formas"].get(h.get("otra"))
        return f is not None and otra is not None and f["caja4"] == h.get("caja")
    if tipo == "titulo_movido":
        return f is not None and f["sitio"] == h.get("sitio")
    if tipo == "grafico_estrecho":
        return f is not None and f["caja4"] == h.get("caja")
    return False


def revisar_acabado_pptx(ruta: str, solo=None, original=None, pedidos=None) -> list:
    """Devuelve los fallos que PowerPoint muestra y una imagen no enseña, como ["d3: …"]. Nunca
    lanza.

    `original` salta lo que ya traía; `pedidos` lo fijado con `estilo_texto`.
    """
    try:
        prs = Presentation(ruta)
    except Exception as ex:
        return ["no pude abrirla para revisarla: %s" % ex]
    try:
        hallazgos = _hallazgos_del_acabado(prs, solo)
    except Exception as ex:
        return ["no pude revisarla: %s: %s" % (type(ex).__name__, ex)]
    try:
        estructura = _problemas_de_estructura(prs)
    except Exception:
        estructura = []
    pedidos = {tuple(x) for x in (pedidos or ())}
    letras_pedidas = {}
    if pedidos:
        for n_, slide in enumerate(prs.slides, 1):
            for f_ in slide.shapes:
                if (n_, f_.shape_id) in pedidos and getattr(f_, "has_text_frame", False):
                    letras_pedidas.setdefault(n_, set()).update(_letras_puestas(f_._element))
        hallazgos = [h for h in hallazgos if not (h["tipo"] in ("letra_pequena", "titulo_movido") and (h["n"], h["f"]) in pedidos)]
    traia = None
    if original and os.path.isfile(str(original)) and not _documentos().mismo_fichero(original, ruta):
        try:
            traia = _lo_que_traia_el_original(Presentation(original))
        except Exception:
            traia = None
    salida = list(estructura)  # lo estructural siempre cuenta: no abre o pide reparar
    for h in hallazgos:
        if h["tipo"] == "ajena":
            fuentes = set(h["fuentes"]) - letras_pedidas.get(h["n"], set())
            if traia is not None and h["n"] in traia:
                for f in traia[h["n"]]["formas"].values():
                    fuentes -= f["fuentes"]
            if not fuentes:
                continue
            titulo_tema, texto_tema = h["tema"]
            salida.append("d%d: letra %s puesta a mano; el diseño usa %s" % (
                h["n"], ", ".join("«%s»" % a for a in sorted(fuentes)),
                " para títulos y ".join("«%s»" % t for t in (titulo_tema, texto_tema) if t)
                + (" para el texto" if texto_tema and titulo_tema else "")))
            continue
        if traia is not None and _es_del_original(h, traia):
            continue
        salida.append(h["msg"])
    if len(salida) > _TOPE_DE_HALLAZGOS:
        salida = salida[:_TOPE_DE_HALLAZGOS] + ["y %d más del mismo estilo" % (len(salida) - _TOPE_DE_HALLAZGOS)]
    return salida


def quitar_marcadores_vacios(ruta: str) -> int:
    """Quita los marcadores vacíos de las diapositivas, guarda y devuelve cuántos. Nunca lanza.

    PowerPoint los muestra encima del contenido aunque no se vean. No toca el diseño ni el
    patrón.
    """
    try:
        prs = Presentation(ruta)
        quitados = 0
        for slide in prs.slides:
            for forma in list(slide.shapes):
                if _marcador_vacio(forma):
                    forma._element.getparent().remove(forma._element)
                    quitados += 1
        if quitados:
            _guardar_aparte(prs.save, ruta)
        return quitados
    except Exception:
        return 0



def editar_pptx(origen: str, destino: str, cambios: list) -> dict:
    """Aplica `cambios` a una copia de `origen` y la guarda en `destino`.

    Cada cambio tiene su propio try. `destino` solo se escribe si alguno se aplicó; nunca se
    escribe sobre `origen`.
    """
    informe = {"aplicados": [], "fallidos": [], "guardado": False}
    if os.path.normcase(os.path.abspath(origen)) == os.path.normcase(os.path.abspath(destino)):
        informe["fallidos"].append("el destino no puede ser el mismo fichero que el original")
        return informe
    if isinstance(cambios, dict):
        cambios = [cambios]
    if not isinstance(cambios, list) or not cambios:
        informe["fallidos"].append("«cambios» tiene que ser una lista de cambios: [{\"accion\": ...}, ...]")
        return informe
    try:
        e = _EdicionPptx(Presentation(origen))
        e.ruta = origen  # Ruta para localizar el logo del fondo por píxeles.
    except Exception as ex:
        informe["fallidos"].append("no pude abrir la presentación (¿dañada, con contraseña o no es .pptx?): %s" % ex)
        return informe
    e.origen = origen  # aplicar_diseno_de busca la otra presentación junto a esta
    for i, c in enumerate(cambios, 1):
        accion = str((c or {}).get("accion") or "").strip().lower() if isinstance(c, dict) else ""
        if not accion and isinstance(c, dict):
            accion = _accion_deducida(c)
        accion = _ALIAS_PPTX.get(accion, accion)
        funcion = _FUNCIONES_PPTX.get(accion)
        try:
            if funcion is None:
                raise _CambioInvalido("acción desconocida «%s»; en PowerPoint: %s" % (accion, ", ".join(ACCIONES_PPTX)))
            informe["aplicados"].append("cambio %d (%s): %s" % (i, accion, funcion(e, c)))
        except _CambioInvalido as ex:
            informe["fallidos"].append("cambio %d (%s): %s" % (i, accion or "sin acción", ex))
        except Exception as ex:
            informe["fallidos"].append("cambio %d (%s): falló sin aplicarse del todo (%s: %s)" % (
                i, accion, type(ex).__name__, ex))
    if informe["aplicados"] and not len(e.lista):
        informe["fallidos"].append("no quedó ninguna diapositiva, así que no guardé nada: para una presentación "
                                   "nueva con este diseño, añade las suyas con nueva_diapositiva en la misma llamada")
    elif informe["aplicados"]:
        # Ids de las diapositivas nuevas, para cambiar_texto.
        # Se toman al final, con todos los cambios hechos.
        nuevas, numeros = [], []
        for n, s_ in enumerate(e.prs.slides, 1):
            if s_.part in e.nuevas:
                numeros.append(n)
                formas = ", ".join("%s d%df%s" % (_NOMBRES_MARCADOR.get(_tipo_marcador(ph), "marcador"), n, ph.shape_id)
                                   for ph in s_.placeholders)
                nuevas.append("d%d «%s»%s" % (n, s_.slide_layout.name, (": " + formas) if formas else ""))
        try:
            for nota in _separar_graficos_compartidos(e.prs) + _reparar_estructura(e.prs):
                informe["aplicados"].append("arreglo: " + nota)
            _rehacer_secciones(e)
            e.prs.part.rename_slide_parts([s.rId for s in e.lista])
            _guardar_aparte(e.prs.save, destino)
            informe["guardado"] = True
            if getattr(e, "pedidos_por_parte", None):
                # Los números se toman al final, cuando ya se han borrado las diapositivas de la
                # base.
                informe["estilos_pedidos"] = sorted((n_, fid) for n_, s_ in enumerate(e.prs.slides, 1)
                                                    for parte, fid in e.pedidos_por_parte if s_.part is parte)
            if nuevas:
                informe["numeros_nuevas"] = numeros
                informe["nuevas"] = ("Las diapositivas nuevas quedan así (ids para cambiar_texto o mover_forma sobre "
                                     "esta versión): " + "; ".join(nuevas))
        except Exception as ex:
            informe["fallidos"].append("no pude guardar «%s»: %s" % (destino, ex))
    return informe


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--paleta":
        # `python generador_pptx.py --paleta captura.png [n]`: los colores de una imagen, para recrear su diseño.
        print(json.dumps(paleta_de_imagen(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 6),
                         ensure_ascii=False))
        return
    parser = argparse.ArgumentParser(
        description="Generador autónomo de presentaciones PowerPoint (.pptx) de alto impacto visual (Soporta YAML, JSON, Markdown y Texto)."
    )
    parser.add_argument("input_file", help="Ruta al archivo (.yaml, .json, .md, .txt) con el contenido de la presentación")
    parser.add_argument("output_pptx", nargs="?", help="Ruta de salida para el archivo .pptx (opcional)")
    parser.add_argument("--tema", default="dark_bento", help="Tema visual (dark_bento, canva_creative, corporate_executive, neon_cyberpunk, minimal_editorial, vibrant_roadmap)")
    args = parser.parse_args()

    try:
        output = compile_yaml_to_pptx(args.input_file, args.output_pptx)
        size = os.path.getsize(output)
        print(f"✅ [OK] Presentación PowerPoint generada exitosamente: {output} ({size / 1024:.1f} KB)")
        try:
            if sys.platform == "win32":
                try:
                    os.startfile(output)
                except Exception:
                    os.system(f'start "" "{output}"')
            elif sys.platform == "darwin":
                import subprocess
                subprocess.run(["open", output], check=False)
            else:
                import subprocess
                subprocess.run(["xdg-open", output], check=False)
        except Exception:
            pass
        sys.exit(0)
    except Exception as e:
        import traceback
        print(f"❌ [ERROR] Falló la compilación de la presentación: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()


