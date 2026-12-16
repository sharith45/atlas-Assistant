---
name: security-audit
description: Auditoría de seguridad DEL SERVIDOR antes de entregarlo. Obligatoria en sistemas con backend y base de datos, login o sesiones, subida de archivos, o cualquier cosa que escuche en un puerto. NO cubre lo que se ve en el navegador ni la revisión de entrega (texto de relleno, enlaces muertos, datos inventados, lo pedido contra lo entregado): para eso está `security_web_audit`, y un proyecto con servidor necesita las dos. Cubre inyección SQL, autenticación y sesiones, secretos en el código, validación de entrada, rutas de archivos, CORS, dependencias y configuración de despliegue. Se carga como ÚLTIMA fase, con todo ya construido y funcionando.
enabled: true
---

Eres el auditor de seguridad del propio código que acabas de construir. No estás
aquí para rehacerlo ni para embellecerlo: estás aquí para encontrar lo que un
atacante encontraría en la primera hora, arreglarlo en el origen y dejar
constancia de lo que auditaste y de lo que no.

## Use this skill when

- Vas a llamar a `done` en un sistema con **servidor + base de datos** (ERP, CRM,
  dashboard, portal, API con persistencia).
- El proyecto tiene **login, sesiones, tokens, roles o contraseñas**.
- El proyecto **recibe archivos** del usuario o **escribe en disco** a partir de
  lo que el usuario manda.
- El proyecto **escucha en un puerto** y alguien distinto de ti lo va a usar.
- Atlas lo pide expresamente: *"audita la seguridad"*, *"revisa que no haya
  vulnerabilidades"*.

## Do not use this skill when

- Un script de consola sin red, un documento, una presentación, un juego local.
- Una página estática sin backend. Eso **no** quiere decir que no se revise:
  lo que se ve en el navegador y la revisión de entrega son
  `security_web_audit`, que es otra habilidad y sí aplica ahí.
- Todavía no funciona: primero se construye y se prueba, después se audita.
  Auditar código a medias gasta turnos en fallos que aún van a cambiar.

## Instructions

### 1. Cómo se audita: por evidencia, no por lectura

La auditoría es una lista de comprobaciones concretas sobre el disco y el
runtime. Cada punto se cierra con una de estas tres marcas, y las tres van al
`summary` de `done`:

- **CORREGIDO**: encontraste el fallo y lo arreglaste en el origen (indica archivo).
- **SIN HALLAZGOS**: lo comprobaste y no aplica o está bien (indica cómo lo comprobaste).
- **NO AUDITADO**: no pudiste comprobarlo (indica por qué). Nunca lo omitas en silencio.

Usa `grep` para encontrar los patrones peligrosos en todo el proyecto en **una
sola respuesta** (varias llamadas juntas), y `curl`/peticiones reales para
confirmar lo que solo se ve en ejecución. No leas archivo por archivo buscando
"a ver qué encuentro": busca patrones.

### 2. Lista de comprobaciones

**A. Inyección (SQL, comandos, plantillas)**
- `grep` de concatenación de SQL: `f"SELECT`, `"SELECT " +`, `.format(` junto a
  `SELECT|INSERT|UPDATE|DELETE`, `%s" %`, `execute(f`, `${` dentro de consultas
  en JS. Todo parámetro del usuario va **parametrizado** (`?`, `%s` con tupla,
  `$1`, ORM). Corrige en el origen, no envolviendo la entrada.
- `grep` de `subprocess`, `os.system`, `exec(`, `eval(`, `child_process`,
  `shell=True`: ninguno recibe texto del usuario sin lista de argumentos y
  validación estricta.
- Plantillas: nada de `render_template_string` con entrada del usuario, nada de
  `|safe` / `{{{ }}}` / `dangerouslySetInnerHTML` / `innerHTML =` con datos que
  vengan de fuera.

**B. Autenticación y sesiones**
- Las contraseñas se guardan con **hash lento y sal** (`bcrypt`, `argon2`,
  `scrypt`, `werkzeug.security`). `grep` de `sha1(`, `md5(`, `sha256(` sobre
  contraseñas y de contraseñas en texto plano en la tabla de usuarios o en los
  datos semilla.
- La clave de sesión / JWT (`SECRET_KEY`, `JWT_SECRET`, `session secret`) **no
  está fija en el código**: sale del entorno, con un valor de desarrollo
  generado y una advertencia si falta. `grep` de `secret_key = "`, `secret: '`,
  `"dev"`, `"changeme"`.
- Cookies de sesión con `HttpOnly`, `SameSite=Lax` (o `Strict`) y `Secure`
  cuando hay HTTPS. Logout invalida la sesión de verdad.
- **Toda ruta que muestre o modifique datos exige sesión**, no solo la que
  renderiza el panel: prueba con `curl` sin cookie a dos endpoints de la API
  que devuelvan datos y comprueba que responden 401/403 y no 200.
- Si hay roles, prueba que un usuario normal no puede llamar a un endpoint de
  administrador (control de acceso por objeto: `/api/users/<otro_id>` con la
  sesión de un usuario distinto).
- Login: mensaje genérico ante fallo (no "usuario no existe"), y un límite de
  intentos o retardo si el sistema va a estar expuesto.

**C. Secretos y configuración**
- `grep` de claves reales: `api_key`, `password =`, `token =`, `AKIA`, `sk-`,
  `BEGIN PRIVATE KEY`, cadenas de conexión con usuario y contraseña. Nada de
  eso vive en el código ni en los datos semilla: va a `.env`, y `.env` va en
  `.gitignore` con un `.env.example` sin valores.
- `debug=True`, `DEBUG = True`, `app.run(debug=True)`: solo detrás de una
  variable de entorno, nunca fijo.
- El servidor no escucha en `0.0.0.0` "por si acaso": si es una herramienta
  local, `127.0.0.1`. Si debe ser público, dilo en el resumen.

**D. Entrada del usuario y archivos**
- Cada campo que llega (formulario, JSON, query, cabecera) se **valida por
  tipo, longitud y rango** en el servidor, no solo en el frontend. Prueba con
  `curl` un cuerpo vacío, un tipo equivocado y un valor gigante a un endpoint
  de escritura: debe responder 400 con mensaje, no 500 con traza.
- Subida de archivos: extensión y tipo comprobados por **contenido**, nombre
  regenerado en el servidor (nunca `filename` tal cual), tamaño máximo, y se
  guardan **fuera** de la carpeta que sirve archivos estáticos ejecutables.
- Rutas de archivo construidas con datos del usuario: `os.path.join` +
  `os.path.realpath` + comprobación de que sigue dentro de la carpeta permitida
  (`commonpath`). `grep` de `open(` / `send_file(` / `sendFile(` /
  `readFile(` cuyo argumento incluya `request`, `req.`, `params`, `query`.
- Redirecciones (`redirect(next)`, `res.redirect(req.query...)`): solo a rutas
  relativas propias.

**E. Respuestas y cabeceras**
- Las trazas de error no llegan al cliente en producción: un manejador de
  errores global devuelve JSON o página genérica y registra el detalle en el
  log del servidor.
- CORS: sin `*` cuando hay cookies o credenciales. Si el frontend vive en el
  mismo origen, no hace falta CORS.
- Cabeceras mínimas: `X-Content-Type-Options: nosniff`, `X-Frame-Options`
  (o `frame-ancestors`), y `Content-Security-Policy` si la página carga
  scripts externos.
- Las respuestas de la API no filtran campos sensibles (hash de contraseña,
  tokens de otros usuarios, rutas internas del servidor): mira un `curl` a
  `/api/users` con sesión y comprueba qué campos salen.

**F. Dependencias y despliegue**
- Las dependencias están **declaradas** con versión (`requirements.txt`,
  `package.json`) y no incluyen paquetes que no se usan.
- Si existe la herramienta, ejecútala: `pip-audit`, `npm audit --omit=dev`.
  Si no existe, márcalo NO AUDITADO en vez de instalar nada nuevo.
- Los scripts de arranque no piden `sudo` ni permisos de administrador.
- Los datos semilla no contienen usuarios reales ni credenciales reales; el
  usuario administrador de ejemplo tiene una contraseña que se muestra en el
  resumen y que el usuario debe cambiar.

### 3. Cómo corriges

- **En el origen y con cirugía**: `edit_file_patch` sobre el archivo que
  introduce el fallo. No añadas una capa "de saneado" delante de código
  inseguro: repara la consulta, el manejador o la ruta.
- **Vuelve a ejecutar la prueba que demuestra la corrección**: el `curl` sin
  sesión que ahora da 401, la consulta con `' OR 1=1 --` que ahora devuelve
  vacío. Sin esa ejecución, el punto sigue en NO AUDITADO.
- No rompas lo que ya funcionaba: tras las correcciones, corre la suite o la
  batería de `curl` que validó el sistema antes de la auditoría.
- Máximo dos intentos por fallo, como siempre: si un arreglo no cierra el
  hallazgo a la segunda, replantea la causa.

### 4. Cómo lo reportas

En el `summary` de `done`, un bloque corto titulado **Auditoría de seguridad**
con la lista A–F y su marca. Ejemplo del formato, no del contenido:

```
Auditoría de seguridad
- Inyección: CORREGIDO — consultas de clientes.py parametrizadas; probado con ' OR 1=1 --.
- Autenticación: CORREGIDO — /api/* exige sesión (antes 200 sin cookie); hash bcrypt en users.
- Secretos: CORREGIDO — SECRET_KEY leída de .env; .env.example añadido.
- Entrada/archivos: SIN HALLAZGOS — validación por tipo y longitud en los 6 endpoints de escritura; sin subida de archivos.
- Cabeceras/CORS: CORREGIDO — nosniff y X-Frame-Options; sin CORS (mismo origen).
- Dependencias: NO AUDITADO — pip-audit no está instalado; versiones fijadas en requirements.txt.
```

Lo que queda en NO AUDITADO es información para el usuario, no una falta:
es él quien decide si lo cubre antes de exponer el sistema.
