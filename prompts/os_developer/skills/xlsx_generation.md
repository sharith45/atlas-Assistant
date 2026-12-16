---
name: Generación de Hojas de Excel (XLSX)
description: Crear hojas de cálculo Excel (.xlsx) profesionales con la especificación JSON (xlsx_spec: fórmulas, tarjetas KPI, gráficos y tablas) y compile_json_to_xlsx (por `comando`); y editar un Excel recibido sin perder nada con abrir_documento / editar_documento.
enabled: true
---

# Generación Profesional de Hojas de Excel (.xlsx) por JSON

## 🛠️ Herramientas Nativas de Compilación
* **`compile_json_to_xlsx`** (por `comando`: `comando(nombre="compile_json_to_xlsx", argumentos='{"json_path": "...", "xlsx_path": "..."}')`): Herramienta nativa para compilar una especificación JSON a un archivo Excel (.xlsx) profesional.
> **Regla de Oro:** Para crear hojas de cálculo Excel desde cero, debes escribir la especificación JSON usando `write_file` / `append_file` (ej: `especificacion.json`) y luego invocar `comando(nombre="compile_json_to_xlsx", argumentos='{"json_path": "especificacion.json", "xlsx_path": "reporte.xlsx"}')`.

---

## ✏️ Editar un Excel recibido (sin rehacerlo)

Un libro que te pasan **no se rehace con el JSON**: se perderían sus formatos, gráficos, imágenes, tablas dinámicas y macros. Se edita:

1. `comando(nombre="abrir_documento", argumentos='{"ruta": "ventas.xlsx"}')`: cada hoja con su rango usado, sus gráficos, imágenes, tablas y celdas combinadas, y las celdas por su dirección (`B5 130`); las fórmulas, con su último valor (`D8 =SUM(D5:D7) → 5715000`; `→ ?` si el libro nunca se abrió en Excel). Si no cabe, la última línea dice con qué `desde` seguir.
2. `comando(nombre="editar_documento", argumentos='{"ruta": "ventas.xlsx", "cambios": [...], "salida": "ventas_v2.xlsx"}')`. Sin `salida` crea `ventas_v2.xlsx`; el original no se toca. El resultado dice qué se aplicó y qué falló y por qué.

| `accion` | Campos | Qué hace |
|---|---|---|
| `cambiar_celda` | `hoja`, `celda`, `valor` | Número JSON, texto, `true`/`false`, `""` para vaciarla o una fórmula. Conserva el formato de la celda. |
| `cambiar_rango` | `hoja`, `desde`, `valores` (`[[...], [...]]`) | Una tabla de valores de una vez, desde esa celda hacia la derecha y abajo. |
| `reemplazar` | `buscar`, `por`, `hoja` (opcional) | Un texto en las celdas de texto, encabezados y pies y, sin `hoja`, en los títulos de los gráficos. No toca números ni fórmulas. |
| `agregar_fila` | `hoja`, `valores` (una fila, desde la A o desde `desde_columna`), opcional `fila` y `formato_de` | INSERTA una fila de verdad: lo de debajo baja, copia el formato de la fila de encima (siguiendo la cebra), un `null` deja la fórmula de esa fila (el subtotal) y la suma del total, los gráficos y los rangos que acababan justo encima pasan a incluirla. Sin `fila`, va justo encima del TOTAL. Para «añade una fila» NUNCA bajes el total reescribiendo celdas: su formato se queda en la fila nueva. |

```json
[{"accion": "cambiar_celda", "hoja": "Ventas", "celda": "B5", "valor": 130},
 {"accion": "cambiar_celda", "hoja": "Ventas", "celda": "C9", "valor": "=SUMA(C5:C7;0,5)"},
 {"accion": "cambiar_rango", "hoja": "Notas", "desde": "A4", "valores": [["Meta", 600], ["Real", 540]]},
 {"accion": "reemplazar", "buscar": "2025", "por": "2026"},
 {"accion": "agregar_fila", "hoja": "Ventas", "valores": ["Soporte técnico", 1, 900000, null, "Remoto"]}]
```

- Fórmulas en español con `;` y coma decimal (`=SUMA(C5:C7;0,5)`) o en inglés con `,`: se guardan en inglés, como las quiere el fichero. Una fecha, como fórmula: `"=FECHA(2026;10;30)"`. Excel recalcula todo el libro al abrirlo.
- No escribe (y lo dice) dentro de una celda combinada que no sea la primera, en una celda suelta de una fórmula matricial, en la primera celda de una fórmula compartida ni deja vacío el encabezado de una tabla. Si cambias el encabezado de una tabla, su columna se renombra igual y el resultado lo avisa: revisa las fórmulas que la nombren.
- Gráficos, imágenes, tablas dinámicas, formatos y macros se copian tal cual; un `.xlsm` se guarda como `.xlsm`.

**Si lo tocas con un script, tres trampas:**
- `openpyxl` al guardar **pierde** lo que no sabe escribir: gráficos e imágenes de un libro ajeno, tablas dinámicas, formas y, sin `keep_vba=True`, las macros. Para un libro recibido, `editar_documento`.
- `load_workbook(..., data_only=True)` lee los valores calculados, pero si guardas ese libro **las fórmulas se convierten en números** para siempre.
- Un `;` en una fórmula escrita con openpyxl deja un libro que Excel no abre; una función en español da `#¿NOMBRE?`.

---

## 📌 Especificación JSON (`xlsx_spec`)

La lee `herramientas/generador_xlsx.py` y solo entiende las claves de esta sección. **Una clave mal escrita o inventada se ignora sin avisar**: el compilador responde `[SUCCESS]` y esa parte simplemente no aparece. Copia los nombres tal cual.

### Ejemplo mínimo (compila tal cual)

```json
{
  "settings": {"theme_color": "#1B365D"},
  "sheets": [
    {
      "name": "Ventas",
      "title": "Ventas del primer trimestre",
      "subtitle": "Importes en USD",
      "freeze_panes": "A5",
      "tables": [
        {
          "start_row": 4,
          "headers": ["Mes", "Unidades", "Ingreso"],
          "rows": [
            ["Enero", 120, "=B5*12.5"],
            ["Febrero", 150, "=B6*12.5"],
            ["Marzo", 180, "=B7*12.5"]
          ],
          "column_formats": {"2": "#,##0", "3": "$#,##0.00"},
          "total_row": true
        }
      ],
      "charts": [
        {"type": "column", "title": "Ingreso por mes", "data_range": "C4:C7", "cats_range": "A5:A7", "cell": "E4"}
      ]
    }
  ]
}
```

Resultado: título en A1, subtítulo en A2, encabezados en la fila 4, datos en las filas 5-7, fila `TOTAL` en la 8 (`=SUM(B5:B7)` y `=SUM(C5:C7)`), encabezado congelado y un gráfico de columnas anclado en E4.

### Raíz

| Clave | Qué hace |
|---|---|
| `settings` | Opcional. `theme_color` (hex; título, encabezados y cifras de los KPI; por defecto `#1B365D`), `zebra_color` (hex de las filas alternas; por defecto `#F2F5F8`), `font_name` (por defecto `Calibri`). |
| `sheets` | **Obligatoria**, lista no vacía: una entrada por pestaña, en orden. Sin ella el compilador devuelve error de esquema. |

### Cada hoja (`sheets[]`)

Se pinta en este orden: título → subtítulo → KPI → celdas `grid` → tablas → gráficos.

| Clave | Qué hace |
|---|---|
| `name` | Nombre de la pestaña. Se corta a 31 caracteres (las fórmulas de otras hojas deben usar el nombre ya cortado). Con `/ \ ? * [ ] :` la compilación falla. Si dos hojas se llaman igual, la segunda pasa a `Nombre1`. |
| `title` | Primera fila, 16 pt en negrita y en `theme_color`. |
| `subtitle` | Debajo del título, cursiva gris. |
| `show_gridlines` | `false` quita la cuadrícula (tableros). Por defecto `true`. |
| `freeze_panes` | Congela lo que queda por encima y a la izquierda de esa celda: `"A5"` fija las filas 1-4. Pon la primera celda de datos, no la del encabezado. |
| `kpis` | Tarjetas de indicador (ver abajo). |
| `grid` | Celdas sueltas por dirección (ver abajo). |
| `tables` | Tablas con encabezado, filas cebra y total opcional (ver abajo). |
| `charts` | Gráficos sobre rangos de esta misma hoja (ver abajo). |

`headers` o `rows` puestos directamente en la hoja **no se leen**: van siempre dentro de `tables`.

#### `kpis[]`

`{"label": "INGRESO", "formula": "=D12", "number_format": "$#,##0"}`

- `label`: texto pequeño de la tarjeta. `value` (número o texto) o `formula` (`"=D12"`); si están las dos, gana `formula`. `number_format` para la cifra. `width`: columnas que ocupa (por defecto 2).
- Van en fila desde la columna A, con una columna de hueco entre tarjetas: tres de ancho 2 ocupan A-B, D-E y G-H. Cada tarjeta ocupa tres filas y **empuja las tablas cuatro filas hacia abajo**.
- Que la cifra sea una fórmula que apunte al total de la tabla, no un número tecleado: si el usuario cambia un dato, la tarjeta se mueve con él.

#### `grid[]`

`{"cell": "D12", "value": "=SUM(D9:D11)", "bold": true, "number_format": "$#,##0"}`

Escribe en esa celda exacta: totales a medida, parámetros, notas, o una hoja entera sin tablas. Solo admite `bold` y `number_format` (sin colores ni bordes). **No mueve la fila de las tablas**: si una tabla cae encima de una celda de `grid`, gana la tabla y el valor se pierde.

#### `tables[]`

| Clave | Qué hace |
|---|---|
| `headers` | Lista de textos; fila de encabezado blanca sobre `theme_color`. |
| `rows` | Lista de filas; cada fila es una lista en el mismo orden que `headers`. |
| `column_formats` | `{"2": "#,##0", "3": "$#,##0.00"}`: la clave es la posición de la columna **dentro de la tabla**, contando desde 1 y escrita como texto (no la letra de Excel). Esas columnas se alinean a la derecha. |
| `total_row` | `true` añade una fila `TOTAL` con `=SUM(...)` bajo cada columna salvo la primera. |
| `start_row` | Fila del encabezado. Si falta, la siguiente libre (ver "Dónde cae cada fila"). |
| `start_col` | Columna inicial (1 = A). Por defecto 1. |

`total_row` suma **todas** las columnas menos la primera sin mirar qué contienen: una columna de texto en medio sale con un `0` y una de fechas con una fecha absurda. En ese caso deja `total_row` fuera y escribe con `grid` solo los totales que tengan sentido.

#### `charts[]`

| Clave | Qué hace |
|---|---|
| `type` | `"column"`, `"line"` o `"pie"`. `"bar"` sale igual que `"column"` (columnas verticales; no hay barras horizontales) y cualquier otro valor (`"area"`, `"scatter"`...) sale como tarta. |
| `title` | Título del gráfico. |
| `data_range` | Valores **con la celda del encabezado arriba**: `"C4:C7"` (C4 da el nombre de la serie). Varias columnas contiguas son varias series: `"B4:C7"`. La tarta solo usa la primera. |
| `cats_range` | Etiquetas del eje, **sin encabezado**: `"A5:A7"`. |
| `cell` | Esquina superior izquierda del gráfico. Por defecto `"I8"`. |
| `width` / `height` | Tamaño en centímetros (por defecto 15 × 9). |
| `titles_from_data` | Por defecto `true`. Con `false`, `data_range` empieza en la primera fila de datos y la serie no tiene nombre. |

- Los rangos son de la misma hoja: `"Datos!B2:B5"` rompe la compilación.
- No metas la fila `TOTAL` en el rango: sale como una barra más.
- El gráfico no aparta nada: si lo anclas encima de una tabla o de los KPI, los tapa. Con tres KPI de ancho 2 ocupados hasta la columna H, ánclalo en J o más a la derecha, o debajo de la última tabla.

### Dónde cae cada fila

El compilador no te dice en qué fila dejó cada tabla, y las fórmulas, los KPI y los gráficos dependen de eso:

- Primera fila libre: 1 sin título ni subtítulo; 3 con solo uno de los dos; 4 con los dos.
- Con `kpis`, las tarjetas se ponen en esa fila y la tabla baja cuatro: con título, subtítulo y KPI, el encabezado de la tabla cae en la **fila 8**.
- Encabezado en la fila H → datos de H+1 a H+N (N = número de filas) → `TOTAL` en H+N+1.
- La tabla siguiente deja dos filas en blanco: su encabezado cae tres filas por debajo de la última usada.

Lo más seguro: pon `start_row` en toda tabla que vaya a leer una fórmula, un KPI o un gráfico, y calcula desde ahí.

### Fórmulas

- Todo texto que empieza por `=` se escribe como fórmula.
- **En inglés y con comas**, como las guarda el fichero: `=SUM(B5:B7)`, `=AVERAGE(...)`, `=IF(C5>0,C5/B5,0)`, `=SUMIFS(...)`, `=IFERROR(...)`, `=INDEX(B5:B7,MATCH("Marzo",A5:A7,0))`. Excel las muestra traducidas al abrir.
  - `=SUMA(...)` da `#¿NOMBRE?`.
  - Un `;` como separador es peor: **Excel no puede abrir el libro** y el compilador habrá respondido `[SUCCESS]`.
- Las funciones de Excel 2019/365 necesitan el prefijo `_xlfn.` o dan `#¿NOMBRE?`: `=_xlfn.XLOOKUP(...)`, `=_xlfn.IFS(...)`, `=_xlfn.TEXTJOIN(...)`. Mejor `INDEX`/`MATCH`, `SUMIFS` e `IFERROR`, que funcionan sin prefijo. Las de matriz dinámica (`FILTER`, `UNIQUE`, `SORT`) no sirven: con prefijo devuelven solo el primer valor, sin desbordar.
- Otra hoja: `='Datos crudos'!B2` (comillas simples si el nombre tiene espacios).
- El fichero no guarda el resultado de las fórmulas: los calcula Excel al abrirlo. Si verificas leyendo el `.xlsx` con `openpyxl` verás el texto de la fórmula (o `None` con `data_only=True`); no es un fallo.

### Números, fechas y formatos

- Números como números JSON: `1500`, `0.125`. `"1.500"` o `"1.234,5"` quedan como texto: no suman y se alinean a la izquierda.
- Porcentajes como fracción: `0.125` con `"0.0%"` se ve 12,5 %.
- Los códigos de formato van en notación inglesa (`,` para miles, `.` para decimales) y Excel los muestra con los separadores del idioma del usuario: `"#,##0.00"` se ve `1.234,50` en un Excel en español. Útiles: `"#,##0"`, `"#,##0.00"`, `"$#,##0.00"`, `"#,##0.00 \"€\""`, `"0.0%"`, `"dd/mm/yyyy"`.
- JSON no tiene fechas: `"2026-02-28"` queda como texto. Para una fecha de verdad, `"=DATE(2026,2,28)"` con `number_format` `"dd/mm/yyyy"`.

### Lo que este compilador no hace

Formato condicional, listas desplegables, colores o fuentes por celda (solo `bold` en `grid`), celdas combinadas fuera de los KPI, anchos de columna a mano, filtros, imágenes, barras horizontales, gráficos de área o de dispersión. No inventes claves para eso: se ignorarían en silencio. Si el encargo lo pide de verdad, dilo en el resumen.

El ancho de cada columna se calcula solo por su texto más largo, **incluido el título de A1**: un título largo ensancha la columna A. Tenlo corto y lleva el detalle al subtítulo.

### Diseño

- Una hoja por tema. `title` corto; `subtitle` con la unidad y el periodo ("Importes en USD · sep. 2026").
- Hoja de datos: `freeze_panes` en la primera celda de datos y `column_formats` en toda columna de dinero, cantidad o porcentaje.
- Tablero: `show_gridlines: false`, tres o cuatro `kpis` con fórmulas que apunten a los totales, la tabla debajo y el gráfico a la derecha de la última tarjeta.
- Totales siempre como fórmula (`total_row` o `grid`), nunca tecleados.
- `theme_color` oscuro (el texto del encabezado es blanco) y `zebra_color` muy claro.

### Escritura y verificación

- Escribe el `.json` directamente con `write_file`. Si es largo, deja el JSON **abierto** en el primer `write_file` y ciérralo solo en el último `append_file`; cerrarlo antes y seguir añadiendo da "Extra data".
- Antes de compilar, repasa los rangos contra "Dónde cae cada fila": `data_range` con encabezado, `cats_range` sin él, ninguno con la fila `TOTAL`, y los KPI apuntando a la fila `TOTAL` que calculaste.
- Busca `;` y nombres de función en español en las fórmulas.
- `[SUCCESS]` solo dice que el fichero existe: una clave mal escrita no da error. Para comprobar dónde quedó cada cosa, lee el `.xlsx` con `openpyxl` (nombres de hoja, fila de cada encabezado, texto de las fórmulas).
