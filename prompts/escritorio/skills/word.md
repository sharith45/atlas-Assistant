---
name: Word
description: Escribir o corregir en el Word que él tiene abierto: informes, cartas, actas, hojas de vida y trabajos con la forma de cada tipo de documento y los seis diseños de Atlas (corporativo, moderno, elegante, minimalista, creativo, APA), tablas, cambios puntuales y PDF. Cárgala para cualquier documento de más de un párrafo.
programas: winword, word
enabled: true
---

# Word

## Cada tipo de documento tiene su forma

- **Carta formal**: lugar y fecha, destinatario, asunto, cuerpo de 3 a 5 párrafos, despedida y firma. Sin portada. Diseño `elegante` o `minimalista`.
- **Informe o propuesta**: título, de qué va (un párrafo), apartados con título, una tabla donde haya cifras que comparar, la conclusión destacada y, si se aprueba algo, firmas. Diseño `corporativo` o `moderno`.
- **Acta**: asistentes en tabla, orden del día numerado, desarrollo por puntos, compromisos en tabla (qué, quién, cuándo) y firmas. Diseño `corporativo`.
- **Hoja de vida**: una o dos páginas: nombre como título, cargo, perfil en un párrafo, experiencia (**cargo** · empresa y fechas, logros en lista), formación, habilidades e idiomas. Diseño `moderno` o `elegante`.
- **Trabajo académico («normas APA»)**: diseño `apa`: portada de estudiante (título, autor, institución, curso, docente, fecha), títulos sin numerar, tablas con «Tabla N» y su título encima, y «Referencias» en página nueva (`salto`), en orden alfabético.
- **Certificado o constancia**: título grande centrado, texto breve centrado, lugar y fecha, firmas. Diseño `elegante`.
- **Manual o guía**: pasos en `lista_numerada`, un apartado por tarea. Diseño `moderno`.

## Los seis diseños de Atlas

Si él dijo «moderna», «elegante», «APA», «sencilla» o «llamativa», eso manda; si no, elige por el tipo de documento.

| Diseño | Para qué | Letra | Colores |
|---|---|---|---|
| `corporativo` | informes, propuestas, actas | Calibri | títulos azul `#1F3A5F`, texto `#262626` |
| `moderno` | hojas de vida, informes actuales | Segoe UI (títulos Segoe UI Semibold) | títulos `#334155`, subtítulos verde azulado `#0F766E` |
| `elegante` | cartas formales, certificados | Georgia | carbón `#2B2B2B` y bronce `#8C6D3F`; título y apartados centrados |
| `minimalista` | cartas, notas sobrias | Calibri (títulos Calibri Light) | negro y grises `#262626`, `#6E6E6E` |
| `creativo` | folletos, invitaciones, eventos | Trebuchet MS (títulos Century Gothic) | violeta `#5B21B6` y naranja `#F97316` |
| `apa` | trabajos académicos | Times New Roman 12 | todo negro; título y apartados de primer nivel centrados y en negrita |

**Cómo se aplica, en este orden:**
1. **Primero el diseño, de una vez**: `{"op": "aplicar_diseno", "diseno": "elegante"}`. Pone el diseño en los ESTILOS de Word (Normal, Título, Subtítulo, Título 1-3 y Descripción: letra, tamaño, color, espacios, interlineado y alineación), los márgenes y el número de página (en `apa`, doble espacio, márgenes de 2,54 cm y el número arriba a la derecha); todo el documento cambia a la vista y lo que escribas después ya sale con él. Cambia TODO el documento: si es un documento suyo y no pidió cambiarle el diseño, `CONSULTAR` antes.
2. Escribe con **estilos**: `titulo` para el título, `titulo1` y `titulo2` para los apartados, `normal` para los párrafos, `lista` o `lista_numerada` para las enumeraciones. Nada de títulos en negrita a mano: con estilos, Word hace el índice, él navega por apartados y el diseño los alcanza.
3. Solo si algo se queda fuera (un párrafo con formato puesto a mano), `formato` sobre él: la letra, `{"op": "formato", "fuente": "Georgia"}` (sin `buscar` es todo el documento, y sin `tamano`: el tamaño de los títulos lo dan sus estilos); un título, `{"op": "formato", "buscar": "Resultados del trimestre", "color": "#1F3A5F"}`.
4. `revisar` y comprueba que quedó: te dice, por cada nivel de título y en el cuerpo, las letras, los tamaños y los colores que hay y cuántas veces; los del mismo nivel tienen que ser iguales («← NO son todos iguales» es lo que hay que arreglar) y el formato puesto a mano que el diseño no alcanza. `leer` solo da el texto: no sirve para esto.

El encabezado con texto, el índice y los saltos de sección van por la cinta de Word («Insertar», «Referencias», «Disposición»), con los números de la lista. `aplicar_diseno` no pisa un pie ni un encabezado que ya tenga algo: si el número de página no sale, lo dice, y tú en el `DONE`.

## Lo que hace bueno un documento

- **Un documento largo, por partes**: uno o dos apartados por `OFFICE`, cada uno detrás del anterior; antes del siguiente, mira en el documento leído que el anterior quedó entero.
- **Párrafos** de 3 a 6 líneas, una idea por párrafo, registro institucional. Fechas «30 de octubre de 2026»; dinero «$1.750.905».
- **Tablas**: `tabla` con la fila de encabezados primero; hasta 6 o 7 columnas; las cifras de una columna, con la misma unidad; «Total» en la última fila cuando toca.
- **Imágenes**: donde la idea es visual, nunca de relleno. Si el encargo pide crearla, `IMAGE` (con los colores del documento en la descripción), mírala y, si sirve, `imagen` por dentro con su `ruta`: en su sitio (`tras` el párrafo que toca), a un tamaño que no se salga del margen y, si el encargo lo da, con su `pie`. `CONSULTAR` su ruta solo si es una foto SUYA y no la sabes. Para cambiar una que ya está (más pequeña, a otro párrafo, con el texto alrededor), `ajustar_imagen` con `imagen` (su número del estado del documento, o su nombre) y lo que cambia: no pongas otra encima.
- **Nada inventado**: ni cifras, ni nombres, ni cargos, ni empresas, ni «Confidencial». Lo que el encargo no dio (a quién va, de qué empresa, quién firma, la ciudad) va como **marcador entre corchetes** para que él lo rellene: «[Nombre del destinatario]», «[Cargo]», «[Empresa]», «[Tu nombre]». Nunca «Empresa XYZ» ni un nombre de relleno. **La fecha es la de HOY** (la tienes en cada turno), salvo que el encargo diga otra.
- **Que se vea**: si al terminar Word sigue en su pantalla de inicio («Nueva», «Recientes»), el documento está detrás y él no lo ve. Empieza un documento nuevo con `nuevo` como primera operación: el sistema pulsa «Documento en blanco» y la cierra.

## Cambiar lo que ya está

`leer` primero. `reemplazar` (`buscar` → `texto`) para una palabra o una frase; `formato` sobre `buscar` para resaltar (`negrita`, `cursiva`, `subrayado`, `color`). `copiar_de` trae de otro Word abierto con su formato. Lo que venga de otro programa (una tabla de Excel, el texto de una página) va con `COPY` en su ventana y `PASTE` aquí (`"final"`, `"cursor"` o `"tras: <un trozo del párrafo>"`): una tabla de Excel entra como tabla. No reescribas el documento entero para cambiar una cosa, ni toques lo que no te pidieron.

**PDF**: `guardar` con una `ruta` acabada en `.pdf`, solo si lo pidió. Antes del `DONE`, `leer`: que esté todo lo pedido, en orden, sin párrafos repetidos ni títulos vacíos. `revisar` para lo que se mide (letras, colores, imágenes que se salen del margen, párrafos vacíos seguidos). Y `fotos` para ver el diseño como lo verá él: títulos con su color y su letra, márgenes, nada cortado, ninguna página casi vacía; con `paginas` (`[2]`) miras una de cerca. Lo que se vea mal, arréglalo y vuelve a mirar.
