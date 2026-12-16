# 🔒 Cómo se compila ATLAS con el código CIFRADO

Esta guía explica **cómo el compilador protege tu código** al empaquetar Atlas:
qué se cifra, con qué motor, cuándo, con qué comando, y cómo comprobar que de
verdad quedó protegido.

> En una frase: el compilador convierte tu código en un `.exe` del que **no se
> puede sacar tu fuente** descompilando la carpeta. Con PyInstaller a secas se
> sacaba en minutos. Las claves no viajan en el `.exe`: van en el `.env`, que se
> reparte en blanco.

---

## 🚀 El comando

Desde la **raíz del proyecto** (la carpeta `ATLAS  ASISTENTE`), NO desde `dist`:

```bash
python compilador/compilar.py
```

Eso hace todo solo y **sobrescribe `dist/Atlas/`** con la versión protegida,
lista para comprimir y enviar.

Si alguna vez quieres compilar **SIN cifrar** (para depurar, es más rápido):

```bash
python compilador/compilar.py --sin-cifrar
```

---

## 🧩 El reparto: qué cifra cada motor, y cuándo

Se combinan **tres motores**, cada uno en lo que es mejor. El reparto es
**automático**, por tamaño de fichero — no hay ninguna lista que mantener a mano.

| Motor | Qué protege | Cuándo se usa | Cómo queda |
|---|---|---|---|
| **PyArmor** | los ficheros **pequeños** (~100) | siempre que el fichero le entre a la trial (≈ ≤ 60 KB) | un blob cifrado que un runtime descifra en memoria |
| **Nuitka** (modo módulo) | los ficheros **grandes** (15) | cuando PyArmor los rechaza por tamaño (`out of license`) | un `.pyd` nativo (código máquina, sin bytecode que descompilar) |
| **PyInstaller** | **empaqueta** todo | siempre, al final | la carpeta `dist/Atlas/` con el `.exe` y sus recursos |

**Cómo decide**: por cada `.py` tuyo, el compilador **intenta cifrarlo con
PyArmor**. Si PyArmor responde que es demasiado grande, ese fichero pasa a
**Nuitka**. Así, si mañana escribes un fichero grande nuevo, se reparte solo
sin tocar nada.

> **Por qué dos motores y no solo uno**
> - PyArmor cifra de verdad (incluidas las cadenas), pero su **licencia trial
>   rechaza los ficheros grandes** (>~60 KB). Son 15 en Atlas.
> - Nuitka no tiene ese límite y es gratis, pero **deja las cadenas de texto
>   legibles** en el `.pyd`. Por eso los grandes van a Nuitka, y ninguna clave
>   puede ir en el código (ver abajo).

---

## 🔑 La clave de voz

La clave del reconocedor de voz **no va en el código**: `core/oido.py` la lee
del `.env` (`VOZ_ATLAS`), igual que el proxy de Antigravity lee su cliente
OAuth (`ANTIGRAVITY_CLIENT_ID` y `ANTIGRAVITY_CLIENT_SECRET`). El `.exe` sale
sin ninguna, y quien lo use la pone en su `.env`; sin ella Atlas funciona pero
no oye.

`cifrado.py` conserva una red por si algún día `oido.py` volviera a llevar una
clave literal: la apartaría a un módulo diminuto `core/_clave_voz.py` que cifra
PyArmor, porque `oido.py` es grande, lo compila Nuitka y Nuitka deja las cadenas
legibles. Todo eso se haría en la **copia de trabajo** de `build/cifrado/`; tu
`core/oido.py` de verdad **no se toca**.

---

## 🚫 Qué NO se cifra (y por qué está bien)

- **Las librerías de terceros** (PyQt6, numpy, openai, playwright…): son
  **públicas**, cualquiera se las baja con `pip`. Cifrarlas no protege nada tuyo
  y solo haría el `.exe` más lento y frágil.
- **Los datos y recursos** (`prompts/`, `browser/`, `assets/`, la bóveda
  plantilla): no son código, viajan al lado del `.exe` como siempre.
- **El `servidor.exe` de Go**: es un binario nativo aparte, no Python. *(Ojo: lleva
  su propia clave Google empotrada, visible con `strings` — revísalo por
  separado cuando quieras; es del binario Go, no de este cifrado.)*
- **Las claves**: no se reparten. Cada instalación pone las suyas en su `.env`
  (la de Gemini, la de voz, las del proxy), que es la única protección total de
  una clave.

---

## ✅ Cómo saber que quedó cifrado

### 1) Mientras compila, mira el paso `[3/6]`
Tiene que salir en verde algo así:
```
OK  PyArmor cifro 100 ficheros (pequenios)
OK  Nuitka compilo 15 ficheros a .pyd nativo
```
Si algo **no** se pudiera proteger, el compilador **no lo esconde**: avisa fuerte
(`⚠️  NO se pudo cifrar...`) y compila en claro. Nunca te entrega una carpeta en
claro creyendo que está protegida.

### 2) Después, con los dos bancos de pruebas
```bash
python compilador/se_puede_sacar_la_clave.py dist/Atlas
```
Debe decir **«no viaja ninguna clave de Google»**: busca cualquier cadena con
forma de clave de Google en la carpeta compilada.

```bash
python compilador/arranca_de_verdad.py dist/Atlas
```
Debe decir **«arranca y los subsistemas de fondo llegan (4/4)»** — o sea:
protegido **y** funciona.

### 3) Un vistazo rápido a mano
```bash
python -c "import os; D=r'dist\Atlas\_internal'; print('.py en claro de tu codigo:', sum(1 for b in ('core','modulos','herramientas','browser','os_agent','utils') for r,_,fs in os.walk(os.path.join(D,b)) for f in fs if f.endswith('.py') and 'Pyarmor' not in open(os.path.join(r,f),encoding='utf-8',errors='replace').read(60)))"
```
Debe dar **0**.

**Regla simple:** si `[3/6]` sale verde y `se_puede_sacar_la_clave.py` dice «no
viaja ninguna clave», está cifrado y sin claves.

---

## 📦 Qué sale y qué NO viaja

Sale en **`dist/Atlas/`**. El compilador la deja lista para repartir:
- ✅ Tu código: 15 `.pyd` + 100 módulos cifrados. **0 ficheros `.py` en claro.**
- ✅ El `.env` **en blanco** (sin tus claves).
- ✅ **Sin** tu sesión de WhatsApp, **sin** tus permisos, **sin** tus logs.

> ⚠️ **Cada vez que abras `dist/Atlas/Atlas.exe` para probarlo, se ensucia** (Atlas
> deja ahí su sesión de WhatsApp, logs, etc.). Si lo probaste antes de enviarlo,
> **vuelve a compilar** para que salga limpio. El compilador te avisa al final con
> «La carpeta se puede comprimir y entregar tal cual» cuando está limpia.

---

## ⚙️ Requisitos y detalles

- **Instalado**: `pyarmor`, `nuitka`, `pyinstaller` y `go` (para el servidor).
- **Tiempo**: ~20 min. Lo lento son los 15 de Nuitka; su caché
  (`C:\Users\<tu_usuario>\.nuitka`) acelera las siguientes veces.
- **No necesitas variables de entorno**: la ruta corta de la caché de Nuitka la
  resuelve el propio compilador (si no, gcc muere por el límite de 260
  caracteres de Windows).
- **La licencia trial de PyArmor**: lo cifrado **no caduca**. Vale para repartir
  Atlas gratis. El día que lo **vendas** de verdad (ventas > 100× el precio de
  una licencia), necesitas una **PyArmor Basic** — y el pipeline la aprovecharía
  sin cambiar nada.

---

## 🗂️ Los ficheros de esta carpeta

| Archivo | Qué hace |
|---|---|
| `compilar.py` | **El maestro.** Go → verificar → **cifrar** → PyInstaller → limpiar. Es el que lanzas. |
| `cifrado.py` | El motor del cifrado: reparte PyArmor/Nuitka, aparta una clave literal si la hubiera, calcula los imports. Lo llama `compilar.py`, no se lanza a mano. |
| `atlas.spec` | Config de PyInstaller. Empaqueta la carpeta cifrada si `compilar.py` se lo indica, o el fuente en claro si no. |
| `recursos.py` | La lista de qué recursos viajan al lado del `.exe` (la misma para todo). |
| `se_puede_sacar_la_clave.py` | **Banco:** ataca la carpeta compilada como quien la recibe y dice si sale alguna clave de Google. |
| `arranca_de_verdad.py` | **Banco:** lanza el `.exe` y comprueba que arranca de verdad (no solo que abre ventana). |

---

## 🆘 Si algo falla

- **«NO se pudo cifrar»** en `[3/6]`: falta PyArmor o Nuitka, o un fichero grande
  no compiló. El compilador sigue en claro y te avisa; mira el motivo que imprime.
- **El `.exe` muere solo a los pocos segundos**: casi siempre es que **otro
  Atlas o servidor.exe sigue abierto** ocupando el puerto 8790. Ciérralos
  (`taskkill /F /IM Atlas.exe` y `taskkill /F /IM servidor.exe`) y reintenta.
- **`ModuleNotFoundError` al arrancar el `.exe`**: cifrar esconde un `import` que
  faltaba nombrar. Se añade al cierre de imports en `cifrado.py`
  (`cierre_de_imports`), con su **ruta punteada entera** (p.ej. `rich.prompt`,
  no solo `rich`).
