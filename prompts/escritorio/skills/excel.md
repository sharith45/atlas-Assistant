---
name: Excel
description: Trabajar dentro del Excel que él tiene abierto: tablas con nombre, fórmulas que no se rompen, buscadores, paneles (dashboards) con el diseño de Atlas y cargas grandes de datos. Cárgala para cualquier trabajo en Excel que pase de escribir unas celdas.
programas: excel
enabled: true
---

# Excel

**Mira antes de escribir.** El libro leído (arriba) dice las hojas y hasta dónde llegan los datos; para un trozo concreto, `leer` con su `rango`. No adivines filas ni columnas, y no reescribas a ciegas lo que ya está.

**Pasar datos de otro sitio** (otro libro, un Word, una página): `COPY` del rango en su ventana y `PASTE` con la celda donde empieza (`"Resumen!A2"`); entre dos libros del mismo Excel van con sus fórmulas y su formato. No los leas para reescribirlos: la lectura recorta.

## El diseño de Atlas (el mismo de sus Excel entregados)

- **Color principal** `#1B365D` (azul sobrio) para el título, los encabezados y las cifras clave; **filas alternas** `#F2F5F8`; texto `#262626` y secundario `#595959`. Si él pide otro color, ese manda: uno oscuro para el principal (el texto del encabezado va en blanco) y uno muy claro para las alternas.
- **Arriba de cada hoja**: el título en A1 (`formato`: `tamano` 16, `negrita`, `color` principal) y, debajo, el subtítulo en cursiva gris con la unidad y el periodo («Importes en COP · nov. 2026»). Título corto: uno largo ensancha la columna A.
- **Encabezados de tabla**: `fondo` principal, `color` blanco, `negrita`, `alinear` centro. Las filas alternas las pone `tabla` (bandas y filtros de una vez).
- **Números**: toda columna de dinero, cantidad o porcentaje con su `formato_numero` (`#,##0`, `#,##0.00`, `$#,##0`, `0.0%`, `dd/mm/yyyy`). Un porcentaje se escribe como fracción (`0.125` se ve 12,5 %). Los números, como números: `1500`, no «1.500».
- **Totales, siempre fórmula** (`=SUM(...)`), nunca tecleados; en negrita.
- **Una hoja por tema**: los datos en la suya y el panel en otra. Al acabar, `ajustar`.

## Los datos, en una tabla con nombre

`{"op": "tabla", "rango": "Hoja1!A1:F551", "nombre": "Datos"}`. En las fórmulas, sus columnas por el encabezado (`Datos[Edad]`, `Datos[Cargo]`): crecen solas al añadir filas y no hay rangos que se queden cortos. Si la tabla ya existía, el resultado de `tabla` te dice cómo se llama.

## Fórmulas que no se rompen

- Funciones en inglés y con coma: `SUM`, `AVERAGE`, `COUNTIFS`, `AVERAGEIFS`, `SUMIFS`, `XLOOKUP`, `FILTER`, `UNIQUE`, `SORT`, `IFERROR`, `TEXT`. Otra hoja: `='Datos crudos'!B2`.
- Lo que puede no encontrar nada, envuelto: `=IFERROR(XLOOKUP(...), "No está")`. Y con la casilla de búsqueda vacía, que no busque: `=IF($C$3="", "", ...)`. Así no sale `#N/A`.
- Después de escribir fórmulas, `leer` sus celdas. `#N/A`: falta el `IFERROR` o el `IF` de la casilla vacía. `#NAME?`: una función que ese Excel no tiene (`FILTER`, `XLOOKUP`, `UNIQUE` y `SORT` piden Excel 365 o 2021): usa `INDEX` y `MATCH`. `#SPILL!`: el resultado no cabe: deja libres las celdas de debajo y de la derecha. `#VALUE!`: texto donde va un número. `#REF!`: una hoja o un rango que no existe.
- Si una fórmula falla dos veces, no la repitas: lee qué da y cambia el planteamiento.

## Un panel (dashboard)

- Hoja `Dashboard`, con su título y subtítulo como arriba.
- **Tres o cuatro tarjetas** en una fila: en cada una, el rótulo pequeño en gris arriba y debajo la cifra grande (`tamano` 20-24, `negrita`, `color` principal), con `combinar`, `bordes` y fondo `#F2F5F8`. Las cifras, con `COUNTIFS`, `AVERAGEIFS` o `SUMIFS` sobre la tabla: cambian solas al añadir filas.
- **Debajo**, tablas pequeñas de resumen (cuántos por cargo: `UNIQUE` para la lista y `COUNTIF` al lado; por tramos de edad con `COUNTIFS`), con sus encabezados del color principal.
- **A la derecha de las tarjetas y las tablas, los gráficos** (`grafico`, con su `celda`) sobre esas tablas de resumen, nunca sobre todas las filas. El tipo lo decide el dato: comparar categorías, `columnas` (`barras` si los nombres son largos); partes de un todo, `circular` (hasta 6 porciones); evolución en el tiempo, `lineas`. Cada uno con un `titulo` corto que diga qué demuestra y con los colores de Atlas en `colores` (uno por serie; en `circular`, uno por porción), el principal primero: `["#1B365D", "#5B7DB1", "#9DB4D8", "#F2A541"]`.
- Todo en rejilla: mismos anchos, bloques alineados, sin celdas sueltas.
- Una imagen (un logo): `imagen` con su `ruta` y su `celda`. Para moverla o cambiarle el tamaño después, `ajustar_imagen` (`imagen`: su número, como salen en la hoja activa del libro leído; si está en otra hoja, di cuál con `hoja`) con su `celda` o su `ancho`: no pongas otra encima.
- **Míralo antes de terminar**: `revisar` la hoja (sin «###» ni errores, ningún gráfico pisando datos o sin título, encabezados con su relleno, letra que se lee sobre su fondo) y `fotos` para verla como él: en horizontal y con todo su ancho en una página. Lo que falle, arréglalo y vuelve a mirar.

## Un buscador (por nombre, cédula, edad…)

Una casilla para escribir lo que se busca, con su rótulo al lado y un `formato` que la distinga (fondo claro, `bordes`); y debajo los resultados, con los encabezados de la tabla encima y las filas de debajo libres.
- Por texto, en varias columnas: `=IF($C$3="", "", FILTER(Datos, ISNUMBER(SEARCH($C$3, Datos[Nombre])) + ISNUMBER(SEARCH($C$3, Datos[Apellidos])), "Sin resultados"))`
- Por un rango de edad (desde C4 hasta D4): `=FILTER(Datos, (Datos[Edad]>=$C$4) * (Datos[Edad]<=$D$4), "Sin resultados")`
- Un dato suelto de una persona: `=IF($C$3="", "", IFERROR(XLOOKUP($C$3, Datos[Cédula], Datos[Nombre]), "No está"))`

## Muchos datos

Por bloques de unas 50 filas, cada uno debajo del anterior, hasta completar lo pedido; cuenta en el libro leído antes del `DONE`. Lo que identifica a cada fila (cédula, código, correo), distinto en todas, también entre bloques: sigue una serie que no se repita.

## Lo que OFFICE no hace aquí

Listas desplegables (validación de datos), formato condicional, inmovilizar paneles y quitar la cuadrícula van por la cinta de Excel, con los números de la lista (pestañas «Datos», «Inicio» y «Vista»). Si no sale, dilo en el `DONE`: no lo des por hecho.
