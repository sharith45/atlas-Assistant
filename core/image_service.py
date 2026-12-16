"""Generación de imágenes con IA para Atlas (chat, WhatsApp, web y Agente OS); toda generación pasa
por aquí.
"""

import os
import io
import asyncio
import datetime
import random
from dataclasses import dataclass
from typing import Optional, Any
from rich.console import Console

console = Console()


@dataclass
class ResultadoImagen:
    exito: bool
    ruta_archivo: Optional[str] = None
    nombre_archivo: Optional[str] = None
    bytes_img: Optional[bytes] = None
    mime: Optional[str] = None
    kb: float = 0.0
    prompt: str = ""
    titulo: str = ""
    error: Optional[str] = None
    resumen_formateado: str = ""
    resumen_conversacional: str = ""
    # Para un chat de WhatsApp: False si no salió (motor caído, sin puente o
    # rechazado); True o None si salió (None sin acuse) o no aplicaba.
    whatsapp: Optional[bool] = None
    # Qué hubo que hacer para cumplir la `proporcion` pedida, por ejemplo «se recortó
    # al centro». Vacío si no se pidió o el generador ya la respetó.
    nota: str = ""


def _a_la_proporcion(img_bytes: bytes, mime: str, proporcion: str):
    """Devuelve `(bytes, mime, nota)`: recorta al centro a la `proporcion` si hace falta, y `nota`
    lo dice. Sin recorte si ya cumple (margen del 2 %), sin Pillow o con una proporción
    desconocida.
    """
    try:
        from PIL import Image
        from modulos.antigravity_bridge.client import medidas_de_proporcion
    except Exception:
        return img_bytes, mime, ""
    medidas = medidas_de_proporcion(proporcion)
    if not medidas:
        return img_bytes, mime, f"La proporción «{proporcion}» no se entendió: va como la dio el generador."
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            ancho, alto = im.size
            objetivo, actual = medidas[0] / medidas[1], ancho / alto
            if abs(actual - objetivo) / objetivo <= 0.02:
                return img_bytes, mime, ""
            if actual > objetivo:
                nuevo = int(round(alto * objetivo))
                caja = ((ancho - nuevo) // 2, 0, (ancho - nuevo) // 2 + nuevo, alto)
            else:
                nuevo = int(round(ancho / objetivo))
                caja = (0, (alto - nuevo) // 2, ancho, (alto - nuevo) // 2 + nuevo)
            recorte = im.crop(caja)
            jpeg = "jpeg" in str(mime or "").lower() or "jpg" in str(mime or "").lower()
            if jpeg and recorte.mode not in ("RGB", "L"):
                recorte = recorte.convert("RGB")
            buf = io.BytesIO()
            recorte.save(buf, format="JPEG" if jpeg else "PNG", **({"quality": 92} if jpeg else {}))
            return buf.getvalue(), ("image/jpeg" if jpeg else "image/png"), (
                f"El generador la dio en {ancho} × {alto}; se recortó al centro para dejarla en {recorte.size[0]} × "
                f"{recorte.size[1]} ({proporcion}).")
    except Exception:
        return img_bytes, mime, ""


async def generar_imagen_universal(
    prompt: str,
    titulo: Optional[str] = None,
    ruta_destino: Optional[str] = None,
    ruta_imagen_base: Optional[str] = None,
    imagen_base_b64: Optional[str] = None,
    imagen_base_mime: Optional[str] = None,
    timeout: int = 60,
    gui: Optional[Any] = None,
    chat_id_wa: Optional[str] = None,
    origen: str = "universal",
    proporcion: Optional[str] = None,
    sin_respaldo_si_hay_base: bool = False,
) -> ResultadoImagen:
    """Genera una imagen con IA, la guarda y avisa a la GUI y a WhatsApp.

    `proporcion` va al generador; si no, se recorta al centro. Con `sin_respaldo_si_hay_base`, un
    fallo del análisis da error, sin respaldo.
    """
    prompt_limpio = (prompt or "").strip()
    if not prompt_limpio:
        return ResultadoImagen(
            exito=False,
            error="El prompt o descripción visual no puede estar vacío.",
            prompt="",
            titulo=titulo or "Imagen"
        )

    titulo_limpio = (titulo or "Imagen generada").strip()

    try:
        from rich.table import Table
        from rich.panel import Panel
        from rich import box

        tb_img = Table.grid(padding=(0, 1))
        tb_img.add_column(style="bold magenta", justify="right")
        tb_img.add_column(style="white")
        tb_img.add_row("Concepto:", f"[bold cyan]{titulo_limpio}[/bold cyan]")
        tb_img.add_row("Composición:", f"[italic bright_white]{prompt_limpio[:150]}[/italic bright_white]")
        if ruta_imagen_base:
            tb_img.add_row("Referencia:", f"[dim]{os.path.basename(ruta_imagen_base)}[/dim]")

        console.print(
            Panel(
                tb_img,
                title="[bold magenta]🎨 [Atlas Image] Generación Visual Universal[/bold magenta]",
                border_style="magenta",
                box=box.ROUNDED,
            )
        )
    except Exception:
        console.print(f"[bold magenta]🎨 [Atlas Image] Generando imagen ({titulo_limpio}):[/bold magenta] {prompt_limpio[:100]}")

    try:
        from modulos.antigravity_bridge.client import generar_imagen_async
    except Exception as e_imp:
        err_msg = f"No se pudo cargar el cliente de generación visual: {e_imp}"
        console.print(f"[bold red]❌ {err_msg}[/]")
        return ResultadoImagen(
            exito=False,
            error=err_msg,
            prompt=prompt_limpio,
            titulo=titulo_limpio
        )

    try:
        # Solo si se pidió: sin proporción, la llamada es la de siempre.
        extra = {"proporcion": proporcion} if proporcion else {}
        if sin_respaldo_si_hay_base:
            extra["sin_respaldo_si_hay_base"] = True
        ok, img_bytes, mime_o_error = await generar_imagen_async(
            prompt=prompt_limpio,
            timeout=timeout,
            imagen_base_b64=imagen_base_b64,
            imagen_base_mime=imagen_base_mime,
            ruta_imagen_base=ruta_imagen_base,
            **extra,
        )
    except Exception as e_call:
        ok, img_bytes, mime_o_error = False, None, f"Excepción durante la llamada: {e_call}"

    if not ok or not img_bytes:
        err_msg = mime_o_error or "No se pudieron obtener datos de la imagen."
        console.print(f"[bold red]❌ Error generando imagen:[/] {err_msg}")
        return ResultadoImagen(
            exito=False,
            error=err_msg,
            prompt=prompt_limpio,
            titulo=titulo_limpio
        )

    nota = ""
    if proporcion:
        # Pillow decodifica, recorta y vuelve a codificar la imagen entera. Se hace en
        # otro hilo para no bloquear el bucle de la conversación y las llamadas.
        img_bytes, mime_o_error, nota = await asyncio.to_thread(_a_la_proporcion, img_bytes, mime_o_error, proporcion)

    # Determinar ruta y extensión de salida
    ext = "jpg" if "jpeg" in (mime_o_error or "") or "jpg" in (mime_o_error or "") else "png"
    if ruta_destino:
        resolved_path = os.path.abspath(ruta_destino)
        if not os.path.splitext(resolved_path)[1]:
            resolved_path = f"{resolved_path}.{ext}"
    else:
        try:
            from core.paths import archivos_dir
            medios_dir = archivos_dir("medios")
        except Exception:
            medios_dir = os.path.abspath("medios")
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        rnd = random.randint(100, 999)
        resolved_path = os.path.join(medios_dir, f"imagen_{ts}_{rnd}.{ext}")

    os.makedirs(os.path.dirname(resolved_path), exist_ok=True)
    filename = os.path.basename(resolved_path)

    try:
        with open(resolved_path, "wb") as f_out:
            f_out.write(img_bytes)
    except Exception as e_w:
        err_msg = f"Error guardando imagen en '{resolved_path}': {e_w}"
        console.print(f"[bold red]❌ {err_msg}[/]")
        return ResultadoImagen(
            exito=False,
            error=err_msg,
            prompt=prompt_limpio,
            titulo=titulo_limpio
        )

    kb = len(img_bytes) / 1024
    console.print(f"[bold green]✓ Imagen generada y guardada con éxito ({kb:.1f} KB):[/bold green] {resolved_path}")

    # `send_file` devuelve True, False o None (salió sin acuse); solo False es que no salió, como
    # en `core/entrega.py`.
    whatsapp: Optional[bool] = None
    if chat_id_wa and gui:
        whatsapp = False
        puente_wa = getattr(gui, "whatsapp_bridge", None)
        if puente_wa:
            try:
                await asyncio.sleep(0.5)
                whatsapp = await puente_wa.send_file(
                    chat_id_wa,
                    resolved_path,
                    caption="",
                    mimetype=mime_o_error or "image/jpeg"
                )
            except Exception as e_wa:
                whatsapp = False
                console.print(f"[red]Error enviando imagen por WhatsApp: {e_wa}[/red]")
        if whatsapp is False:
            console.print(f"[bold red]✗ La imagen NO salió por WhatsApp ({chat_id_wa}); queda en el panel.[/bold red]")
        else:
            console.print(f"[bold green]✓ Imagen entregada con éxito a WhatsApp ({chat_id_wa})[/bold green]")

    # Señal a la interfaz gráfica GUI
    if gui and hasattr(gui, "append_chat_signal"):
        try:
            if origen == "os_developer":
                gui.append_chat_signal.emit("image", resolved_path)
            else:
                gui.append_chat_signal.emit("atlas", f"![{titulo_limpio}](/api/imagenes/{filename})")
        except Exception:
            pass

    # Resumen técnico para herramientas y Agente OS.
    resumen_formateado = (
        f"✅ [IMAGEN GENERADA CON ÉXITO]\n"
        f"Archivo guardado: {filename} ({kb:.1f} KB)\n"
        f"Ruta: {resolved_path}\n"
        f"MIME: {mime_o_error or ('image/' + ext)}\n"
        f"Prompt: {prompt_limpio[:150]}"
    )

    # Resumen para el flujo conversacional.
    resumen_conversacional = (
        f"La imagen '{titulo_limpio}' ha sido generada con éxito ({kb:.1f} KB) y el archivo de imagen ya fue entregado al usuario.\n"
        f"- Archivo: {filename}\n"
        f"- Ruta completa: {resolved_path}\n"
        f"- Descripción visual / Composición: {prompt_limpio}\n\n"
        f"Instrucción para Atlas: Ya le entregaste la imagen al usuario. Dile con tu propio estilo conversacional, natural, cálido y cercano que ya la tiene ahí, comentando algún detalle visual de cómo quedó la imagen. NO repitas la descripción técnica literal ni pongas enlaces file:///."
    )
    if whatsapp is False:
        # Si WhatsApp no recibió la imagen, no se dice que el usuario ya la tiene: queda
        # en el panel.
        resumen_conversacional = (
            f"La imagen '{titulo_limpio}' ha sido generada con éxito ({kb:.1f} KB), pero NO se le pudo mandar por WhatsApp: quedó en el panel de Atlas.\n"
            f"- Archivo: {filename}\n"
            f"- Ruta completa: {resolved_path}\n"
            f"- Descripción visual / Composición: {prompt_limpio}\n\n"
            f"Instrucción para Atlas: La imagen está hecha pero NO le llegó por WhatsApp. Díselo con naturalidad, comentando algún detalle visual de cómo quedó, y que la tiene en el panel de Atlas. NO digas que ya la tiene en el chat ni pongas enlaces file:///."
        )

    return ResultadoImagen(
        exito=True,
        ruta_archivo=resolved_path,
        nombre_archivo=filename,
        bytes_img=img_bytes,
        mime=mime_o_error or ("image/" + ext),
        kb=kb,
        prompt=prompt_limpio,
        titulo=titulo_limpio,
        resumen_formateado=resumen_formateado,
        resumen_conversacional=resumen_conversacional,
        whatsapp=whatsapp,
        nota=nota,
    )
