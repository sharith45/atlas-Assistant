---
name: Windows
description: Manejar el propio Windows: abrir, cerrar, mover y acomodar ventanas y programas, el Explorador de archivos (carpetas, renombrar, buscar), Configuración, diálogos de abrir y guardar, e instalar desde la Microsoft Store. Cárgala cuando el encargo sea organizar la pantalla o moverse por sus carpetas.
programas: explorer, systemsettings
enabled: true
---

# Windows: ventanas, programas y archivos

## Programas y ventanas

- **Abrir**: `OPEN_APP` con el nombre como lo diría él («Bloc de notas», «Spotify»). Un fichero o una carpeta, `OPEN_LINK` con su ruta completa: se abre con su programa.
- **Pasar de una a otra**: `WINDOWS` para ver las que hay y `SWITCH_WINDOW` con su id. Nunca `alt+tab`: es del sistema y no se pulsa desde aquí.
- **Agrandarla a toda su pantalla**: `MAXIMIZE`, que no le quita el teclado (con las teclas de abajo, su ventana se pone delante).
- **Acomodar la ventana actual**: `KEY` `win+left` o `win+right` (media pantalla), `win+down` (restaurar; otra vez, minimizar). Al otro monitor: `win+shift+left` o `win+shift+right`. Dos ventanas lado a lado: una a `win+left`, pasa a la otra y `win+right`.
- **Mover o cambiar de tamaño a mano**: `DRAG` desde su barra de título (para moverla) o desde un borde (para el tamaño), con `x`,`y` de la captura.
- **Cerrar**: `CLOSE_WINDOW`. Si pregunta por guardar, es decisión suya: `CONSULTAR`, salvo que el encargo ya lo diga.
- **Lo que no se hace desde aquí**: minimizarlo todo (`win+d`), «Ejecutar» (`win+r`), bloquear la PC, el Administrador de tareas. Si el encargo es eso, dilo en el `DONE`: es del agente de sistema.

## Explorador de archivos

- **Ir a una carpeta**: `OPEN_LINK` con su ruta (`C:\Users\…\Documents`); o en su barra de direcciones (`ctrl+l`), `TYPE` la ruta e Intro.
- **Ver qué hay**: los ficheros salen en la lista con su nombre. Buscar dentro: su cuadro «Buscar» (`ctrl+e`).
- **Seleccionar y abrir**: `CLICK` en un fichero lo selecciona, sin abrirlo (con `modificadores: "ctrl"`, se suma a lo seleccionado); `DOUBLE_CLICK` lo abre. **Renombrar**: `CLICK` en él, `KEY` `f2`, `TYPE` el nombre nuevo e Intro. **Carpeta nueva**: `ctrl+shift+n`, el nombre e Intro. **Subir un nivel**: `alt+up`.
- **Mover un fichero a una carpeta**: `DRAG` del fichero (o `value: "seleccion"`) a la carpeta de la lista (`to_target`), o a otra ventana del Explorador con `to_window`; con `modificadores: "ctrl"`, se copia. Va por dentro y nunca pisa uno que ya esté. No con `ctrl+x` y `ctrl+v`. **Borrar ficheros** es del agente de sistema: dilo en el `DONE`.
- **Llevar un fichero a otro programa** (una foto a Word, un PDF a un chat): su carpeta sale en la cabecera («carpeta: …»), pero la ruta a mano (esa carpeta y su nombre) solo vale si la lista enseña el nombre con su extensión, que nunca se adivina. Si no la enseña, `DRAG` del fichero con `to_window` (el id de la otra ventana): el sistema encuentra el fichero y lo lleva allí, por dentro a Word, Excel, PowerPoint y a los programas de canal directo; a uno clásico lo pega con su portapapeles y su teclado. Si no está en ninguna ventana, `CONSULTAR` su ruta.
- **Un diálogo de «Abrir» o «Guardar como»** es otra ventana (`WINDOWS` y `SWITCH_WINDOW` si no te pasaron a ella): la ruta completa en «Nombre de archivo» y su botón. Si avisa de que ya existe, `CONSULTAR`.

## Configuración

- Directo a su página con `OPEN_LINK`: `ms-settings:display` (pantalla), `ms-settings:sound`, `ms-settings:bluetooth`, `ms-settings:network-wifi`, `ms-settings:personalization-background` (fondo), `ms-settings:nightlight`, `ms-settings:apps-volume`, `ms-settings:windowsupdate`, `ms-settings:defaultapps`.
- Un interruptor se pulsa por su nombre en la lista; comprueba que cambió de estado antes del `DONE`.
- Lo que pida permisos de administrador (un aviso de «¿Quieres permitir…?») es suyo: `HUMAN_INTERVENTION`.

## Instalar un programa

- De la Microsoft Store: `OPEN_LINK` `ms-windows-store://search/?query=<nombre>`, entra en su ficha y pulsa «Obtener» o «Instalar»; `WAIT` hasta que diga «Abrir». Solo si es gratis: una compra no se hace.
- Un instalador descargado (`.exe`, `.msi`) o por comando (winget) es del agente de sistema: dilo en el `DONE`.
