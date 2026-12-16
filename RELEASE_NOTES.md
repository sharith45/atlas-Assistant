## Novedades de esta versión

### Sistema de MCP (Model Context Protocol)
- Atlas ya puede instalar y usar servidores MCP: le pasas el enlace de un repositorio de GitHub y ella misma lo clona, lo instala, confirma que arranca y lo deja registrado.
- Cada MCP instalado genera automáticamente su propia "habilidad" dentro del sistema, con la firma exacta de cada una de sus herramientas — así el asistente sabe de entrada cómo usarlas, sin tener que explorar ni adivinar.
- Nueva pestaña **MCP** en la interfaz, para ver de un vistazo qué servidores están instalados y activarlos o desactivarlos cuando quieras.
- Los servidores MCP ahora se instalan en su propia carpeta, separada de tus proyectos, para no mezclarlos.

### WhatsApp
- Arreglado: el módulo de WhatsApp a veces no cargaba bien, o se quedaba sin responder para algunos usuarios.
- Nuevo modo **"Solo canal personal"**: actívalo y Atlas deja de administrar los chats de tus contactos por completo — solo te contesta a ti, por tu propio chat de WhatsApp. Pensado para quien solo quiere usarla como asistente personal, sin que hable con nadie más por su cuenta.
- **"Desconectar" ahora es de verdad persistente**: si cierras Atlas con WhatsApp desconectado a propósito, sigue así al volver a abrirla — no se reconecta sola en silencio.
- Varios arreglos en la voz durante las llamadas telefónicas (el saludo, cortes de audio, respuestas que se perdían).
- El servidor de WhatsApp ya no se queda corriendo de fondo después de cerrar Atlas.
- Se le cambió el nombre al ejecutable interno del módulo, para que no parezca un archivo sospechoso.

### Navegación por internet
- Arreglado: una sesión larga de navegación podía caerse y quedarse sin recuperarse ante ciertos errores.
- Mejoras generales de estabilidad para tareas de navegación de varias horas.

### Interfaz
- Ajustes para que los paneles y elementos de la ventana se acomoden correctamente.

### Seguridad y legitimidad
- Atlas.exe ahora lleva firma de información (nombre, versión, autor) para que Windows y los antivirus no lo traten como un archivo sospechoso.

---

## Instalación

1. Descarga **`Atlas-v1.0.0-windows.rar`** desde este release y descomprímelo donde quieras.
2. Abre el archivo **`.env`** con el Bloc de notas y configura tus claves de API (ver abajo).
3. Ejecuta **`Atlas.exe`**.

### Claves

- `GOOGLE_API_KEY` — https://aistudio.google.com/apikey (obligatoria, gratis — sin esta, Atlas no puede pensar)
- `DEEPSEEK_API_KEY` — https://platform.deepseek.com/ (para programar y manejar el PC, de pago)
- `BRAVE_API_KEY` — opcional, https://brave.com/search/api
- `NVIDIA_API_KEY` — opcional, https://build.nvidia.com/explore

### Requisitos

- Windows 10 o posterior (64 bits) recomendado. Puede funcionar en versiones anteriores, sin garantía de compatibilidad total.
- ~3 GB de espacio en disco.
- Conexión a internet y micrófono para hablarle.

### Al abrirlo, Windows te avisará

Verás **"Windows protegió tu PC"** — es porque el ejecutable no lleva un certificado de firma comprado, no porque tenga nada malo. Pulsa **Más información → Ejecutar de todas formas**.

Si tu antivirus se queja por lo mismo, añade la carpeta a las excepciones.

---

Gracias por probar Atlas. Si encuentras un error, abre un [issue](../../issues) contando qué hacías, qué esperabas y qué pasó — si sale un mensaje de error, pégalo.
