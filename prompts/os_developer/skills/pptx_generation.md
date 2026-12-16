---
name: Presentaciones PowerPoint (PPTX)
description: Hacer presentaciones como las haría un buen diseñador: nuevas sin base (python-pptx), editar un .pptx sin perder su diseño (abrir_documento / editar_documento), una nueva con la plantilla o el diseño de otra, ponerle a una el diseño y el logo de otra, recrear un diseño visto en una imagen o un PDF; con imágenes, gráficos, tablas y referencias bien puestas.
enabled: true
---

# Presentaciones PowerPoint (.pptx)

La persona lo pide con sus palabras («hazme una expo bonita de…», «ponle la plantilla de la U», «arréglame esta», «añádele una de conclusiones»). Lo que quiere siempre es lo mismo: que quede como si la hubiera hecho alguien que sabe. Eso lo decide §3; el camino lo decide §1.

## 1. Qué camino tomar

| Encargo | Camino |
|---|---|
| Una presentación nueva, sin ninguna base ni plantilla | Script `generar_presentacion_[tema].py` con python-pptx (§4), ejecutado con `execute_command`, y revisión con fotos (§6). |
| Cambiar algo de un .pptx recibido: textos, cifras, notas, una tabla, los datos de un gráfico, duplicar / borrar / mover / ocultar diapositivas | `abrir_documento` + `editar_documento` (§2). **Nunca lo rehagas** con tu propio diseño: se pierden patrón, logo, colores y diseños. |
| Una diapositiva o presentación NUEVA con el diseño de otra o de una plantilla (.pptx / .potx): «a partir de esta», «con la plantilla de la universidad hazme una sobre…» | Se entrega SOLO lo nuevo, nunca la base con lo nuevo en medio. Diseños con marcadores: `nueva_diapositiva` (con sus imágenes, gráficos y tablas) + `borrar_diapositiva` de las de la base en UNA llamada (§2). Sin marcadores (Canva): reutiliza SUS diapositivas (§5.3, «Sin marcadores»). |
| Añadir diapositivas a ESA presentación: «agrégale», «mete una sobre…» | `nueva_diapositiva` con `a_posicion` (§2); se entrega entera con la nueva. |
| Una presentación que YA existe con el diseño, el logo o la marca de agua de otra, o «mejórala» / «ponle imágenes»: «ponle el diseño de esta», «pásala a nuestra plantilla» | `editar_documento` con `aplicar_diseno_de` (§5.1) y, en la llamada siguiente, un `poner_imagen` (solo diapositiva y ruta) por diapositiva; `cambiar_texto` y `borrar_forma` para el resto; nunca un script. |
| Recrear un diseño que solo está en una imagen, un PDF o una web | Míralo, saca paleta, letras y disposición, y script (§5.2). |
| «Hazla más bonita», «dale un aire profesional» sin otra plantilla | Sobre ella misma con el editor: la forma de cada diapositiva según §3 (`cambiar_diseno`, `vinetas`, `anclar`), letras y tamaños coherentes con `estilo_texto`, imágenes con `poner_imagen`, fondo con `cambiar_fondo`; nunca se rehace desde cero. Si la persona tiene una plantilla suya, `aplicar_diseno_de`. |

`compile_yaml_to_pptx` no es la vía: da siempre la misma rejilla.

## 2. Editar un .pptx recibido

**Las medidas las pone el editor.** Tú no mides ni mueves cajas: `poner_imagen`, `poner_tabla` y `poner_texto` SIN x/y, y lo que se pise lo aparta él. x/y y `mover_forma`, solo si la persona dijo dónde o de qué tamaño.

1. Ábrelo UNA vez, sin `paginas`: `comando(nombre="abrir_documento", argumentos='{"ruta": "informe.pptx"}')`. Devuelve el tema, los diseños con sus marcadores, los fondos e imágenes del patrón y, por diapositiva, cada forma con su id `d<diapositiva>f<forma>` (`d3f5`), tipo, posición, letra y texto por párrafo; tablas, gráficos, notas, avisos y las miniaturas de TODAS. `paginas` es para ver luego en grande la que no se lee; el `.md` de la carpeta sobra. Si no cabe todo, la última línea dice con qué `desde` seguir; para otra con su diseño basta la cabecera y las miniaturas: no sigas.
2. Cámbialo: `comando(nombre="editar_documento", argumentos='{"ruta": "informe.pptx", "cambios": [...], "salida": "informe_v2.pptx"}')`. Sin `salida` crea `informe_v2.pptx`, `_v3`…; el original no se toca. El resultado dice qué se aplicó y qué falló, con fotos: corrige solo lo fallido.

| `accion` | Campos | Qué hace |
|---|---|---|
| `reemplazar` | `buscar`, `por`, `en` (opc.) | Cambia un texto conservando el formato de cada palabra. Sin `en`: todas las diapositivas con tablas, grupos, SmartArt y títulos de gráfico. `en`: `"d3"`, `"d3f5"`, `"notas"`, `"patron"` (pie y textos fijos del patrón) o `"todo"`. |
| `cambiar_texto` | `forma`, `texto`; opc. `vinetas`, `sangria_francesa`, `alinear`, `tamano` | TODO el texto de la forma, un párrafo por línea (`\n`); cada párrafo conserva el formato del que había, palabra a palabra. Salto DENTRO del párrafo: `↵`; tabulador: `⇥`. |
| `cambiar_celda` | `forma`, `fila`, `columna`, `texto` | Una celda de una tabla (desde 1). |
| `cambiar_notas` | `diapositiva`, `texto` | Notas del orador (las crea si no había). |
| `duplicar_diapositiva` | `diapositiva`, `a_posicion` (opc.) | Copia con fondo, imágenes, gráficos y SmartArt propios y sus notas; por defecto, justo detrás. |
| `borrar_diapositiva` | `diapositiva`: una (`3`) o varias (`[1, 2]`, `"1-13"`) | Limpia también secciones, presentaciones personalizadas y enlaces a ella. |
| `nueva_diapositiva` | `diseno` (de `abrir_documento`), `textos` (`{"0": "Título", "1": "punto\n  subpunto"}` por `idx`, o `{"texto", "vinetas", "sangria_francesa", "alinear", "anclar", "tamano"}`; dos espacios = segundo nivel; `**así**` negrita, `*así*` cursiva), `sin_vinetas`, `imagen` (ruta, o `{"ruta", "marcador", "recortar", "completa"}`; `imagenes`: lista), `grafico` (`{"tipo": "barras"|"columnas"|"lineas"|"circular", "categorias", "series", "titulo"}`; `graficos`: lista), `tabla` (`{"encabezado", "filas"}`; `tablas`: lista), `a_posicion`, `notas` | Diapositiva con ese diseño: fondo, logo, letras y viñetas los pone él; imagen, gráfico y tabla van al hueco libre (si los dos cuerpos llevan texto, lo junta a la izquierda y la pieza va a la derecha; una pieza sola o un texto solo ocupan las dos columnas); quita los marcadores sin texto; `completa` pone la imagen a toda la diapositiva con una banda tras el título. |
| `mover_diapositiva` | `diapositiva`, `a_posicion` | Posición final, desde 1. |
| `ocultar_diapositiva` | `diapositiva`, `ocultar` | La oculta en la proyección sin borrarla. |
| `borrar_forma` | `forma` | Quita una forma o un grupo entero. |
| `mover_forma` | `forma` y uno o varios de `x`, `y`, `ancho`, `alto` (cm) | Recoloca o redimensiona una forma, un grupo o una tabla (sus columnas se escalan); una imagen no se deforma (una medida guarda la proporción; las dos, recorta). |
| `duplicar_forma` | `forma`, `x` e `y` (opc.) | Otra igual en la misma diapositiva (tarjeta, círculo; un gráfico, con datos propios); sin `x`/`y` va debajo; da el id nuevo. |
| `poner_imagen` | `diapositiva`, `ruta`; opc. `completa`, `x`, `y`, `ancho`/`alto`, `recortar` | Una imagen en una diapositiva que YA existe. Dala SIN x/y: el editor le hace sitio (columna libre, o estrecha la tabla o el cuerpo). Con x/y, lo que pise se estrecha, o la recoloca él y te lo dice. `completa`: toda la diapositiva, detrás de todo. |
| `cambiar_imagen` | `forma` (una imagen), `ruta` | Otra imagen en su misma caja y capa, sin deformarla: así se rellena una diapositiva duplicada de Canva. |
| `poner_tabla` | `diapositiva`, `encabezado`, `filas`; opc. `x`, `y`, `ancho`, `alto` | Una tabla con la cabecera del color del tema, letra del tema, anchos según el contenido y cifras a la derecha; sin medidas le busca sitio. |
| `poner_texto` | `diapositiva`, `texto`; opc. `como` ("d3f5": copia su formato), `tamano`, `x`, `y`, `ancho` | Un cuadro de texto NUEVO (sin sitio, busca hueco); da su id. |
| `estilo_texto` | `forma` y lo que cambie: `tamano`, `negrita`, `cursiva`, `subrayado`, `color` (hex), `letra`, `alinear` | La letra de una forma (o de un `parrafo`); lo que la persona pida así (Arial, 12 pt) vale y la revisión no lo cobra. |
| `cambiar_diseno` | `diapositiva`, `diseno` | Otro diseño para una diapositiva que ya existe; el contenido se queda donde está. |
| `cambiar_fondo` | `diapositiva`, `color` (hex) o `imagen` | El fondo de esa diapositiva (un color tapa el logo que el diseño pinta en su fondo: te lo dice). |
| `ordenar_forma` | `forma`, `orden` (frente, atras, adelante, detras) | Capas. |
| `cambiar_datos_grafico` | `forma`, `categorias`, `series` `[{"nombre", "valores"}]` | Datos nuevos de un gráfico de categorías, con su libro de datos. |
| `aplicar_diseno_de` | `plantilla` (la otra .pptx / .potx) | Le pone el diseño de la otra conservando todo el contenido (§5.1). |

```json
[{"accion": "reemplazar", "buscar": "2025", "por": "2026", "en": "todo"},
 {"accion": "cambiar_texto", "forma": "d2f3", "texto": "16 proyectos activos\nNómina cerrada a tiempo"},
 {"accion": "cambiar_datos_grafico", "forma": "d3f4", "categorias": ["Montería", "Cereté"], "series": [{"nombre": "2026", "valores": [13, 9]}]},
 {"accion": "borrar_diapositiva", "diapositiva": 5}]
```

- **Números de diapositiva e ids: los de `abrir_documento`**, aunque en la misma llamada muevas, dupliques o borres. La copia de un duplicado tiene ids nuevos: primero la estructura, luego `abrir_documento` del resultado y después el texto de la copia.
- Un dato que se repite (año, nombre, cifra) va con `reemplazar`. **Corregir palabras** (tildes, un nombre): `reemplazar` con `en` = la forma; `cambiar_texto` reescribe la forma entera y baja la letra si ya no cabe.
- **Más huecos que contenido** (4 tarjetas y tienes 3): quita el GRUPO entero con `borrar_forma`; un marcador vacío, también.
- **Una presentación nueva con el diseño de otra**: UNA llamada sobre la base, con un nombre propio en `salida`, y se entrega lo que sale:

```json
[{"accion": "nueva_diapositiva", "diseno": "Dos objetos", "textos": {"0": "Seguridad informática", "1": "Confidencialidad\nIntegridad\nDisponibilidad", "2": "Ransomware\nPhishing"}},
 {"accion": "nueva_diapositiva", "diseno": "Título y objetos", "textos": {"0": "Incidentes por año"}, "grafico": {"tipo": "columnas", "categorias": ["2024", "2025", "2026"], "series": [{"nombre": "Incidentes", "valores": [12, 19, 27]}]}},
 {"accion": "borrar_diapositiva", "diapositiva": "1-13"}]
```

  **Así se copia una guía**: cada diapositiva en SUS diseños y marcadores (título en el del título, texto en el del cuerpo; `imagen`, `grafico` y `tabla` en la misma llamada; fotos con `"recortar": true`). Nunca cuadros de texto propios ni letras a mano: es lo que hace que «no se parezca». Una línea = un párrafo; la viñeta la pone el diseño: no escribas «•». Varias: un `nueva_diapositiva` por cada una, en orden; el cierre puede ir sin `textos` si su diseño ya lo trae. El editor baja la letra hasta que quepa (nunca de 14), la iguala entre columnas y da los ids de las nuevas. Lo que falle o se vea mal en las fotos: OTRA llamada al editor sobre esa versión (`cambiar_texto` más corto, `mover_forma`), nunca un script: el editor encadena la versión que se entrega. Con `cambios_archivo`, su `write_file` va en la MISMA respuesta.
- **Una más en ESA presentación**: `nueva_diapositiva` con `a_posicion` (y el índice con `cambiar_texto`). Sin marcadores, `duplicar_diapositiva` de la más parecida y ajusta la copia tras abrirla.
- **Sin scripts para inspeccionar ni para comprobar**: lo de la base está en la cabecera de `abrir_documento`; lo aplicado, en la respuesta de `editar_documento`; el resultado, en `abrir_documento` de la versión nueva. Nada de `python -c` ni `inspect_*.py`.
- **Todos los cambios en UNA llamada**, y otra solo para lo que falló. Se entrega la última versión con su nombre; el original no se renombra, mueve ni borra.

## 3. Lo que hace buena una presentación (siempre, con plantilla o SIN base)

- **Una idea por diapositiva.** El título es la conclusión, en una línea («Cada bit añade 6 dB», no «Bits»); sin punto final.
- **Poco texto, bien partido, pero con sustancia**: hasta 6 líneas por cuerpo y unas 12 palabras por línea; dos niveles como mucho; cifra y unidad juntas («20 kHz»). Si no cabe, se parte en dos diapositivas, no se baja la letra. Y al revés: una diapositiva de solo texto explica algo de verdad (3-5 ideas desarrolladas o un párrafo de 40-60 palabras), nunca una frase suelta con media diapositiva vacía; la frase suelta es solo para la cita, la cifra o la sección.
- **La forma la decide el contenido**, no siempre título + viñetas. Con la plantilla, cada forma es una receta de `nueva_diapositiva`:
  - *Portada*: diseño de título, subtítulo con autor, programa y fecha; una imagen si el diseño la deja.
  - *Agenda*: 4-6 bloques, en una o dos columnas.
  - *Sección*: el título grande y en medio de la diapositiva (`{"0": {"texto": "1. La red", "alinear": "centro", "anclar": "centro", "tamano": 40}}`) y, si el diseño tiene cuerpo, una línea con lo que viene en el bloque.
  - *Una idea o cita*: un párrafo grande sin viñetas (`{"1": {"texto": "…", "vinetas": false, "tamano": 28}}`; queda centrado en su caja); una cita, en cursiva con el autor debajo.
  - *Lista*: 3-6 puntos cortos, cada uno con negrita en lo que importa.
  - *Comparación*: dos cuerpos del diseño de dos columnas, títulos cortos en negrita arriba de cada uno.
  - *Imagen protagonista*: título corto + `imagen` con `"completa": true` (sin texto de cuerpo).
  - *Imagen con texto*: cuerpo con 3-4 puntos e `imagen` sin marcador: va al hueco, sin deformarse.
  - *Cifras*: la cifra grande (`{"vinetas": false, "alinear": "centro", "tamano": 44}`) en un cuerpo y su lectura en el otro, o 3-4 cifras en una tabla de una fila.
  - *Gráfico y conclusión*: `grafico` en el hueco y el título diciendo lo que el gráfico demuestra; dos comparados: `graficos` en «Dos objetos» sin textos 1 y 2, mismas categorías en el mismo orden.
  - *Tabla*: `tabla` con cabecera, hasta 6 filas × 5 columnas; más que eso, dos tablas o un gráfico.
  - *Cronología*: una lista con el año en negrita al principio de cada línea.
  - *Conclusiones*: 3-5 ideas; la última, la que debe recordarse. **El final va siempre en este orden: conclusiones → referencias → cierre.**
  - *Referencias*: buscadas con `websearch` y abiertas con `webfetch`, nunca de memoria; una por párrafo, APA, URL al final, `"sangria_francesa": true`, 14-16 pt, a lo ancho, en orden alfabético.
  - *Cierre*: el diseño de la plantilla que ya lo trae («Gracias», logo), sin inventarle texto.
  Nunca tres seguidas iguales, y cada dos o tres de texto, una visual.
- **Imágenes**: donde la idea es visual (un lugar, un objeto, un proceso), no de relleno. Todas las de una presentación con el mismo estilo: la misma frase de estilo al final de cada `generate_image` («ilustración plana, azul y blanco, sin texto»), nunca texto dentro de la imagen. 16:9 si va completa, 4:3 si va al lado del texto.
- **Gráficos**: partes de un todo → `circular` (hasta 6 porciones); comparar categorías → `columnas` (`barras` si los nombres son largos); evolución en el tiempo → `lineas`. Datos reales y su fuente en las `notas` o en una línea del cuerpo. Un `titulo` corto en cada gráfico.
- **Plantilla y marca**: logo, bandas y colores salen del diseño; nada se pone encima del logo ni del pie. El editor sube el título a la cabecera (a la altura del logo, a su derecha) cuando el diseño lo dejaba a media diapositiva con hueco encima, y sube el cuerpo con él: no lo bajes tú. Si la persona pide una letra, un color o un tamaño, se respeta con `estilo_texto`.
- **Notas del orador** en `notas`, nunca en una caja de la diapositiva.
- **Antes de entregar**, las miniaturas de TODAS juntas (`abrir_documento`) y, en este orden: texto que se sale o se corta, solapes, letra menor de 14, títulos a distinta altura, imágenes estiradas o pixeladas, gráficos ilegibles, restos de plantilla y marcadores vacíos. Lo que la «🧐 Revisión del acabado» diga, se arregla antes de `done`.

## 4. Solo SIN base: diseño propio con python-pptx

- **Paleta elegida para ESTE tema**, nunca un azul genérico ni un oscuro por defecto: un dominante (60-70 %), uno o dos de apoyo y UN acento. Fondo claro en las de contenido; oscuro solo en portada y cierre.
- **Un motivo visual repetido** (números en círculos del dominante, marcos redondeados); nada de barras de acento bajo el título ni franjas en los bordes: delatan una presentación hecha por IA.
- **Letra**: títulos 36-44 pt en negrita, iguales en todas; subtítulos 20-24; cuerpo 16-18 y **nunca menos de 14**; pies 10-12. Calibri, Arial, Cambria (títulos en Cambria y cuerpo en Calibri); nunca Aptos. En Linux, Carlito mide como Calibri.
- **Márgenes** de 0,5" como mínimo y huecos iguales entre bloques; cuerpo a la izquierda (centrado solo en portada o cita); contraste claro/oscuro, nunca gris claro sobre blanco.
- **Que el texto quepa lo decide la caja**, no el autoajuste: `texto()` avisa si no cabe.

```python
import sys
from pathlib import Path
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
CARPETA = Path(__file__).parent
C = {"oscuro": "0B1F33", "dominante": "0E7C86", "suave": "E8F3F4", "acento": "F2A541",
     "fondo": "FFFFFF", "texto": "1E293B", "texto_suave": "5B6B7A", "claro": "FFFFFF"}  # paleta de ESTE tema
TITULOS, CUERPO, ANCHO, ALTO, MARGEN, AVISOS = "Cambria", "Calibri", 13.333, 7.5, 0.6, []

def rgb(h): return RGBColor.from_string(C.get(h, h))

def renglones(texto, ancho_in, tam, negrita=False):
    por_linea = max(1, int(ancho_in * 72 / (tam * (0.48 if negrita else 0.45))))
    return sum(max(1, -(-len(l) // por_linea)) for l in texto.split("\n"))

def texto(s, x, y, w, h, contenido, tam=18, color="texto", negrita=False, fuente=CUERPO,
          alinear=PP_ALIGN.LEFT, anclaje=MSO_ANCHOR.TOP, espacio=6):
    tf = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)).text_frame
    tf.word_wrap, tf.auto_size, tf.vertical_anchor = True, MSO_AUTO_SIZE.NONE, anclaje
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, linea in enumerate(contenido.split("\n")):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = alinear
        if i: p.space_before = Pt(espacio)
        r = p.add_run(); r.text = linea            # la letra va en cada trozo, no solo en el párrafo
        r.font.size, r.font.bold, r.font.name, r.font.color.rgb = Pt(tam), negrita, fuente, rgb(color)
    if renglones(contenido, w, tam, negrita) * tam * 1.2 / 72 > h * 1.05:
        AVISOS.append(f"diapositiva {len(prs.slides)}: «{contenido[:40]}» no cabe en {h} in")
    if tam < 14 and len(contenido) > 80:
        AVISOS.append(f"diapositiva {len(prs.slides)}: «{contenido[:40]}» va a {tam} pt; el cuerpo no baja de 14")
    return tf

def vinetas(s, x, y, w, h, items, tam=18):
    tf = texto(s, x, y, w, h, "\n".join(items), tam, espacio=10)
    for p in tf.paragraphs:                        # viñeta de verdad; nunca «• » escrito
        ppr = p._p.get_or_add_pPr()
        ppr.set("marL", str(Emu(Inches(0.28)))); ppr.set("indent", str(-Emu(Inches(0.28))))
        ppr.insert_element_before(ppr.makeelement(qn("a:buChar"), {"char": "•"}), "a:tabLst", "a:defRPr", "a:extLst")

def forma(s, x, y, w, h, color, tipo=MSO_SHAPE.RECTANGLE):
    f = s.shapes.add_shape(tipo, Inches(x), Inches(y), Inches(w), Inches(h))
    f.fill.solid(); f.fill.fore_color.rgb = rgb(color); f.line.fill.background(); f.shadow.inherit = False
    return f

def titulo(s, contenido):                          # mismo sitio y tamaño en todas las de contenido
    if renglones(contenido, ANCHO - 2 * MARGEN, 36, True) > 1:
        AVISOS.append(f"diapositiva {len(prs.slides)}: el título «{contenido}» no cabe en una línea")
    texto(s, MARGEN, 0.45, ANCHO - 2 * MARGEN, 0.75, contenido, 36, "texto", True, TITULOS, anclaje=MSO_ANCHOR.BOTTOM)

def nueva(fondo="fondo"):
    s = prs.slides.add_slide(prs.slide_layouts[6])  # en blanco: sin base no hay marcadores que valgan
    s.background.fill.solid(); s.background.fill.fore_color.rgb = rgb(fondo)
    return s

prs = Presentation()
prs.slide_width, prs.slide_height = Inches(ANCHO), Inches(ALTO)  # 16:9 de verdad
s = nueva("oscuro")                                 # portada
texto(s, MARGEN, 2.05, 6.9, 2.0, "Señales analógicas\ny digitales", 44, "claro", True, TITULOS, espacio=0)
s.shapes.add_picture(str(CARPETA / "onda.png"), Inches(7.9), Inches(1.0), height=Inches(5.5))
s = nueva()                                         # gráfico nativo + conclusión
titulo(s, "Cada bit añade unos 6 dB de relación señal-ruido")
datos = CategoryChartData(); datos.categories = ["8 bits", "16 bits", "24 bits"]; datos.add_series("SNR (dB)", (49.9, 98.1, 146.3))
g = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(MARGEN), Inches(1.55), Inches(7.4), Inches(5.0), datos).chart
g.has_legend = g.has_title = False; g.font.size, g.font.name = Pt(14), CUERPO
plot = g.plots[0]; plot.gap_width = 70; plot.has_data_labels = True
plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END; g.value_axis.visible = False; g.value_axis.has_major_gridlines = False
forma(s, 8.5, 1.75, 4.23, 4.6, "suave", MSO_SHAPE.ROUNDED_RECTANGLE).adjustments[0] = 0.05
vinetas(s, 8.85, 2.1, 3.6, 3.0, ["N = bits por muestra", "16 bits ya superan el oído"])
prs.save(str(CARPETA / "presentacion_senales.pptx"))
for aviso in AVISOS: print("⚠ AVISO:", aviso)
```

Patrones para alternar (13,333 × 7,5 in): portada / cierre con fondo oscuro e imagen a la derecha; cita o sección con fondo dominante; columnas con figura (2-4, panel suave, círculo con número, nombre 22 pt y texto 18); imagen + pasos; cifras grandes de 40-60 pt del mismo tamaño; gráfico + conclusión (nativo, sin 3D, etiquetas de datos en vez de eje); comparación en dos paneles tintados. Imágenes con `generate_image` o matplotlib (PNG); los datos, en gráficos nativos.

## 5. A partir de una presentación o plantilla (.pptx / .potx)

### 5.1 Una que ya existe, con el diseño de otra

`comando(nombre="editar_documento", argumentos='{"ruta": "informe.pptx", "cambios": [{"accion": "aplicar_diseno_de", "plantilla": "marca.pptx"}]}')`. Sale `informe_v2.pptx` con su contenido (mismos ids) y, de la otra, tema, patrón, diseños, fondos, letras, colores, marca de agua y logo (del patrón o pintados en cada diapositiva, como en Canva). Cada diapositiva va al diseño más parecido; el logo y la marca que esta repetía se quitan; los textos de muestra de la otra no se copian. La respuesta dice qué tomó y qué quitó, y avisa de lo que no cabe o queda sobre el logo: arréglalo en la llamada siguiente mirando las fotos. Un pie con texto de la otra se cambia con `reemplazar`. Es la primera acción de la lista.

### 5.2 Un diseño que solo está en una imagen, un PDF o una web

1. Míralo: un PDF o un Office con `abrir_documento`; una imagen con `take_web_screenshot(url="file:///<ruta absoluta>")`; una web con `take_web_screenshot(url=...)`.
2. Sácale la paleta en hex (fondo, dominante, apoyo, acento, texto), las letras (con serifa → Cambria o Georgia; de palo seco → Calibri o Segoe UI), la disposición y el motivo que repite. La paleta exacta: `Image.open(ref).convert("RGB").quantize(colors=8).getpalette()`.
3. Script de §4 con esa paleta en `C`, esas letras y esa disposición. Compara tus fotos con la referencia.

### 5.3 Una nueva sobre la base

**Con diseños con marcadores**, todo va con el editor (`nueva_diapositiva` con `textos`, `imagen`, `grafico` y `tabla`, + `borrar_diapositiva`, §2; una `.potx` sale como `.pptx`); un SmartArt es lo único que pide después un script corto sobre lo que dio el editor. El texto fijo del patrón (pie con el año) va con `reemplazar` (`en: "patron"`). Elige el diseño por lo que trae: el de dos cuerpos para comparar o para dos piezas; el de solo título para una sección o una imagen completa; el de título y cuerpo para lo demás.

**Sin marcadores** («DEFAULT: sin marcadores»), su aspecto vive en las formas de cada diapositiva: reutilízalas con el editor. En UNA llamada, `duplicar_diapositiva` las que vas a repetir, `mover_diapositiva` y `borrar_diapositiva` las que sobran; `abrir_documento` del resultado para los ids nuevos; y en la siguiente, `cambiar_texto`, `cambiar_imagen`, `poner_imagen` (sin x/y), `poner_tabla`, `borrar_forma` y `duplicar_forma`; `mover_forma` solo si la persona pidió un sitio. Muchos cambios: `"cambios_archivo"` (hasta 300). La revisión del acabado calla lo que ya traía la de la persona: lo que diga es tuyo.

## 6. Protocolo de un script: escribir, ejecutar, MIRAR, corregir

1. Escribe el script entero con `write_file` (rutas con `Path(__file__).parent`) y ejecútalo con `execute_command`. Corrige cada `⚠ AVISO` antes de seguir.
2. Míralo: si el resultado trae «📸 Fotos», llegan solas en el turno siguiente; si no, `abrir_documento`. Si trae «🧐 Revisión del acabado», arréglalo: es lo que la foto no enseña y al abrirla en PowerPoint sí se ve. Con `"paginas": [3]`, la 3 en grande.
3. Revisa con la lista de §3 y compáralas entre sí. Corrige en el script (la función, no microparches), ejecútalo y mira otra vez. Un defecto visto se arregla cambiando el enfoque (caja más alta, menos texto, otra disposición).
4. Sin fotos (servidor sin Office ni LibreOffice), guíate por los avisos de `abrir_documento` y dilo. En `done`, `entregable` es el .pptx.

## 7. Trampas de python-pptx

- `p.text = …` borra el formato de los trozos: cambia `run.text`; la letra va en cada trozo.
- Un gráfico copiado con `deepcopy` comparte su parte con el original (cambiar uno cambia el otro y PowerPoint no abre el fichero): `duplicar_forma` del editor lo clona bien.
- Las diapositivas de la base se borran con el editor (`borrar_diapositiva`): borrar y añadir a mano repite nombres de parte y el .pptx sale roto.
- SmartArt, animaciones y vídeo: no se crean.
