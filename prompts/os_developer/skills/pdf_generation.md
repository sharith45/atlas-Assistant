---
name: Documentos PDF
description: PDF en Atlas: un documento de texto en PDF (informe, trabajo, carta) se hace en Word y se convierte con compile_docx_to_pdf; un diseño libre (folleto, certificado, factura) se diseña en HTML y se compila con compile_html_to_pdf; cambiar o tachar textos cortos de un PDF existente con abrir_documento y editar_documento; leer, unir o dividir PDFs.
enabled: true
---

# Documentos PDF

## 1. Qué camino tomar

| Pedido | Camino |
|---|---|
| Un **documento de texto** en PDF: informe, trabajo académico (APA), carta, acta, propuesta, hoja de vida, manual | **Word y se convierte** (sección 1.1). No se escribe HTML |
| Un **diseño libre** en PDF: folleto, certificado, diploma, invitación, factura con maqueta propia, o copiar al detalle la maqueta de otro PDF | HTML + CSS escrito con `write_file` y compilado con `compile_html_to_pdf` (secciones 2-4) |
| Cambiar una fecha, un nombre o una cifra de un PDF que ya existe | El editor: `abrir_documento` y `editar_documento` (sección 5) |
| Ocultar datos sensibles de un PDF (cédulas, cuentas) | El editor, acción `tachar` (sección 5) |
| Rehacer el contenido de un PDF | Pide el Word o el Excel del que salió; si no lo hay, crea uno nuevo |
| Leer, unir, dividir o rotar PDFs | Sección 7 |

Las herramientas van por `comando` (no están en tu lista como herramientas propias):

- `comando(nombre="compile_html_to_pdf", argumentos='{"html_path": "reporte.html", "pdf_path": "reporte.pdf"}')`
- `comando(nombre="abrir_documento", argumentos='{"ruta": "contrato.pdf"}')` — opcionales `"desde": N`, `"paginas": [2]`.
- `comando(nombre="editar_documento", argumentos='{"ruta": "contrato.pdf", "cambios": [...], "salida": "contrato_2026.pdf"}')` — sin `salida` crea `contrato_v2.pdf`; nunca edita el original.

Rutas siempre relativas a la carpeta de trabajo. No escribas scripts de Python intermedios ni compiles por consola.

### 1.1 Documento de texto en PDF: Word → PDF

El diseño lo pone el sistema (portada, estilos, tablas, numeración, referencias): tú escribes el contenido.

1. **Investiga antes de escribir**, si lleva fuentes (`websearch`, `webfetch`).
2. **La guía es la de Word.** Si no la tienes cargada, suelta esta y cárgala (no hacen falta las dos): `skill(name="pdf_generation", action="unload")` y `skill(name="docx_generation")`. Ahí están el JSON, los estilos (`apa`, `corporate`…) y los bloques (`cover_page`, `table`, `chart`, `organigrama`, `references`).
3. Escribe el JSON y compila: `comando(nombre="compile_json_to_docx", argumentos='{"json_path": "informe.json", "docx_path": "informe.docx"}')`.
4. **Mira las fotos** del Word y corrige el JSON hasta que quede bien.
5. Convierte: `comando(nombre="compile_docx_to_pdf", argumentos='{"docx_path": "informe.docx", "pdf_path": "informe.pdf"}')`. Es la misma conversión de las fotos: el PDF sale igual que lo que miraste.
6. En `done`, el entregable es **el PDF** (el Word solo si también lo pidieron).

Un cambio después se hace en el JSON (o con `editar_documento` sobre el Word) y se vuelve a convertir; el PDF no se remienda.

## 2. Diseño libre en HTML: el flujo

Las secciones 2, 3, 4, 6 y 8 son solo de este camino. Un informe, una carta o un trabajo APA van por la 1.1; sus estilos de la tabla de la sección 4 se usan únicamente si te piden HTML expresamente.

1. Escribe el `.html` autocontenido con `write_file`: todo el CSS en `<style>`, sin archivos externos, sin fuentes por URL, sin JavaScript.
2. Compila: `comando(nombre="compile_html_to_pdf", argumentos='{"html_path": "reporte.html", "pdf_path": "reporte.pdf"}')`.
3. Mira las fotos de las páginas que llegan (sección 6); corrige el HTML y vuelve a compilar.

Lo que el compilador ya hace por ti:

- **«Página X de Y»** al pie, a la derecha, en todas las páginas. No lo escribas en el HTML. Para un texto a la izquierda del pie: `<meta name="pdf-pie" content="SJM Retail · Confidencial">`. Para quitarlo: `<meta name="pdf-numeros" content="no">` (también se quita solo si el `@page` deja el margen de abajo a 0).
- **Manda tu `@page`**: si declaras tamaño y márgenes, esos valen tal cual. Sin `@page`, papel carta con márgenes de 18/16/20/16 mm (arriba, lados, abajo).
- Fondos y colores se imprimen; el PDF lleva marcadores de los títulos.

## 3. Plantilla base

```html
<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="pdf-pie" content="SJM Retail S.A.S. · Propuesta técnica">
  <style>
    @page { size: Letter; margin: 18mm 16mm 20mm 16mm; }   /* A4: size: A4 */
    * { box-sizing: border-box; }
    body { margin: 0; font-family: Calibri, Arial, sans-serif; font-size: 10.5pt; line-height: 1.5; color: #262626; }
    h1 { font-size: 22pt; color: #1F3A5F; margin: 0 0 4mm; }
    h2 { font-size: 14pt; color: #1F3A5F; margin: 8mm 0 2mm; break-after: avoid; }
    h3 { font-size: 11.5pt; color: #3D5677; margin: 5mm 0 1.5mm; break-after: avoid; }
    p { margin: 0 0 3mm; }
    .subtitulo { font-size: 12pt; color: #595959; margin-bottom: 8mm; }
    table { width: 100%; border-collapse: collapse; margin: 3mm 0 2mm; font-size: 9.5pt; break-inside: avoid; }
    thead { display: table-header-group; }   /* el encabezado se repite si la tabla cruza de página */
    th { background: #1F3A5F; color: #fff; text-align: left; padding: 2mm 3mm; }
    td { padding: 1.8mm 3mm; border-bottom: 0.5pt solid #DDE3EA; }
    td.num, th.num { text-align: right; }
    tr.total td { font-weight: bold; border-top: 1pt solid #1F3A5F; background: #EEF1F4; }
    .nota { font-size: 8.5pt; color: #595959; }
    .destacado { background: #EEF1F4; border-left: 3pt solid #1F3A5F; padding: 3mm 4mm; margin: 4mm 0; break-inside: avoid; }
    figure { margin: 4mm 0; text-align: center; break-inside: avoid; }
    figcaption { font-size: 8.5pt; color: #595959; margin-top: 1.5mm; }
    .salto { break-before: page; }
  </style>
</head>
<body>
  <h1>Propuesta técnica de migración</h1>
  <p class="subtitulo">Infraestructura, costos y plan para SJM Retail · 30 de octubre de 2026</p>

  <h2>1. Resumen ejecutivo</h2>
  <p>La migración busca <strong>reducir los tiempos de caída</strong> y el costo total en tres años.</p>
  <div class="destacado"><strong>Conclusión.</strong> Una sola caída larga en diciembre cuesta más que siete meses de la infraestructura propuesta.</div>

  <h2>2. Presupuesto</h2>
  <table>
    <thead><tr><th>Concepto</th><th class="num">Mensual (COP)</th><th class="num">Anual (COP)</th></tr></thead>
    <tbody>
      <tr><td>Servidores</td><td class="num">850.000</td><td class="num">10.200.000</td></tr>
      <tr class="total"><td>Total</td><td class="num">850.000</td><td class="num">10.200.000</td></tr>
    </tbody>
  </table>
  <p class="nota">Fuente: tarifa del proveedor a octubre de 2026.</p>

  <h2 class="salto">3. Anexo</h2>
  <p>Contenido en página nueva…</p>
</body>
</html>
```

Los márgenes los pone SOLO el `@page`: nada de `padding` en `body` encima (saldrían dobles).

## 4. Reglas de diseño

- **El estilo se elige por el TIPO de documento y por lo que pidió la persona**, nunca el mismo para todo. La plantilla de §3 es la «corporativa»; para las demás cambia solo estas piezas del `<style>`:

| Estilo | Para qué | Qué cambia en el CSS |
|---|---|---|
| corporativo | informes, propuestas, actas | la plantilla tal cual (Calibri, títulos `#1F3A5F`, `th` de fondo `#1F3A5F`) |
| moderno | hoja de vida, propuesta de tecnología, portafolio | `font-family: "Segoe UI", Calibri, sans-serif`; títulos `#0F766E`; `h2 { border-left: 4px solid #0F766E; padding-left: 3mm }`; `th { background: #E6F2F1; color: #0F766E }` |
| elegante | carta formal, certificado, invitación seria | `font-family: Georgia, Cambria, serif`; títulos `#1C1C1C` en versalitas (`font-variant: small-caps; letter-spacing: .06em`) y centrados; filetes `#8C6D3F`; tablas solo con rayas horizontales, sin fondos |
| minimalista | memo, nota interna, documento breve | todo negro y grises (`#111`, `#595959`); títulos sin color, solo tamaño y peso; mucho aire; sin fondos |
| creativo | folleto, evento, invitación informal | títulos en `"Century Gothic", "Trebuchet MS", sans-serif`; `#5B21B6` con acento `#F97316`; `h1` dentro de una banda de color a todo el ancho con texto blanco |
| apa | trabajo académico «con normas APA» | `"Times New Roman"` 12 pt, `line-height: 2`, `p { text-indent: 12.7mm; margin: 0 }`, márgenes `@page { margin: 25.4mm }`, todo negro, título 1 centrado en negrita, 2 a la izquierda en negrita, 3 en negrita cursiva; referencias con `padding-left: 12.7mm; text-indent: -12.7mm`; y `<meta name="pdf-numeros" content="arriba">` (número arriba a la derecha, sin pie). Si lo piden «en Word», mejor el estilo `apa` del Word |

- Sin emojis ni iconos informales en ninguno; un solo color de acento; cuerpo gris oscuro o negro.
- Interlineado 1,4-1,6; espacio entre párrafos de 3-4 mm; celdas con aire (`padding` de 2-3 mm).
- Números a la derecha y con el formato de Colombia («$1.750.905», «99,9 %»); fechas «30 de octubre de 2026».
- **Saltos**: `break-before: page` para empezar página; `break-inside: avoid` en tablas cortas, recuadros y figuras; `break-after: avoid` en los títulos para que no queden solos al pie.
- Funciona: CSS en `<style>`, fuentes del sistema (Calibri, Arial, Georgia, Times New Roman), tablas, imágenes en base64 o por ruta absoluta, SVG en línea.
- Evita: `position: fixed` (se repite o se rompe entre páginas), JavaScript (no se ejecuta), fuentes por URL, CSS Grid complejo (usa tablas), SVG externo en `<img>`.

## 5. Editar un PDF que ya existe

Un PDF no tiene párrafos: cada línea está fija en la página. El editor quita el texto viejo y escribe el nuevo en la misma línea, con su tamaño y color y una letra estándar parecida (Helvetica o Times); si el nuevo es más largo, se achica hasta un 30 %. Imágenes y dibujos de debajo se quedan.

`abrir_documento` devuelve las líneas numeradas de cada página:

```
Documento PDF: 3 páginas, carta. En un PDF solo se cambian textos cortos en su mismo sitio («reemplazar», «tachar»)…
Página 1:
  l1: CONTRATO DE PRESTACIÓN DE SERVICIOS
  l2: Montería, 15 de enero de 2024
```

| Acción | Campos | Qué hace |
|---|---|---|
| `reemplazar` | `buscar`, `por`, opcional `pagina` | Cambia un texto de UNA línea en su sitio. Con `"por": ""` lo borra |
| `tachar` | `buscar`, opcional `pagina` | Quita el texto del PDF y deja un recuadro negro (datos sensibles: el texto ya no se puede copiar) |

```json
[
  {"accion": "reemplazar", "buscar": "15 de enero de 2024", "por": "15 de enero de 2026"},
  {"accion": "reemplazar", "buscar": "Ana Gómez", "por": "Carlos Ruiz", "pagina": 3},
  {"accion": "tachar", "buscar": "1.067.234.567"}
]
```

- Busca un trozo corto y de una sola línea, tal como lo enseña `abrir_documento`.
- Un PDF escaneado (solo imágenes) no se edita: dilo y pide el original.
- Para cambios grandes (párrafos, tablas, páginas nuevas) no remiendes el PDF: rehazlo desde su Word o con un HTML nuevo.

## 6. Revisar mirando las páginas

Después de compilar o editar, el sistema saca fotos del PDF y te las pone delante. Para una página en grande: `comando(nombre="abrir_documento", argumentos='{"ruta": "reporte.pdf", "paginas": [2]}')`. Busca texto cortado o que se monta, tablas partidas, títulos solos al pie, páginas casi vacías, márgenes dobles, contraste pobre; corrige el HTML, recompila y vuelve a mirar. Sin fotos, guíate por `abrir_documento` y dilo en el resumen.

## 7. Leer y operar PDFs existentes

Para leer el texto basta `abrir_documento`. Para unir, dividir, rotar o cifrar, un script corto con `pypdf`, ejecutado con `execute_command`:

```python
from pypdf import PdfReader, PdfWriter
w = PdfWriter()
for archivo in ["doc1.pdf", "doc2.pdf"]:          # unir
    for pagina in PdfReader(archivo).pages:
        w.add_page(pagina)
with open("combinado.pdf", "wb") as f:
    w.write(f)
# dividir: w.add_page(PdfReader("x.pdf").pages[i]); rotar: pagina.rotate(90); cifrar: w.encrypt("clave")
```

## 8. Antes de entregar (camino HTML)

- [ ] `<meta charset="UTF-8">`, todo el CSS en `<style>`, ninguna ruta externa que pueda faltar.
- [ ] Márgenes solo en `@page`; sin pie ni números de página escritos a mano.
- [ ] `compile_html_to_pdf` devolvió `[SUCCESS]` y miraste las páginas.
- [ ] Datos, fechas y tablas con el contenido real, sin marcadores sin llenar.
- [ ] Primero se investiga y luego se escribe. Referencias, cifras y datos de fuentes: buscados con `websearch` y abiertos con `webfetch`, nunca de memoria; se cita la página exacta que se abrió.
- [ ] Letra del cuerpo de 10,5 pt o más. Si no cabe, hay más páginas o menos texto: no se encoge.
- [ ] Si se pidió el mismo diseño que otro documento: misma letra y tamaño, misma portada y mismas figuras, comparadas con sus fotos a tamaño grande. El número de páginas no es un objetivo: no se encoge la letra para cuadrarlo.
- [ ] El HTML es solo la fuente: se entrega el PDF, y a un PDF no se le pasa `inspect_web` ni revisión a anchos de móvil.
