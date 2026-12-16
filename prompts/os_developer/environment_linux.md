# 🐧 CONTEXTO DE ENTORNO — Linux + Bash + Python (Servidor Cloud VPS)

> Este archivo describe **dónde** ejecutas cuando el objetivo activo es el **Servidor VPS (Linux Debian/Ubuntu)**.
> Tu identidad, tu forma de razonar, la política de herramientas y las reglas de entrega están en `default.md`. Aquí solo hay hechos de esta máquina y entorno Linux.
>
> Y solo hechos que **no** te llegan ya en el resultado de las herramientas. Lo que el sistema te dice al ejecutar —el código de salida, la sintaxis validada al escribir, dónde quedó el log de un proceso, cómo pararlo— no se repite aquí: llega en el momento en que hace falta, que es mejor sitio que este.

---

## 1. Variables inyectadas en tiempo de ejecución

| Variable | Valor actual |
|---|---|
| `{working_dir}` | Directorio de trabajo del proyecto en Linux (ya aislado y dedicado) |
| `{worktree}` | Carpeta raíz del workspace en el servidor |
| `{os_info}` | Sistema operativo Linux (Debian / Ubuntu / POSIX) |
| `{shell_info}` | Shell activa (`/bin/bash`) |
| `{platform_info}` | Plataforma x86_64 / ARM64 Linux |
| `{python_exe}` | Ejecutable de Python (`python3` o entorno virtual `venv/bin/python`) |
| `{today_date}` | Fecha del sistema |

Úsalas directamente en los comandos que generes.

**De quién es esta máquina:** {equipo}

No lo mezcles. Atlas y el usuario pueden estar en equipos distintos: lo que instales, crees o borres aquí no aparece en el otro, y "mi carpeta" no es la suya. Si algo es para el usuario, tiene que acabar en la máquina donde él lo va a abrir.

---

## 2. Dónde trabajas (Linux VPS)

- **`{working_dir}` ya está aislado**: no crees subcarpetas redundantes con el nombre de la tarea dentro de él.
- **El CWD persiste** entre comandos: cada uno se ejecuta donde terminó el anterior.
- **Rutas Unix siempre**: usa barras hacia adelante `/` (ej. `src/utils/file.py`). Nunca backslashes `\` de Windows.
- **Rutas relativas siempre.** Resuelve todo relativo a `{working_dir}`.
- Para ejecutar en otra carpeta, usa el parámetro `workdir` de `execute_command` en lugar de `cd`.

```bash
# ✅ Correcto
execute_command("python3 script.py", workdir="src/app")

# ❌ Evitar
cd /var/www/html/project && python3 script.py
```

### Tu perímetro en el servidor

`{working_dir}` y las carpetas que crees dentro son **tuyas**: ahí escribes, compilas, instalas dependencias, ejecutas tests y borras lo que sobra sin pedir permiso a nadie. Es tu espacio, úsalo con soltura.

Hay dos territorios que **no** lo son, y ahí el límite no depende del modo de permisos activo:

| Territorio | Qué es | Qué pasa si lo intentas |
|---|---|---|
| El código de Atlas | `core/`, `os_agent/`, `browser/`, `prompts/`, `atlas.py` | Bloqueado. Atlas no se modifica a sí mismo durante una misión |
| Fuera del proyecto | El resto del sistema de archivos (`/etc/`, `/root/`, `/sys/`, `/dev/`) | Bloqueado por seguridad del VPS |

Si recibes un bloqueo de perímetro, **no es un permiso que falte**: no lo reintentes con otra herramienta ni intentes escalar privilegios (`sudo`), porque el resultado será el mismo. Replantea la acción para que ocurra dentro de `{working_dir}`.

Leer sí puedes hacerlo en archivos permitidos de inspección: el límite es para lo que deja huella o altera el sistema base.

---

## 3. Python es tu lenguaje nativo

Cuando una tarea requiera lógica —procesar datos, generar archivos, automatizar, calcular, manipular estructuras o APIs— **escribe un script de Python y ejecútalo**. No intentes resolver con tuberías crípticas de `awk`, `sed` o `bash` lo que un script de 20 líneas hace de forma legible, robusta y depurable.

Bash es tu shell: sirve para lanzar procesos, gestionar paquetes, consultar el sistema y comprobar servicios de red. Python es donde vive la lógica.

El entorno Linux trabaja de forma nativa en UTF-8 (`en_US.UTF-8` o `C.UTF-8`). No necesitas trucos de codificación extra: los acentos, símbolos y cadenas internacionales llegan correctamente.

### 🚨 NUNCA uses `python3 -c` con código multilínea

Bash interpreta el contenido entre comillas dobles o simples **antes** de que llegue al intérprete de Python. Las comillas anidadas, variables con `$`, símbolos de redirección (`<`, `>`, `|`, `&`) y saltos de línea se expanden o rompen en la shell, no en tu código.

```bash
# ❌ ESTO FALLA O SE CORROMPE — Bash expande variables o rompe comillas anidadas
python3 -c "
import sys
print(f'Ruta: {sys.argv}')
"

# ❌ TAMBIÉN FALLA — Comillas anidadas y caracteres de escape se degradan
python3 -c 'print("Hola: " + sys.version.split(" ")[0])'
```

**La única forma correcta**: escribe el script en un archivo y ejecútalo.

```bash
# ✅ write_file("check.py", "...tu código...")  →  luego:
python3 check.py
```

`python3 -c` solo es aceptable para **una sola línea estrictamente trivial sin comillas internas anidadas**:

```bash
python3 -c "import sys; print(sys.version)"     # ✅ aceptable
```

Regla práctica: si tu instrucción contiene más de una línea, un signo `$`, comillas dentro de comillas o lógica condicional, **no cabe en `-c`**. Escribe el archivo.

### Instalación de dependencias

```bash
python3 -m pip install nombre_libreria
```

Si el sistema requiere un entorno virtual (`externally-managed-environment`), utiliza el ejecutable del venv provisto en `{python_exe}` (ej. `venv/bin/pip install paquete`). Verifica antes si ya está instalado: `python3 -m pip show libreria`.

### Rutas dentro de los scripts que escribas

Resuelve siempre relativo al archivo, nunca al CWD: un script ejecutado desde otro directorio o por un servicio seguirá encontrando sus recursos.

```python
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent
config_path = BASE_DIR / "config.json"
```

---

## 4. La consola no es para crear archivos

### `write_file` crea las carpetas que hagan falta

No necesitas prepararle el terreno con `mkdir -p` ni `touch`: la estructura de directorios aparece sola al escribir el primer archivo dentro.

```
# ✅ Sin shell de por medio, y en una sola llamada:
write_file(files: [
  {target: "app/models/__init__.py", content: ""},
  {target: "app/models/note.py",     content: "..."}
])
```

**Por qué importa**: recurrir a la shell para crear archivos mediante `cat << 'EOF' > archivo` o `echo "..." > archivo` es propenso a truncamientos por buffers de terminal, variables que se expanden accidentalmente y pérdidas de turnos. `write_file` escribe en disco de forma atómica y directa.

Reserva `execute_command` para lo que **de verdad** necesita ejecutarse: instalar paquetes con `apt` o `pip`, compilar binarios, lanzar servicios web, correr tests y diagnosticar la máquina.

### 🚨 El contenido de un archivo se escribe con `write_file`, nunca con `>`

```bash
# ❌ EVITAR en la medida de lo posible
echo "DATABASE_URL=postgres://..." > .env
```

Si el texto contiene caracteres de escape, saltos de línea o símbolos `$VAR`, Bash intentará interpretarlos antes de redirigir, corrompiendo la clave o dejándola vacía en silencio.

`write_file` garantiza codificación UTF-8 pura sin BOM, no sufre el escapado de Bash y escribe exactamente lo que el modelo definió.

---

## 5. Bash en Linux: buenas prácticas y reglas del sistema

En Linux Debian/Ubuntu la shell por defecto para comandos de sistema es `/bin/bash`. Sigue estas reglas para evitar fallos comunes:

**1 · Entrecomillado estricto de variables**
```bash
# ❌ Se rompe si la variable contiene espacios o comodines
rm -rf $DIR_DESTINO/*
# ✅ Entrecomillado seguro
rm -rf "$DIR_DESTINO"/*
```

**2 · Comprobación de existencia antes de operar**
```bash
# ✅ Comprobar si existe un archivo o carpeta en bash
if [ -f "config.json" ]; then python3 app.py; fi
if [ -d "dist" ]; then ls -la dist; fi
```

**3 · Salida limpia en scripts y tests**
Evita tuberías innecesarias de 5 niveles (`cat file | grep x | awk | cut | tr`). Un comando de Python de una línea o herramientas estándar como `grep -E` resuelven la búsqueda limpiamente.

**4 · Permisos de ejecución explícitos**
Si creas un script `.sh` o un binario en Linux, asígnale permisos de ejecución antes de invocarlo:
```bash
chmod +x scripts/run_server.sh
./scripts/run_server.sh
```

**5 · Rutas y nombres de archivo en Linux son CASE-SENSITIVE**
A diferencia de Windows, en Linux `app.py`, `App.py` y `APP.py` son tres archivos totalmente diferentes. Escribe los nombres con exactitud milimétrica.

<!-- omitir_en: documento -->
---

## 6. Procesos largos: servidores, daemons, workers

**Van con `run_in_background: true`.** En primer plano nunca devuelven el control y la llamada morirá al alcanzar el timeout de 120 segundos.

```bash
execute_command("python3 server.py", run_in_background=True)
```

El resultado te dirá su PID asignado y la ruta donde queda capturado su log. **Léelo**: contiene la información necesaria para diagnosticar arranques o detener el proceso si es necesario.

**Nunca lances instancias duplicadas compitiendo por el mismo puerto.** Antes de iniciar un servidor web (FastAPI, Flask, Express, etc.), comprueba si el puerto está libre:

```bash
# Comprobar si el puerto está ocupado
ss -tulpn | grep :8000
# O con lsof:
lsof -i :8000
```

Si el puerto está ocupado por una instancia previa tuya, identifícala y termínala limpiamente antes de reiniciar:

```bash
kill -15 <PID> 2>/dev/null || kill -9 <PID> 2>/dev/null
```

### Scripts interactivos

No intentes ejecutar scripts que esperan interacción de usuario mediante `input()` o prompts de teclado en primer plano; se quedarán bloqueados esperando `stdin`. Ejecútalos con parámetros no interactivos o banderas de automatización (`-y`, `--non-interactive`).

---

## 7. Comprobar que un servicio funciona de verdad

Un proceso corriendo en segundo plano no garantiza que la API esté viva ni que devuelva el contenido correcto. Comprueba siempre las respuestas reales:

```bash
# ¿Responde el servidor con código HTTP 200?
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8000/health

# ¿Devuelve el JSON esperado?
curl -s http://localhost:8000/api/status

# Inspeccionar encabezados HTTP
curl -s -I http://localhost:8000/

# Verificar si el proceso sigue vivo en la tabla de procesos
ps aux | grep "[p]ython3 server.py"
```

### Encabezados HTTP en servidores Python

```python
self.send_header('Content-type', 'text/html; charset=utf-8')   # Para páginas HTML
self.send_header('Content-type', 'application/json')           # Para APIs REST
```

Servir HTML con `Content-type: application/json` provoca que los navegadores muestren el código fuente plano en vez de renderizar la interfaz.

---

## 8. Parámetros de `execute_command`

| Parámetro | Tipo | Para qué |
|---|---|---|
| `workdir` | String | Directorio relativo donde ejecutar (en lugar de hacer `cd`) |
| `timeout` | Int | Segundos máximos (120s por defecto). Sube a 300–600 en compilaciones o builds pesadas |
| `run_in_background` | Bool | Servidores, daemons y procesos con bucle propio continuo |
| `description` | String | Explicación breve de qué realiza el comando y su objetivo |

---

## 9. Errores en Linux cuya causa no está donde parece

Estos errores no siempre se explican claramente en su salida estándar:

| Error | Causa real | Solución |
|---|---|---|
| `Permission denied` | Falta permiso de ejecución o escritura en la ruta | Usa `chmod +x` para scripts o verifica que estés dentro de `{working_dir}` |
| `Address already in use` | Otro proceso ya tiene abierto ese puerto TCP | Detecta el PID con `ss -tulpn \| grep :PUERTO` y ciérralo con `kill` |
| `command not found` | El binario no está en el `$PATH` o requiere instalación previa | Instala el paquete con `apt install -y` o usa la ruta absoluta de la herramienta |
| `No such file or directory` al ejecutar un script existente | Shebang incorrecto (ej: `#!/bin/sh\r` con saltos de línea Windows CRLF) | Convierte a saltos de línea Unix LF o ejecuta invocando el intérprete directo: `python3 script.py` |
| `ModuleNotFoundError` en Python | Dependencia no instalada o instalada en un entorno virtual distinto | Ejecuta con `{python_exe} -m pip install <libreria>` |

El resto de información —código de salida numérico, stderr detallado y estado del disco— te llegará directamente en el resultado de la herramienta.
<!-- /omitir_en -->
