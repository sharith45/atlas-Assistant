---
name: Power BI (proyecto .pbip y tablero)
description: Tableros y laboratorios de Power BI hechos de verdad, no descritos en un Word: el proyecto .pbip (modelo TMDL con su Power Query y sus medidas DAX + informe PBIR con tarjetas, anillo, barras, columnas, treemap, líneas, tablas y segmentadores, tema propio, bordes y sombra) escrito de una vez con compile_json_to_project en la PC, abierto en Power BI Desktop, actualizado y fotografiado para comprobarlo; las cifras se calculan del Excel y se cotejan; el .pbix, la publicación y el informe que acompaña.
enabled: true
---

# Power BI: el proyecto real, abierto y comprobado

Una guía de Power BI («carga el Excel, transforma en Power Query, crea medidas, arma el tablero, entrega el .pbix y un informe») se cumple **haciendo el proyecto**, no escribiendo un Word que lo cuente. Power BI Desktop solo existe en Windows: la misión va en la **PC** del usuario y el proyecto se escribe allí. Las plantillas de abajo las abrió y guardó Power BI Desktop 2.157 (noviembre de 2026): no inventes otras claves.

## 1. Orden de trabajo

1. **Lee la guía entera** (`abrir_documento` sobre el PDF/Word) y apunta cada paso que pide, en su orden: columnas a dividir, valores a reemplazar, mayúsculas, medidas, visuales con su título, filtro o segmentador, colores, letra, entregables.
2. **Mira el Excel de verdad** con un script corto (`pandas`): hojas, nombres EXACTOS de las columnas (con tildes y espacios), tipos, 5 filas de muestra, valores distintos de las columnas de texto. El archivo es el que dio el usuario, con su nombre exacto: nunca inventes uno ni lo copies con otro nombre.
3. **Calcula las cifras de referencia** con ese mismo script (totales, medias, recuentos por categoría, rango de fechas). Son las que el tablero tiene que enseñar: si no coinciden, el error está en tu proyecto.
4. **Escribe UNA especificación** `proyecto_pbi.json` con todos los ficheros (sección 2) y `comando(nombre="compile_json_to_project", argumentos='{"json_path": "proyecto_pbi.json", "destino": "<Nombre>"}')`.
5. **Ábrelo y compruébalo** (sección 6): Power BI lo abre, actualiza los datos desde el Excel, y la captura enseña el tablero con las cifras del paso 3. Si sale un error, corrige la especificación y recompila.
6. **Entrega** (sección 7): proyecto, .pbix si se pidió, informe con la captura real.

## 2. Los ficheros de un .pbip (N = nombre del proyecto, sin espacios raros)

```
N.pbip
N.SemanticModel/.platform
N.SemanticModel/definition.pbism
N.SemanticModel/definition/database.tmdl
N.SemanticModel/definition/model.tmdl
N.SemanticModel/definition/expressions.tmdl        (el parámetro con la ruta del Excel)
N.SemanticModel/definition/tables/<Tabla>.tmdl     (una por tabla)
N.Report/.platform
N.Report/definition.pbir
N.Report/definition/version.json
N.Report/definition/report.json
N.Report/definition/pages/pages.json
N.Report/definition/pages/{{id:p1}}/page.json
N.Report/definition/pages/{{id:p1}}/visuals/{{id:v1}}/visual.json   (uno por visual)
N.Report/StaticResources/RegisteredResources/Tema.json
```

En la especificación: los `.json` con la clave `json` (objeto) y los `.tmdl` con `lineas` y **sangría con tabuladores** (`\t`). Todo en UTF-8 **sin BOM** (lo de por defecto: no pongas `codificacion`). `{{uuid:x}}` para cada `lineageTag`/`logicalId` (uno distinto por objeto: `{{uuid:col_fecha}}`, `{{uuid:med_total}}`…) y `{{id:x}}` para páginas y visuales; la carpeta del visual y su `name` usan el MISMO marcador. `"variables": {"RUTA_EXCEL": "C:\\Users\\...\\Datos.xlsx"}` y en M `{{var:RUTA_EXCEL}}`.

### Plantillas fijas (cambia N y los marcadores)

- Pasa SIEMPRE `destino` (en la PC es obligatorio: es la carpeta que se te pregunta y la que se escribe). Al recompilar, el resultado avisa de los ficheros de la compilación anterior que la nueva ya no trae: un visual o una página renombrados se cargarían duplicados, así que bórralos con `delete_file` (mejor: no renombres los marcadores entre compilaciones).
- `N.pbip`: `{"version": "1.0", "artifacts": [{"report": {"path": "N.Report"}}], "settings": {"enableAutoRecovery": true}}`
- `.platform` (los dos): `{"$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json", "metadata": {"type": "SemanticModel", "displayName": "N"}, "config": {"version": "2.0", "logicalId": "{{uuid:modelo}}"}}` — en el informe `"type": "Report"` y `{{uuid:informe}}`.
- `definition.pbism`: `{"version": "4.2", "settings": {}}`
- `definition.pbir`: `{"version": "4.0", "datasetReference": {"byPath": {"path": "../N.SemanticModel"}}}`
- `version.json`: `{"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/versionMetadata/1.0.0/schema.json", "version": "2.0.0"}`
- `database.tmdl`: `["database", "\tcompatibilityLevel: 1606"]`
- `model.tmdl`:
```
model Model
	culture: es-CO
	defaultPowerBIDataSourceVersion: powerBI_V3
	sourceQueryCulture: es-CO
	dataAccessOptions
		legacyRedirects
		returnErrorValuesAsNull

annotation __PBI_TimeIntelligenceEnabled = 0

annotation PBI_QueryOrder = ["RutaExcel","<Tabla>"]

ref table '<Tabla>'
```
- `expressions.tmdl`:
```
expression RutaExcel = "{{var:RUTA_EXCEL}}" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]
	lineageTag: {{uuid:ruta_excel}}

	annotation PBI_ResultType = Text
```
- `pages.json`: `{"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/pagesMetadata/1.0.0/schema.json", "pageOrder": ["{{id:p1}}"], "activePageName": "{{id:p1}}"}`
- `page.json`: `{"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/1.0.0/schema.json", "name": "{{id:p1}}", "displayName": "Tablero", "displayOption": "FitToPage", "height": 720, "width": 1280}`
- `report.json`: `$schema` `.../report/definition/report/3.3.0/schema.json`; `themeCollection` con `baseTheme` `{"name": "CY24SU10", "reportVersionAtImport": {"visual": "1.8.91", "report": "2.0.91", "page": "1.3.91"}, "type": "SharedResources"}` y `customTheme` igual con `"name": "Tema.json", "type": "RegisteredResources"`; `resourcePackages`: `{"name": "SharedResources", "type": "SharedResources", "items": [{"name": "CY24SU10", "path": "BaseThemes/CY24SU10.json", "type": "BaseTheme"}]}` y `{"name": "RegisteredResources", "type": "RegisteredResources", "items": [{"name": "Tema.json", "path": "Tema.json", "type": "CustomTheme"}]}`; `settings`: `{"useStylableVisualContainerHeader": true, "defaultFilterActionIsDataFilter": true, "useEnhancedTooltips": false, "useDefaultAggregateDisplayName": true}`.
- `Tema.json`: `{"name": "Tema", "dataColors": ["#0F4C81", "#F58220", "#2CA58D", "#D7263D", "#6A4C93", "#FFB400", "#1B998B", "#3F88C5"], "background": "#FFFFFF", "foreground": "#252423", "tableAccent": "#0F4C81", "textClasses": {"callout": {"fontFace": "Segoe UI", "fontSize": 32, "color": "#1F3A5F"}, "title": {"fontFace": "Segoe UI", "fontSize": 12, "color": "#252423"}, "header": {"fontFace": "Segoe UI", "fontSize": 12}, "label": {"fontFace": "Segoe UI", "fontSize": 10}}}` — los colores y la letra que pida la guía van aquí.

## 3. La tabla: columnas, medidas y Power Query

```
table '<Tabla>'
	lineageTag: {{uuid:tabla}}

	measure 'Total Llamadas' = COUNTROWS('<Tabla>')
		formatString: #,0
		lineageTag: {{uuid:m_total}}

	column Fecha
		dataType: dateTime
		formatString: Short Date
		lineageTag: {{uuid:c_fecha}}
		summarizeBy: none
		sourceColumn: Fecha

		annotation SummarizationSetBy = User

	partition '<Tabla>' = m
		mode: import
		source =
				let
				    Origen = Excel.Workbook(File.Contents(RutaExcel), null, true),
				    Hoja = Origen{[Item="<hoja>",Kind="Sheet"]}[Data],
				    Encabezados = Table.PromoteHeaders(Hoja, [PromoteAllScalars=true]),
				    Limpios = Table.TransformColumnNames(Encabezados, each Text.Trim(Text.Clean(_))),
				    Tipos = Table.TransformColumnTypes(Limpios, {{"Fecha", type date}, {"Área", type text}}),
				    Resultado = Tipos
				in
				    Resultado

	annotation PBI_ResultType = Table
```

- Una `column` por cada columna que sale de la consulta FINAL (tras dividir y renombrar), con `sourceColumn` igual a su nombre. `dataType`: `string`, `int64`, `double`, `decimal`, `dateTime` (fechas, con `formatString: Short Date` y `annotation UnderlyingDateTimeDataType = Date`), `boolean`. Numéricas: `summarizeBy: sum` y `annotation SummarizationSetBy = Automatic`; texto y fechas: `none` / `User`.
- Nombres con espacios, tildes o signos van entre comillas simples: `column 'Índice de satisfacción'`, `'<Tabla>'[Índice de satisfacción]`.
- **Una medida NO puede llamarse como una columna de su tabla** (Power BI no abre el modelo). `/// texto` encima de una medida es su descripción.
- Las líneas de M van con dos tabuladores más cuatro espacios, como arriba. Pasos de la guía, en Power Query (lo que se pide en Power Query queda en Power Query, no en Python):
  - dividir: `Table.SplitColumn(Prev, "Respondido - Resuelto (S/N)", Splitter.SplitTextByDelimiter(" - ", QuoteStyle.Csv), {"Respondido", "Resuelto"})` y luego `Table.TransformColumns(P, {{"Respondido", Text.Trim, type text}, {"Resuelto", Text.Trim, type text}})`
  - reemplazar: `Table.ReplaceValue(Prev, "S", "Sí", Replacer.ReplaceValue, {"Resuelto"})` (`ReplaceValue` = celda entera; `ReplaceText` = trozo)
  - mayúsculas: `Table.TransformColumns(Prev, {{"Área", Text.Upper, type text}})`
  - renombrar: `Table.RenameColumns(Prev, {{"Viejo", "Nuevo"}})`; quitar: `Table.RemoveColumns(Prev, {"X"})`
  - columna nueva: `Table.AddColumn(Prev, "Minutos", each [Segundos] / 60, type number)`
  - Los tipos se fijan ANTES de dividir sobre las columnas originales; una columna de texto tipo «00:05:12» queda en texto si la guía no pide convertirla.
- DAX habitual: `COUNTROWS(T)`, `AVERAGE(T[c])`, `SUM(T[c])`, `DISTINCTCOUNT(T[c])`, `DIVIDE(a, b)`, `CALCULATE([Total], T[Resuelto] = "Sí")`. `formatString`: `#,0`, `0.00`, `0.0%`.

## 4. Visuales

Cada `visual.json`:
```json
{"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.12.0/schema.json",
 "name": "{{id:v1}}",
 "position": {"x": 20, "y": 100, "width": 300, "height": 110, "z": 1000, "tabOrder": 1000},
 "visual": {"visualType": "card", "drillFilterOtherVisuals": true,
   "query": {"queryState": {"Values": {"projections": [
     {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": "<Tabla>"}}, "Property": "Total Llamadas"}},
      "queryRef": "<Tabla>.Total Llamadas", "nativeQueryRef": "Total Llamadas"}]}}},
   "objects": {},
   "visualContainerObjects": {
     "title": [{"properties": {"show": {"expr": {"Literal": {"Value": "true"}}}, "text": {"expr": {"Literal": {"Value": "'Total de llamadas'"}}}, "fontSize": {"expr": {"Literal": {"Value": "12D"}}}, "fontFamily": {"expr": {"Literal": {"Value": "'Segoe UI'"}}}, "bold": {"expr": {"Literal": {"Value": "true"}}}}}],
     "border": [{"properties": {"show": {"expr": {"Literal": {"Value": "true"}}}, "radius": {"expr": {"Literal": {"Value": "10D"}}}, "color": {"solid": {"color": {"expr": {"Literal": {"Value": "'#D0D7E2'"}}}}}}}],
     "dropShadow": [{"properties": {"show": {"expr": {"Literal": {"Value": "true"}}}}}],
     "background": [{"properties": {"show": {"expr": {"Literal": {"Value": "true"}}}, "color": {"solid": {"color": {"expr": {"Literal": {"Value": "'#FFFFFF'"}}}}}}}]}}}
```
- Un campo de columna es `{"Column": {...igual...}}` en vez de `Measure`, y lleva `"active": true` en su proyección. Los literales de texto van entre comillas simples dentro del `Value` (`"'Segoe UI'"`), los números con `D` (`"12D"`).
- Papeles (`queryState`) por `visualType`:
  - `card`: `Values` (medida)
  - `donutChart` / `pieChart`: `Category` (columna) + `Y` (medida); `objects`: `labels` con `labelStyle` `"'Category, percent of total'"` y `legend` con `position` `"'Top'"`
  - `barChart` (barras apiladas), `columnChart` (columnas apiladas), `clusteredBarChart`, `clusteredColumnChart`, `lineChart`: `Category` + `Y` (+ `Series` para apilar por otra columna); `objects.labels` show true para ver los valores
  - `treemap`: `Group` (columna) + `Values` (medida)
  - `tableEx`: `Values` (columnas y medidas)
  - `slicer`: `Values` (columna); `objects.data` `mode`: `"'Between'"` (deslizador de fechas o números), `"'Basic'"` (lista), `"'Dropdown'"`; `objects.header` con `text`
  - `textbox` (título del tablero, sin `query`): `"objects": {"general": [{"properties": {"paragraphs": [{"textRuns": [{"value": "Mi título", "textStyle": {"fontWeight": "bold", "fontFamily": "Segoe UI", "fontSize": "20pt", "color": "#1f3a5f"}}]}]}}]}`
- **Colocación** en el lienzo de 1280×720 con márgenes de 20: título arriba (y 20, alto 56) y el segmentador a su derecha; fila de tarjetas (y 100, alto 110, todas del mismo ancho); dos filas de gráficos debajo (y 230 y y 471, alto 229, dos o tres por fila). Que nada se salga de 1260 de ancho ni de 700 de alto, sin solapes, y `z`/`tabOrder` crecientes (1000, 2000…).

## 5. Trampas que tumban la apertura

- BOM en un `.tmdl` o en un `.json` → «no se puede abrir el proyecto». No pongas `codificacion`.
- Medida con el nombre de una columna → el modelo no carga.
- `report.json > settings` con claves inventadas (p. ej. `useNewFilterPaneExperience`) → error de esquema. Solo las de la plantilla.
- `name` del visual distinto del nombre de su carpeta, o página fuera de `pageOrder` → no aparece.
- Columna de `queryState` que no existe en la tabla final (nombre sin tilde, sin el espacio o anterior a renombrar) → visual con la X roja.
- Ruta del Excel que no existe en ESA PC → la tabla queda vacía («Algunas de las tablas tienen datos incompletos»).

## 6. Abrir, actualizar y mirar (en la PC)

Escribe `abrir_pbi.ps1` y ejecútalo con `execute_command` y **`"timeout": 300`** (el de por defecto, 120 s, lo corta antes de la captura): `powershell -NoProfile -ExecutionPolicy Bypass -File abrir_pbi.ps1 -Pbip "<ruta absoluta>\N.pbip" -Captura "<carpeta>\tablero.png"`:
```powershell
param([string]$Pbip, [string]$Captura, [int]$Espera = 240)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type 'using System;using System.Runtime.InteropServices;public class W{[DllImport("user32.dll")]public static extern bool PrintWindow(IntPtr h,IntPtr d,uint f);[DllImport("user32.dll")]public static extern bool GetWindowRect(IntPtr h,out R r);[DllImport("user32.dll")]public static extern bool ShowWindow(IntPtr h,int n);[DllImport("user32.dll")]public static extern bool IsIconic(IntPtr h);public struct R{public int L,T,Ri,B;}}'
$A = [System.Windows.Automation.AutomationElement]
function Busca($r, $n) { $r.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, $n))) }
$antes = @(Get-Process PBIDesktop -EA SilentlyContinue | % Id)
$exe = "C:\Program Files\Microsoft Power BI Desktop\bin\PBIDesktop.exe"
if (Test-Path $exe) { Start-Process $exe -ArgumentList ('"' + $Pbip + '"') } else { Start-Process $Pbip }   # el de la Tienda: por la asociación del .pbip
$fin = (Get-Date).AddSeconds($Espera); $p = $null
while (-not $p -and (Get-Date) -lt $fin) { Start-Sleep 2; $p = Get-Process PBIDesktop -EA SilentlyContinue | ? { $antes -notcontains $_.Id -and $_.MainWindowHandle -ne 0 } | select -First 1 }
if (-not $p) { "SIN_VENTANA"; exit 2 }; "PID=$($p.Id)"
$pulsado = $false
while ((Get-Date) -lt $fin) {
  Start-Sleep 3; $p.Refresh(); $r = $A::FromHandle($p.MainWindowHandle)
  foreach ($n in "Actualizar ahora", "Refresh now") { $b = Busca $r $n; if ($b -and -not $pulsado) { $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); "PULSADO=$n"; $pulsado = $true } }
  if ($pulsado -and -not (Busca $r "Algunas de las tablas tienen datos incompletos o no tienen datos.") -and -not (Busca $r "Cargar")) { Start-Sleep 8; break }
}
if ([W]::IsIconic($p.MainWindowHandle)) { [W]::ShowWindow($p.MainWindowHandle, 4) | Out-Null; Start-Sleep 3 }   # minimizada: se restaura SIN quitar el foco
$q = New-Object W+R; [W]::GetWindowRect($p.MainWindowHandle, [ref]$q) | Out-Null
$bmp = New-Object System.Drawing.Bitmap ($q.Ri - $q.L), ($q.B - $q.T); $g = [System.Drawing.Graphics]::FromImage($bmp); $h = $g.GetHdc()
[W]::PrintWindow($p.MainWindowHandle, $h, 2) | Out-Null; $g.ReleaseHdc($h); $bmp.Save($Captura); "CAPTURA=$Captura"
```
- La captura es la del script (PrintWindow de la VENTANA de Power BI), nunca una de la pantalla entera: saldría lo que el usuario tenga delante (pasó: un informe entregado con una captura de YouTube). Luego `abrir_documento` sobre `tablero.png` y comprueba que se ve Power BI: mira cada visual (cifras, títulos, la X roja de un campo roto, nada cortado) y compáralas con las del paso 3. Un treemap (o un anillo) vacío con su `visual.json` bien es la animación sin pintar en una ventana tapada, no un error: vuelve a capturar al rato. Un error de apertura sale como diálogo: léelo en la captura, corrige la especificación y recompila (cierra antes esa ventana por su PID: `Stop-Process -Id <PID>`).
- Si Power BI no abre (sin `PBIDesktop.exe`, o la misión no es de la PC), dilo en el `summary`: no des por bueno un proyecto que nadie abrió.

## 7. Entrega

- **El proyecto**: la carpeta `N` (el `.pbip` con sus dos carpetas), comprimida en `N.zip` si se entrega como archivo. Power BI Desktop la abre con doble clic en el `.pbip`.
- **El .pbix**, si la guía lo pide: en Power BI, Archivo > Guardar como > Examinar este dispositivo > Tipo «Archivos de Power BI (*.pbix)». Por automatización NO: el «Invoke» de *Examinar* deja pasar un Enter al diálogo y guarda al instante otra copia del .pbip donde caiga. Si no puedes hacer ese clic, deja el proyecto abierto y di al usuario que es ese paso, en una línea.
- **El informe** (Word o PDF, con su habilidad): portada, objetivos, el proceso paso a paso tal como se hizo (las transformaciones de Power Query y las medidas DAX, copiadas del proyecto), la **captura real** del tablero, los resultados con las cifras del paso 3, conclusiones y bibliografía. Nunca cifras ni capturas inventadas.
- **Publicar en la web** (Publicar en la Web, enlace público) exige la sesión de Power BI del usuario y su permiso: **pregúntaselo siempre antes** y no metas credenciales. Si no hay sesión, entrégalo todo y explica que publicar es suyo.
