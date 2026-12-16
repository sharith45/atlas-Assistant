---
name: Edición de vídeo
description: Editar vídeo en CapCut, Clipchamp, DaVinci Resolve, Shotcut, Premiere o Vegas: crear el proyecto, importar, montar en la línea de tiempo, cortar, texto y subtítulos, música, transiciones, velocidad, formato vertical y exportar. Cárgala para cualquier montaje o recorte de vídeo.
programas: capcut, clipchamp, resolve, shotcut, premiere, vegas
enabled: true
---

# Editar vídeo

Un editor de vídeo es casi todo lienzo: la línea de tiempo y el visor no salen en la lista. Trabaja con `SCREENSHOT` y las `x`,`y` de la captura, y con sus teclas; los botones con nombre (Importar, Exportar, pestañas y menús) sí salen. Los nombres cambian un poco de una versión a otra: guíate por lo que ves.

## El orden de siempre

1. **Proyecto**: en su pantalla de inicio, «Nuevo proyecto» (o «Crear proyecto»).
2. **Importar**: con su ventana elegida, `DROP_FILE` con la ruta completa del vídeo (o de las fotos o la música) sobre su zona de medios, o su botón «Importar» y el diálogo de abrir. Sin la ruta, `CONSULTAR`: no la inventes.
3. **A la línea de tiempo**: `DRAG` desde la miniatura hasta la pista, abajo. Varios clips, uno detrás de otro en el orden pedido.
4. **Cortar**: el cabezal al punto (`CLICK` en la regla de tiempos, encima de las pistas) y dividir. Quitar un trozo: `CLICK` en él y `delete`. Deshacer: `ctrl+z`. Reproducir o parar: `space`.
5. **Texto, música y transiciones**: su pestaña, y `DRAG` del elemento a una pista (la transición, a la unión de dos clips). El texto se edita en el panel de la derecha o con doble clic sobre él en el visor.
6. **Exportar**: nombre, carpeta, resolución (1080p si no dicen otra) y formato MP4. Tarda: `WAIT` y `SCREENSHOT` hasta que diga que terminó.

**Comprueba con la vista**: tras cada corte o cada cosa que pongas, `SCREENSHOT` y mira la línea de tiempo. Si una tecla no hace nada, ese editor no la tiene: usa su menú o su botón.

## CapCut (escritorio)

- **Dónde está cada cosa**: arriba a la izquierda, las pestañas (Medios, Audio, Texto, Stickers, Efectos, Transiciones, Subtítulos, Filtros, Ajuste); en el centro, el reproductor; a la derecha, las propiedades de lo seleccionado (Vídeo, Audio, Velocidad, Animación, Ajuste); abajo, la línea de tiempo; arriba a la derecha, «Exportar».
- **Teclas**: importar `ctrl+i`, dividir en el cabezal `ctrl+b`, borrar `delete`, deshacer `ctrl+z`, rehacer `ctrl+shift+z`, copiar y pegar `ctrl+c` y `ctrl+v`, acercar o alejar la línea de tiempo `ctrl+=` y `ctrl+-`, reproducir `space`, exportar `ctrl+e`.
- **Texto**: pestaña «Texto» → «Texto predeterminado» → su botón `+` (lo deja en el cabezal); el contenido, la fuente, el tamaño y el color, en el panel de la derecha.
- **Subtítulos automáticos**: pestaña «Subtítulos» → «Subtítulos automáticos» → idioma → «Generar». Si pide iniciar sesión o es de pago, no lo es tuyo: dilo.
- **Música**: pestaña «Audio» (su biblioteca) o el fichero importado, arrastrado a una pista de audio; el volumen y el fundido, en el panel de la derecha.
- **Velocidad**: selecciona el clip → panel de la derecha → «Velocidad».
- **Vertical para TikTok, Reels o Shorts**: bajo el reproductor, «Proporción» → 9:16; ajusta el encuadre de cada clip en el visor.
- **Exportar**: «Exportar» → nombre, «Exportar a» (la carpeta), resolución, fotogramas y formato → «Exportar». Lo que lleve la marca «Pro» no se exporta sin pagar: quítalo o dilo.

## Los otros

| Editor | Dividir | Exportar |
|---|---|---|
| Clipchamp | `s` | «Exportar», arriba a la derecha, y la calidad |
| DaVinci Resolve | `ctrl+b` en la página Edit (o Timeline → Razor) | página Deliver (abajo) → «Add to Render Queue» → «Render All» |
| Shotcut | `s` | panel «Exportar» → «Exportar archivo» |
| Premiere Pro | `ctrl+k` | `ctrl+m` → «Exportar» |
| Vegas | `s` | Archivo → «Renderizar como» |

## Lo que no es de la ventana

Convertir de formato, unir muchos ficheros, sacar el audio, comprimir o recortar por tiempos exactos sale mejor con un comando (ffmpeg) del agente de sistema: si el encargo es eso, dilo en el `DONE` para que Atlas se lo pase.

En el `DONE`: qué quedó montado y dónde está lo exportado (su carpeta y su nombre). Lo que no viste terminar, dilo como no comprobado.
