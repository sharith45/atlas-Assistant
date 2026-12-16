# -*- coding: utf-8 -*-
"""Contrato de `desktop_action` con el agente de escritorio.

Cada parámetro leído en `escritorio/agente.py::AgenteDeEscritorio._ejecutar` debe estar aquí.
"""

from core.schema import Schema, Tool

from escritorio import oficina

NOMBRE = "desktop_action"
# Herramienta del revisor de diseño: ver `construir_critico`.
NOMBRE_DEL_CRITICO = "revision_de_diseno"
# Máximo de problemas que señala el revisor en una revisión: los más importantes.
TOPE_DE_PROBLEMAS = 6

COMANDOS = [
    # MAXIMIZE agranda la ventana a toda la pantalla sin quitarle el foco del teclado
    # (`ventanas.Escritorio.agrandar`).
    "OPEN_APP", "WINDOWS", "SWITCH_WINDOW", "OPEN_LINK", "REOPEN", "CLOSE_WINDOW", "MAXIMIZE",
    # Actuar sobre un elemento (o sobre un punto de lo que se ve)
    "CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "TYPE", "KEY", "SELECT", "SCROLL", "DRAG", "DROP_FILE",
    # Word, Excel y PowerPoint, por dentro
    "OFFICE",
    # Crear una imagen y dejarla en la carpeta Imágenes, para colocarla con OFFICE.
    "IMAGE",
    # Pasa algo entre programas con el portapapeles de la misión (no el del usuario).
    "COPY", "PASTE",
    # Esperar y mirar
    "WAIT", "SCREENSHOT",
    # Organizarse, preguntar y terminar
    "TODO", "SKILL", "CONSULTAR", "HUMAN_INTERVENTION", "DONE",
]

# Acciones que pueden ir en `chain`: su efecto no cambia de ventana.
ENCADENABLES = ["CLICK", "DOUBLE_CLICK", "TYPE", "KEY", "SELECT", "SCROLL", "WAIT", "DRAG"]

# Ctrl, Mayús y Alt se mantienen pulsadas durante un clic o arrastre
# (`ventanas._modificadores`). La tecla de Windows no se usa nunca.
MODIFICADORES = ["ctrl", "shift", "alt", "ctrl+shift", "ctrl+alt", "shift+alt"]

# Todas las operaciones de OFFICE, sin repetir (cada programa tiene las suyas en
# `oficina.OPERACIONES`).
_OPERACIONES = sorted({op for ops in oficina.OPERACIONES.values() for op in ops})


def _operacion() -> Schema.Struct:
    """Una operación de Office. Solo `op` es obligatorio.

    Cada campo que lee el ayudante (`oficina.FUENTE_CS`) debe estar aquí o en
    `oficina.CAMPOS_DEL_SISTEMA`. El banco de pruebas lo comprueba.
    """
    def texto(descripcion):
        return Schema.String().annotate(descripcion).optional()

    def si_no(descripcion):
        return Schema.Boolean().annotate(descripcion).optional()

    return Schema.Struct({
        "op": Schema.String(enum=_OPERACIONES).annotate(
            "EXCEL: celdas (escribe un bloque), leer, formato, grafico, hoja (la crea o la activa), tabla, ordenar, "
            "borrar, ajustar, copiar_de (trae un rango de OTRO libro abierto, con sus fórmulas y su formato). WORD: escribir (añade texto), tabla, leer, reemplazar, copiar_de (trae contenido de "
            "OTRO documento abierto), formato, salto, aplicar_diseno (un diseño de Atlas a TODO el documento de "
            "una vez: letras, tamaños y colores de sus estilos, márgenes y número de página; con `diseno`). POWERPOINT: diapositiva (añade una), texto (cambia "
            "una), leer. En los tres: imagen (pone una imagen de su PC, con `ruta`: en Word donde digan `donde` o `tras`, "
            "en PowerPoint en su `diapositiva` y `posicion`, en Excel en su `celda`), ajustar_imagen (cambia una que YA está puesta, "
            "sin poner otra: `imagen` dice cuál, por su número del estado del documento o su nombre; con su tamaño y "
            "dónde va, como en imagen, y `capa`), fotos (fotos de sus páginas, diapositivas o de la hoja, tal como las verá él, "
            "para mirar el diseño; con `paginas`, esas de cerca), revisar (mide el diseño por dentro sin cambiar "
            "nada: letras, tamaños y colores de cada nivel de título, texto que se sale de su caja, letra pequeña, "
            "«###», errores, gráficos que pisan datos, contraste), nuevo (documento en blanco), abrir (un fichero, con "
            "`ruta`), guardar."),
        "texto": texto("El texto: lo que se escribe (escribir), el reemplazo (reemplazar) o las viñetas de una "
                       "diapositiva, una por línea."),
        "estilo": texto("Word, en escribir y formato: titulo, subtitulo, titulo1, titulo2, titulo3, normal, lista, "
                        "lista_numerada o cita (por defecto, normal). Excel, en tabla: su estilo (TableStyleMedium2 "
                        "por defecto)."),
        "donde": texto("Word, en escribir, tabla, copiar_de, imagen y ajustar_imagen (para pasarla a otro párrafo): final (por defecto), inicio o cursor (detrás de lo "
                       "que él tenga seleccionado, sin sustituirlo; una tabla o una imagen, en un párrafo nuevo tras el de "
                       "su cursor)."),
        "tras": texto("Word, en escribir, tabla, copiar_de, imagen y ajustar_imagen: un trozo del párrafo DETRÁS del cual va (en vez de "
                      "al final)."),
        "filas": Schema.Array(items=Schema.String(), description=(
            "Las filas de celdas (celdas, tabla): cada fila es UN texto con sus celdas separadas por | . Ejemplo: "
            "[\"Mes|Ventas\", \"Enero|1200\", \"Total|=SUM(B2:B2)\"]. Un número va tal cual; una fórmula empieza "
            "por = y lleva las funciones en inglés (SUM, AVERAGE, IF) con coma.")).optional(),
        "rango": texto("Excel: la celda de arriba a la izquierda donde empieza el bloque (celdas: 'A1'), o el "
                       "rango sobre el que se actúa (formato, grafico, tabla, ordenar, borrar, leer: 'A1:D10'; en "
                       "copiar_de, el del OTRO libro). Con otra hoja: 'Datos!A1:B6'."),
        "destino": texto("Excel, en copiar_de: la celda de ESTE libro donde empieza lo copiado ('Resumen!A1'; A1 si no "
                         "la das)."),
        "solo_valores": si_no("Excel, en copiar_de: true para traer solo los valores (sin fórmulas ni formato)."),
        "hoja": texto("Excel: la hoja sobre la que se actúa, si no es la activa (también la que se fotografía o se "
                      "revisa)."),
        "nombre": texto("Excel, en hoja: el nombre de la hoja que se crea o se activa; en tabla: el nombre de la "
                        "tabla, para usar sus columnas en las fórmulas (Datos[Edad])."),
        "nuevo_nombre": texto("Excel, en hoja: el nombre nuevo, para renombrar la hoja `nombre`, que tiene que existir "
                              "(si no existe, no se crea: se dice cuáles hay). Como mucho 31 caracteres."),
        "tipo": texto("Excel, en grafico: columnas, barras, lineas, circular, anillo, area, dispersion o apiladas. "
                      "PowerPoint, en diapositiva: portada, texto (por defecto), solo_titulo, en_blanco o dos (dos "
                      "columnas; el `texto` va a la izquierda)."),
        "titulo": texto("El título del gráfico (grafico) o de la diapositiva (diapositiva, texto)."),
        "celda": texto("Excel, en grafico, imagen y ajustar_imagen: la celda donde va su esquina de arriba a la izquierda "
                       "('Dashboard!B4')."),
        "buscar": texto("Word: el texto que se busca (reemplazar, formato) o un trozo del párrafo que hay que "
                        "copiar del otro documento (copiar_de)."),
        "hasta": texto("Word, en copiar_de con `buscar`: un trozo del ÚLTIMO párrafo que hay que copiar (se copia "
                       "desde el de `buscar` hasta ese)."),
        "origen": texto("En copiar_de: el nombre del otro documento (Word) o libro (Excel) abierto del que se copia."),
        "seleccion": si_no("Word, en copiar_de: true para copiar lo que el usuario tiene SELECCIONADO en el otro "
                           "documento. En leer: true para leer solo lo seleccionado."),
        "formulas": si_no("Excel, en leer: true para ver las fórmulas y no sus resultados."),
        "tope": Schema.Number().annotate("Word y PowerPoint, en leer: cuántos caracteres como mucho, un número entero "
                                         "positivo (12000 si no lo das; hasta 200000).").optional(),
        "desde": Schema.Number().annotate("Word y PowerPoint, en leer: desde qué carácter sigue la lectura de algo largo "
                                          "(el resultado te lo dice: «el resto, con `desde`: 12000»).").optional(),
        "todo": si_no("Word, en reemplazar: false para cambiar solo la PRIMERA vez (por defecto, todas)."),
        "mayusculas": si_no("Word, en reemplazar: true para distinguir mayúsculas al buscar."),
        # Texto fijo de la herramienta: si cambia entre turnos, se rompe la caché del prompt.
        "ruta": texto("En abrir, el fichero que se abre, y en imagen, la imagen de su PC (la que te dio IMAGE, o una "
                      "suya): su ruta completa. En guardar, dónde se guarda: para sus Documentos basta el nombre "
                      "('Informe.docx'); en otra carpeta, una ruta que hayas VISTO, nunca 'C:\\Users\\<un nombre>' de "
                      "memoria. Sin ella se guarda donde ya estaba, o en Documentos si es nuevo; acabada en .pdf, lo "
                      "exporta."),
        "reemplazar": si_no("En guardar: true SOLO si el usuario pidió sustituir un fichero que ya existe."),
        "por": texto("Excel, en ordenar: la letra de la columna por la que se ordena ('B')."),
        "descendente": si_no("Excel, en ordenar: true de mayor a menor."),
        "encabezado": si_no("Excel en ordenar y Word en tabla: false si la primera fila NO son títulos (por defecto "
                            "lo son)."),
        "ajustar": si_no("Excel, en celdas: false para no ensanchar las columnas a lo escrito."),
        "negrita": si_no("En formato: poner (true) o quitar (false) la negrita."),
        "cursiva": si_no("En formato: poner (true) o quitar (false) la cursiva."),
        "subrayado": si_no("Word, en formato: poner (true) o quitar (false) el subrayado."),
        "fuente": texto("Word, en formato: el nombre de la letra ('Georgia', 'Segoe UI', 'Times New Roman')."),
        "resaltado": si_no("Word, en formato: true para resaltar el texto."),
        "tamano": Schema.Number().annotate("En formato: el tamaño de la letra, en puntos.").optional(),
        "color": texto("En formato: el color de la letra ('#1B365D', o rojo, verde, azul, blanco, negro…)."),
        "fondo": texto("Excel, en formato: el color de fondo de las celdas."),
        "formato_numero": texto("Excel, en formato: '#,##0.00', '0%', '$#,##0', 'dd/mm/yyyy'."),
        "alinear": texto("En formato: izquierda, centro, derecha (y justificado en Word). Word, en imagen y ajustar_imagen: izquierda, "
                         "centro (por defecto) o derecha."),
        "combinar": si_no("Excel, en formato: true para combinar y centrar el rango (un rótulo de un panel)."),
        "bordes": si_no("Excel, en formato: true para ponerle bordes al rango."),
        "ajustar_texto": si_no("Excel, en formato: true para partir el texto largo en varias líneas de su celda."),
        "ancho": Schema.Number().annotate(
            "Excel, en formato: ancho de las columnas, en caracteres (el normal, 8.43); en grafico: ancho del gráfico, "
            "en puntos (420). En imagen (los tres): su ancho en puntos (72 = 2,54 cm; 8 cm = 227), sin deformarla; sin "
            "él, cabe entre los márgenes.").optional(),
        "alto": Schema.Number().annotate(
            "Excel, en formato: alto de las filas, en puntos (el normal, 15); en grafico: alto del gráfico, en puntos "
            "(260). En imagen: su alto en puntos, si no das `ancho` (sin deformarla).").optional(),
        "ancho_pct": Schema.Number().annotate(
            "Word y PowerPoint, en imagen: su ancho en % del ancho útil de la página (entre márgenes) o de la "
            "diapositiva (50 = la mitad), sin deformarla. En vez de `ancho`.").optional(),
        "ajuste": texto("Word, en imagen y ajustar_imagen: cómo la rodea el texto: en_linea (por defecto: va en su propio párrafo), "
                        "cuadrado, estrecho, arriba_abajo, detras o delante."),
        "pie": texto("Word, en imagen: su pie de foto (Word lo numera: «Figura 1: …»). Solo si el encargo lo da o lo "
                     "pide; nada inventado."),
        "posicion": texto("PowerPoint, en imagen y ajustar_imagen: centro (por defecto), derecha o izquierda (la mitad de la diapositiva; "
                          "el texto que choque con ella se estrecha) o completa (toda la diapositiva, detrás del texto, "
                          "como fondo)."),
        "diapositiva": Schema.Number().annotate("PowerPoint, en texto: el número de la diapositiva que se cambia; en leer, "
                                                "la que se lee (sin él, todas, con su texto entero); en imagen, donde va "
                                                "(sin él, la que tiene a la vista).").optional(),
        # `diseno` lo lee Python (`oficina.CAMPOS_DE_PYTHON`); `colores`, el ayudante de Office.
        "diseno": texto("Word, en aplicar_diseno: corporativo, moderno, elegante, minimalista, creativo o apa (los seis "
                        "diseños de Atlas). Cambia TODO el documento: úsalo si el encargo es de diseño o si el documento lo "
                        "creaste en esta misión; si es suyo y no lo pidió, CONSULTAR antes."),
        "colores": Schema.Array(items=Schema.String(), description=(
            "Excel, en grafico: un color por serie, en orden (en circular y anillo, uno por porción): "
            "[\"#1B365D\", \"#5B7DB1\", \"#F2A541\"]. Sin él, los de Office.")).optional(),
        "imagen": texto("En ajustar_imagen: cuál, por su número tal como sale en el estado del documento (en Word, las de en "
                        "línea y luego las flotantes; en Excel, las de la hoja; en PowerPoint, las de su `diapositiva`) o por "
                        "su nombre ('portada.png'). Sin él, la única que haya."),
        "capa": texto("En ajustar_imagen: delante o detras de las demás formas (en Word, solo si no va en línea)."),
        "a_diapositiva": Schema.Number().annotate(
            "PowerPoint, en ajustar_imagen: el número de la diapositiva a la que se lleva. Solo para una imagen que puso "
            "Atlas desde ese fichero, y con su `ruta` en su PC (la de IMAGE, o la de su fichero): se rehace allí desde él "
            "(con su recorte, su tamaño, su sitio y su capa; un borde, un efecto o una animación puestos después no pasan) "
            "y se quita de donde estaba. Una imagen suya no se lleva así: díselo.").optional(),
        # Páginas de cerca: las lee Python, no el ayudante (`oficina.CAMPOS_DE_PYTHON`).
        "paginas": Schema.Array(items=Schema.Integer(), description=(
            "En fotos: las páginas (o diapositivas) que quieres ver de cerca, a tamaño grande, desde 1: [2] o [4, 5, 6]; "
            "como mucho 3 por vez. Sin ella, todas en miniatura (si son una o dos, en grande).")).optional(),
    })


def construir_critico() -> list:
    """Herramienta del revisor de diseño: un rol aparte (`agente.ROL_DEL_CRITICO`) revisa fotos y
    hechos con la ficha `diseno`.

    Los hallazgos vuelven al agente; `zona` va de 0 a 1000, como sus coordenadas.
    """
    problema = Schema.Struct({
        "donde": Schema.String().annotate(
            "Dónde está, en llano: «página 2, el título», «diapositiva 3», «hoja Dashboard, el gráfico de ventas»."),
        "que": Schema.String().annotate("Qué falla, en una frase: «los apartados salen en dos tamaños distintos»."),
        "arreglo": Schema.String().annotate(
            "El arreglo concreto, con valores: «Título 1 en Georgia 15 pt, #2B2B2B, centrado»; «ensanchar la columna C»."),
        "gravedad": Schema.String(enum=["alta", "media", "baja"]).annotate(
            "alta: lo estropea (texto cortado o que no se lee, «###», un gráfico encima de los datos, una página en "
            "blanco); media: se nota (títulos de un mismo nivel distintos, colores fuera de la paleta, desalineado, sin "
            "aire); baja: un detalle de gusto."),
        "imagen": Schema.Integer().annotate("En qué imagen se ve, desde 1 (la primera, si solo hay una).").optional(),
        "zona": Schema.Array(items=Schema.Number(), description=(
            "Dónde se ve en esa imagen: [x, y, ancho, alto], de 0 a 1000 sobre la imagen (x e y, la esquina de arriba a "
            "la izquierda). Sin ella si no se ve en ninguna (un hecho medido).")).optional(),
    })
    herramienta = Tool(
        id=NOMBRE_DEL_CRITICO,
        description="Tu veredicto sobre el diseño de lo que hizo el agente, con el criterio fijo de Atlas.",
        parameters=Schema.Struct({
            "veredicto": Schema.String(enum=["listo", "arreglar"]).annotate(
                "listo: se puede entregar así. arreglar: hay algo de gravedad alta o media."),
            "resumen": Schema.String().annotate("Cómo se ve, en una o dos frases, para la persona."),
            "problemas": Schema.Array(items=problema, description=(
                f"Como mucho {TOPE_DE_PROBLEMAS}, los más importantes primero. Vacío si está listo.")).optional(),
            # Cada problema señalado en la revisión anterior se reevalúa por separado: ver
            # `agente._con_lo_de_antes`.
            "anteriores": Schema.Array(items=Schema.Struct({
                "punto": Schema.Integer().annotate("Su número en LO QUE SEÑALASTE EN LA VUELTA ANTERIOR, desde 1."),
                "estado": Schema.String(enum=["resuelto", "sigue"]).annotate(
                    "resuelto: ya no se ve; sigue: se ve todavía, aunque sea en parte."),
            }), description=(
                "Solo en la segunda vuelta: de CADA punto de la vuelta anterior, si quedó resuelto o sigue.")).optional(),
        }),
    )
    return [herramienta.to_json_schema()]


def construir() -> list:
    propiedades = {
        # Lo que hay en la captura, frente a lo pretendido y a lo pedido. Un plan no cuenta como
        # hecho. Va antes que `comando`.
        "mirada": Schema.String().annotate(
            "Solo si este turno te llega una imagen: lo que HAY ahora en ella comparado con lo que pretendías y con lo "
            "que se pidió. Si salió como querías, dilo; si no, qué salió mal y qué vas a hacer, en una o dos frases («El "
            "título quedó en negro: lo paso al azul»; «La tabla quedó centrada y con bordes, como quería»). Nunca tu plan "
            "contado como hecho. Describe lo que hay y lo que falla o no sabes, sin ponerle nota (nada de «perfecto», "
            "«perfectamente», «impecable», «limpio»): la calidad la juzga el revisor. Como mucho 240 caracteres. Vacío si "
            "no te llega ninguna: lo que no ves no se cuenta."
        ).optional(),
        "voy_a": Schema.String().annotate(
            "Lo que vas a hacer en este turno, dicho para él en presente y en pocas palabras, sin comandos ni números "
            "(«Busco la canción», «Pongo los títulos en azul»). Como mucho 90 caracteres."
        ).optional(),
        "comando": Schema.String(enum=COMANDOS).annotate("La acción a ejecutar en el escritorio del usuario."),
        # En el Explorador, CLICK selecciona un fichero sin abrirlo: para abrirlo, DOUBLE_CLICK.
        # Ver `ventanas.Escritorio._seleccionar_en_el_explorador`.
        "target": Schema.String().annotate(
            "El número del elemento, tal como sale entre corchetes en la lista de la ventana (ej. '12'), sin "
            "corchetes; o su NOMBRE exacto, si sabes cómo se llama y no lo ves en la lista. En SWITCH_WINDOW y CLOSE_WINDOW, el id de la ventana (ej. 'w-123456'). En SCROLL, KEY y "
            "DROP_FILE es opcional: sobre qué elemento. En CLICK, un fichero de la lista del Explorador se SELECCIONA sin "
            "abrirlo (abrirlo es DOUBLE_CLICK). En DRAG, el elemento que se arrastra. En IMAGE, el nombre del "
            "fichero de la imagen, sin ruta ('portada_informe'). "
            # Sin `target` (ni `x`, `y`), TYPE escribe con el teclado en lo que tiene el foco. Más
            # de 120 letras o saltos de línea se pegan.
            "En TYPE sin `target` (ni `x`, `y`), se escribe con el teclado en lo que tiene el foco ahora: el cuadro de "
            "renombrar del Explorador tras F2, el campo de un diálogo que ya tiene el cursor (lo de más de 120 letras o "
            "con saltos de línea, en cambio, se pega)."
        ).optional(),
        "value": Schema.String().annotate(
            "Lo que acompaña al comando: el nombre del programa en OPEN_APP ('Spotify', 'Bloc de notas', 'Excel'), "
            "el texto en TYPE, la tecla o el atajo en KEY ('enter', 'escape', 'ctrl+s', 'w'), la opción en SELECT, "
            "'right' en DRAG para arrastrar con el botón derecho o 'look' para mover la vista sin pulsar nada (la "
            "cámara de un juego), 'pantalla' en SCREENSHOT para fotografiar la pantalla entera y no una ventana ('pantalla 2': solo su segundo "
            "monitor), "
            "la dirección o la RUTA en OPEN_LINK ('spotify:track:…', 'ms-settings:display', "
            "'C:\\Users\\…\\Documents'), la ruta completa del fichero en DROP_FILE, o el resultado de la misión en DONE. "
            # 'quieta' espera a que la ventana lleve un rato sin cambiar. Mide el tiempo sin
            # cambios, no si la tarea terminó.
            "En WAIT, 'quieta' espera hasta que la ventana lleve un rato sin cambiar (con `seconds` de tope). "
            "En IMAGE, la descripción de la imagen que se crea: qué se ve, el estilo y los colores del documento donde va "
            "(«ilustración plana de un equipo trabajando, en azul #1B365D y gris, fondo blanco, sin texto»). "
            "En COPY, QUÉ se copia de la ventana actual: en Excel el rango ('A1:F37', 'Datos!A1:F37'; sin él, la hoja "
            "entera); en Word un trozo del párrafo ('Resultados'; 'Resultados … Conclusiones' para varios seguidos), "
            "'seleccion' o 'todo'; en PowerPoint el número de la diapositiva o 'todo'; en otro programa, el elemento de "
            "`target` (entero) o, con 'seleccion', solo lo que él tiene seleccionado en ese campo; en una tabla de una "
            "página, `desde` cuenta filas. En PASTE, DÓNDE se pega: en Excel la celda donde empieza ('A2', "
            "'Resumen!B4'); en Word 'final' (por defecto), 'cursor', 'inicio' o 'tras: <un trozo del párrafo>'; en "
            "PowerPoint el número de la diapositiva a cuyo texto se AÑADE (con `modo` 'reemplazar', lo sustituye; sin "
            "número, una nueva)."
        ).optional(),
        "key": Schema.String().annotate(
            "Solo para TYPE: 'Enter' escribe y pulsa Intro (un buscador, el cuadro de un chat); 'None' solo escribe, "
            "que es lo que toca en un formulario de varios campos. Por defecto 'None'. (TYPE lleva `target`, o `x` e "
            "`y` para escribir en un punto de la captura; sin ninguno, escribe en lo que tiene el foco: con el teclado, o "
            "pegado si pasa de 120 letras o lleva saltos de línea.)"
        ).optional(),
        "direction": Schema.String(enum=["down", "up"]).annotate("Solo para SCROLL. Por defecto 'down'.").optional(),
        "formato": Schema.String().annotate(
            "Solo para IMAGE: su proporción: horizontal (16:9), vertical, cuadrada, o una como '4:3'. La del sitio donde "
            "va: a lo ancho de una página o de una diapositiva, horizontal.").optional(),
        "base": Schema.String().annotate(
            "Solo para IMAGE: la ruta en SU PC de una imagen (suya, o una que creaste) para MODIFICARLA en vez de crear "
            "otra: `value` dice qué cambiar. La suya no se toca: la nueva va aparte.").optional(),
        # Copiar, pegar y escribir sin pisar: `enviar_lo_suyo` solo vale para KEY
        # (ver `ventanas.Escritorio._tecla`).
        "modo": Schema.String(enum=["reemplazar", "añadir", "insertar", "cambiar", "enviar_lo_suyo"]).annotate(
            "Para TYPE y PASTE: qué pasa con lo que ya había en el campo. reemplazar (lo sustituye entero), añadir "
            "(al final), insertar (donde está su cursor, detrás de lo que tenga seleccionado) o cambiar (solo el trozo "
            "de `buscar`). Sin él: en un campo de una línea, reemplazar; en un documento o un cuadro de varias líneas, "
            "añadir, y con 'Enter' en uno de esos que ya tiene texto (puede ser un borrador suyo) no se escribe ni se "
            "envía nada: elige el modo. Solo KEY: enviar_lo_suyo, pulsar el Intro igualmente aunque el campo tenga texto "
            "que no escribiste tú (un salto de línea en un editor, aceptar lo que ya pone un diálogo, o enviar lo que él "
            "dejó escrito); sin él, ese Intro no se pulsa. En una nota o un documento suyo nunca reemplazar: se lo "
            "sustituiría entero.").optional(),
        "buscar": Schema.String().annotate(
            "Solo para TYPE y PASTE con modo 'cambiar': el trozo exacto que hay ahora en el campo y que se cambia por "
            "lo nuevo.").optional(),
        "desde": Schema.Number().annotate(
            "Solo para COPY: desde qué carácter (en una tabla de una página, desde qué fila) sigue algo largo que no cupo "
            "entero (el resultado te lo dice).").optional(),
        # Desde el Explorador, DRAG a otra ventana del Explorador mueve el fichero. A Office y
        # canal directo va por dentro; a un programa clásico se pega.
        "to_window": Schema.String().annotate(
            "Para PASTE y DRAG: el id de la ventana destino (ej. 'w-123456'). En PASTE, pasa a ella y pega en el mismo "
            "turno. En DRAG, solo desde el Explorador: el fichero (`target`, o `value` 'seleccion') se lleva allí; a "
            "otra ventana del Explorador se mueve a su carpeta (con ctrl, se copia); por dentro a Word, Excel, PowerPoint "
            "y a los programas de canal directo; a uno clásico se pega con su portapapeles y su teclado.").optional(),
        "seconds": Schema.Number().annotate(
            "En WAIT: segundos a esperar (entre 0.5 y 15); con value 'quieta', el tope (de 10 a 90; 90 si no lo das). "
            "En KEY: segundos que la tecla se MANTIENE pulsada "
            "(avanzar en un juego: value 'w', seconds 1.5); sin él, la tecla se pulsa y se suelta. En CLICK y "
            "RIGHT_CLICK: cuánto se MANTIENE pulsado el botón (de 0.1 a 10). En DRAG: cuánto dura el trayecto con el "
            "botón pulsado (de 0.2 a 10; sin él, 0.6).").optional(),
        "modificadores": Schema.String(enum=MODIFICADORES).annotate(
            "Solo CLICK, DOUBLE_CLICK, RIGHT_CLICK y DRAG: teclas que se mantienen durante el clic o el arrastre (ctrl: "
            "añadir a la selección o copiar al arrastrar; shift: un tramo). Nunca la de Windows.").optional(),
        "x": Schema.Number().annotate(
            "Solo cuando lo que necesitas NO está en la lista (un juego, un lienzo, un dibujo): la posición "
            "horizontal del punto donde actuar, de 0 (borde izquierdo) a 1000 (borde derecho) sobre la última "
            "captura de la ventana. Vale en CLICK, DOUBLE_CLICK, RIGHT_CLICK, DRAG y TYPE (escribe en ese punto), "
            "en vez de `target`. Tiene que haber una captura de esa ventana (la recibes sola si la ventana no tiene "
            "lista; si no, SCREENSHOT).").optional(),
        "y": Schema.Number().annotate("La posición vertical de ese punto, de 0 (arriba) a 1000 (abajo).").optional(),
        # Con `to_window` no es un elemento. En el Explorador, `to_target` es la carpeta de destino
        # (ver `ventanas.Escritorio._mover_aqui`).
        "to_target": Schema.String().annotate(
            "Solo para DRAG: el número del elemento donde se suelta (en el Explorador, la carpeta de su lista: el "
            "fichero se mueve a ella por dentro, sin pisar nada). Con `to_window`: en Excel, la celda («B4»); en "
            "PowerPoint, el número de la diapositiva; hacia otro programa no va.").optional(),
        # En DRAG, un extremo puede ser un elemento de la lista y el otro coordenadas
        # (ver `ventanas.Escritorio._un_extremo_de_la_lista`).
        "to_x": Schema.Number().annotate(
            "Solo para DRAG: dónde se suelta, de 0 a 1000 sobre la captura (también desde un `target`).").optional(),
        "to_y": Schema.Number().annotate("Solo para DRAG: dónde se suelta, de 0 a 1000.").optional(),
        # Números y zoom sobre la captura: ver `ventanas.Escritorio.captura` y `ampliar`.
        # Las descripciones cortas van en la cabeza de la caché de cada turno.
        "numeros": Schema.Boolean().annotate(
            "Solo SCREENSHOT de una ventana con lista: false = foto limpia, sin números (por defecto los lleva).").optional(),
        "zona": Schema.Array(items=Schema.Number(), description=(
            "Solo SCREENSHOT: [x, y, ancho, alto] de 0 a 1000 sobre la última imagen de esta ventana: se recorta y se "
            "amplía.")).optional(),
        "operaciones": Schema.Array(
            items=_operacion(),
            description=(
                "Solo para OFFICE: lo que hay que hacer en el documento de Word, Excel o PowerPoint, en orden y en "
                "UN solo turno (un informe entero, una hoja con sus datos, su formato y su gráfico). Se hace por "
                "dentro del documento abierto, en vivo y sin usar el teclado del usuario. Si una falla, las de "
                "después no se ejecutan y se te dice cuál fue.")
        ).optional(),
        "todos": Schema.Array(
            items=Schema.Struct({
                "content": Schema.String().annotate("El paso, en imperativo: 'Rellenar los datos del cliente'."),
                "status": Schema.String(enum=["pending", "in_progress", "completed"]).annotate(
                    "Cómo va. Solo UNO puede estar en 'in_progress' a la vez."),
                "active_form": Schema.String().annotate("El mismo paso en gerundio: 'Rellenando los datos del cliente'.").optional(),
            }),
            # Solo para misiones de más de cinco acciones. Si se usa, va entera en cada turno,
            # con los mismos pasos y palabras; solo cambia el `status`.
            description=(
                "La lista de pasos de la misión. SOLO para misiones largas (más de cinco acciones): en poner una "
                "canción, pausar, escribir un texto o leer una ventana NO la mandes. Si la usas, va entera cada vez, "
                "con los MISMOS pasos y las mismas palabras: solo cambia el `status` de cada uno."
            )
        ).optional(),
        "pregunta": Schema.String().annotate(
            "Solo para CONSULTAR y HUMAN_INTERVENTION. En CONSULTAR, el dato que te falta ('¿en qué carpeta lo "
            "guardo?'). En HUMAN_INTERVENTION, lo que SOLO el usuario puede hacer con sus manos ('escribe tu "
            "contraseña en la ventana de Spotify y avísame'): nunca el propio encargo. Como se lo dirías a una "
            "persona: quien lo lee es Atlas."
        ).optional(),
        # Estos campos valen para DONE y también con `y_termina`.
        "entregar_captura": Schema.Boolean().annotate(
            "Para DONE (o con `y_termina`): true si el usuario pidió que le mandes la captura que tomaste (se le "
            "envía la última)."
        ).optional(),
        # Varias capturas en una entrega: `Schema.Integer` no lleva mínimo ni máximo;
        # el rango 1-4 se aplica en `_parte`.
        "cuantas_capturas": Schema.Integer().annotate(
            "Con entregar_captura: cuántas de las últimas que pediste con SCREENSHOT le mandas (de 1 a 4; una por "
            "pantalla o por ventana)."
        ).optional(),
        # Lo que falta y lo no comprobado tienen cada uno su campo del DONE; el parte los escribe
        # en líneas fijas que lee el sistema.
        "falta": Schema.String().annotate(
            "Para DONE (o con `y_termina`): lo que quedó SIN hacer del encargo, en una frase («falta el gráfico de "
            "ventas»; «no pude enviarlo: el chat no se abría»). Si quedó todo hecho, no lo pongas."
        ).optional(),
        "sin_comprobar": Schema.String().annotate(
            "Para DONE (o con `y_termina`): lo que hiciste pero NO pudiste comprobar en la ventana, en una frase («lo "
            "pulsé, pero la ventana no enseña si se envió»). Si lo comprobaste todo, no lo pongas."
        ).optional(),
        "entregar_archivos": Schema.Boolean().annotate(
            "Para DONE (o con `y_termina`): true si el usuario pidió que le mandes los ficheros que guardaste o "
            "exportaste en su PC en esta misión (un PDF, el documento): se le envían los que el sistema vio guardar."
        ).optional(),
        # Sin `archivos` se envían todos los ficheros que el sistema vio guardar,
        # incluidos los que se guardaron por el camino.
        "archivos": Schema.Array(items=Schema.String(), description=(
            "Para DONE (o con `y_termina`), con `entregar_archivos`: cuáles de los que guardaste le mandas, si no son "
            "todos (su nombre o su ruta: [\"Informe.pdf\"]). Solo los que él pidió; sin esto, van todos los que el "
            "sistema vio guardar."
        )).optional(),
        # Cierra el encargo en esta misma acción solo si el sistema comprueba que se hizo
        # (ver `AgenteDeEscritorio._lo_comprobo_el_sistema`).
        "y_termina": Schema.String().annotate(
            "El resumen del DONE cuando ESTA acción deja el encargo hecho y no necesitas ver el resultado para terminar "
            "(el mensaje enviado con Intro, la captura que pidió). Solo cierra si el sistema comprueba que se hizo; si "
            "no, sigue un turno normal. Los campos del DONE (falta, sin_comprobar, entregar_captura, cuantas_capturas, "
            "entregar_archivos, archivos) van igual en el nivel de arriba."
        ).optional(),
        "chain": Schema.Array(
            items=Schema.Struct({
                "comando": Schema.String(enum=ENCADENABLES).annotate("La sub-acción."),
                "target": Schema.String().annotate(
                    "El elemento: su número en la lista de ESTE turno, o su nombre (también el de algo que aparecerá "
                    "con el paso anterior: la opción del menú que abres). Tras cada paso la ventana se relee y el "
                    "sistema vuelve a encontrar ese mismo elemento.").optional(),
                "value": Schema.String().annotate("Texto, tecla u opción, si la acción lo lleva.").optional(),
                "key": Schema.String().annotate("Solo para TYPE: 'Enter' para enviar tras escribir.").optional(),
                # Se lee en cada paso (ver `_ejecutar`); sin ello, un SCROLL encadenado siempre
                # bajaría.
                "direction": Schema.String(enum=["down", "up"]).annotate(
                    "Solo para SCROLL: 'down' (por defecto) o 'up'.").optional(),
                # DRAG es encadenable: en una cadena puede arrastrar hasta un elemento
                # (`to_target`), no solo por coordenadas. Ver `AgenteDeEscritorio.run`.
                "seconds": Schema.Number().annotate(
                    "En KEY, segundos que se mantiene; en WAIT, que se espera; en CLICK, que se mantiene el botón; en "
                    "DRAG, lo que dura el trayecto.").optional(),
                "modificadores": Schema.String(enum=MODIFICADORES).annotate(
                    "Solo CLICK, DOUBLE_CLICK y DRAG: ctrl, shift o alt mantenidas durante el clic o el arrastre."
                ).optional(),
                "x": Schema.Number().annotate("En vez de `target`: posición horizontal (0-1000) sobre la captura.").optional(),
                "y": Schema.Number().annotate("En vez de `target`: posición vertical (0-1000) sobre la captura.").optional(),
                "to_target": Schema.String().annotate(
                    "Solo para DRAG: el elemento donde se suelta, por su número en la lista de ESTE turno o por su "
                    "nombre.").optional(),
                "to_x": Schema.Number().annotate("Solo para DRAG por coordenadas: dónde se suelta (0-1000).").optional(),
                "to_y": Schema.Number().annotate("Solo para DRAG por coordenadas: dónde se suelta (0-1000).").optional(),
            }),
            description=(
                "Más acciones que van DETRÁS de la principal, en este mismo turno y en orden: rellenar varios campos "
                "seguidos, escribir y pulsar una tecla, todas las teclas de una cuenta, varios movimientos seguidos en "
                "un juego. Úsala cuando ya sepas los pasos que vienen: cada uno es un turno menos; también hacia lo "
                "que aparecerá con el paso anterior (la opción del menú que abres, el botón del diálogo que sale), por "
                "su nombre. Tras cada paso la ventana se relee y el sistema vuelve a encontrar cada elemento por lo que es; "
                "si alguno no está, la cadena se corta ahí. Con `ojos` al_final no se relee entre paso y paso: lo que "
                "aparece en la misma ventana con un paso (un menú, un panel) no está para el siguiente, así que no "
                "encadenes hacia ello. Si un paso abre otra ventana, la cadena sigue en ella solo si lo que queda va por "
                "nombre. Cuatro o más CLICK en botones de la misma ventana (una calculadora) van de un solo viaje y se lee "
                "la ventana al final; si uno falla, se para ahí y te dice cuál. Si una acción viene mal formada (sin "
                "`target` ni punto, un DRAG sin sus dos extremos), no se hace ninguna. Si él está usando la PC, antes de "
                "ponerle delante una ventana se espera a que pare; si no para, o vuelve a escribir con ella delante, se "
                "corta ahí y te dice lo que quedó sin hacer."
            )
        ).optional(),
        # Con `al_final`, no encadenar hacia lo que aparece en la misma ventana: no estará en la
        # lista. Lo que sostiene un envío se lee igual.
        "ojos": Schema.String(enum=["al_final", "cada_paso"]).annotate(
            "Cuánto mirar en esta acción y su `chain`. al_final: lo rutinario y seguro de una ventana que ya conoces "
            "(rellenar campos, los botones de una cadena ya resuelta, un atajo conocido): entre paso y paso no se relee la "
            "ventana; se lee una vez al acabar (y siempre tras un fallo, si se abre otra ventana o al enviar lo escrito). "
            "Por eso, con al_final no encadenes hacia lo que aparece en la misma ventana con un paso (la opción de un menú "
            "que abres ahí): no estará en la lista. cada_paso: lo visual, lo nuevo, lo que acaba de fallar o no se "
            "deshace: se lee (y, si se maneja por lo que se ve, se fotografía) tras cada paso, sin juntar la cadena en un "
            # Sin `ojos`, dos creaciones visuales o más no van en un viaje: tras cada una se lee la
            # ventana y se corta si no se creó nada.
            "viaje. Sin él, como siempre; y si la cadena crea dos cosas o más a la vista (trazos, formas, textos sobre un "
            "lienzo), no van en un viaje: tras cada una el sistema lee la ventana y la fotografía, y si no se creó nada "
            "corta ahí la cadena; lo que cambió te llega en el resultado, para tu turno siguiente."
        ).optional(),
    }
    herramienta = Tool(
        id=NOMBRE,
        description=("Ejecuta una acción en el escritorio de la PC del usuario: abrir un programa, pulsar, escribir "
                     "o arrastrar en su ventana, trabajar por dentro en un documento de Office, mirar, o terminar la "
                     "misión."),
        parameters=Schema.Struct(propiedades),
    )
    return [herramienta.to_json_schema()]
