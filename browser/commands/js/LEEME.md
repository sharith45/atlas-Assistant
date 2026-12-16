# El JavaScript que Atlas ejecuta dentro de la página

Aquí vive el código que corre **en el navegador**, no en Python. Estaba metido en
cadenas de Python dentro de `dom.py`: novecientas líneas en un `r"""..."""`, sin
resaltado de sintaxis, sin poder probarse por partes, y donde un error de comillas
solo aparecía al ejecutarlo — pasó con `[role="button"]`, que partía la cadena en
dos y dejaba la búsqueda sin encontrar nada, **en silencio**.

Se cargan con `leer_js()` (ver `js_loader.py`), igual que los recursos del HUD, y
se empaquetan en el `.exe` desde `atlas.spec`.

## Una regla, y no es opcional

> **El archivo debe contener la expresión y nada más. Ni un comentario.**

Playwright decide si lo que le pasas es una *función* (a la que llamar con
argumentos) o una *expresión* (que solo evalúa) mirando el texto completo. Un
comentario suelto —al principio o al final— le hace tomar la segunda vía: la
función nunca se llama, no recibe sus argumentos, y lo que vuelve no sirve.

Medido al extraer estos archivos: con una cabecera de comentarios explicando qué
hacía el archivo, la extracción devolvía **cero elementos** y la página parecía
vacía. Sin ningún error: simplemente no había nada. Se tarda en encontrar.

Los comentarios **dentro** de la función van bien. Es fuera donde no caben.

Por eso lo que hay que explicar del archivo se explica aquí, o en el Python que
lo carga.

## Los marcadores

Antes de mandarlo, Python sustituye:

| Marcador | Por | Quién |
|---|---|---|
| `__AYUDAS_DE_FORMULARIO__` | Las funciones para leer etiquetas y saber si un campo es obligatorio o es una contraseña | `form_utils.con_ayudas()` |
| `__SELECTOR_PULSABLE__` | La lista de lo que se puede pulsar, compartida con la búsqueda y con la comprobación de IDs | `core.registry.SELECTOR_PULSABLE` |
| `__FIRMA_FN__` | La función que firma el contenido de lo manejable (un botón que pasa de «reproducir» a «pausar», un valor escrito), la misma que compara el pulso del ejecutor tras un clic. Solo `extraer_dom.js` | `dom._JS_FIRMA_FN` |
| `__SELECTOR_HUELLA__` | Lo que cuenta como manejable para la huella de «la página no cambió». Solo `extraer_dom.js` | `dom._SELECTOR_HUELLA` |

Están en un solo sitio a propósito: cuando esa lista vivía copiada en tres
archivos, a uno le faltaba `role="gridcell"` y las filas de chat de WhatsApp no
recibían número. El agente veía los nombres y no tenía nada que pulsar.

## Los archivos

- **`extraer_dom.js`** — recorre la página y devuelve lo que el agente puede ver y
  tocar: qué hay en pantalla, qué se puede pulsar, qué campos están vacíos o son
  obligatorios, y qué queda fuera de la vista. Lo usa `DOM_EXTRACT`.
  Desde el 31/10/2026 ve también lo `position: fixed`: lo daba por no pintado
  (`offsetParent` es `null` para todo lo fijo), y el texto de un aviso de cookies
  o de un modal no llegaba al agente ni existía un botón flotante de chat. Entra
  si tiene caja dentro de la ventana. Lo que vive en una capa fija que **tapa** la
  página (cookies, modal; no una cabecera fija ni un botón flotante) sale primero,
  con `section: 'encima'` —`dom.py` lo titula «ENCIMA DE LA PÁGINA»— y sin que lo
  corte el tope de 250.
- **`buscar_en_dom.js`** — busca un texto por toda la página, sin distinguir
  mayúsculas ni tildes, y devuelve los elementos que casan con su número y una
  puntuación de cuánto se parecen. Lo usa `SEARCH`, y por eso tiene que numerar
  **exactamente igual** que el anterior: si los dos no coinciden, SEARCH da un
  número que luego CLICK no reconoce.

Los dos dejan fuera el HUD de Atlas (`#atlas-cgi-container`, de
`browser/hud_assets/js/base.js`): su caja de pensamiento es fija y a pantalla
completa, y se leía como si fuera la página —la línea «ATLAS» y el propio
pensamiento del modelo— (31/10/2026).

## Cómo se prueban

En el banco, `modulos/whatsapp/pruebas/system_one.py`. Los scripts que citaba
este texto (`probar_js_en_archivos.py`, `probar_lectura_real.py`) ya no existen.

- **Sección [76]**: lee el JS real en un navegador de verdad (Chromium headless de
  Playwright). Carga `extraer_dom.js` y `buscar_en_dom.js` con `leer_js()`,
  sustituye los marcadores como `dom_extract` y SEARCH, monta páginas con
  `set_content` —tienda con aviso de cookies, modal y botón flotante; noticia con
  cabecera fija; formulario con `details`, casilla y sombra; app en un contenedor
  fijo; `<body>` bloqueado; más de 250 elementos; y una con el HUD real pensando—
  y redacta lo leído con `_redactar_elementos`. No escribe en el proyecto.
- **Sección [72]**: mira el texto que se carga, sin motor de JS (por ejemplo, que
  el número más alto ya puesto se busca también dentro de los shadow root, en la
  lectura y en SEARCH).

Ya no hay una comparación carácter a carácter de la salida (el `--comparar` de
antes): [76] comprueba fila a fila lo que tiene que entrar, salir y en qué orden.
