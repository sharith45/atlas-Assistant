"""Poda y colapsa el DOM para cada agente, conservando el contenido útil y los elementos interactivos."""

import re
import logging

logger = logging.getLogger("DOMPruner")

# Separador que dom.py pone delante de cada vídeo: `--- [VIDEO 3 ] ---`.
_SEPARADOR_DE_VIDEO = re.compile(r'^---\s*\[\s*VIDEO\s+\d+')

# La URL del tramo `| URL: https://...` acaba en el primer espacio.
# Cortar hasta la barra siguiente se llevaría el estado de después.
_TRAMO_URL = re.compile(r'\s*\|\s*URL:\s*\S+')


def _cola(linea: str, desde: int) -> str:
    """Estado de un elemento tras su etiqueta: `[YA ESCRITO: '…']`, `[VACÍO · OBLIGATORIO]`,
    `[SIN MARCAR]`, `[SELECCIONADO]`, y el formulario (`Form: login`). No se recorta.
    """
    cola = _TRAMO_URL.sub("", linea[desde:]).strip()
    return f" {cola}" if cola else ""

class DOMPruner:
    """Podado semántico del DOM, adaptado al rol de cada agente."""
    
    @staticmethod
    def prune_for_searcher(dom: str) -> str:
        """Poda y colapsa el DOM para el agente de búsqueda: agrupa formularios y barras
        de navegación, pero conserva íntegros párrafos, índices, artículos y tablas,
        y los enlaces e IDs interactivos.
        """
        if not dom:
            return ""
            
        lines = [line.strip() for line in dom.split("\n")]
        pruned_lines = []
        
        sections = []
        current_sec_title = "GENERAL"
        current_sec_lines = []
        
        for line in lines:
            if line.startswith("### ") or line.startswith("# ") or line.startswith("--- ⬇️"):
                if current_sec_lines:
                    sections.append((current_sec_title, current_sec_lines))
                current_sec_title = line
                current_sec_lines = []
            else:
                if line:
                    current_sec_lines.append(line)
                    
        if current_sec_lines:
            sections.append((current_sec_title, current_sec_lines))
            
        for sec_title, sec_lines in sections:
            pruned_lines.append(sec_title)
            
            i = 0
            n = len(sec_lines)
            while i < n:
                line = sec_lines[i]
                
                # El separador de cada vídeo (YouTube) se conserva. Los elementos del vídeo no se
                # agrupan:
                # el último se tragaría lo que venga después.
                if _SEPARADOR_DE_VIDEO.match(line):
                    pruned_lines.append(line)
                    i += 1
                    continue
                
                # Campos de formulario y controles.
                if line.startswith("ID: ") and ("CAMPO EDITABLE" in line or "ÁREA DE TEXTO" in line or "Selector" in line):
                    form_elements = []
                    while i < n and sec_lines[i].startswith("ID: ") and any(x in sec_lines[i] for x in ["CAMPO EDITABLE", "ÁREA DE TEXTO", "Selector", "BOTÓN", "Botón", "Checkbox", "Radio", "ENLACE"]):
                        fl = sec_lines[i]
                        id_m = re.match(r'ID:\s*(\d+)\s*\|', fl)
                        el_id = id_m.group(1) if id_m else "?"
                        
                        type_m = re.search(r'\|\s*([^:]+):', fl)
                        el_type = type_m.group(1).strip() if type_m else "Interactivo"
                        el_type = el_type.replace("⌨️ ", "").replace("🔘 ", "").replace("☑️ ", "").replace("🔗 ", "").replace("🖊️ ", "")
                        
                        label_m = re.search(r'[^:]+:\s*"([^"]+)"', fl)
                        el_label = label_m.group(1).strip() if label_m else "Campo"
                        el_label = re.sub(r'^\[____\]\s*', '', el_label)
                        el_label = re.sub(r'^\[\s*\]\s*', '', el_label)
                        el_label = re.sub(r'^\(\s*\)\s*', '', el_label)
                        el_label = re.sub(r':\s*$', '', el_label)
                        
                        cola = _cola(fl, label_m.end()) if label_m else ""
                        form_elements.append(f"{el_type} \"{el_label}\" [ID: {el_id}]{cola}")
                        i += 1
                        
                    if form_elements:
                        if len(form_elements) >= 2:
                            pruned_lines.append(f"📝 FORMULARIO/CONTROLES: " + " | ".join(form_elements))
                        else:
                            pruned_lines.append(f"📝 {form_elements[0]}")
                        continue
                
                # Grupos de navegación y pestañas.
                if line.startswith("ID: ") and ("🔗 ENLACE" in line or "PESTAÑA" in line or "Botón (Link)" in line):
                    nav_items = []
                    while i < n and sec_lines[i].startswith("ID: ") and any(x in sec_lines[i] for x in ["🔗 ENLACE", "PESTAÑA", "Botón (Link)", "🔘 BOTÓN", "Botón"]):
                        if any(w in sec_lines[i] for w in ["Menú de acciones", "Interactivo sin etiqueta", "Borrar búsqueda"]):
                            i += 1
                            continue
                            
                        fl = sec_lines[i]
                        id_m = re.match(r'ID:\s*(\d+)\s*\|', fl)
                        el_id = id_m.group(1) if id_m else "?"
                        
                        label_m = re.search(r'[^:]+:\s*"([^"]+)"', fl)
                        el_label = label_m.group(1).strip() if label_m else "Enlace"
                        
                        nav_items.append(f"\"{el_label}\" [ID: {el_id}]")
                        i += 1
                        
                    if nav_items:
                        if len(nav_items) >= 3:
                            pruned_lines.append(f"🧭 NAVEGACIÓN / PESTAÑAS: " + " | ".join(nav_items))
                        else:
                            for item in nav_items:
                                match = re.match(r'"([^"]+)"\s*\[ID:\s*(\d+)\]', item)
                                if match:
                                    pruned_lines.append(f"🔗 ENLACE: \"{match.group(1)}\" [ID: {match.group(2)}]")
                        continue
                
                # Elementos interactivos sueltos.
                if line.startswith("ID: "):
                    if not any(w in line for w in ["Menú de acciones", "Interactivo sin etiqueta", "Borrar búsqueda"]):
                        cleaned_line = _TRAMO_URL.sub('', line)
                        id_match = re.match(r'ID:\s*(\d+)\s*\|\s*([^:]+):\s*"([^"]+)"', cleaned_line)
                        if id_match:
                            el_id = id_match.group(1)
                            el_type = id_match.group(2).strip().replace("🔗 ", "").replace("🔘 ", "").replace("☑️ ", "").replace("⌨️ ", "")
                            el_label = id_match.group(3).strip()
                            pruned_lines.append(f"📍 {el_type}: \"{el_label}\" [ID: {el_id}]{_cola(cleaned_line, id_match.end())}")
                        else:
                            pruned_lines.append(cleaned_line)
                elif line.startswith("⚠️") or line.startswith("🔒"):
                    pruned_lines.append(line)
                elif len(line) > 1:
                    # Los párrafos se conservan enteros, con sus enlaces inline `[ID:XX]`.
                    if not line.startswith("---") and not line.startswith("Usa el ID"):
                        pruned_lines.append(line)
                        
                i += 1
                
        return "\n".join(pruned_lines)
