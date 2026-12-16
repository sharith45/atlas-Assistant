# 🛠️ Carpeta Compilador de ATLAS SYSTEM

Esta carpeta contiene todas las herramientas, configuraciones y scripts necesarios para compilar y empaquetar de forma automatizada tanto el **servidor de WhatsApp en Go** como el **sistema completo de Atlas en Python**.

---

## 📁 Contenido de esta carpeta

| Archivo | Descripción |
|---|---|
| [`compilar.py`](compilar.py) | **Script maestro de compilación**. Compila Go, comprueba librerías, ejecuta PyInstaller y estructura la carpeta final `dist/Atlas/`. |
| [`atlas.spec`](atlas.spec) | **Especificación PyInstaller**. Define todas las librerías ocultas (PyQt6, Playwright, Scipy, SQLite, Audio), exclusiones y estructura `--onedir`. |
| [`compilar_atlas.bat`](compilar_atlas.bat) | Ejecutable rápido en Windows para compilar todo el sistema con un doble clic. |
| [`compilar_go.bat`](compilar_go.bat) | Compila **únicamente** el servidor Go (`servidor.exe`) en 2 segundos y lo sincroniza a `dist/Atlas/`. |
| `cifrado.py` | Motor del **cifrado del código propio** (PyArmor + Nuitka). Lo llama `compilar.py`; no se lanza a mano. |
| `recursos.py` | La lista de recursos que viajan al lado del `.exe` (la misma para todo el compilador). |
| `se_puede_sacar_la_clave.py` | **Banco:** ataca la carpeta compilada y dice si sale alguna clave de Google. |
| `arranca_de_verdad.py` | **Banco:** lanza el `.exe` y comprueba que arranca de verdad (no solo que abre ventana). |
| **[`CIFRADO.md`](CIFRADO.md)** | 🔒 **Cómo se cifra el código**: qué motor cifra qué, con qué comando y cómo verificarlo. |

> 🔒 **El `.exe` sale con el código CIFRADO por defecto.** Qué se cifra con qué
> motor y cómo comprobarlo está en **[`CIFRADO.md`](CIFRADO.md)**.

---

## 🚀 Formas de Compilar

### 1. Compilación Completa (Go + Python + Distribución)
Desde la terminal o haciendo doble clic en `compilar_atlas.bat`:
```bash
python compilador/compilar.py
```
O desde la raíz:
```bash
python compilar.py
```

### 2. Compilar Únicamente el Servidor de WhatsApp en Go
Si solo hiciste cambios en el código Go de WhatsApp:
```bash
compilador\compilar_go.bat
```
O por terminal:
```bash
cd modulos/whatsapp/servidor
go build -o whatsapp.exe ./whatsapp
```
(En Linux, `go build -o servidor ./whatsapp`. **Nunca `./atlas`**: es la copia vieja
del motor y, entre otras cosas, deja a Sharith «en línea» en WhatsApp todo el día.)

---

## 📦 Resultado de la Compilación (`dist/Atlas/`)

La compilación genera un paquete portable listo para usar en:
`dist/Atlas/`
- `Atlas.exe` (Ejecutable principal)
- `_internal/` (Binarios de Python, DLLs y dependencias de C)
- `modulos/whatsapp/servidor/servidor.exe` (Motor Go de WhatsApp)
- `prompts/` (Prompts del sistema editables)
- `herramientas/` (Generadores docx, xlsx, pptx, pdf, skills)
- `browser/` (Componentes del navegador y HUD)
- `assets/` (Iconos de la interfaz)
- `.env` y `atlas_permissions.json` (Configuración y permisos activos)

---

## 🧩 Los módulos propios ya no se listan a mano (25/08/2026)

`atlas.spec` tenía la lista de módulos de `core/` y `modulos/whatsapp/` escrita
a mano, y una lista a mano **solo está bien el día que se escribe**. Estaba mal
de las dos formas posibles a la vez:

- **Sobraba** `modulos.whatsapp.bridge_manager`, borrado en el port a Go.
- **Faltaban** `perdidas`, `revisar`, `carriles` y `core.vigilante_bucle`.

Y que falte uno **no se ve al compilar**: se ve al arrancar el `.exe`, con un
`ModuleNotFoundError` de un import que en el código está perfecto. El peor sitio
donde enterarse.

Ahora la lista se genera sola con `collect_submodules` sobre `core`, `modulos` y
`herramientas` (los bancos de `modulos/whatsapp/pruebas/` se quedan fuera a
propósito). **Un `.py` nuevo entra en la compilación desde que existe.**

## 🔍 Paso `[4/5]`: revisar que no falte nada

PyInstaller apunta en `build/atlas/warn-atlas.txt` todo lo que no supo resolver.
Son cientos de líneas de librerías de terceros que sobran, así que
`revisar_lo_que_falto()` filtra a **lo nuestro** — `core.`, `modulos.`,
`herramientas.` — donde cualquier falta es un fallo de verdad.

No corta la compilación (la carpeta hecha sirve para depurar), pero lo dice
fuerte y **sale con código 1**, que es lo que evita mandar un ejecutable roto
sin darse cuenta.

## ✅ Antes de compilar, pasar los bancos

```bash
python -m modulos.whatsapp.pruebas.todos
```

Veinte bancos, cada uno en su proceso. Los dos de la separación de carriles
(`probar_carriles` y `probar_almacen_escribano`) comprueban justo lo que se
rompe si alguien vuelve a meter trabajo dentro del lector del canal.
