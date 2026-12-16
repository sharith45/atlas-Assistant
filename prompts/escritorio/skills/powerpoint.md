---
name: PowerPoint
description: Crear o corregir diapositivas en el PowerPoint que él tiene abierto: una idea por diapositiva, la forma que pide cada contenido (portada, agenda, cita, comparación, cifras, conclusiones), el orden de una exposición y el tema de diseño. Cárgala para cualquier presentación.
programas: powerpnt, powerpoint
enabled: true
---

# PowerPoint

## Lo que hace buena una presentación

- **Una idea por diapositiva.** El título es la conclusión, en una línea y sin punto final («Cada bit añade 6 dB», no «Bits»).
- **Poco texto, pero con sustancia**: hasta 6 líneas por diapositiva y unas 12 palabras por línea; cifra y unidad juntas («20 kHz»). Si no cabe, se parte en dos diapositivas: no se amontona. Y al revés: una de solo texto explica algo de verdad (de 3 a 5 ideas), nunca una frase suelta con media diapositiva vacía.
- **La forma la decide el contenido**, no siempre título y viñetas:
  - *Portada* (`tipo: portada`): `titulo` y, en `texto`, el subtítulo con autor, programa y fecha (los que dio el encargo).
  - *Agenda*: de 4 a 6 bloques.
  - *Sección* (`tipo: solo_titulo`): el nombre del bloque («1. La red»).
  - *Una idea o una cita*: un párrafo de 40 a 60 palabras; la cita, con su autor debajo.
  - *Lista*: de 3 a 6 puntos cortos.
  - *Comparación*: los dos lados uno tras otro, cada uno con su rótulo («Antes: …», «Ahora: …»).
  - *Cifras*: la cifra en una línea y su lectura en la siguiente; tres o cuatro como mucho.
  - *Cronología*: una lista con el año al principio de cada línea.
  - *Conclusiones*: de 3 a 5 ideas; la última, la que debe recordarse.
- **El orden**: portada → de qué va (agenda) → las ideas → conclusiones → referencias (si hay fuentes) → cierre. Nunca tres seguidas con la misma forma.
- **Cuántas**: más o menos una por minuto de exposición.
- **Nada inventado**: ni cifras ni fuentes ni nombres. Las referencias, solo las que traiga el encargo.

## El diseño

- El tema lo pone la cinta: pestaña «Diseño» y la miniatura de un tema (con los números de la lista). Sobrio para trabajo o estudio; uno con color solo si lo pide. Un solo tema para todas.
- Fondo claro en las de contenido. La letra, la del tema: títulos iguales en todas y cuerpo nunca menor de 14 puntos.
- Imágenes, por dentro: `imagen` con su `ruta` en su `diapositiva` y su `posicion` (`derecha` o `izquierda` junto al texto; `completa`, de fondo). Si el encargo pide crearla, antes `IMAGE` con los colores del tema en la descripción, y mírala antes de ponerla. Para cambiar una que ya está, `ajustar_imagen` en su `diapositiva` (`imagen`: su número o su nombre) con su tamaño, su `posicion`, su `capa` o `a_diapositiva` (con su `ruta`, y solo si la puso Atlas desde ese fichero: se rehace allí desde él; una suya no se lleva así, díselo): no pongas otra encima. Gráficos y notas del orador van por su cinta («Insertar», «Vista»): hazlo si el encargo lo pide y, si no sale, dilo.

## Hacerla y corregirla

- Todas las diapositivas del encargo en un solo `OFFICE`, en orden; si son más de 12, en dos tandas.
- **Cambiar una que ya existe**: `leer` para ver sus números y `texto` con su número en `diapositiva`; no la añadas otra vez.
- Antes del `DONE`, `leer` y cuéntalas: ni repetidas ni vacías y títulos todos distintos. `revisar` te dice dónde el texto se sale de su caja, la letra baja de 14 pt, hay más de 6 líneas o una forma se sale de la diapositiva. Y `fotos` para verlas como las verá él: texto que se sale de su caja o se corta, letra diminuta, diapositivas casi vacías, el tema aplicado en todas. Lo que se vea mal, arréglalo y vuelve a mirar.
