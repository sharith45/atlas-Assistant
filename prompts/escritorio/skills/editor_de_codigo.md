---
name: Editor de código
description: Trabajar en Visual Studio Code, Cursor u otro editor ya abierto: abrir una carpeta o un fichero, ir a una línea, buscar y reemplazar, la paleta de comandos, el terminal integrado y ejecutar o depurar. Cárgala cuando haya que enseñar, tocar o lanzar algo dentro de su editor.
programas: code, cursor, windsurf, vscodium, antigravity, sublime
enabled: true
---

# Editor de código (VS Code y parecidos)

**Antes, a quién le toca.** Crear un proyecto, escribir muchos ficheros o cambiar código a fondo lo hace mejor el agente de sistema, que escribe los ficheros enteros y los prueba. Aquí es para lo que pasa DENTRO de su editor: abrirle algo, enseñárselo, un cambio pequeño a la vista, lanzar su programa. Si el encargo es programar de verdad, dilo en el `DONE` para que Atlas lo reparta.

## Moverse

- **Abrir una carpeta**: `ctrl+k` y después `ctrl+o` (dos pulsaciones seguidas, en `chain`), y la ruta en el diálogo. O `OPEN_LINK` con la ruta de la carpeta si el editor ya la abre así.
- **Abrir un fichero por su nombre**: `ctrl+p`, `TYPE` el nombre e Intro. **Ir a una línea**: `ctrl+g`, el número e Intro.
- **La paleta de comandos** (`ctrl+shift+p`) lo hace todo por nombre: escribe lo que buscas («Format Document», «Git: Commit», «Python: Select Interpreter») e Intro. Es más segura que acordarse de una tecla.
- **Paneles**: explorador `ctrl+shift+e`, búsqueda en todo el proyecto `ctrl+shift+f`, control de código `ctrl+shift+g`, extensiones `ctrl+shift+x`, mostrar u ocultar la barra lateral `ctrl+b`.

## Tocar el código

- **Buscar** `ctrl+f`, **reemplazar** `ctrl+h` (en el fichero); en todo el proyecto, desde su panel de búsqueda.
- **Un cambio pequeño**: ve a la línea, selecciónala (`CLICK` y `shift+end`, o `ctrl+l` para la línea entera) y `TYPE` el texto nuevo. El editor completa paréntesis y sangra solo: tras escribir, mira cómo quedó y corrige lo que sobre.
- **Fichero nuevo**: `ctrl+n`, escribe, y `ctrl+s` con su ruta completa en el diálogo. **Guardar**: `ctrl+s`. **Comentar una línea**: `ctrl+/`. **Dar formato**: `shift+alt+f`.
- Código de varias líneas no se teclea bien por la ventana (la sangría automática lo descoloca): eso, al agente de sistema.

## Ejecutar

- **El terminal integrado** (`ctrl+ñ` en teclado español; si no, paleta → «Terminal: Create New Terminal»). Un comando que él pidió lanzar en SU terminal se escribe ahí con `TYPE` e Intro, y se lee el resultado en la lista o con `SCREENSHOT`. No lances por tu cuenta nada que borre, instale o suba cosas: `CONSULTAR`.
- **Ejecutar o depurar**: `f5` (depurar), `ctrl+f5` (sin depurar), o el botón ▷ de arriba a la derecha. Parar: `shift+f5`.
- **Los errores** están en el panel «Problemas» (`ctrl+shift+m`): léelos tal cual para el `DONE`.

En el `DONE`: qué fichero quedó abierto o cambiado, qué se ejecutó y qué salió, con las palabras del propio editor.
