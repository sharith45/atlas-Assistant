---
name: Diseño
description: El criterio fijo para juzgar y mejorar cómo se ve un documento, una hoja, unas diapositivas o cualquier trabajo visual (jerarquía, rejilla, aire, letras, colores, contraste, nada cortado) y la paleta de Atlas en cada formato. Cárgala cuando el encargo sea de aspecto («ponle diseño», «que quede bonito», un cartel, un panel) o antes de dar por bueno un trabajo visual.
enabled: true
---

# Diseño

Lo que hace que algo se vea bien, medido siempre igual. Es el mismo criterio con el que lo mira el revisor de diseño antes de que termines: si lo cumples, no hay vuelta extra.

## El criterio

1. **Jerarquía**: de un vistazo se ve qué es lo principal (el título), qué lo secundario (apartados, rótulos) y qué el cuerpo. Cada nivel, siempre igual: la misma letra, el mismo tamaño y el mismo color en todos los títulos de un mismo nivel.
2. **Rejilla y alineación**: los bloques empiezan en la misma línea; tarjetas, tablas y gráficos alineados entre sí y con los mismos anchos. Nada suelto ni torcido.
3. **Aire**: márgenes generosos y el mismo espacio entre bloques del mismo tipo. Ni páginas casi vacías ni todo apretado; el espacio lo dan los estilos, no tramos de párrafos vacíos.
4. **Como mucho dos letras y tres colores**: una letra para los títulos y otra para el cuerpo (o la misma); el color principal, uno de acento y el del texto. Lo demás, grises.
5. **Contraste de 4,5:1 o más** entre la letra y su fondo: blanco sobre el color principal, texto oscuro sobre fondos claros. Nada de gris claro sobre blanco ni de letra blanca sobre amarillo.
6. **Nada cortado ni desbordado**: ningún texto que se salga de su caja o de su celda («###»), ningún gráfico encima de los datos, ninguna imagen que se salga del margen o de la diapositiva.
7. **Tamaños que se leen**: el cuerpo, de 11 pt o más en Word y de 14 pt o más en diapositivas; los títulos, claramente más grandes que el cuerpo.
8. **Imágenes proporcionadas**: sin deformar, del tamaño que pide su sitio (ni diminutas ni más anchas que el texto) y solo donde aportan algo.

## La paleta de Atlas: la de sus generadores

Es la misma con la que Atlas entrega sus ficheros: un documento hecho en el escritorio se ve como uno entregado.

- **Excel**: principal `#1B365D` (título, encabezados y cifras clave), filas alternas `#F2F5F8`, texto `#262626` y secundario `#595959`. En los gráficos, el principal primero: `colores` en `grafico`.
- **Word**: los seis diseños de Atlas, de una vez con `aplicar_diseno` (la ficha `word` dice cuál va con cada tipo de documento):

| Diseño | Letra | Colores |
|---|---|---|
| `corporativo` | Calibri | títulos `#1F3A5F`, texto `#262626` |
| `moderno` | Segoe UI (títulos Segoe UI Semibold) | títulos `#334155`, apartados `#0F766E` |
| `elegante` | Georgia | carbón `#2B2B2B` y bronce `#8C6D3F` |
| `minimalista` | Calibri (títulos Calibri Light) | negro y grises: `#1A1A1A`, `#262626`, `#6E6E6E` |
| `creativo` | Trebuchet MS (títulos Century Gothic) | violeta `#5B21B6` y naranja `#F97316` |
| `apa` | Times New Roman 12 | todo negro |

- **PowerPoint**: para trabajo o estudio, fondo blanco, texto `#0F172A`, acento azul marino `#1E3A8A` y, si hace falta un segundo, ámbar `#D97706`, en Calibri; para algo más cálido, fondo `#FAF8F5`, texto `#1C1917` y acento `#B45309`, en Georgia. Un tema con más color, solo si lo pide.
- Si él pide otro color o otra letra, eso manda.

## Nada inventado

Mejorar el aspecto nunca es añadir contenido: ni cifras, ni nombres, ni logos, ni frases de relleno, ni imágenes que el encargo no dio. Si para que quede bien hace falta algo que no tienes (un logo, una foto, un dato), se pide con `CONSULTAR` o se dice en el `DONE`.
