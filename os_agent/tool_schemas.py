"""Schemas JSON de las herramientas del Agente OS que ve el modelo.

Cada una debe existir en `os_agent/tool_registry.py` (`verify_registry_sync()`).
"""

import json

from os_agent.validator import PermissionAction
from core.schema import Schema, Tool

OS_TOOLS_DEFINITIONS = [
    Tool(
        id="create_workspace",
        description=(
            "Crea la carpeta de este proyecto dentro de 'workspace/' y pasa a ser tu "
            "directorio de trabajo: después de llamarla, las rutas relativas cuelgan "
            "de ahí. Llámala UNA vez, antes de escribir el primer archivo del "
            "proyecto. NO la llames si la misión no va a dejar archivos de proyecto "
            "(responder una pregunta, revisar código, o redactar un plan: el plan se "
            "guarda en 'missions/', no necesita carpeta propia)."
        ),
        parameters=Schema.Struct({
            "name": Schema.String().annotate(
                "Nombre de la carpeta en minúsculas con guiones bajos, 2 o 3 palabras "
                "que digan QUÉ es el proyecto, no lo que se pidió: 'inventario_tienda', "
                "'pagina_web_restaurante'. Sin verbos ('crear', 'hacer'), sin el "
                "lenguaje o la herramienta si no forma parte del nombre, y sin rutas."
            )
        })
    ),
    Tool(
        id="write_file",
        description=(
            "Escribe o sobrescribe un archivo de código completo en el workspace. "
            "Crea automáticamente directorios intermedios si es necesario. "
            "SIEMPRE QUE VAYAS A CREAR MÁS DE UNO, usa `files`: los metes todos en UNA "
            "llamada, en vez de gastar un turno por archivo. Así treinta archivos no "
            "cuestan treinta turnos y la misión no se agota antes que el proyecto. Un "
            "`__init__.py` no ocupa un turno para él solo: va en el lote. "
            "`files` es una LISTA de objetos y va en su propio parámetro — nunca metas "
            "esa lista dentro de `target`. "
            "Cuántos van en cada llamada lo decides tú: si en ese momento solo toca uno, "
            "escribe uno con `target` + `content`, que además es lo natural cuando es "
            "largo —más de ~150 líneas— y quieres verlo verificado antes de construir "
            "encima. El sistema comprueba la sintaxis de cada archivo al escribirlo y te "
            "dice cuál falló."
        ),
        parameters=Schema.Struct({
            "files": Schema.Array(Schema.Struct({
                "target": Schema.String().annotate("Ruta relativa del archivo (ej: 'entities/plant.py')"),
                "content": Schema.String().annotate("Código o contenido completo de ese archivo"),
            })).annotate(
                "Varios archivos en una sola llamada. Preferido siempre que crees más de uno."
            ).optional(),
            "target": Schema.String().annotate("Ruta relativa de UN archivo suelto (alternativa a 'files')").optional(),
            "content": Schema.String().annotate("Contenido completo de ese archivo suelto").optional()
        })
    ),
    Tool(
        id="append_file",
        description="Añade (anexa) contenido al final de un archivo existente sin sobrescribirlo. Crea el archivo si no existe.",
        parameters=Schema.Struct({
            "target": Schema.String().annotate("Ruta relativa del archivo a anexar (ej: 'styles.css')"),
            "content": Schema.String().annotate("Contenido a añadir al final del archivo")
        })
    ),
    Tool(
        id="edit_file_patch",
        description=(
            "Realiza una modificación parcial (buscar y reemplazar) en un archivo existente. "
            "VARIOS CAMBIOS EN EL MISMO ARCHIVO: mándalos juntos en `edits`, una lista de "
            "{find_content, replace_content}; se aplican en orden y de forma atómica (si uno "
            "no coincide, no se escribe ninguno). NUNCA mandes dos llamadas separadas al MISMO "
            "archivo en un turno: la segunda busca un texto que la primera acaba de cambiar. "
            "Cambios en archivos DISTINTOS sí van en llamadas separadas dentro de la misma "
            "respuesta. Copia `find_content` tal cual del `read_file` (sin los números de "
            "línea ni la barra: si te los llevas, el sistema los descarta igual)."
        ),
        parameters=Schema.Struct({
            "target": Schema.String().annotate("Ruta relativa del archivo a editar (ej: 'app.py')"),
            "find_content": Schema.String().annotate("Texto exacto a buscar en el archivo (para un solo cambio)").optional(),
            "replace_content": Schema.String().annotate("Nuevo texto con el cual reemplazar el texto buscado").optional(),
            "edits": Schema.Array(Schema.Struct({
                "find_content": Schema.String().annotate("Texto exacto a buscar"),
                "replace_content": Schema.String().annotate("Texto de reemplazo (vacío para borrar el bloque)"),
            })).annotate(
                "Varios cambios al mismo archivo en una sola llamada, en orden. Preferido cuando hay más de uno."
            ).optional(),
        })
    ),
    Tool(
        id="move_file",
        description=(
            "Mueve o renombra un archivo o carpeta dentro del workspace. Es una edición, no un "
            "comando de shell: no pide permiso extra en modo BUILD. Crea las carpetas intermedias "
            "del destino. Falla si el destino ya existe."
        ),
        parameters=Schema.Struct({
            "source": Schema.String().annotate("Ruta relativa actual (ej: 'src/old_name.py')"),
            "destination": Schema.String().annotate("Ruta relativa nueva (ej: 'src/new_name.py' o 'legacy/old_name.py')"),
        })
    ),
    Tool(
        id="delete_file",
        description=(
            "Borra un archivo o una carpeta dentro del workspace (por ejemplo un archivo que ya "
            "no se usa tras una refactorización, o un `node_modules` corrupto de tu propio "
            "proyecto). Nunca el workspace entero ni carpetas con más de 500 archivos: para eso "
            "va execute_command, que pide permiso."
        ),
        parameters=Schema.Struct({
            "target": Schema.String().annotate("Ruta relativa de lo que se borra"),
        })
    ),
    Tool(
        id="read_file",
        description=(
            "Lee el contenido de un archivo en el workspace, con cada línea numerada "
            "(`  42| texto`): los números y la barra son referencia para start_line, "
            "end_line y los mensajes de error, NO forman parte del archivo. "
            "AGRUPA SIEMPRE: leer no modifica nada, así que cuando necesites varios "
            "archivos pídelos TODOS en el mismo turno, en llamadas separadas dentro de "
            "una misma respuesta. No hay límite ni riesgo. Leer nueve archivos de uno en "
            "uno gasta nueve turnos para conseguir lo mismo que uno."
        ),
        parameters=Schema.Struct({
            "target": Schema.String().annotate("Ruta relativa del archivo"),
            "start_line": Schema.Integer().annotate("Opcional. Línea inicial a leer (1-based)").optional(),
            "end_line": Schema.Integer().annotate("Opcional. Línea final a leer (1-based)").optional()
        })
    ),
    Tool(
        id="list_directory",
        description=(
            "Lista el contenido de un directorio en el workspace. De cada archivo dice "
            "su peso y cuántas líneas tiene, y de cada carpeta cuántos elementos "
            "contiene: úsalo para decidir qué leer entero y qué leer por partes, y para "
            "pedir en un mismo turno todos los archivos que necesites."
        ),
        parameters=Schema.Struct({
            "target": Schema.String().annotate("Ruta del directorio relativa al workspace (ej: '', 'src')").optional().default("")
        })
    ),
    Tool(
        id="execute_command",
        description=(
            "Ejecuta comandos físicos de terminal y operaciones en la shell anfitriona. "
            "SI ABRE UNA VENTANA O SE QUEDA CORRIENDO (un juego, una app gráfica, un "
            "servidor), lánzalo con `run_in_background: true`: si no, te quedas esperando "
            "a que el usuario la cierre y bloqueas el resto de la misión. "
            "Y cuando termine, NO lo interpretes como un fallo: que el usuario cierre la "
            "ventana es lo normal, no un cierre silencioso ni un cuelgue. Si arrancó sin "
            "volcar un error, arrancó — no vuelvas a ejecutarlo 'para comprobarlo', porque "
            "cada intento le pide permiso otra vez y la misión se va en eso. "
            "UN PROGRAMA CON BUCLE PROPIO NO TERMINA SOLO: un juego o un servidor no te "
            "devuelven el control, así que en primer plano se comen el timeout entero "
            "(120s) y no obtienes nada. Y forzarlo sin pantalla "
            "(`SDL_VIDEODRIVER=dummy` y parecidos) lo EMPEORA: quitas la ventana que el "
            "usuario podría cerrar y el bucle corre hasta el timeout igual. Para "
            "comprobar que un programa así está bien, importa sus módulos o lanza una "
            "comprobación corta que termine sola; para verlo funcionar de verdad, "
            "`run_in_background: true`."
        ),
        parameters=Schema.Struct({
            "command": Schema.String().annotate("El comando a ejecutar en PowerShell o Bash"),
            "timeout": Schema.Integer().annotate("Timeout opcional en segundos (por defecto 120)").optional(),
            "workdir": Schema.String().annotate("Directorio de trabajo opcional en el cual ejecutar el comando. Úsalo en lugar de 'cd'.").optional(),
            "run_in_background": Schema.Boolean().annotate("Opcional. Si es True, ejecuta el comando en segundo plano sin bloquear la terminal y retorna el PID asignado.").optional(),
            "description": Schema.String().annotate(
                "Para qué lo ejecutas, en una frase corta. Si el comando necesita permiso, es el "
                "motivo que lee el usuario al autorizarlo.")
        })
    ),
    Tool(
        id="mcp_call",
        description=(
            "Llama a una herramienta de un servidor MCP ya instalado y activo. Si esta "
            "misión tiene un MCP asignado, su catálogo de herramientas (nombre y qué hace "
            "cada una) ya viene en tu prompt del sistema -- usa ese nombre exacto en "
            "'herramienta'. Si trabajas con más de un MCP a la vez, indica también "
            "'servidor'; si solo hay uno asignado, puedes omitirlo."
        ),
        parameters=Schema.Struct({
            "herramienta": Schema.String().annotate(
                "Nombre exacto de la herramienta del MCP, tal como aparece en su catálogo."
            ),
            "argumentos": Schema.String().annotate(
                "Los argumentos de la llamada como texto JSON, ej: '{\"router_count\": 3}'. "
                "Vacío u omitido si la herramienta no necesita ninguno."
            ).optional(),
            "servidor": Schema.String().annotate(
                "Nombre del servidor MCP a usar. Solo hace falta si esta misión tiene "
                "más de un MCP activo a la vez."
            ).optional(),
            "timeout": Schema.Integer().annotate(
                "Segundos de espera para ESTA llamada (por defecto 120, máximo 600). Súbelo "
                "para herramientas lentas: armar una topología, renderizar, scrapear."
            ).optional(),
        })
    ),
    Tool(
        id="mcp_registrar_servidor",
        description=(
            "Anota un servidor MCP recién instalado en el registro de Atlas, para que quede "
            "disponible en futuras misiones y visible en la sección MCP de la GUI. Llámala "
            "SOLO después de haber clonado el repositorio e instalado sus dependencias con "
            "tus herramientas normales (`execute_command`, `write_file`), y de haber "
            "confirmado que el comando de arranque funciona. Esta herramienta no instala "
            "nada por su cuenta: solo registra."
        ),
        parameters=Schema.Struct({
            "nombre": Schema.String().annotate(
                "Nombre corto en minúsculas con guiones, ej: 'packet-tracer'."
            ),
            "command": Schema.String().annotate(
                "El ejecutable que arranca el servidor, ej: 'node', 'python', 'npx'."
            ),
            "args": Schema.Array(Schema.String()).annotate(
                "Argumentos del comando de arranque, ej: ['ruta/al/index.js']."
            ).optional(),
            "env": Schema.String().annotate(
                "Variables de entorno que necesita, como texto JSON, ej: '{\"API_KEY\": \"...\"}'."
            ).optional(),
            "cwd": Schema.String().annotate(
                "Directorio de trabajo del servidor, si no es la carpeta del repo clonado."
            ).optional(),
            "origen_url": Schema.String().annotate(
                "La URL del repositorio de origen, solo informativo."
            ).optional(),
        })
    ),
    Tool(
        id="grep",
        description="Busca un patrón de expresión regular (regex) dentro de los archivos del proyecto.",
        parameters=Schema.Struct({
            "pattern": Schema.String().annotate("El patrón regex a buscar en el contenido de los archivos"),
            "path": Schema.String().annotate("Opcional. Directorio o archivo donde buscar.").optional(),
            "include": Schema.String().annotate("Opcional. Patrón de coincidencia de archivos (ej: '*.py')").optional()
        })
    ),
    Tool(
        id="glob",
        description="Busca archivos que coincidan con un patrón de comodín (glob) en el proyecto.",
        parameters=Schema.Struct({
            "pattern": Schema.String().annotate("El patrón glob (ej: '**/tests/*.py', 'src/**/*.js')"),
            "path": Schema.String().annotate("Opcional. Directorio base para la búsqueda.").optional()
        })
    ),
    Tool(
        id="webfetch",
        description="Descarga el contenido de una URL web y lo convierte a texto.",
        parameters=Schema.Struct({
            "url": Schema.String().annotate("La URL a descargar (ej: https://example.com)"),
            "format": Schema.String(enum=["markdown", "text", "html"]).annotate("El formato de salida").optional(),
            "timeout": Schema.Integer().annotate("Opcional. Timeout en segundos (máx 120, por defecto 30)").optional()
        })
    ),
    Tool(
        id="websearch",
        description="Realiza una búsqueda web para responder a consultas de información actualizada.",
        parameters=Schema.Struct({
            "query": Schema.String().annotate("La consulta o palabras clave de búsqueda")
        })
    ),
    Tool(
        id="question",
        description="Hace una pregunta aclaratoria al usuario antes de proceder con una acción.",
        parameters=Schema.Struct({
            "text": Schema.String().annotate("La pregunta a realizar al usuario"),
            "opciones": Schema.Array(Schema.String()).annotate(
                "Opcional. Si la respuesta es elegir entre pocas alternativas, ponlas aquí (2 a 6, "
                "cortas): el usuario las ve numeradas por WhatsApp y como botones en el panel, y "
                "puede contestar con el número. Sin opciones, la pregunta es abierta."
            ).optional(),
        })
    ),
    Tool(
        id="apply_patch",
        description=(
            "Aplica UNO O VARIOS bloques SEARCH/REPLACE al mismo archivo en una sola llamada, "
            "de forma atómica: si un bloque no coincide, no se escribe ninguno. Un REPLACE "
            "vacío borra el bloque buscado. Alternativa a `edit_file_patch` con `edits` cuando "
            "prefieres el formato de marcadores."
        ),
        parameters=Schema.Struct({
            "target": Schema.String().annotate("La ruta relativa del archivo a modificar"),
            "patch": Schema.String().annotate("El bloque del parche en formato SEARCH/REPLACE (con marcas <<<<<<< SEARCH, =======, y >>>>>>> REPLACE)")
        })
    ),
    Tool(
        id="compile_html_to_pdf",
        description="Convierte un archivo HTML con estilos CSS embebidos a un archivo PDF (utiliza Playwright Chromium por debajo).",
        parameters=Schema.Struct({
            "html_path": Schema.String().annotate("Ruta relativa al archivo HTML de origen (ej: 'reporte.html')"),
            "pdf_path": Schema.String().annotate("Ruta relativa de salida para el archivo PDF (ej: 'reporte.pdf')")
        })
    ),
    Tool(
        id="compile_docx_to_pdf",
        description="Convierte a PDF un documento ya hecho (un Word .docx; también .pptx o .xlsx), con la misma conversión con la que se sacan sus fotos: el PDF sale igual que lo que miraste. Es la vía para entregar en PDF un informe, un trabajo o una carta.",
        parameters=Schema.Struct({
            "docx_path": Schema.String().annotate("Ruta relativa al documento de origen ya compilado (ej: 'informe.docx')"),
            "pdf_path": Schema.String().annotate("Ruta relativa de salida para el PDF (ej: 'informe.pdf')")
        })
    ),
    Tool(
        id="compile_json_to_docx",
        description="Convierte una especificación JSON estructurada (creada previamente en el disco con write_file) a un documento Word (.docx) aplicando estilos corporativos y formateo profesional.",
        parameters=Schema.Struct({
            "json_path": Schema.String().annotate("Ruta relativa al archivo JSON de origen (este archivo debe ser escrito previamente en el disco usando write_file, ej: 'especificacion.json')"),
            "docx_path": Schema.String().annotate("Ruta relativa de salida para el archivo Word (ej: 'documento.docx')")
        })
    ),
    Tool(
        id="compile_json_to_xlsx",
        description="Convierte una especificación JSON/JSONL estructurada (creada previamente con write_file/append_file) a una hoja de cálculo Excel (.xlsx) con tablas, fórmulas, gráficos y estilos corporativos.",
        parameters=Schema.Struct({
            "json_path": Schema.String().annotate("Ruta relativa al archivo JSON/JSONL de origen (ej: 'especificacion.json')"),
            "xlsx_path": Schema.String().annotate("Ruta relativa de salida para el archivo Excel (ej: 'reporte.xlsx')")
        })
    ),
    Tool(
        id="compile_json_to_project",
        description=("Escribe un PROYECTO de varios ficheros (Power BI .pbip, C#/.NET, Android, una web, "
                     "cualquier programa) desde UNA especificación JSON escrita antes con write_file: "
                     '{"carpeta": "...", "variables": {...}, "archivos": [{"ruta": "...", '
                     '"contenido"|"lineas"|"json"|"base64": ..., "codificacion": "utf-8|utf-8-sig|utf-16", '
                     '"fin_de_linea": "lf|crlf"}]}. Marcadores {{uuid:x}}, {{id:x}}, {{var:X}}: el mismo nombre, '
                     "el mismo valor en todo el proyecto. Valida todo antes de escribir. Lo que lleva cada tipo "
                     "de proyecto lo dice su habilidad. En una misión de la PC lo deja en la PC."),
        parameters=Schema.Struct({
            "json_path": Schema.String().annotate("Ruta de la especificación JSON (ej: 'proyecto.json')"),
            "destino": Schema.String().annotate("Carpeta del proyecto (ej: 'Laboratorio2'). Vacío: la `carpeta` de la especificación")
        })
    ),
    Tool(
        id="compile_yaml_to_pptx",
        description="Convierte una especificación YAML/JSON estructurada a una presentación PowerPoint (.pptx) usando el motor nativo de python-pptx del sistema.",
        parameters=Schema.Struct({
            "yaml_path": Schema.String().annotate("Ruta relativa al archivo YAML/JSON de origen (ej: 'presentacion.yaml')"),
            "pptx_path": Schema.String().annotate("Ruta relativa de salida para la presentación (ej: 'presentacion.pptx')")
        })
    ),
    Tool(
        id="abrir_documento",
        description=(
            "Abre un Word, PowerPoint, Excel (o su plantilla .dotx/.potx/.xltx) o PDF para trabajar con él: "
            "devuelve su estructura con un id por párrafo, tabla, diapositiva o forma (lo que pide "
            "editar_documento) y las acciones de edición del formato, y te pone delante FOTOS de las páginas "
            "en el turno siguiente. Con `paginas` solo las fotos de esas páginas, grandes. Úsalo antes de "
            "editar un documento recibido y para mirar lo que acabas de generar."
        ),
        parameters=Schema.Struct({
            "ruta": Schema.String().annotate("Ruta relativa del documento (ej: 'informe.docx')"),
            "desde": Schema.Integer().annotate(
                "Bloque desde el que seguir si la estructura no cupo entera (te lo dice la última línea)"
            ).optional(),
            "paginas": Schema.Array(Schema.Integer()).annotate(
                "Páginas o diapositivas a ver grandes, desde 1 (máximo 4), ej: [3, 4]"
            ).optional(),
        })
    ),
    Tool(
        id="editar_documento",
        description=(
            "Cambia un Word, PowerPoint, Excel (o su plantilla) o PDF SIN PERDER SU DISEÑO: aplica los cambios a "
            "una copia y conserva estilos, encabezados, patrón, logos y todo lo que no se toca. El original "
            "nunca se modifica. Los ids salen de abrir_documento. Devuelve qué se aplicó y qué no, y fotos "
            "del resultado en el turno siguiente."
        ),
        parameters=Schema.Struct({
            "ruta": Schema.String().annotate("Ruta relativa del documento original (ej: 'contrato.docx')"),
            "cambios": Schema.Array(Schema.Struct({
                "accion": Schema.String().annotate(
                    "La acción (las de cada formato te las da abrir_documento), ej: 'reemplazar'"
                ),
            })).annotate(
                "Lista de cambios, cada uno con 'accion' y sus campos, ej: "
                "[{\"accion\": \"reemplazar\", \"buscar\": \"2024\", \"por\": \"2026\"}]"
            ).optional(),
            "cambios_archivo": Schema.String().annotate(
                "En vez de 'cambios': ruta de un .json con esa misma lista (escríbelo con write_file). Para "
                "muchos cambios, como rehacer el contenido de una presentación entera sobre su diseño"
            ).optional(),
            "salida": Schema.String().annotate(
                "Ruta relativa del documento nuevo; si se omite, '<nombre>_v2.<ext>' (y _v3, _v4... al corregir)"
            ).optional(),
        })
    ),
    Tool(
        id="skill",
        description=(
            "Consulta el catálogo de habilidades especializadas del sistema o carga una en tu contexto. "
            "Llámala SIN argumentos para ver qué hay disponible. Llámala con 'name' para cargar las "
            "directivas completas de esa habilidad antes de trabajar en su dominio "
            "(generación de documentos, presentaciones, arquitectura backend, etc.). "
            "ES TU VÍA PARA LEER UNA HABILIDAD: no busques su `.md` en disco, y da igual "
            "cómo te den el nombre (con `.md`, con ruta o a secas) — se resuelve solo. "
            "SI TE PIDEN UNA HABILIDAD SIN DECIR CUÁL ('lee alguna skill que te sirva', "
            "'mira si hay algo que te ayude'), no preguntes cuál: llámala sin argumentos, "
            "lee el catálogo y decide tú si alguna encaja con lo que estás haciendo. Si "
            "ninguna aplica, dilo y sigue con la tarea — no cargues una por cumplir. "
            "Puedes llamarla EN CUALQUIER MOMENTO de la misión, no solo al empezar: si a mitad "
            "del trabajo descubres que la tarea toca un dominio con directrices propias, cárgala "
            "entonces y sigue. "
            "PERO NO A CIEGAS: lo que cargues se queda en tu contexto para el resto de la "
            "misión, incluso tras compactar. Si no estás seguro de que la habilidad encaja, mira "
            "primero el catálogo sin argumentos — cargar una que no corresponde (arquitectura "
            "backend para un videojuego) gasta un turno y te deja instrucciones que no aplican. "
            "Con action='unload' la DESCARGAS: sus directivas dejan de aplicarse desde ya y su "
            "texto sale del contexto en la próxima compactación. La brújula de fase te avisa cuándo una habilidad ya sobra "
            "(terminaste el backend y pasas al frontend, terminaste el diseño y pasas a "
            "verificar). Si más adelante vuelves a esa capa, la cargas otra vez."
        ),
        parameters=Schema.Struct({
            "name": Schema.String().annotate(
                "Identificador de la habilidad (ej: 'pptx_generation'). Omítelo para listar el catálogo."
            ).optional(),
            "action": Schema.String().annotate(
                "'load' (por defecto) carga la habilidad; 'unload' la da por soltada."
            ).optional(),
        })
    ),
    Tool(
        id="todo_write",
        description=(
            "Crea o actualiza la lista de tareas viva de la misión. Adapta la longitud al encargo: ligera (1-3 tareas) "
            "para arreglos o tareas puntuales; larga/exhaustiva (4-8+ tareas) para proyectos con múltiples entregables "
            "(ej: crear una página web y luego un documento) o sistemas completos, reflejando el encargo y el plan maestro "
            "al pie de la letra sin omitir entregables. Envía SIEMPRE la lista completa, no solo los cambios. Marca exactamente "
            "una tarea como 'in_progress' antes de empezarla y muévela a 'completed' en cuanto termine, en la misma llamada en que marcas la siguiente. "
            "Va SIEMPRE en la misma respuesta que la acción siguiente (varias llamadas a la vez), nunca en una respuesta sola: "
            "una respuesta que solo trae la lista es un turno perdido. LA EXCEPCIÓN: si el usuario añade o cambia algo a mitad de camino, "
            "la lista lo recoge EN CALIENTE, en tu respuesta inmediata, aunque vaya sola (ese turno no se te cobra): un añadido es una "
            "tarea nueva con sus palabras; un cambio, la tarea que toque cambiada. Nunca al final, cuando ya esté hecho."
        ),
        parameters=Schema.Struct({
            "todos": Schema.Array(
                items=Schema.Struct({
                    # Los ejemplos de estos campos son los que el modelo copia: no deben sugerir un
                    # tipo de tarea concreto.
                    "content": Schema.String().annotate("La tarea en imperativo, con las palabras del encargo (ej: 'Abrir el acta', 'Aplicar los cambios', 'Crear la página de reservas')"),
                    "status": Schema.String(enum=["pending", "in_progress", "completed"]).annotate("Estado actual de la tarea"),
                    "active_form": Schema.String().annotate("La tarea en gerundio, mostrada mientras está en curso (ej: 'Abriendo el acta', 'Aplicando los cambios')")
                }),
                description="Lista completa de tareas de la misión con su estado actual (ligera o exhaustiva según la complejidad)."
            )
        })
    ),
    Tool(
        id="generate_image",
        description=(
            "Genera una imagen artística, técnica o comercial en alta resolución con IA "
            "(Google Antigravity gemini-3.1-flash-image con fallback multi-modelo a Flux/SDXL) "
            "y la guarda directamente en disco. Úsala cuando una aplicación web, landing page, "
            "juego, presentación o documento requiera activos visuales reales (logos, banners hero, "
            "fondos, avatares, texturas o ilustraciones) en lugar de dejar URLs rotas o usar solo texto."
        ),
        parameters=Schema.Struct({
            "prompt": Schema.String().annotate(
                "Descripción visual detallada de la imagen a generar (estilo, composición, colores, iluminación, ambiente)."
            ),
            "target": Schema.String().annotate(
                "Ruta relativa donde se guardará la imagen en el workspace (ej: 'static/img/hero.png', 'assets/logo.png')."
            ).optional(),
            "image_base_path": Schema.String().annotate(
                "Ruta de una imagen base previa si se desea hacer transformación o edición (Image-to-Image)."
            ).optional()
        })
    ),
    Tool(
        id="take_web_screenshot",
        description=(
            "Toma una captura de pantalla rápida en segundo plano ('por debajo', sin abrir ventanas en el escritorio) "
            "de una URL completa o de una sección/selector específico. Es ultraligero y de bajo consumo: no realiza el "
            "análisis pesado de auditoría ni consume turnos excesivos. Ideal para verificar visualmente una sección, "
            "un componente, o el estado tras hacer clic en una pestaña. La imagen va al chat del usuario y al disco; "
            "a ti te llega el título, el tamaño y un aviso si la página quedó en blanco. Para saber si algo se ve "
            "ROTO (consola, CSS caído, desbordamiento, imágenes rotas) usa inspect_web, que sí te lo cuenta."
        ),
        parameters=Schema.Struct({
            "url": Schema.String().annotate(
                "URL completa a abrir (ej: 'http://localhost:8001/dashboard', 'http://localhost:8001/portal')."
            ),
            "output_path": Schema.String().annotate(
                "Ruta del archivo PNG de salida (ej: 'captura_turnos.png', 'captura_kpis.png')."
            ).optional(),
            "selector": Schema.String().annotate(
                "Selector CSS de la sección o elemento específico a capturar (ej: '#sec-turnos', '#tabla-contratos'). Si no se indica, captura la página entera."
            ).optional(),
            "click_target": Schema.String().annotate(
                "Selector CSS de un botón o pestaña para cliquear antes de tomar la foto (ej: '#btn-turnos', '#btn-nomina')."
            ).optional(),
            "wait_seconds": Schema.Number().annotate(
                "Segundos de espera tras la carga o clic para estabilidad de renderizado (por defecto 1.5)."
            ).optional(),
            "full_page": Schema.Boolean().annotate(
                "Si es True, captura toda la página verticalmente. Por defecto True si no hay selector."
            ).optional()
        })
    ),
    Tool(
        id="inspect_web",
        description=(
            "Abre y audita en caliente una aplicación web o URL local en el navegador de Atlas (Playwright). "
            "REGLA DE USO: TODA página web se audita aquí antes de cerrar la misión, tenga servidor o no, sea una SPA o un solo "
            "index.html. Si hay servidor, pásale su http://localhost:<puerto>; si NO lo hay (sitio estático en disco), NO levantes "
            "uno: ábrela por `file:///<ruta absoluta>/index.html`, que es lo mismo de rápido y audita igual. "
            "Detecta automáticamente errores de consola JavaScript (console.error, excepciones no capturadas), "
            "recursos fallidos (404/500), analiza los elementos interactivos del DOM y captura una captura de pantalla (PNG). "
            "Devuelve un reporte exhaustivo y emite un susurro de auditoría para autocuración inmediata en caliente."
        ),
        parameters=Schema.Struct({
            "url": Schema.String().annotate(
                "URL completa a abrir e inspeccionar. Con servidor: 'http://localhost:5000', 'http://localhost:8000/dashboard'. Sin servidor (página estática): 'file:///C:/ruta/absoluta/index.html' en Windows, 'file:///home/usuario/proyecto/index.html' en Linux."
            ),
            "goal": Schema.String().annotate(
                "Objetivo de la inspección o comportamiento esperado (ej: 'Verificar que la tabla de turnos cargue y el botón liquidar esté habilitado')."
            ).optional(),
            "take_screenshot": Schema.Boolean().annotate(
                "Si es True, toma una captura visual y la guarda en disco (por defecto True)."
            ).optional(),
            "screenshot_target": Schema.String().annotate(
                "Ruta del archivo de imagen para la captura (ej: 'captura_dashboard.png')."
            ).optional(),
            "wait_seconds": Schema.Number().annotate(
                "Segundos de espera tras la carga para que los scripts asíncronos y APIs respondan (por defecto 3.0)."
            ).optional(),
            "click_sections": Schema.Boolean().annotate(
                "Si es True, recorre e interactúa con todas las pestañas y secciones detectadas de la app, evaluando visibilidad y capturando evidencia fotográfica de cada una sin errores JS."
            ).optional()
        })
    ),
    Tool(
        id="reportar",
        description=(
            "Le cuenta a Atlas cómo vas SIN parar el trabajo: un hito cerrado, lo que encontraste "
            "al mirar y qué vas a tocar (si tus instrucciones lo piden), un problema que te frena o, si llevas varios turnos "
            "callado, dónde vas. Una o dos frases "
            "en español dirigidas a ella, no al usuario. No es un log ('leí el archivo'): "
            "es lo que Atlas necesita saber ('el bot ya opera en simulación y deja "
            "informe.jsonl'). Nunca claves ni secretos. Llega al momento; si reportas "
            "varias veces en pocos turnos, se agrupan en uno."
        ),
        parameters=Schema.Struct({
            "texto": Schema.String().annotate("El parte, en una o dos frases."),
            "nivel": Schema.String(enum=["avance", "hito", "problema"]).annotate(
                "avance: todo sigue en marcha; hito: algo quedó terminado o, si tus instrucciones lo "
                "piden, terminaste de mirar y dices qué vas a tocar; problema: algo te "
                "frena y Atlas debe decidir."
            ).optional(),
        })
    ),
    Tool(
        id="done",
        description="Declara que la tarea ha sido finalizada con éxito y proporciona un resumen.",
        parameters=Schema.Struct({
            # Lo lee Atlas para contárselo al usuario: debe ser breve y en llano, no un acta.
            "summary": Schema.String().annotate(
                "Parte breve y en llano para Atlas: qué entregas, qué cambiaste (con los datos) y qué no "
                "salió o queda sin comprobar"),
            "entregable": Schema.String().annotate(
                "Qué debe RECIBIR el usuario, relativo al workspace: la carpeta del proyecto "
                "(se comprime entera), un fichero (va tal cual) o varios separados por coma. "
                "Cadena vacía si no hay nada que entregar: mantenimiento, análisis, un proceso "
                "que sigue corriendo, o un encargo de HACER algo (subir, desplegar, instalar, "
                "configurar), aunque por el camino crearas ficheros: los scripts, el paquete con que "
                "subiste algo (.tar/.zip), los respaldos y los logs son andamio. Los documentos "
                "compilados (docx/xlsx/pptx/pdf) se entregan solos aunque no los nombres."
            ).optional()
        })
    )
]

# Comandos diferidos: no van como esquema en cada turno, sino por `comando`.
# No tocar la lista a mitad de misión: invalida la caché.

# inspect_web, take_web_screenshot y generate_image no van por `comando`: `done` y la brújula los
# piden casi siempre. mcp_call tampoco.
COMANDOS_DIFERIDOS = (
    "compile_html_to_pdf",
    "compile_json_to_docx",
    "compile_docx_to_pdf",
    "compile_json_to_xlsx",
    "compile_yaml_to_pptx",
    "compile_json_to_project",
    "abrir_documento",
    "editar_documento",
    "mcp_registrar_servidor",
)
COMANDO_GENERICO = "comando"


def _definicion(nombre: str):
    return next((t for t in OS_TOOLS_DEFINITIONS if t.id == nombre), None)


def _requeridos(nombre: str) -> list:
    t = _definicion(nombre)
    return (t.parameters.to_json().get("required") or []) if t is not None else []


def _mcp_registrado(nombre: str) -> bool:
    """Indica si ya hay un MCP con ese nombre en el registro.

    Solo lee el JSON; si no se puede leer, devuelve False para no bloquear el registro.
    """
    if not nombre:
        return False
    try:
        from core.mcp_client import mcp_manager
        return nombre in (mcp_manager.listar_todos() or {})
    except Exception:
        return False


# Una línea por comando diferido, con sus argumentos, para la descripción de `comando`.
# El esquema completo llega con `esquema_de_comando`.
_EN_UNA_LINEA = {
    "compile_html_to_pdf": "HTML con su CSS -> PDF (html_path, pdf_path).",
    "compile_json_to_docx": "especificación JSON ya escrita en disco -> Word .docx (json_path, docx_path).",
    "compile_docx_to_pdf": "Word (o .pptx/.xlsx) ya hecho -> PDF idéntico a sus fotos (docx_path, pdf_path).",
    "compile_json_to_xlsx": "especificación JSON ya escrita en disco -> Excel .xlsx (json_path, xlsx_path).",
    "compile_yaml_to_pptx": "especificación YAML/JSON -> PowerPoint .pptx (yaml_path, pptx_path).",
    "compile_json_to_project": ("especificación JSON con TODOS los ficheros de un proyecto (Power BI, C#, "
                                "cualquier programa) -> su carpeta, en la PC si la misión es de la PC "
                                "(json_path, destino)."),
    "abrir_documento": ("Word/PowerPoint/Excel/PDF -> su estructura con ids y FOTOS de las páginas; con "
                        "`paginas` solo esas, grandes (ruta, desde, paginas)."),
    "editar_documento": ("cambia un Word/PowerPoint/Excel/PDF en una copia SIN PERDER SU DISEÑO; ids de "
                         "abrir_documento (ruta, cambios, salida)."),
    "mcp_registrar_servidor": ("registra un servidor MCP ya instalado y probado (nombre, command, "
                               "args, env, cwd, origen_url)."),
}


def _tool_comando(nombres) -> Tool:
    """`comando` para estos diferidos: su lista y su enum dicen solo los que valen."""
    return Tool(
        id=COMANDO_GENERICO,
        description=(
            "Comandos de uso ocasional que no viajan con su esquema en cada turno. Con "
            "`nombre` y SIN `argumentos` te devuelve su esquema; con `argumentos` (texto "
            "JSON) lo ejecuta. Si ya sabes sus argumentos --te los da esta lista o una "
            "habilidad--, pásaselos en `argumentos` sin pedir antes el esquema. Disponibles:\n"
            + "\n".join(f"- {n}: {_EN_UNA_LINEA.get(n) or _definicion(n).description}"
                        for n in nombres)
        ),
        parameters=Schema.Struct({
            "nombre": Schema.String(enum=list(nombres)).annotate(
                "El comando a usar, tal cual aparece en la lista."
            ),
            "argumentos": Schema.String().annotate(
                "Sus argumentos como texto JSON, ej: '{\"json_path\": \"especificacion.json\", "
                "\"docx_path\": \"informe.docx\"}'. Omítelo para recibir el esquema."
            ).optional(),
        })
    )


OS_TOOLS_DEFINITIONS.append(_tool_comando(COMANDOS_DIFERIDOS))


def esquema_de_comando(nombre: str) -> str:
    """Devuelve el esquema de un comando diferido.

    No empieza por «[ERROR]»: el anti-bucle guarda las llamadas fallidas y bloquearía la
    siguiente con la misma firma.
    """
    t = _definicion(nombre)
    if t is None:
        return f"[ERROR] No existe el comando '{nombre}'."
    esquema = t.parameters.to_json()
    requeridos = esquema.get("required") or []
    lineas = [f"📘 Esquema de `{nombre}`: {' '.join(str(t.description).split())}", "",
              "Argumentos (van como texto JSON en `argumentos`):"]
    for clave, prop in (esquema.get("properties") or {}).items():
        tipo = prop.get("type", "string")
        if tipo == "array":
            tipo = f"lista de {(prop.get('items') or {}).get('type', 'string')}"
        lineas.append(f"- `{clave}` ({tipo}, {'obligatorio' if clave in requeridos else 'opcional'}): "
                      f"{prop.get('description', '')}")
    ejemplo = json.dumps({clave: "..." for clave in requeridos}, ensure_ascii=False)
    lineas += ["", f"Llámalo así: {COMANDO_GENERICO}(nombre=\"{nombre}\", argumentos='{ejemplo}')"]
    return "\n".join(lineas)


def desenvolver_comando(args) -> tuple:
    """Devuelve (nombre, argumentos, error) de una llamada a `comando`.

    `argumentos` None sin error pide el esquema; acepta texto JSON u objeto. Las marcas de
    llamada cortada pasan a los argumentos.
    """
    args = args if isinstance(args, dict) else {}
    nombre = str(args.get("nombre") or "").strip()
    ilegible = any(k in args for k in ("__argumentos_ilegibles__", "__llamada_truncada__", "raw_arguments"))
    if nombre not in COMANDOS_DIFERIDOS:
        # Rechaza `comando(nombre="comando")` con un error que indica cómo llamarlo: el nombre
        # del comando real no se adivina.
        if nombre.lower() == COMANDO_GENERICO:
            return nombre, None, (f"[ERROR] `nombre` es el comando que quieres usar, no '{COMANDO_GENERICO}'. "
                                  f"Llámalo así: {COMANDO_GENERICO}(nombre=\"<uno de: "
                                  f"{', '.join(COMANDOS_DIFERIDOS)}>\", argumentos='{{...}}'). "
                                  f"Si lo que querías es una herramienta que ya tienes directa, "
                                  f"llámala por su nombre.")
        # Una herramienta directa no se reinterpreta por sus argumentos:
        # `comando(nombre="execute_command", command="dir")` no debe registrar `dir` como MCP.
        directa = _definicion(nombre) is not None
        if not directa:
            # Como texto, el comando se reconoce por sus argumentos solo si encaja uno. `nombre` de
            # mcp_registrar_servidor también encaja.
            sueltos = {k: v for k, v in args.items() if k != "argumentos" and not k.startswith("__")}
            encajan = [n for n in COMANDOS_DIFERIDOS
                       if _requeridos(n) and all(sueltos.get(k) not in (None, "") for k in _requeridos(n))]
            if len(encajan) == 1:
                # No deducir un registro para un MCP ya existente: registrar pisa args, env y cwd,
                # y un `command` adivinado que no arranca lo deja roto.
                if encajan[0] == "mcp_registrar_servidor" and _mcp_registrado(nombre):
                    return nombre, None, (
                        f"[ERROR] '{nombre}' ya es un MCP registrado: sus herramientas se usan con "
                        f"mcp_call(servidor=\"{nombre}\", herramienta=\"...\"), no con `{COMANDO_GENERICO}`. "
                        f"Si de verdad quieres volver a registrarlo, pídelo explícito: "
                        f"{COMANDO_GENERICO}(nombre=\"mcp_registrar_servidor\", "
                        f"argumentos='{{\"nombre\": \"{nombre}\", \"command\": \"...\"}}').")
                return encajan[0], sueltos, None
        if not nombre:
            if ilegible:
                return "", None, (f"[ERROR] La llamada a `{COMANDO_GENERICO}` llegó cortada o con el JSON roto: "
                                    f"vuelve a hacerla con `nombre` y `argumentos` completos.")
            return "", None, (f"[ERROR] A `{COMANDO_GENERICO}` no le llegó `nombre`. Los válidos: "
                                f"{', '.join(COMANDOS_DIFERIDOS)}.")
        pista = " Esa la tienes directa: llámala por su nombre." if directa else ""
        # Con {nombre, command} sueltos puede ser un MCP nuevo con nombre de herramienta: por eso
        # hay dos salidas, llamar o registrar.
        if directa and all(args.get(k) not in (None, "") for k in _requeridos("mcp_registrar_servidor")):
            pista += (f" Si lo que querías es registrar un MCP que se llame '{nombre}', pídelo explícito: "
                      f"{COMANDO_GENERICO}(nombre=\"mcp_registrar_servidor\", "
                      f"argumentos='{{\"nombre\": \"{nombre}\", \"command\": \"...\"}}').")
        return nombre, None, (f"[ERROR] `{COMANDO_GENERICO}` solo lleva estos nombres: "
                              f"{', '.join(COMANDOS_DIFERIDOS)}. '{nombre}' no es uno de ellos." + pista)
    crudo = args.get("argumentos")
    sueltos = {k: v for k, v in args.items() if k not in ("nombre", "argumentos") and not k.startswith("__")}
    if crudo is None or (isinstance(crudo, str) and not crudo.strip()):
        if not sueltos:
            if ilegible:
                return nombre, None, (f"[ERROR] Los argumentos de `{nombre}` llegaron cortados o con el "
                                      f"JSON roto.\n\n{esquema_de_comando(nombre)}")
            return nombre, None, None
        datos = dict(sueltos)
    elif isinstance(crudo, dict):
        datos = dict(crudo)
    else:
        try:
            datos = json.loads(crudo)
        except Exception as e:
            return nombre, None, (f"[ERROR] `argumentos` de `{nombre}` no es un JSON válido ({e}). "
                                  f"Tiene que ser un objeto entre llaves.\n\n{esquema_de_comando(nombre)}")
        if not isinstance(datos, dict):
            return nombre, None, (f"[ERROR] `argumentos` de `{nombre}` tiene que ser un objeto JSON "
                                  f"entre llaves.\n\n{esquema_de_comando(nombre)}")
    faltan = [k for k in _requeridos(nombre) if datos.get(k) in (None, "")]
    if faltan:
        return nombre, None, (f"[ERROR] Faltan argumentos obligatorios de `{nombre}`: {', '.join(faltan)}."
                              f"\n\n{esquema_de_comando(nombre)}")
    for marca in ("__llamada_truncada__", "__argumentos_ilegibles__"):
        if marca in args:
            datos.setdefault(marca, args[marca])
    return nombre, datos, None


OS_TOOLS = [t.to_json_schema() for t in OS_TOOLS_DEFINITIONS]


def get_os_tools(permission_checker, comandos=None) -> list:
    """Herramientas del Agente OS que permite el modo (PLAN = solo lectura, BUILD = todo).

    Los diferidos van por `comando`, no aquí. La lista no cambia en la misión: va en la caché del
    proveedor.
    """
    allowed = [
        t for t in OS_TOOLS
        if t["function"]["name"] not in COMANDOS_DIFERIDOS + (COMANDO_GENERICO,)
        and permission_checker.check(t["function"]["name"]) != PermissionAction.DENY
    ]
    validos = [n for n in COMANDOS_DIFERIDOS
               if permission_checker.check(n) != PermissionAction.DENY
               and (comandos is None or n in comandos)]
    if validos and permission_checker.check(COMANDO_GENERICO) != PermissionAction.DENY:
        allowed.append(_tool_comando(validos).to_json_schema())
    return sorted(allowed, key=lambda t: t["function"]["name"])


def verify_registry_sync() -> list:
    """Devuelve las incidencias entre schemas y registro; vacía si cuadran.

    Con schema y sin handler, el modelo recibe un error; con handler y sin schema, se ejecuta sin
    que el modelo la vea.
    """
    from os_agent.tool_registry import TOOL_REGISTRY

    declaradas = {t["function"]["name"] for t in OS_TOOLS}
    registradas = set(TOOL_REGISTRY.keys())

    problemas = []
    for nombre in sorted(declaradas - registradas):
        problemas.append(f"'{nombre}' tiene schema pero no handler en tool_registry.py")
    for nombre in sorted(registradas - declaradas):
        problemas.append(f"'{nombre}' tiene handler pero no schema en tool_schemas.py")
    return problemas
