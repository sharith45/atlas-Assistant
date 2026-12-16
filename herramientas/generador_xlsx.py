"""Compila hojas de cálculo Excel (.xlsx) desde JSON y permite editar o inspeccionar libros existentes."""

import io
import os
import re
import sys
import json
import zipfile
import argparse
import posixpath
import openpyxl
from lxml import etree
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.chart import BarChart, LineChart, PieChart, Reference

# En Windows, fuerza UTF-8 en stdout y stderr para evitar UnicodeEncodeError.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

def hex_to_clean(hex_str):
    """Limpia cadenas de color hex (quita # y asegura 6 caracteres)."""
    if not hex_str:
        return "1B365D"
    clean = hex_str.lstrip('#')
    if len(clean) == 3:
        clean = ''.join([c*2 for c in clean])
    return clean.upper()


def compile_json_to_xlsx(json_input, output_path):
    """Compila una especificación JSON (ruta o dict) en un .xlsx con KPIs, fórmulas, formato
    condicional, tablas y gráficos.

    La validación y reparación las hace `orchestrator.compile_json_to_xlsx` antes.
    """
    if isinstance(json_input, str):
        if os.path.exists(json_input):
            with open(json_input, "r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = json.loads(json_input)
    else:
        data = json_input

    wb = openpyxl.Workbook()
    if wb.active:
        wb.remove(wb.active)

    settings = data.get("settings", {})
    theme_color = hex_to_clean(settings.get("theme_color", "1B365D"))
    zebra_color = hex_to_clean(settings.get("zebra_color", "F2F5F8"))
    font_name = settings.get("font_name", "Calibri")
    
    font_title = Font(name=font_name, size=16, bold=True, color=theme_color)
    font_subtitle = Font(name=font_name, size=10, italic=True, color="555555")
    font_header = Font(name=font_name, size=11, bold=True, color="FFFFFF")
    font_bold = Font(name=font_name, size=11, bold=True)
    font_norm = Font(name=font_name, size=11)
    font_kpi_label = Font(name=font_name, size=9, bold=True, color="555555")
    font_kpi_val = Font(name=font_name, size=20, bold=True, color=theme_color)

    fill_header = PatternFill(start_color=theme_color, end_color=theme_color, fill_type="solid")
    fill_zebra = PatternFill(start_color=zebra_color, end_color=zebra_color, fill_type="solid")
    fill_kpi = PatternFill(start_color="EBF3FA", end_color="EBF3FA", fill_type="solid")

    thin_side = Side(style='thin', color='CCCCCC')
    thin_border = Border(top=thin_side, bottom=thin_side, left=thin_side, right=thin_side)
    double_bottom_border = Border(top=thin_side, bottom=Side(style='double', color=theme_color))

    sheets_data = data.get("sheets", [])
    if not sheets_data:
        sheets_data = [{"name": "Datos", "tables": [{"headers": data.get("headers", []), "rows": data.get("rows", [])}]}]

    for s_idx, sheet_spec in enumerate(sheets_data):
        sheet_name = sheet_spec.get("name", f"Hoja {s_idx+1}")
        ws = wb.create_sheet(title=sheet_name[:31]) # Límite Excel 31 caracteres
        
        ws.views.sheetView[0].showGridLines = sheet_spec.get("show_gridlines", True)
        if "freeze_panes" in sheet_spec:
            ws.freeze_panes = sheet_spec["freeze_panes"]
            
        current_row = 1

        if "title" in sheet_spec:
            ws.cell(row=current_row, column=1, value=sheet_spec["title"]).font = font_title
            current_row += 1
        if "subtitle" in sheet_spec:
            ws.cell(row=current_row, column=1, value=sheet_spec["subtitle"]).font = font_subtitle
            current_row += 1
        if "title" in sheet_spec or "subtitle" in sheet_spec:
            current_row += 1

        kpis = sheet_spec.get("kpis", [])
        if kpis:
            kpi_row = current_row
            col_start = 1
            for kpi in kpis:
                c_lbl = ws.cell(row=kpi_row, column=col_start, value=kpi.get("label", "KPI"))
                c_lbl.font = font_kpi_label
                c_lbl.alignment = Alignment(horizontal="center", vertical="center")
                
                val_row = kpi_row + 1
                c_val = ws.cell(row=val_row, column=col_start, value=kpi.get("formula") or kpi.get("value", 0))
                c_val.font = font_kpi_val
                c_val.alignment = Alignment(horizontal="center", vertical="center")
                if "number_format" in kpi:
                    c_val.number_format = kpi["number_format"]

                col_end = col_start + kpi.get("width", 2) - 1
                ws.merge_cells(start_row=kpi_row, start_column=col_start, end_row=kpi_row, end_column=col_end)
                ws.merge_cells(start_row=val_row, start_column=col_start, end_row=val_row+1, end_column=col_end)
                
                for r in range(kpi_row, val_row + 2):
                    for c in range(col_start, col_end + 1):
                        ws.cell(row=r, column=c).fill = fill_kpi
                        ws.cell(row=r, column=c).border = thin_border
                        
                col_start = col_end + 2
            current_row += 4

        for cell_spec in sheet_spec.get("grid", []):
            ref = cell_spec.get("cell")
            if ref:
                c = ws[ref]
                c.value = cell_spec.get("value")
                if cell_spec.get("bold"):
                    c.font = font_bold
                if cell_spec.get("number_format"):
                    c.number_format = cell_spec["number_format"]

        for tbl_spec in sheet_spec.get("tables", []):
            start_row = tbl_spec.get("start_row", current_row)
            start_col = tbl_spec.get("start_col", 1)
            
            headers = tbl_spec.get("headers", [])
            rows = tbl_spec.get("rows", [])
            col_formats = tbl_spec.get("column_formats", {})
            
            if headers:
                for c_off, h_text in enumerate(headers):
                    cell = ws.cell(row=start_row, column=start_col + c_off, value=h_text)
                    cell.font = font_header
                    cell.fill = fill_header
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    cell.border = thin_border
                start_row += 1

            r_idx = start_row
            for r_data in rows:
                is_even = (r_idx % 2 == 0)
                for c_off, val in enumerate(r_data):
                    col_num = start_col + c_off
                    cell = ws.cell(row=r_idx, column=col_num, value=val)
                    cell.font = font_norm
                    cell.border = thin_border
                    if is_even:
                        cell.fill = fill_zebra
                        
                    # Formato numérico por columna. Las claves de `column_formats` son índices
                    # 1-based (str o int).
                    fmt_key = str(c_off + 1)
                    if fmt_key in col_formats:
                        cell.number_format = col_formats[fmt_key]
                        cell.alignment = Alignment(horizontal="right")
                    elif isinstance(val, (int, float)):
                        cell.alignment = Alignment(horizontal="right")
                    elif isinstance(val, str) and val.startswith("="):
                        cell.alignment = Alignment(horizontal="right")
                    else:
                        cell.alignment = Alignment(horizontal="left")
                r_idx += 1

            if tbl_spec.get("total_row", False):
                ws.cell(row=r_idx, column=start_col, value="TOTAL").font = font_bold
                ws.cell(row=r_idx, column=start_col).border = double_bottom_border
                for c_off in range(1, len(headers)):
                    col_num = start_col + c_off
                    col_let = get_column_letter(col_num)
                    fmt_key = str(c_off + 1)
                    
                    sum_formula = f"=SUM({col_let}{start_row}:{col_let}{r_idx-1})"
                    cell = ws.cell(row=r_idx, column=col_num, value=sum_formula)
                    cell.font = font_bold
                    cell.border = double_bottom_border
                    cell.alignment = Alignment(horizontal="right")
                    if fmt_key in col_formats:
                        cell.number_format = col_formats[fmt_key]
                r_idx += 1

            current_row = r_idx + 2

        for chart_spec in sheet_spec.get("charts", []):
            c_type = chart_spec.get("type", "column")
            chart = BarChart() if c_type in ["column", "bar"] else (LineChart() if c_type == "line" else PieChart())
            chart.title = chart_spec.get("title", "Gráfico")
            
            data_ref_str = chart_spec.get("data_range")
            cats_ref_str = chart_spec.get("cats_range")
            
            if data_ref_str:
                min_c, min_r, max_c, max_r = openpyxl.utils.range_boundaries(data_ref_str)
                data_ref = Reference(ws, min_col=min_c, min_row=min_r, max_col=max_c, max_row=max_r)
                chart.add_data(data_ref, titles_from_data=chart_spec.get("titles_from_data", True))
                
            if cats_ref_str:
                min_c, min_r, max_c, max_r = openpyxl.utils.range_boundaries(cats_ref_str)
                cats_ref = Reference(ws, min_col=min_c, min_row=min_r, max_col=max_c, max_row=max_r)
                chart.set_categories(cats_ref)
                
            chart.width = chart_spec.get("width", 15)
            chart.height = chart_spec.get("height", 9)
            ws.add_chart(chart, chart_spec.get("cell", "I8"))

        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                if cell.value and not str(cell.value).startswith("="):
                    max_len = max(max_len, len(str(cell.value)))
            ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    parent_dir = os.path.dirname(os.path.abspath(output_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    wb.save(output_path)
    print(f"✅ Documento Excel compilado exitosamente en: '{output_path}'")
    return output_path


# Cambia el XML de cada hoja; no escribe en celdas combinadas ni matriciales. Si algo cambia, quita
# `calcChain.xml` y activa `fullCalcOnLoad`.

_M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PR = "http://schemas.openxmlformats.org/package/2006/relationships"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
_ESPACIO = "{http://www.w3.org/XML/1998/namespace}space"
_CELDA = re.compile(r"^([A-Z]{1,3})([1-9][0-9]{0,6})$")
_RANGO = re.compile(r"^([A-Z]{1,3}[1-9][0-9]{0,6})(?::([A-Z]{1,3}[1-9][0-9]{0,6}))?$")
_ENCABEZADOS = ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter")
# Trozos de texto de un párrafo DrawingML (títulos de gráfico, cuadros de texto), en orden.
_XP_TROZOS_A = etree.XPath("./a:r/a:t | ./a:br | ./a:fld/a:t", namespaces={"a": _A})

# Tamaño máximo en caracteres de cada llamada a `inspeccionar_xlsx`.
TOPE_INSPECCION = 11000
MAX_FILAS = 5000  # Se leen por bloques de FILAS_POR_BLOQUE, indicando `desde`.
MAX_COLUMNAS = 60
FILAS_POR_BLOQUE = 40

# Las funciones de Excel 2019/365 llevan el prefijo `_xlfn.`; sin él dan #¿NOMBRE?.
_FUNCIONES = {
    "SUMAR.SI.CONJUNTO": "SUMIFS", "CONTAR.SI.CONJUNTO": "COUNTIFS", "PROMEDIO.SI.CONJUNTO": "AVERAGEIFS",
    "CONTAR.SI": "COUNTIF", "SUMAR.SI": "SUMIF", "PROMEDIO.SI": "AVERAGEIF", "SI.ERROR": "IFERROR",
    "SI.CONJUNTO": "_xlfn.IFS", "BUSCARX": "_xlfn.XLOOKUP", "UNIRCADENAS": "_xlfn.TEXTJOIN",
    "PROMEDIO": "AVERAGE", "CONCATENAR": "CONCATENATE", "REDONDEAR.MAS": "ROUNDUP",
    "REDONDEAR.MENOS": "ROUNDDOWN", "REDONDEAR": "ROUND", "BUSCARV": "VLOOKUP", "BUSCARH": "HLOOKUP",
    "INDICE": "INDEX", "ÍNDICE": "INDEX", "COINCIDIR": "MATCH", "CONTARA": "COUNTA",
    "CONTAR.BLANCO": "COUNTBLANK", "CONTAR": "COUNT", "SUMAPRODUCTO": "SUMPRODUCT", "ENTERO": "INT",
    "TRUNCAR": "TRUNC", "RESIDUO": "MOD", "POTENCIA": "POWER", "RAIZ": "SQRT", "RAÍZ": "SQRT",
    "TEXTO": "TEXT", "VALOR": "VALUE", "IZQUIERDA": "LEFT", "DERECHA": "RIGHT", "EXTRAE": "MID",
    "LARGO": "LEN", "MAYUSC": "UPPER", "MINUSC": "LOWER", "ESPACIOS": "TRIM", "SUSTITUIR": "SUBSTITUTE",
    "HALLAR": "SEARCH", "ENCONTRAR": "FIND", "FECHA.MES": "EDATE", "FIN.MES": "EOMONTH",
    "DIAS.LAB": "NETWORKDAYS", "DIASEM": "WEEKDAY", "FECHA": "DATE", "AÑO": "YEAR", "MES": "MONTH",
    "DIA": "DAY", "DÍA": "DAY", "HOY": "TODAY", "AHORA": "NOW", "ESBLANCO": "ISBLANK",
    "ESERROR": "ISERROR", "ESNUMERO": "ISNUMBER", "ESNÚMERO": "ISNUMBER", "SUMA": "SUM", "SI": "IF",
    "NO": "NOT", "Y": "AND", "O": "OR",
    "BUSCAR": "LOOKUP", "ELEGIR": "CHOOSE", "MAX.SI.CONJUNTO": "_xlfn.MAXIFS", "MIN.SI.CONJUNTO": "_xlfn.MINIFS",
    "CONCAT": "_xlfn.CONCAT", "UNICOS": "_xlfn.UNIQUE", "ÚNICOS": "_xlfn.UNIQUE", "SECUENCIA": "_xlfn.SEQUENCE",
    "FILTRAR": "_xlfn._xlws.FILTER", "ORDENAR": "_xlfn._xlws.SORT", "CAMBIAR": "_xlfn.SWITCH",
    # Funciones 365 escritas en inglés: también necesitan su prefijo `_xlfn.`.
    "XLOOKUP": "_xlfn.XLOOKUP", "TEXTJOIN": "_xlfn.TEXTJOIN", "IFS": "_xlfn.IFS", "MAXIFS": "_xlfn.MAXIFS",
    "MINIFS": "_xlfn.MINIFS", "UNIQUE": "_xlfn.UNIQUE", "SEQUENCE": "_xlfn.SEQUENCE", "SWITCH": "_xlfn.SWITCH",
    "FILTER": "_xlfn._xlws.FILTER", "SORT": "_xlfn._xlws.SORT", "LET": "_xlfn.LET",
}
_RE_FUNCION = re.compile(r"(?<![A-Za-z0-9_.])(" + "|".join(re.escape(k) for k in sorted(_FUNCIONES, key=len, reverse=True))
                         + r")\s*\(", re.IGNORECASE)


class _CambioInvalidoXlsx(ValueError):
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


def formula_interna(texto):
    """Traduce una fórmula en español a inglés, sin el «=».

    Lo que va entre comillas no se toca. La coma es decimal: pasa a punto antes de cambiar «;»
    por «,».
    """
    cuerpo = str(texto).strip()
    if cuerpo.startswith("="):
        cuerpo = cuerpo[1:].strip()
    partes = re.split(r'("[^"]*")', cuerpo)
    espanola = any(";" in re.sub(r"\{[^}]*\}", "", partes[i]) for i in range(0, len(partes), 2))
    for i in range(0, len(partes), 2):
        p = _RE_FUNCION.sub(lambda m: _FUNCIONES[m.group(1).upper()] + "(", partes[i])
        if espanola:
            p = re.sub(r"(?<=\d),(?=\d)", ".", p).replace(";", ",")
        partes[i] = p
    return "".join(partes)


def _columna(letras):
    n = 0
    for ch in letras:
        n = n * 26 + (ord(ch) - 64)
    return n


def _letras(n):
    fuera = ""
    while n:
        n, r = divmod(n - 1, 26)
        fuera = chr(65 + r) + fuera
    return fuera


def _celda(texto):
    ref = str(texto or "").strip().upper().replace("$", "")
    m = _CELDA.match(ref)
    if not m:
        raise _CambioInvalidoXlsx("«%s» no es una celda (se escribe B5)" % texto)
    return ref, _columna(m.group(1)), int(m.group(2))


def _limites(rango):
    """«B2:D9» -> (col1, fila1, col2, fila2)."""
    m = _RANGO.match(str(rango or "").strip().upper().replace("$", ""))
    if not m:
        return None
    _r1, c1, f1 = _celda(m.group(1))
    _r2, c2, f2 = _celda(m.group(2) or m.group(1))
    return min(c1, c2), min(f1, f2), max(c1, c2), max(f1, f2)


def _visible(texto, largo=120):
    texto = str(texto).replace("\t", "\\t").replace("\n", "\\n")
    return texto if len(texto) <= largo else texto[:largo - 1].rstrip() + "…"


def _cita(texto, largo=60):
    return "«%s»" % _visible(texto, largo)


class _Libro:
    """Un .zip de xlsx en memoria; las partes XML tocadas se escriben al final."""

    def __init__(self, ruta):
        with zipfile.ZipFile(ruta) as z:
            self.infos = z.infolist()
            self.datos = {i.filename: z.read(i.filename) for i in self.infos}
        if "xl/workbook.xml" not in self.datos:
            raise _CambioInvalidoXlsx("el fichero no es un libro de Excel (.xlsx)")
        self.arboles = {}
        self.hojas = self._hojas()
        self.recalcular = False
        self.tocadas = set()
        self.avisos = []
        # Celdas escritas en esta edición, como (parte, celda). Solo sus columnas de tabla se
        # renombran.
        self.escritas = set()

    def arbol(self, parte):
        if parte not in self.arboles:
            self.arboles[parte] = etree.fromstring(self.datos[parte])
        return self.arboles[parte]

    def relaciones(self, parte):
        """[(Id, tipo corto, parte destino o URL, externa)] de una parte."""
        carpeta, nombre = posixpath.split(parte)
        rels = posixpath.join(carpeta, "_rels", nombre + ".rels")
        if rels not in self.datos:
            return []
        fuera = []
        for r in self.arbol(rels).iter("{%s}Relationship" % _PR):
            destino = r.get("Target", "")
            externa = r.get("TargetMode") == "External"
            if not externa:
                destino = destino.lstrip("/") if destino.startswith("/") else posixpath.normpath(posixpath.join(carpeta, destino))
            fuera.append((r.get("Id"), r.get("Type", "").rsplit("/", 1)[-1], destino, externa))
        return fuera

    def _hojas(self):
        destinos = {i: d for i, _t, d, _e in self.relaciones("xl/workbook.xml")}
        hojas = {}
        for s in self.arbol("xl/workbook.xml").iter("{%s}sheet" % _M):
            parte = destinos.get(s.get("{%s}id" % _R), "")
            if parte in self.datos:
                hojas[s.get("name")] = parte
        return hojas

    def hoja(self, nombre):
        n = str(nombre or "").strip()
        if not n and len(self.hojas) == 1:
            return next(iter(self.hojas.values()))
        if not n:
            raise _CambioInvalidoXlsx("falta «hoja» (hay %d: %s)" % (len(self.hojas), ", ".join(self.hojas)))
        for k, v in self.hojas.items():
            if k.lower() == n.lower():
                return v
        raise _CambioInvalidoXlsx("no existe la hoja «%s»; hojas: %s" % (nombre, ", ".join(self.hojas)))

    def nombre_de(self, parte):
        return next((k for k, v in self.hojas.items() if v == parte), parte)

    def compartidos(self):
        if "xl/sharedStrings.xml" not in self.datos:
            return []
        return self.arbol("xl/sharedStrings.xml").findall("{%s}si" % _M)

    def texto_de_celda(self, c):
        tipo = c.get("t")
        if tipo == "s":
            try:
                si = self.compartidos()[int(c.findtext("{%s}v" % _M))]
            except (TypeError, ValueError, IndexError):
                return ""
            return "".join(t.text or "" for t in _trozos_si(si))
        if tipo == "inlineStr":
            caja = c.find("{%s}is" % _M)
            return "".join(t.text or "" for t in _trozos_si(caja)) if caja is not None else ""
        return c.findtext("{%s}v" % _M) or ""

    def guardar(self, destino):
        if self.recalcular:
            self._recalcular_al_abrir()
        self._sincronizar_tablas()
        salida = io.BytesIO()
        with zipfile.ZipFile(salida, "w") as z:
            for info in self.infos:
                if info.filename not in self.datos:
                    continue
                datos = self.datos[info.filename]
                if info.filename in self.arboles:
                    datos = etree.tostring(self.arboles[info.filename], xml_declaration=True,
                                           encoding="UTF-8", standalone=True)
                z.writestr(info, datos, compress_type=info.compress_type)
        carpeta = os.path.dirname(os.path.abspath(destino))
        os.makedirs(carpeta, exist_ok=True)
        temporal = os.path.join(carpeta, ".~%s.tmp" % os.path.basename(destino))
        try:
            with open(temporal, "wb") as f:
                f.write(salida.getvalue())
            os.replace(temporal, destino)
        finally:
            if os.path.exists(temporal):
                os.remove(temporal)

    def _recalcular_al_abrir(self):
        """Sin calcChain.xml (quedaría desactualizada) y con fullCalcOnLoad: Excel recalcula todo al abrir."""
        if "xl/calcChain.xml" in self.datos:
            del self.datos["xl/calcChain.xml"]
            rels = self.arbol("xl/_rels/workbook.xml.rels")
            for r in list(rels):
                if str(r.get("Target", "")).endswith("calcChain.xml"):
                    rels.remove(r)
            tipos = self.arbol("[Content_Types].xml")
            for o in list(tipos):
                if o.get("PartName") == "/xl/calcChain.xml":
                    tipos.remove(o)
        wb = self.arbol("xl/workbook.xml")
        calc = wb.find("{%s}calcPr" % _M)
        if calc is None:
            calc = etree.Element("{%s}calcPr" % _M)
            ancla = None
            for nombre in ("sheets", "functionGroups", "externalReferences", "definedNames"):
                el = wb.find("{%s}%s" % (_M, nombre))
                if el is not None:
                    ancla = el
            if ancla is not None:
                ancla.addnext(calc)
            else:
                wb.append(calc)
        calc.set("fullCalcOnLoad", "1")

    def tablas(self, parte):
        """[(parte de la tabla, raíz)] de las tablas de Excel (ListObject) de una hoja."""
        return [(d, self.arbol(d)) for _i, t, d, e in self.relaciones(parte) if t == "table" and not e and d in self.datos]

    def _sincronizar_tablas(self):
        """El nombre de cada columna de tabla = el texto de su celda de encabezado."""
        for parte in self.tocadas:
            filas = {}
            datos = self.arbol(parte).find("{%s}sheetData" % _M)
            if datos is None:
                continue
            for _d, tabla in self.tablas(parte):
                lim = _limites(tabla.get("ref"))
                if lim is None or tabla.get("headerRowCount", "1") == "0":
                    continue
                c1, f1, c2, _f2 = lim
                if f1 not in filas:
                    filas[f1] = {c.get("r"): c for row in datos.findall("{%s}row" % _M)
                                 if row.get("r") == str(f1) for c in row.findall("{%s}c" % _M)}
                columnas = tabla.find("{%s}tableColumns" % _M)
                if columnas is None:
                    continue
                usados = set()
                for k, col in enumerate(columnas.findall("{%s}tableColumn" % _M)):
                    ref = "%s%d" % (_letras(c1 + k), f1)
                    celda = filas[f1].get(ref)
                    if (parte, ref) not in self.escritas:
                        # Un encabezado no editado conserva su nombre. Normalizarlo (espacios al
                        # borde, saltos de línea) cambiaría columnas que no se pidieron tocar.
                        usados.add((col.get("name") or "").lower())
                        continue
                    texto = self.texto_de_celda(celda) if celda is not None else ""
                    # Excel guarda el salto de línea de un encabezado como _x000a_.
                    texto = texto.replace("\r\n", "\n").replace("\n", "_x000a_")
                    if texto and texto.lower() in usados:
                        texto = "%s %d" % (texto, k + 1)
                    if texto and texto != col.get("name"):
                        self.avisos.append("la columna «%s» de la tabla «%s» pasa a llamarse «%s» (como su "
                                           "encabezado); revisa las fórmulas que la nombren"
                                           % (col.get("name"), tabla.get("displayName") or tabla.get("name"), texto))
                        col.set("name", texto)
                    usados.add((texto or col.get("name") or "").lower())


def _trozos_si(si):
    """Los `t` de un texto compartido o en línea (simple o con formato por partes), sin la guía fonética."""
    if si is None:
        return []
    return [t for t in si.iter("{%s}t" % _M) if t.getparent().tag in ("{%s}si" % _M, "{%s}r" % _M, "{%s}is" % _M)]


def _fila_xml(datos, numero):
    for row in datos.findall("{%s}row" % _M):
        r = int(row.get("r", "0") or 0)
        if r == numero:
            return row
        if r > numero:
            nueva = etree.Element("{%s}row" % _M, r=str(numero))
            row.addprevious(nueva)
            return nueva
    return etree.SubElement(datos, "{%s}row" % _M, r=str(numero))


def _celda_xml(row, ref, col):
    for c in row.findall("{%s}c" % _M):
        m = _CELDA.match(c.get("r", ""))
        actual = _columna(m.group(1)) if m else 0
        if c.get("r") == ref:
            return c
        if actual > col:
            nueva = etree.Element("{%s}c" % _M, r=ref)
            c.addprevious(nueva)
            return nueva
    nueva = etree.Element("{%s}c" % _M, r=ref)
    ext = row.find("{%s}extLst" % _M)
    if ext is not None:
        ext.addprevious(nueva)
    else:
        row.append(nueva)
    spans = row.get("spans")
    if spans and ":" in spans:
        a, b = spans.split(":", 1)
        if a.isdigit() and b.isdigit():
            row.set("spans", "%d:%d" % (min(int(a), col), max(int(b), col)))
    return nueva


def _vaciar(c):
    for hijo in list(c):
        if hijo.tag in ("{%s}v" % _M, "{%s}f" % _M, "{%s}is" % _M):
            c.remove(hijo)
    for atributo in ("t", "cm", "vm"):  # tipo y metadatos: matrices dinámicas e imágenes en celda
        if atributo in c.attrib:
            del c.attrib[atributo]


def _obstaculos(raiz):
    """Devuelve las celdas combinadas y fórmulas de rango de la hoja: [(tipo, límites, rango,
    ancla)].

    Se calculan una vez por cambio: recorrerlas por celda es cuadrático.
    """
    fuera = []
    for mc in raiz.iter("{%s}mergeCell" % _M):
        lim = _limites(mc.get("ref"))
        if lim:
            fuera.append(("merge", lim, mc.get("ref"), None))
    for f in raiz.iter("{%s}f" % _M):
        if f.get("t") not in ("array", "dataTable", "shared") or not f.get("ref"):
            continue
        lim = _limites(f.get("ref"))
        if lim:
            fuera.append((f.get("t"), lim, f.get("ref"), f.getparent().get("r")))
    return fuera


def _comprobar_destino(raiz, ref, col, fila, obstaculos=None):
    """Comprueba que escribir en `ref` no rompa una celda combinada ni una fórmula matricial."""
    for tipo, lim, rango, ancla in (obstaculos if obstaculos is not None else _obstaculos(raiz)):
        if not (lim[0] <= col <= lim[2] and lim[1] <= fila <= lim[3]):
            continue
        if tipo == "merge":
            if (col, fila) != (lim[0], lim[1]):
                raise _CambioInvalidoXlsx("%s está dentro de la celda combinada %s: escribe en %s%d"
                                          % (ref, rango, _letras(lim[0]), lim[1]))
            continue
        una_sola = lim[0] == lim[2] and lim[1] == lim[3]
        if tipo == "shared":
            if ancla == ref and not una_sola:
                raise _CambioInvalidoXlsx("%s lleva la fórmula compartida de todo %s: cámbiala en Excel para no "
                                          "romper las demás" % (ref, rango))
            continue
        if not una_sola:
            raise _CambioInvalidoXlsx("%s es parte de la fórmula matricial de %s: no se puede cambiar una "
                                      "celda suelta" % (ref, rango))


def _escribir_celda(libro, parte, ref, col, fila, valor, comprobada=False):
    """Escribe `valor` en la celda conservando su estilo (`s`) y devuelve un texto con el resultado.

    `comprobada`: `_comprobar_destino` ya corrió sobre la celda (un rango lo hace de una vez).
    """
    raiz = libro.arbol(parte)
    datos = raiz.find("{%s}sheetData" % _M)
    if datos is None:
        raise _CambioInvalidoXlsx("la hoja no tiene celdas que se puedan cambiar")
    if not comprobada:
        _comprobar_destino(raiz, ref, col, fila)
    for _d, tabla in libro.tablas(parte):
        lim = _limites(tabla.get("ref"))
        if lim and tabla.get("headerRowCount", "1") != "0" and fila == lim[1] and lim[0] <= col <= lim[2]:
            if valor is None or str(valor).strip() == "":
                raise _CambioInvalidoXlsx("%s es el encabezado de la tabla «%s»: no puede quedar vacío"
                                          % (ref, tabla.get("displayName") or tabla.get("name")))
            if isinstance(valor, str) and valor.strip().startswith("="):
                raise _CambioInvalidoXlsx("%s es el encabezado de la tabla «%s»: un encabezado no lleva fórmula"
                                          % (ref, tabla.get("displayName") or tabla.get("name")))
            if not isinstance(valor, str):
                # El encabezado de una tabla es texto para Excel (su nombre de columna): un valor
                # numérico ahí obliga a reparar el libro.
                valor = str(valor)
    if isinstance(valor, (dict, list)):
        raise _CambioInvalidoXlsx("el valor de %s tiene que ser un número, un texto o una fórmula" % ref)
    celda = _celda_xml(_fila_xml(datos, fila), ref, col)
    # La dimensión de la hoja indica hasta dónde hay datos para openpyxl y otros
    # lectores: una celda escrita fuera de ese rango les queda invisible.
    dimension = raiz.find("{%s}dimension" % _M)
    lim = _limites(dimension.get("ref")) if dimension is not None else None
    if lim and not (lim[0] <= col <= lim[2] and lim[1] <= fila <= lim[3]):
        dimension.set("ref", "%s%d:%s%d" % (_letras(min(lim[0], col)), min(lim[1], fila),
                                            _letras(max(lim[2], col)), max(lim[3], fila)))
    if isinstance(valor, str) and re.search("[\x00-\x08\x0b\x0c\x0e-\x1f]", valor):
        raise _CambioInvalidoXlsx("el valor de %s lleva caracteres de control que Excel no admite" % ref)
    if isinstance(valor, float) and (valor != valor or valor in (float("inf"), float("-inf"))):
        # `<v>nan</v>` deja un libro que Excel tiene que reparar.
        raise _CambioInvalidoXlsx("el valor de %s no es un número de verdad (%r)" % (ref, valor))
    _vaciar(celda)
    if isinstance(valor, bool):
        celda.set("t", "b")
        etree.SubElement(celda, "{%s}v" % _M).text = "1" if valor else "0"
        descripcion = "VERDADERO" if valor else "FALSO"
    elif isinstance(valor, (int, float)):
        etree.SubElement(celda, "{%s}v" % _M).text = repr(valor) if isinstance(valor, float) else str(valor)
        descripcion = str(valor)
    elif valor is None or (isinstance(valor, str) and valor == ""):
        descripcion = "(vacía)"
    elif isinstance(valor, str) and valor.strip().startswith("="):
        interna = formula_interna(valor)
        etree.SubElement(celda, "{%s}f" % _M).text = interna
        descripcion = "=" + interna
    else:
        texto = str(valor)
        if texto.startswith("'"):  # como en Excel: el apóstrofo obliga a texto
            texto = texto[1:]
        celda.set("t", "inlineStr")
        t = etree.SubElement(etree.SubElement(celda, "{%s}is" % _M), "{%s}t" % _M)
        t.text = texto
        t.set(_ESPACIO, "preserve")
        descripcion = _cita(texto)
    libro.recalcular = True
    libro.tocadas.add(parte)
    libro.escritas.add((parte, ref))
    return descripcion


def _accion_cambiar_celda(libro, c):
    if "valor" not in c:
        raise _CambioInvalidoXlsx("falta «valor»")
    parte = libro.hoja(c.get("hoja"))
    ref, col, fila = _celda(c.get("celda"))
    descripcion = _escribir_celda(libro, parte, ref, col, fila, c["valor"])
    return "%s!%s: %s" % (libro.nombre_de(parte), ref, descripcion)


def _accion_cambiar_rango(libro, c):
    parte = libro.hoja(c.get("hoja"))
    ref, col, fila = _celda(c.get("desde") or c.get("celda"))
    valores = c.get("valores")
    if not isinstance(valores, list) or not valores or not all(isinstance(f, list) for f in valores):
        raise _CambioInvalidoXlsx("«valores» tiene que ser una lista de filas: [[1, 2], [3, 4]]")
    total = sum(len(f) for f in valores)
    if total > 5000:
        raise _CambioInvalidoXlsx("son %d celdas; el tope por cambio es 5000" % total)
    # Primero se comprueba todo: un rango a medias es peor que ninguno.
    raiz = libro.arbol(parte)
    obstaculos = _obstaculos(raiz)
    for i, f in enumerate(valores):
        for k, _v in enumerate(f):
            r = "%s%d" % (_letras(col + k), fila + i)
            _comprobar_destino(raiz, r, col + k, fila + i, obstaculos)
    for i, f in enumerate(valores):
        for k, v in enumerate(f):
            _escribir_celda(libro, parte, "%s%d" % (_letras(col + k), fila + i), col + k, fila + i, v,
                            comprobada=True)
    ancho = max(len(f) for f in valores)
    return "%s!%s:%s%d: %d celdas" % (libro.nombre_de(parte), ref, _letras(col + ancho - 1), fila + len(valores) - 1, total)


def _reemplazar_trozos(nodos, buscar, por):
    return _documentos().reemplazar_en_trozos(nodos, buscar, por)


def _accion_reemplazar(libro, c):
    buscar = c.get("buscar")
    por = c.get("por")
    if not isinstance(buscar, str) or not buscar:
        raise _CambioInvalidoXlsx("falta «buscar»")
    if por is None or isinstance(por, (dict, list)):
        raise _CambioInvalidoXlsx("falta «por» (un texto; \"\" para borrar)")
    por = str(por)
    veces = {}

    def sumar(clave, n):
        if n:
            veces[clave] = veces.get(clave, 0) + n

    partes = [libro.hoja(c["hoja"])] if c.get("hoja") else list(libro.hojas.values())
    lista_si = libro.compartidos()
    if lista_si and not c.get("hoja"):
        # Todas las hojas usan los mismos textos compartidos.
        for si in lista_si:
            sumar("celdas", _reemplazar_trozos(_trozos_si(si), buscar, por))
        if veces:
            libro.tocadas.update(libro.hojas.values())
    for parte in partes:
        raiz = libro.arbol(parte)
        antes = sum(veces.values())
        for celda in raiz.iter("{%s}c" % _M):
            tipo = celda.get("t")
            if tipo == "inlineStr" and celda.find("{%s}is" % _M) is not None:
                sumar("celdas", _reemplazar_trozos(_trozos_si(celda.find("{%s}is" % _M)), buscar, por))
            elif tipo == "s" and c.get("hoja") and lista_si:
                # Si el cambio es solo de esta hoja, la celda pasa a tener su copia del texto
                # compartido (con sus negritas), y es esa copia la que cambia.
                try:
                    si = lista_si[int(celda.findtext("{%s}v" % _M))]
                except (TypeError, ValueError, IndexError):
                    continue
                if buscar not in "".join(t.text or "" for t in _trozos_si(si)):
                    continue
                caja = etree.Element("{%s}is" % _M)
                for hijo in si:
                    caja.append(etree.fromstring(etree.tostring(hijo)))
                n = _reemplazar_trozos(_trozos_si(caja), buscar, por)
                if n:
                    _vaciar(celda)
                    celda.set("t", "inlineStr")
                    celda.append(caja)
                    sumar("celdas", n)
        for nombre in _ENCABEZADOS:
            for el in raiz.iter("{%s}%s" % (_M, nombre)):
                if el.text and buscar in el.text:
                    sumar("encabezados y pies", el.text.count(buscar))
                    el.text = el.text.replace(buscar, por)
        if sum(veces.values()) > antes:
            libro.tocadas.add(parte)
    if not c.get("hoja"):  # títulos de los gráficos y cuadros de texto
        for parte in [p for p in libro.datos if re.match(r"xl/(charts|drawings)/[^/]+\.xml$", p)]:
            raiz = libro.arbol(parte)
            for p in raiz.iter("{%s}p" % _A):
                sumar("gráficos y dibujos", _reemplazar_trozos(_XP_TROZOS_A(p), buscar, por))
    total = sum(veces.values())
    if not total:
        raise _CambioInvalidoXlsx("no encontré %s en los textos%s (los números y las fórmulas no se buscan: "
                                  "cámbialos con cambiar_celda)" % (_cita(buscar), (" de «%s»" % c["hoja"]) if c.get("hoja") else ""))
    libro.recalcular = True
    return "%s → %s (%d %s: %s)" % (_cita(buscar), _cita(por), total, "vez" if total == 1 else "veces",
                                    ", ".join("%s ×%d" % (k, v) if v > 1 else k for k, v in veces.items()))


# Insertar una fila desplaza todo lo que hay debajo en todas las partes que apuntan
# a la hoja: celdas, formatos, fórmulas y gráficos.

# Referencia de celda, rango o filas en una fórmula. No cuenta nombres (`MiA1`), funciones
# (`LOG10(`) ni lo que va tras un libro externo (`[1]Hoja!A1`).
_REF_EN_FORMULA = re.compile(
    r"(?<![\w.$'\]!])"
    r"(?P<hoja>(?:'(?:[^']|'')+'|[^\W\d][\w.]*)!)?"
    r"(?:(?P<a>\$?[A-Z]{1,3}\$?\d+)(?::(?P<b>\$?[A-Z]{1,3}\$?\d+))?"
    r"|(?P<f1>\$?\d+):(?P<f2>\$?\d+))"
    r"(?![\w(!])")
_PARTES_REF = re.compile(r"^(\$?)([A-Z]{1,3})(\$?)(\d+)$")
_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"


def _nombre_de_hoja(prefijo):
    """«'Mi hoja'!» -> «Mi hoja»."""
    p = prefijo[:-1]
    return p[1:-1].replace("''", "'") if p.startswith("'") else p


def _recorrer_refs(texto, cambio):
    """`cambio(hoja o None, match)` sobre cada referencia, sin tocar lo que va entre comillas."""
    trozos = re.split(r'("(?:[^"]|"")*")', texto or "")
    for i in range(0, len(trozos), 2):
        trozos[i] = _REF_EN_FORMULA.sub(
            lambda m: cambio(_nombre_de_hoja(m.group("hoja")) if m.group("hoja") else None, m), trozos[i])
    return "".join(trozos)


def _correr_refs(texto, propia, objetivo, desde, ampliar=True, ampliados=None):
    """Baja una fila las referencias a filas >= `desde` de `objetivo`.

    `propia`: hoja de la fórmula; None si toda referencia lleva hoja. Con `ampliar`, un rango que
    acaba justo encima de la fila nueva lo incluye.
    """
    def fila(n):
        return n + 1 if n >= desde else n

    def cambio(hoja, m):
        destino = hoja if hoja is not None else propia
        if destino is None or destino.lower() != objetivo.lower():
            return m.group(0)
        pre = m.group("hoja") or ""
        if m.group("a"):
            d1, c1, e1, f1 = _PARTES_REF.match(m.group("a")).groups()
            if not m.group("b"):
                return "%s%s%s%s%d" % (pre, d1, c1, e1, fila(int(f1)))
            d2, c2, e2, f2 = _PARTES_REF.match(m.group("b")).groups()
            n1, n2 = int(f1), int(f2)
            fin = n2 + 1 if (ampliar and n2 == desde - 1 and n1 < n2) else fila(n2)
            nuevo = "%s%s%s%s%d:%s%s%s%d" % (pre, d1, c1, e1, fila(n1), d2, c2, e2, fin)
            if fin != fila(n2) and ampliados is not None:
                ampliados.append(nuevo)
            return nuevo
        r1, r2 = m.group("f1"), m.group("f2")
        n1, n2 = int(r1.lstrip("$")), int(r2.lstrip("$"))
        fin = n2 + 1 if (ampliar and n2 == desde - 1 and n1 < n2) else fila(n2)
        return "%s%s%d:%s%d" % (pre, "$" if r1.startswith("$") else "", fila(n1),
                                "$" if r2.startswith("$") else "", fin)
    return _recorrer_refs(texto, cambio)


def _desplazar_relativas(texto, dfilas, dcols=0):
    """La fórmula copiada a otra celda: las referencias sin `$` se mueven con ella."""
    def mover(ref):
        d, col, e, f = _PARTES_REF.match(ref).groups()
        n_col = _columna(col) + (0 if d else dcols)
        n_fila = int(f) + (0 if e else dfilas)
        if n_col < 1 or n_fila < 1:
            raise _CambioInvalidoXlsx("la fórmula de la fila modelo apunta fuera de la hoja al copiarla")
        return "%s%s%s%d" % (d, _letras(n_col), e, n_fila)

    def cambio(_hoja, m):
        pre = m.group("hoja") or ""
        if m.group("a"):
            return pre + ":".join(mover(r) for r in (m.group("a"), m.group("b")) if r)
        partes = []
        for r in (m.group("f1"), m.group("f2")):
            partes.append(r if r.startswith("$") else str(int(r) + dfilas))
        return pre + ":".join(partes)
    return _recorrer_refs(texto, cambio)


def _correr_lista(sqref, objetivo, desde, ampliar=True):
    """«A1:B2 D5:D9» (sqref) con sus rangos corridos."""
    return " ".join(_correr_refs(r, objetivo, objetivo, desde, ampliar) for r in str(sqref or "").split())


def _partes_de(libro, parte, tipo):
    """Las partes de un tipo (drawing, comments, vmlDrawing, table, chart) colgadas de `parte`."""
    return [d for _i, t, d, e in libro.relaciones(parte) if t == tipo and not e and d in libro.datos]


def _correr_hoja(libro, parte, nombre, desde, ampliados):
    """Todo lo que está en la fila `desde` o debajo baja una fila, en el libro entero."""
    raiz = libro.arbol(parte)
    datos = raiz.find("{%s}sheetData" % _M)
    for row in reversed(datos.findall("{%s}row" % _M)):
        r = int(row.get("r"))
        if r < desde:
            break
        row.set("r", str(r + 1))
        for c in row.findall("{%s}c" % _M):
            m = _CELDA.match(c.get("r", ""))
            if m:
                c.set("r", "%s%d" % (m.group(1), r + 1))
    for nombre_hoja, otra in libro.hojas.items():
        otra_raiz = libro.arbol(otra)
        for f in otra_raiz.iter("{%s}f" % _M):
            if f.text and (otra == parte or nombre.lower() in f.text.lower()):
                crecen = []
                f.text = _correr_refs(f.text, nombre_hoja, nombre, desde, ampliados=crecen)
                if crecen and otra == parte:
                    ampliados.append("%s =%s" % (f.getparent().get("r"), f.text))
            if otra == parte and f.get("ref"):
                f.set("ref", _correr_lista(f.get("ref"), nombre, desde, ampliar=False))
    # Rangos de la hoja: los que crecen con el bloque y los que solo se corren.
    for etiqueta, atributo, ampliar in (("mergeCell", "ref", False), ("conditionalFormatting", "sqref", True),
                                        ("dataValidation", "sqref", True), ("hyperlink", "ref", False),
                                        ("autoFilter", "ref", True), ("selection", "sqref", False),
                                        ("selection", "activeCell", False), ("pane", "topLeftCell", False),
                                        ("ignoredError", "sqref", False), ("protectedRange", "sqref", False)):
        for el in raiz.iter("{%s}%s" % (_M, etiqueta)):
            if el.get(atributo):
                el.set(atributo, _correr_lista(el.get(atributo), nombre, desde, ampliar))
    for etiqueta in ("formula", "formula1", "formula2"):   # reglas de formato y validaciones
        for el in raiz.iter("{%s}%s" % (_M, etiqueta)):
            if el.text:
                el.text = _correr_refs(el.text, nombre, nombre, desde)
    for brk in raiz.iter("{%s}brk" % _M):
        if brk.getparent().tag == "{%s}rowBreaks" % _M and (brk.get("id") or "").isdigit() \
                and int(brk.get("id")) >= desde:
            brk.set("id", str(int(brk.get("id")) + 1))
    dimension = raiz.find("{%s}dimension" % _M)
    if dimension is not None and _limites(dimension.get("ref")):
        c1, f1, c2, f2 = _limites(dimension.get("ref"))
        dimension.set("ref", "%s%d:%s%d" % (_letras(c1), f1, _letras(c2), max(f2 + 1, desde)))
    # Tablas de Excel, nombres definidos, gráficos y tablas dinámicas.
    for tabla_parte in _partes_de(libro, parte, "table"):
        tabla = libro.arbol(tabla_parte)
        for el in [tabla] + list(tabla.iter("{%s}autoFilter" % _M)):
            if el.get("ref"):
                el.set("ref", _correr_lista(el.get("ref"), nombre, desde))
    libro_xml = libro.arbol("xl/workbook.xml")
    for nombre_def in libro_xml.iter("{%s}definedName" % _M):
        if nombre_def.text and nombre.lower() in nombre_def.text.lower():
            nombre_def.text = _correr_refs(nombre_def.text, None, nombre, desde)
    for p in [d for d in libro.datos if d.startswith("xl/charts/chart") and d.endswith(".xml")]:
        for f in libro.arbol(p).iter("{%s}f" % _C):
            if f.text and nombre.lower() in f.text.lower():
                crecen = []
                f.text = _correr_refs(f.text, None, nombre, desde, ampliados=crecen)
                ampliados.extend("el gráfico (%s)" % x for x in crecen)
    for p in [d for d in libro.datos if d.startswith("xl/pivotCache/pivotCacheDefinition") and d.endswith(".xml")]:
        for fuente in libro.arbol(p).iter("{%s}worksheetSource" % _M):
            if (fuente.get("sheet") or "").lower() == nombre.lower() and fuente.get("ref"):
                fuente.set("ref", _correr_lista(fuente.get("ref"), nombre, desde))
    # Lo dibujado sobre la hoja (anclas de 0: la fila `desde` es la `desde - 1`).
    for dibujo in _partes_de(libro, parte, "drawing"):
        for ancla in libro.arbol(dibujo).iter("{%s}from" % _XDR, "{%s}to" % _XDR):
            fila = ancla.find("{%s}row" % _XDR)
            if fila is not None and (fila.text or "").isdigit() and int(fila.text) >= desde - 1:
                fila.text = str(int(fila.text) + 1)
    for comentarios in _partes_de(libro, parte, "comments"):
        for com in libro.arbol(comentarios).iter("{%s}comment" % _M):
            if com.get("ref"):
                com.set("ref", _correr_lista(com.get("ref"), nombre, desde, ampliar=False))
    for vml in _partes_de(libro, parte, "vmlDrawing"):
        try:
            arbol_vml = libro.arbol(vml)
        except etree.XMLSyntaxError:
            libro.avisos.append("las notas de la hoja «%s» no se corrieron: revisa dónde quedan" % nombre)
            continue
        for el in arbol_vml.iter():
            if isinstance(el.tag, str) and el.tag.endswith("}Row") and (el.text or "").strip().isdigit() \
                    and int(el.text) >= desde - 1:
                el.text = str(int(el.text) + 1)
    for p in [parte] + list(libro.hojas.values()):
        libro.tocadas.add(p)


def _fila_del_total(libro, datos):
    """La primera fila cuyo primer texto empieza por «Total» (o None)."""
    for row in datos.findall("{%s}row" % _M):
        for c in row.findall("{%s}c" % _M):
            texto = libro.texto_de_celda(c).strip()
            if texto or c.find("{%s}f" % _M) is not None:
                if c.get("t") in ("s", "inlineStr", "str") and re.match(r"(?i)total\b", texto):
                    return int(row.get("r"))
                break
    return None


def _estilos_de_fila(row):
    """{columna: estilo} de una fila (None si no existe)."""
    if row is None:
        return None
    return {_CELDA.match(c.get("r", "")).group(1): c.get("s", "0")
            for c in row.findall("{%s}c" % _M) if _CELDA.match(c.get("r", ""))}


def _iguales(a, b):
    """Mismo estilo en las columnas que tienen las dos filas (una nota suelta en F no cuenta)."""
    comunes = set(a) & set(b)
    return bool(comunes) and all(a[k] == b[k] for k in comunes)


def _accion_agregar_fila(libro, c):
    parte = libro.hoja(c.get("hoja"))
    nombre = libro.nombre_de(parte)
    raiz = libro.arbol(parte)
    datos = raiz.find("{%s}sheetData" % _M)
    if datos is None:
        raise _CambioInvalidoXlsx("la hoja no tiene filas")
    filas = datos.findall("{%s}row" % _M)
    if any(not (r.get("r") or "").isdigit() for r in filas):
        raise _CambioInvalidoXlsx("esta hoja no numera sus filas: no sé insertar sin riesgo")
    valores = c.get("valores", [])
    if valores is None:
        valores = []
    if not isinstance(valores, list) or any(isinstance(v, (dict, list)) for v in valores):
        raise _CambioInvalidoXlsx("«valores» es UNA fila: [\"Concepto\", 1, 900000] (null = deja la fórmula "
                                  "de la fila modelo, si la tiene)")
    letra = str(c.get("desde_columna") or "A").strip().upper().replace("$", "")
    if not re.fullmatch(r"[A-Z]{1,3}", letra):
        raise _CambioInvalidoXlsx("«desde_columna» es una letra de columna (A, B…), no «%s»" % letra)
    col0 = _columna(letra)
    pedida = c.get("fila", c.get("antes_de_fila"))
    if pedida in (None, ""):
        total = _fila_del_total(libro, datos)
        ultima = max((int(r.get("r")) for r in filas), default=0)
        desde = total or ultima + 1
        donde = ("encima del total (que pasa a la fila %d)" % (total + 1) if total
                 else "debajo de la última fila")
    else:
        try:
            desde = int(str(pedida).strip())
        except ValueError:
            raise _CambioInvalidoXlsx("«fila» es el número de la fila nueva (10), no «%s»" % pedida)
        if not 2 <= desde <= 1048575:
            raise _CambioInvalidoXlsx("la fila %d no existe en Excel" % desde)
        donde = "en la fila %d" % desde
    por_numero = {int(r.get("r")): r for r in filas}
    # La fila modelo: la de encima; con filas en cebra, la de dos más arriba para seguir el patrón.
    modelo_pedido = c.get("formato_de")
    if modelo_pedido not in (None, ""):
        modelo_n = int(str(modelo_pedido).strip())
    else:
        modelo_n = desde - 1
        arriba, dos, tres = (_estilos_de_fila(por_numero.get(desde - k)) for k in (1, 2, 3))
        if arriba and dos and tres and not _iguales(arriba, dos) and _iguales(arriba, tres) \
                and set(arriba) & set(dos):
            modelo_n = desde - 2
        for _d, tabla in libro.tablas(parte):
            lim = _limites(tabla.get("ref"))
            if lim and tabla.get("headerRowCount", "1") != "0" and modelo_n == lim[1]:
                modelo_n = desde  # la fila de encima es encabezado: se copia la de debajo
    modelo = por_numero.get(modelo_n)
    ampliados = []
    _correr_hoja(libro, parte, nombre, desde, ampliados)
    if modelo_n >= desde:
        modelo_n += 1
    nueva = _fila_xml(datos, desde)
    if modelo is not None:
        for k, v in modelo.attrib.items():
            if k != "r":
                nueva.set(k, v)
    copiadas = []
    maestras = {f.get("si"): f for f in raiz.iter("{%s}f" % _M) if f.get("t") == "shared" and f.text}
    for celda in (modelo.findall("{%s}c" % _M) if modelo is not None else []):
        m = _CELDA.match(celda.get("r", ""))
        if not m:
            continue
        col = _columna(m.group(1))
        ref = "%s%d" % (m.group(1), desde)
        nueva_c = _celda_xml(nueva, ref, col)
        if celda.get("s"):
            nueva_c.set("s", celda.get("s"))
        k = col - col0
        if 0 <= k < len(valores) and valores[k] is not None:
            continue
        f = celda.find("{%s}f" % _M)
        if f is None or f.get("t") in ("array", "dataTable"):
            continue
        if f.get("t") == "shared":
            maestra = maestras.get(f.get("si"))
            if maestra is None:
                continue
            mm = _CELDA.match(maestra.getparent().get("r", ""))
            texto = _desplazar_relativas(maestra.text, desde - int(mm.group(2)), col - _columna(mm.group(1)))
        elif f.text:
            texto = _desplazar_relativas(f.text, desde - modelo_n)
        else:
            continue
        etree.SubElement(nueva_c, "{%s}f" % _M).text = texto
        copiadas.append("%s =%s" % (ref, texto))
    escritas = []
    for k, valor in enumerate(valores):
        if valor is None:
            continue
        ref = "%s%d" % (_letras(col0 + k), desde)
        escritas.append("%s %s" % (ref, _escribir_celda(libro, parte, ref, col0 + k, desde, valor)))
    libro.recalcular = True
    partes = ["fila %d insertada %s en «%s» con el formato de la fila %d; lo de debajo bajó una fila"
              % (desde, donde, nombre, modelo_n if modelo_n < desde else modelo_n - 1)]
    if escritas:
        partes.append("valores: " + ", ".join(escritas))
    if copiadas:
        partes.append("fórmulas copiadas: " + ", ".join(copiadas))
    if ampliados:
        partes.append("ahora incluyen la fila nueva: " + ", ".join(dict.fromkeys(ampliados)))
    return "; ".join(partes)


ACCIONES_XLSX = {
    "cambiar_celda":"hoja, celda (\"B5\"), valor: número JSON, texto, true/false, \"\" para vaciarla, o fórmula "
                     "(\"=SUMA(B2:B9;C2)\" o \"=SUM(B2:B9,C2)\": se guarda en inglés con coma). Conserva el formato "
                     "de la celda; Excel recalcula al abrir.",
    "cambiar_rango": "hoja, desde (celda de arriba a la izquierda), valores: [[fila1...], [fila2...]] con las mismas "
                     "reglas que cambiar_celda. Para poner o actualizar una tabla de datos de una vez.",
    "reemplazar": "buscar, por, hoja (opcional): cambia un texto en las celdas de texto, encabezados y pies, y (sin "
                  "hoja) en los títulos de gráficos y cuadros de texto. No toca números ni fórmulas.",
    "agregar_fila": "hoja, valores (UNA fila, desde la columna A o desde_columna; null deja la fórmula de la fila "
                    "modelo, p. ej. el subtotal), fila (opcional: el número que tendrá la nueva; sin ella va justo "
                    "encima del TOTAL, o debajo de la última), formato_de (opcional: la fila cuyo formato copia; por "
                    "defecto la de encima, siguiendo la cebra). Inserta de verdad: lo de debajo baja, y las fórmulas, "
                    "gráficos y rangos que acababan justo encima incluyen la fila nueva.",
}
_FUNCIONES_XLSX = {"cambiar_celda": _accion_cambiar_celda, "cambiar_rango": _accion_cambiar_rango,
                   "reemplazar": _accion_reemplazar, "agregar_fila": _accion_agregar_fila}
_ALIAS_XLSX = {"cambiar_celdas": "cambiar_rango", "escribir_rango": "cambiar_rango", "celda": "cambiar_celda",
               "insertar_fila": "agregar_fila", "anadir_fila": "agregar_fila", "añadir_fila": "agregar_fila"}


def editar_xlsx(origen: str, destino: str, cambios: list) -> dict:
    """Aplica `cambios` editando el XML de una copia de `origen`; gráficos, imágenes, tablas
    dinámicas, macros y formatos se copian tal cual. Solo escribe `destino` si algún cambio se
    aplicó.
    """
    informe = {"aplicados": [], "fallidos": [], "guardado": False}
    if os.path.normcase(os.path.abspath(origen)) == os.path.normcase(os.path.abspath(destino)):
        informe["fallidos"].append("el destino no puede ser el mismo fichero que el original")
        return informe
    if os.path.splitext(origen)[1].lower() == ".xlsm" and os.path.splitext(destino)[1].lower() != ".xlsm":
        informe["fallidos"].append("el libro tiene macros (.xlsm): la copia tiene que llamarse también .xlsm, "
                                   "o Excel no la abre")
        return informe
    if isinstance(cambios, dict):
        cambios = [cambios]
    if not isinstance(cambios, list) or not cambios:
        informe["fallidos"].append("«cambios» tiene que ser una lista de cambios: [{\"accion\": ...}, ...]")
        return informe
    try:
        libro = _Libro(origen)
    except (zipfile.BadZipFile, OSError, KeyError, etree.XMLSyntaxError, _CambioInvalidoXlsx) as ex:
        informe["fallidos"].append("no pude abrir el Excel (¿dañado, con contraseña o no es .xlsx?): %s" % ex)
        return informe
    import copy
    for i, c in enumerate(cambios, 1):
        accion = str((c or {}).get("accion") or (c or {}).get("action") or (c or {}).get("tipo") or "").strip().lower() \
            if isinstance(c, dict) else ""
        if not accion and isinstance(c, dict):
            claves = set(c)
            accion = ("reemplazar" if {"buscar", "por"} <= claves else
                      "cambiar_celda" if {"celda", "valor"} <= claves else
                      "cambiar_rango" if {"desde", "valores"} <= claves else "")
        accion = _ALIAS_XLSX.get(accion, accion)
        funcion = _FUNCIONES_XLSX.get(accion)
        # Cada cambio entra entero o no entra: si falla a mitad se restaura la foto tomada antes.
        antes = (copy.deepcopy(libro.arboles), set(libro.tocadas), libro.recalcular, list(libro.avisos),
                 set(libro.escritas))
        try:
            if funcion is None:
                raise _CambioInvalidoXlsx("acción desconocida «%s»; en Excel: %s" % (accion, ", ".join(ACCIONES_XLSX)))
            informe["aplicados"].append("cambio %d (%s): %s" % (i, accion, funcion(libro, c)))
        except _CambioInvalidoXlsx as ex:
            libro.arboles, libro.tocadas, libro.recalcular, libro.avisos, libro.escritas = antes
            informe["fallidos"].append("cambio %d (%s): %s" % (i, accion or "sin acción", ex))
        except Exception as ex:
            libro.arboles, libro.tocadas, libro.recalcular, libro.avisos, libro.escritas = antes
            informe["fallidos"].append("cambio %d (%s): falló (%s: %s)" % (i, accion, type(ex).__name__, ex))
    if informe["aplicados"]:
        try:
            libro.guardar(destino)
            informe["guardado"] = True
            informe["aplicados"] += ["aviso: " + a for a in dict.fromkeys(libro.avisos)]
        except Exception as ex:
            informe["fallidos"].append("no pude guardar «%s»: %s" % (destino, ex))
    return informe


def _objetos_de_hojas(ruta):
    """{nombre de hoja: "1 gráfico («Ventas»), 2 imágenes, tabla «T1» (A4:C8)"} leyendo el zip."""
    try:
        libro = _Libro(ruta)
    except Exception:
        return {}
    fuera = {}
    for nombre, parte in libro.hojas.items():
        graficos, imagenes, piezas = [], 0, []
        for _i, tipo, destino, externa in libro.relaciones(parte):
            if externa or destino not in libro.datos:
                continue
            if tipo == "drawing":
                for _i2, t2, d2, e2 in libro.relaciones(destino):
                    if e2 or d2 not in libro.datos:
                        continue
                    if t2 == "chart":
                        titulo = "".join(libro.arbol(d2).xpath(".//*[local-name()='title']//*[local-name()='t']/text()"))
                        graficos.append(titulo.strip())
                    elif t2 == "image":
                        imagenes += 1
            elif tipo == "table":
                t = libro.arbol(destino)
                piezas.append("tabla «%s» (%s)" % (t.get("displayName") or t.get("name"), t.get("ref")))
            elif tipo == "pivotTable":
                piezas.append("tabla dinámica")
        if graficos:
            con = [g for g in graficos if g]
            piezas.insert(0, "%d gráfico%s%s" % (len(graficos), "" if len(graficos) == 1 else "s",
                                                 (" (" + ", ".join(_cita(g, 40) for g in con) + ")") if con else ""))
        if imagenes:
            piezas.insert(1 if graficos else 0, "%d imagen%s" % (imagenes, "" if imagenes == 1 else "es"))
        combinadas = len(libro.arbol(parte).findall(".//{%s}mergeCell" % _M))
        if combinadas:
            piezas.append("%d %s" % (combinadas, "rango combinado" if combinadas == 1 else "rangos combinados"))
        fuera[nombre] = ", ".join(piezas)
    return fuera


def _valor_visible(v):
    import datetime
    if isinstance(v, bool):
        return "VERDADERO" if v else "FALSO"
    if isinstance(v, datetime.datetime):
        return v.date().isoformat() if (v.hour, v.minute, v.second) == (0, 0, 0) else v.isoformat(sep=" ")
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, float):
        return "%.10g" % v
    if isinstance(v, int):
        return str(v)
    return _cita(v, 120)


def inspeccionar_xlsx(ruta: str, desde: int = 0) -> str:
    """Resume el libro para pedir cambios: hojas, rango usado, objetos y celdas con su dirección;
    fórmulas con su último valor.

    `desde`: bloque por el que seguir (0 = desde el principio).
    """
    try:
        wb_f = openpyxl.load_workbook(ruta, read_only=True, data_only=False, keep_links=False)
        wb_v = openpyxl.load_workbook(ruta, read_only=True, data_only=True, keep_links=False)
    except Exception as e:
        return "[ERROR] No pude abrir «%s» como libro de Excel (¿dañado, con contraseña o no es .xlsx?): %s" % (
            os.path.basename(ruta), e)
    try:
        desde = max(int(desde or 0), 0)
    except (TypeError, ValueError):
        desde = 0
    objetos = _objetos_de_hojas(ruta)
    bloques = []
    sin_calcular = False
    try:
        for ws_f in wb_f.worksheets:
            ws_v = wb_v[ws_f.title]
            try:
                rango = ws_f.calculate_dimension()
            except ValueError:
                rango = ws_f.calculate_dimension(force=True)
            cabecera = "\nHoja «%s» — usado %s%s" % (ws_f.title, rango, (" · " + objetos[ws_f.title]) if objetos.get(ws_f.title) else "")
            max_fila = min(ws_f.max_row or 0, MAX_FILAS)
            max_col = min(ws_f.max_column or 0, MAX_COLUMNAS)
            if not max_fila or not max_col:
                bloques.append(cabecera + " · vacía")
                continue
            valores = list(ws_v.iter_rows(min_row=1, max_row=max_fila, max_col=max_col, values_only=True))
            lineas, primera = [cabecera], True
            for r, fila in enumerate(ws_f.iter_rows(min_row=1, max_row=max_fila, max_col=max_col, values_only=True), 1):
                celdas = []
                for k, v in enumerate(fila, 1):
                    if v is None or (isinstance(v, str) and not v.strip()):
                        continue
                    ref = "%s%d" % (_letras(k), r)
                    texto = getattr(v, "text", None) if not isinstance(v, (str, int, float)) else None
                    if isinstance(v, str) and v.startswith("=") or texto:
                        formula = texto or v
                        calc = valores[r - 1][k - 1] if r - 1 < len(valores) and k - 1 < len(valores[r - 1]) else None
                        if calc is None:
                            sin_calcular = True
                        celdas.append("%s %s → %s" % (ref, formula, _valor_visible(calc) if calc is not None else "?"))
                    else:
                        celdas.append("%s %s" % (ref, _valor_visible(v)))
                if celdas:
                    lineas.append("  fila %d: %s" % (r, " | ".join(celdas)))
                if len(lineas) > FILAS_POR_BLOQUE or r == max_fila:
                    if len(lineas) > 1 or primera:
                        bloques.append("\n".join(lineas))
                    lineas, primera = ["Hoja «%s» (sigue)" % ws_f.title], False
            if (ws_f.max_row or 0) > MAX_FILAS or (ws_f.max_column or 0) > MAX_COLUMNAS:
                bloques[-1] += "\n  (se enseñan hasta %d filas y %d columnas; el resto sigue en el libro)" % (MAX_FILAS, MAX_COLUMNAS)
    finally:
        wb_f.close()
        wb_v.close()
    cabecera = ("Libro «%s»: %d hoja%s (%s). Celdas por su dirección (B5) y la hoja por su nombre. Fórmulas como "
                "las guarda el fichero (en inglés y con coma) con su último valor calculado." % (
                    os.path.basename(ruta), len(wb_f.sheetnames), "" if len(wb_f.sheetnames) == 1 else "s",
                    ", ".join(wb_f.sheetnames)))
    if sin_calcular:
        cabecera += " «→ ?» = sin valor guardado (el libro no se ha abierto en Excel desde que se escribió)."
    if desde:
        cabecera = "Libro «%s», desde el bloque %d:" % (os.path.basename(ruta), desde)
    salida, total = [cabecera], len(cabecera)
    for i in range(desde, len(bloques)):
        if total + len(bloques[i]) + 1 > TOPE_INSPECCION and len(salida) > 1:
            salida.append("… (sigue: abrir_documento con desde=%d)" % i)
            break
        texto = bloques[i]
        if total + len(texto) + 1 > TOPE_INSPECCION:
            texto = texto[:TOPE_INSPECCION - total - 60].rstrip() + "\n  … (recortado)"
        salida.append(texto)
        total += len(texto) + 1
    return "\n".join(salida)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compilador JSON a Excel (.xlsx) para ATLAS")
    parser.add_argument("json_path", help="Ruta al archivo JSON de especificación")
    parser.add_argument("output_path", help="Ruta de salida para el archivo .xlsx final")
    args = parser.parse_args()

    try:
        compile_json_to_xlsx(args.json_path, args.output_path)
        try:
            if sys.platform == "win32":
                try:
                    os.startfile(args.output_path)
                except Exception:
                    os.system(f'start "" "{args.output_path}"')
            elif sys.platform == "darwin":
                import subprocess
                subprocess.run(["open", args.output_path], check=False)
            else:
                import subprocess
                subprocess.run(["xdg-open", args.output_path], check=False)
        except Exception:
            pass
    except Exception as e:
        print(f"❌ Error compilando archivo Excel: {e}", file=sys.stderr)
        sys.exit(1)
