# -*- coding: utf-8 -*-
"""Agente de escritorio: una ventana a la vez, con sus elementos numerados.

El foco es del usuario: se actúa sin quitárselo o se pregunta antes.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import ntpath
import os
import re
import struct
import time
import unicodedata
from collections import Counter
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from escritorio import canal_web, motor, oficina

# Impiden que Chromium duerma la ventana tapada; sin ellas, el primer evento de ratón
# sobre ella puede tardar varios segundos.
BANDERAS_DEL_CANAL = ("--disable-backgrounding-occluded-windows --disable-renderer-backgrounding "
                      "--disable-features=CalculateNativeWinOcclusion")

# Nunca se abre ni reabre un navegador con canal de DevTools: daría acceso a la sesión del usuario.
# Sus ventanas se manejan por accesibilidad.
NAVEGADORES = frozenset({"chrome", "msedge", "brave", "firefox", "opera", "opera_gx", "vivaldi", "chromium", "iexplore",
                         "arc", "thorium", "librewolf", "waterfox", "tor", "zen", "safari", "browser", "duckduckgo"})

# Si el id no es ya la ruta del ejecutable, se mira su acceso directo, que solo vale sin
# argumentos.
_GUION_DEL_EJECUTABLE = r"""[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$id = __ID__; $n = __NOMBRE__; $exe = ''
if ($id -match '^[A-Za-z]:\\.+\.exe$' -and (Test-Path -LiteralPath $id -PathType Leaf)) { $exe = $id }
else {
  $carpetas = @((Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'), (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs')) | Where-Object { Test-Path -LiteralPath $_ }
  $l = Get-ChildItem -LiteralPath $carpetas -Recurse -Filter '*.lnk' -ErrorAction SilentlyContinue | Where-Object { $_.BaseName -eq $n } | Select-Object -First 1
  if ($l) { try { $s = (New-Object -ComObject WScript.Shell).CreateShortcut($l.FullName); if ($s.TargetPath -match '\.exe$' -and -not $s.Arguments -and (Test-Path -LiteralPath $s.TargetPath -PathType Leaf)) { $exe = $s.TargetPath } } catch {} }
}
$cr = 0
if ($exe) { $d = Split-Path -Parent $exe; foreach ($m in @('libcef.dll', 'chrome_elf.dll', 'chrome_100_percent.pak', 'resources\app.asar', 'resources\app')) { if (Test-Path -LiteralPath (Join-Path $d $m)) { $cr = 1 } } }
$p = 0; try { $t = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, 0); $t.Start(); $p = $t.LocalEndpoint.Port; $t.Stop() } catch {}
'ATLAS_EXE|' + $cr + '|' + $p + '|' + $exe"""


def guion_del_ejecutable(appid: str, nombre: str) -> str:
    """El guion que dice qué ejecutable abre esa entrada del menú Inicio: `ATLAS_EXE|<chromium 0/1>|<puerto>|<ruta>`."""
    def citar(valor):
        limpio = "".join(c for c in str(valor or "") if c.isprintable())[:400]
        return "'" + limpio.replace("'", "''") + "'"
    return _GUION_DEL_EJECUTABLE.replace("__ID__", citar(appid)).replace("__NOMBRE__", citar(nombre))


def leer_ejecutable(salida) -> dict:
    """Lo que contestó ese guion: `{"exe", "chromium", "puerto"}` (vacío si no contestó)."""
    hallado = re.search(r"ATLAS_EXE\|([01])\|(\d+)\|([^\r\n]*)", str(salida or ""))
    if not hallado:
        return {}
    return {"chromium": hallado.group(1) == "1", "puerto": int(hallado.group(2)), "exe": hallado.group(3).strip()}


# Permisos «siempre» del usuario, por PC y programa: clave «<node_id o local>|<programa>», válida
# solo mientras vive el proceso de Atlas.
_SIEMPRE: set = set()

# Entradas del menú Inicio que no son Chromium, por PC y `appid`; dura lo que el proceso. Evita
# repetir el guion de PowerShell, que es lento.
_NO_CHROMIUM: Dict[str, float] = {}
# Desde Inicio, Word y PowerPoint no admiten COM: por su ejecutable (`EN_BLANCO_AL_ABRIR`) abren un
# documento en blanco. Excel no tiene esa opción.
EN_BLANCO_AL_ABRIR = {"winword.exe": "/w", "powerpnt.exe": "/B"}
# Con `vigilar`, si la ventana de Office de Atlas se pone delante sola, se devuelve el foco al
# usuario. Otras de ese Office no se tocan.
VIGIA_EN_OFFICE = True

_TOPE_LINEAS = 300
_TOPE_CARACTERES = 13000
_ROLES_DE_TEXTO = frozenset({"statictext", "text", "label", "heading", "status", "paragraph", "tooltip", "alert"})
_ENVOLTORIOS = frozenset({"group", "generic", "unknown", "pane", "panel", "custom", "window", "image", "separator",
                          "titlebar", "scrollbar", "thumb"})
_ESQUEMAS_FUERA = frozenset({"file", "javascript", "data", "vbscript", "shell", "ms-msdt", "search-ms",
                             "ms-officecmd", "cmd", "powershell"})
_ACCIONES_DEL_MOTOR = ("click", "double-click", "right-click", "set-value", "clear", "select", "press", "scroll",
                       "expand", "menu", "toggle", "check", "uncheck")
# Acciones de accesibilidad que cuentan como clic. Un elemento que no anuncia ninguna va con el
# ratón de verdad.
_SE_PULSAN = frozenset({"click", "press", "invoke", "toggle", "select", "expand", "collapse", "showmenu"})
# Si un interruptor no cambia con el clic de accesibilidad y la ventana muestra marcas, se pulsa
# con el ratón. Nunca en una casilla.
_INTERRUPTORES = frozenset({"switch", "radiobutton", "togglebutton"})
_MARCAS_DE_ESTADO = frozenset({"selected", "checked", "pressed", "on", "toggled", "mixed"})
# Tras el clic de accesibilidad se mira el propio elemento (`_quedo_elegido`), no la ventana: otra
# marca pudo cambiar antes.
_SE_ELIGEN = frozenset({"option", "listitem", "tab", "menuitemradio", "menuitemcheckbox"})
#: Los que, ya marcados, se desmarcan al pulsarlos: marcados antes y después es que no cambió (como un interruptor).
_SE_ALTERNAN = frozenset({"menuitemcheckbox"})
# Si el clic no cambia nada, el elemento se ve y no molesta al usuario, se repite con el ratón. No
# en alternables, casillas ni `listitem`.
_AL_RATON_SI_NADA_CAMBIA = (_SE_ELIGEN - _SE_ALTERNAN) - {"listitem"}
# Un inicio fuera de la superficie se lleva MARGEN_DE_LA_SUPERFICIE milésimas dentro del borde; el
# final tiene TOLERANCIA_DEL_FINAL de holgura.
SUPERFICIE_MINIMA, SUPERFICIE_MAXIMA = 0.15, 0.9
MARGEN_DE_LA_SUPERFICIE, TOLERANCIA_DEL_FINAL = 4, 4
# Mide la hoja dentro de la superficie: la lista da el área de trabajo entera, no la hoja. Una
# página oscura sobre mesa clara no cuenta.
HOJA_UMBRAL, HOJA_ANILLO, HOJA_MESA_UNIFORME = 3, 4, 0.5
HOJA_PARTE_MINIMA, HOJA_LLENA, HOJA_LO_QUE_HAY = 0.10, 0.9, 0.6
HOJA_SOMBRA_MAXIMA, HOJA_SOMBRA_TONO = 6, 24
HOJA_LADOS_MAXIMOS = 2
# Espera SU_PAUSA_MS sin entrada del usuario (tope TOPE_DE_SU_PAUSA_MS) antes de poner delante una
# ventana; si no para, la orden no se hace.
ESPERAR_SU_PAUSA = True
SU_PAUSA_MS, TOPE_DE_SU_PAUSA_MS = 1500, 20000
# Para cortar (`SuyaConElla`), su entrada debe ser posterior a la última acción de Atlas y de hace
# menos de TECLEA_AHORA_MS.
TECLEA_AHORA_MS = 2 * SU_PAUSA_MS
# Roles donde escribir añade al final (documento) en vez de sustituir (campo de una línea).
_DE_VARIAS_LINEAS = frozenset({"document", "textarea"})
# Reconoce la respuesta de Office al guardar o exportar. Va anclada a la frase entera, para que un
# texto del documento no dé una ruta falsa.
_GUARDADO_EN = re.compile(r"^(?:Libro|Documento|Presentación) (?:guardad[oa]|exportad[oa] a PDF) en (.+?)\.\s*$")
# Ruta de disco de la PC. Un documento de OneDrive o SharePoint devuelve una dirección https, que
# no se puede traer.
_RUTA_DE_DISCO = re.compile(r"^(?:[A-Za-z]:\\|\\\\)")
# Scripts e instaladores no se abren aquí aunque se dé su ruta: los lleva el agente de sistema, con
# perímetro y consola.
_NO_SE_ABREN = frozenset({".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta",
                          ".scr", ".reg", ".msi", ".msp", ".com", ".pif", ".cpl", ".jar", ".py", ".pyw", ".sh"})
_SE_PREGUNTAN = frozenset({".exe", ".lnk", ".url", ".appref-ms"})
_VK_DE_MODIFICADOR = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "mayus": 0x10, "mayús": 0x10, "alt": 0x12,
                      "win": 0x5B, "cmd": 0x5B, "meta": 0x5B}
# Modificadores de clic (Ctrl, Mayús, Alt) con su código de Windows, su bit en CDP y su nombre. La
# tecla Windows no lo es.
_MODIFICADORES_DEL_CLIC = {"ctrl": (0x11, 2, "Ctrl"), "control": (0x11, 2, "Ctrl"), "shift": (0x10, 8, "Mayús"),
                           "mayus": (0x10, 8, "Mayús"), "mayús": (0x10, 8, "Mayús"), "alt": (0x12, 1, "Alt")}
_NOMBRE_DEL_MODIFICADOR = {vk: nombre for vk, _bit, nombre in _MODIFICADORES_DEL_CLIC.values()}
# Por mensajes, Chromium podría no tomar el modificador de un clic en una ventana con página: hasta
# verificarlo, va por el camino físico.
MODS_POR_MENSAJES = False
# Pulsado (`seconds` de CLICK y RIGHT_CLICK) y arrastre (`seconds` de DRAG), en ms.
PULSADO_MINIMO_MS, PULSADO_MAXIMO_MS = 100, 10000
ARRASTRE_MINIMO_MS, ARRASTRE_MAXIMO_MS = 200, 10000
# Si el usuario usa la PC, el botón se mantiene 300 ms como mucho y un arrastre 600 ms: con el
# botón abajo arrastraría lo que hay debajo.
PULSADO_CON_EL_DELANTE_MS, TRAYECTO_CON_EL_DELANTE_MS = 300, 600
# Sin BLOQUEAR_SI_LA_USA se actúa al acabar la cuenta (AVISO_MS). Con él espera AVISO_QUIETO_MS sin
# entrada (tope AVISO_MAXIMO_MS); si no, no actúa.
BLOQUEAR_SI_LA_USA = False
AVISO_MS, AVISO_QUIETO_MS, AVISO_MAXIMO_MS = 3000, 1200, 8000
AVISO_PLAZO_EXTRA_S = 8.0
# Un latido cada DESPIERTA_CADA_S impide la suspensión. Con DESPIERTA_CON_PANTALLA la pantalla
# tampoco se apaga.
DESPIERTA_CON_PANTALLA = False
DESPIERTA_CADA_S, DESPIERTA_SEGUNDOS, DESPIERTA_TOPE_MIN = 120.0, 300, 75
# Modos de permisos en que se mira pero no se maneja nada.
# Los usan `_autorizar` y `_su_teclado_un_rato`.
_MODOS_SOLO_LECTURA = ("plan", "solo_lectura", "readonly", "read_only")
# `value` de un DRAG que mueve la vista sin pulsar nada (la cámara de un juego).
# Lo usan `_arrastrar` y `clic_en_llano`.
_MOVER_LA_VISTA = ("look", "mirar", "vista", "camara", "camera")
# `value` de un DRAG del Explorador que lleva lo seleccionado.
_LO_SELECCIONADO = ("seleccion", "seleccionado", "seleccionados", "loseleccionado", "selection")
# Botones de la barra de título.
# Una ventana que solo trae estos no muestra su contenido.
_DEL_MARCO = frozenset({"minimizar", "maximizar", "restaurar", "cerrar", "sistema", "minimize", "maximize", "restore",
                        "close", "system"})
# Rótulo que separa, en una ventana de Office, el documento (leído por dentro)
# de su cinta y sus diálogos.
_POR_FUERA_EN_OFFICE = ("LA VENTANA POR FUERA (su cinta y sus diálogos; el documento NO se escribe por aquí, sino con "
                        "OFFICE):\n")
# Respuesta de `ver(solo_documento=True)` si reusa la ventana por fuera sin releerla.
# Así `oficina()` sabe que esa vista no es de una lectura real.
_FUERA_SIN_RELEER = "Documento leído por dentro; la ventana por fuera no cambió."
_FALLOS_DEL_FISICO = {
    "sin_ventana": ("esa ventana ya no está a la vista (se cerró, se fue a la bandeja o su programa se está "
                    "reiniciando): OPEN_APP con el nombre del programa la trae de vuelta, y WINDOWS te enseña las que hay"),
    "no_se_puso_delante": ("Windows no dejó poner esa ventana delante (pasa con los programas que corren como "
                           "administrador): no se puede manejar con el ratón ni el teclado. Díselo al usuario"),
    "perdio_el_foco": ("el usuario cambió de ventana (u otro programa se puso delante) a mitad de la acción y se paró "
                       "para no escribir donde no era. Mira la ventana antes de repetir"),
    "fuera_de_la_ventana": ("ese punto ya no cae en la ventana (otra la tapa justo ahí, o esa parte queda fuera de la "
                            "pantalla) y no se pulsó, para no pulsar en la de otro. Mira la ventana antes de repetir"),
    "cambio_de_tamano": ("la ventana cambió de tamaño a mitad de la acción y se paró: lo leído ya no valía. Mira cómo "
                         "quedó antes de seguir"),
    # Paso `campo` del ayudante: ver `Escritorio._escribir_en_su_foco`
    # y `Escritorio._escribir_en`.
    "sin_campo_con_foco": ("al ponerla delante, lo que tenía el foco no era un campo de texto (una lista de ficheros, un "
                           "botón) o no era el campo que se pedía, y no se tecleó nada, para no escribir en otro sitio"),
    # Un diálogo modal bloquea la ventana; lo contesta también un KEY o un TYPE sin `target`. Ver
    # `TapadoPorSuDialogo`.
    "dialogo_delante": ("ese programa tiene abierto un diálogo (un «Guardar como», un aviso) que bloquea la ventana, y lo "
                        "que ibas a hacer no iba a un campo de ese diálogo (las teclas habrían caído en él): no se hizo "
                        "nada. Atiende antes ese diálogo (búscalo en la lista o con WINDOWS)"),
    # Frases de la respuesta del aviso de pantalla.
    # Viven en motor.py, una sola vez.
    **motor._ESC_POR_EL_AVISO,
}
# La ventana cambió entre leerla y actuar y no se pudo actuar con seguridad.
# No se tocó nada; la ventana ya está releída.
_NO_ANCLADA = {
    "cambio_de_tamano": ("la ventana está cambiando de tamaño o de sitio ahora mismo (él la está moviendo) y no se pulsó "
                         "nada. Ya está releída: WAIT 1 y repite con la lista de este turno"),
    "se_mueve": ("la ventana se está moviendo ahora mismo (él la está arrastrando) y no se pulsó nada. Ya está releída: "
                 "WAIT 1 y repite con la lista de este turno"),
    "ya_no_esta": ("la ventana cambió de tamaño y ese elemento ya no está donde estaba (o ya no se ve), así que no se "
                   "pulsó nada. Ya está releída: elige de nuevo en la lista de este turno"),
}
# Orden al ayudante sin confirmar: pudo hacerse; no se repite
# por otro camino (`_con_ancla`, `_por_mensajes`, `_fisico`, `_escribir_sin_pisar`).
_PUEDE_QUE_SE_HICIERA = ("La orden no llegó a su PC o su respuesta no volvió: puede que se hiciera. Mira la ventana antes "
                         "de repetir nada.")
# Sin respuesta del ayudante a `Escritorio._fisico`: puede que se hiciera.
# Quien llama no la da por fallida (`Escritorio._escribir_en_su_foco`).
_NO_CONTESTO_EL_AYUDANTE = ("El ayudante de la PC no contestó, así que no sé si llegó a hacerse: mira la ventana antes de "
                            "repetir nada.")


def _al_ayudante(paso: dict, con_caja: bool) -> dict:
    """Un paso tal como viaja al ayudante, sin las claves que empiezan por `_`. En `al_dialogo` el
    punto lleva su `caja` (x, y, ancho, alto), tomada del `_de` vigente, para comprobar que es
    ese campo.
    """
    limpio = {k: x for k, x in paso.items() if not k.startswith("_")}
    de = paso.get("_de")
    if con_caja and isinstance(de, dict):
        try:
            limpio["caja"] = [int(round(float(de[k]))) for k in ("x", "y", "w", "h")]
        except (KeyError, TypeError, ValueError):
            pass
    return limpio


# Roles en los que se puede escribir.
# Elegir mal el campo es escribir en otro programa.
_CAMPOS_DE_TEXTO = frozenset({"textfield", "textarea", "searchfield", "richedit", "edit"})
# Los mismos roles, tal como los nombra el canal directo (páginas de Chromium).
_CAMPOS_WEB = frozenset({"textbox", "searchbox", "combobox", "textarea", "textfield", "input", "spinbutton"})
# Nombre de cada rol para el usuario al pedirle permiso.
# Por WhatsApp no se lee «textfield».
_ROL_PARA_EL_USUARIO = {
    "textfield": "el campo de texto", "textarea": "el cuadro de texto", "searchfield": "el buscador",
    "combobox": "el desplegable", "button": "el botón", "menubutton": "el botón de menú", "checkbox": "la casilla",
    "radiobutton": "la opción", "switch": "el interruptor", "link": "el enlace", "menuitem": "la opción de menú",
    "tab": "la pestaña", "listitem": "el elemento", "treeitem": "el elemento", "row": "la fila", "cell": "la celda",
    "slider": "el deslizador", "document": "el documento", "image": "la imagen",
}
# Título de la página del panel de Atlas (`web/panel.html`), en texto plano.
# Lo que cuelga de ella es el chat con el usuario: el agente no lo maneja.
_PANEL_DE_ATLAS = "atlashyperdimensionalorb"
# Texto con que empieza el aviso al agente cuando la ventana murió y su programa
# sigue en otra (`_seguir_al_programa`).
_SIGUE_EN_OTRA = "La ventana anterior ya no está"
# Aviso de que no se tomó la captura para no tapar su ventana. No afirma que use la PC: sin teclado
# ni ratón puede estar viendo un vídeo.
_MIRADA_TAPADA = ("(No te llega la foto de cómo quedó: su ventana está tapada por otra, y una foto que nadie pidió no "
                  "la pone encima de lo que él tiene delante. Comprueba el resultado en la lista; no la pidas por otro "
                  "camino.)")
# Imágenes de `fotos` por turno (`FOTOS_AL_MODELO`): tres hojas de miniaturas
# o tres páginas. Solo se envían si se piden con `fotos` o antes del DONE.
FOTOS_AL_MODELO = 3
# Clics de Office sin cambio en el documento: portada, «Habilitar edición»,
# «Aceptar», «No guardar» o X. Contarlos daría editado un doc solo leído.
_CLICS_QUE_NO_CAMBIAN = frozenset({
    "habilitaredicion", "enableediting", "aceptar", "ok", "cancelar", "cancel", "noguardar", "dontsave", "guardar",
    "save", "cerrar", "close", "minimizar", "minimize", "maximizar", "maximize", "restaurar", "restore",
    "restaurarabajo", "restoredown", "si", "yes", "no", "archivo", "file"}) | oficina.EN_BLANCO
# Por clase: la pestaña de una hoja de Excel o de la cinta solo muestra otra cosa;
# la barra de título, nada.
_ROLES_QUE_NO_CAMBIAN = frozenset({"tab", "tabitem", "titlebar"})
# Máximo de caracteres que se copian de un texto de una vez; lo demás va con `desde`.
# En hojas lo acota el ayudante de Office por peso (`XlCrudo`).
TOPE_DE_COPIA = 200000
# Valores de `modo` de TYPE y PASTE, con sus alias,
# y cómo se les dice al ayudante (sin la eñe).
_MODOS = {"reemplazar": "reemplazar", "sustituir": "reemplazar", "replace": "reemplazar", "añadir": "añadir",
          "anadir": "añadir", "agregar": "añadir", "alfinal": "añadir", "append": "añadir", "insertar": "insertar",
          "insert": "insertar", "cursor": "insertar", "enelcursor": "insertar", "cambiar": "cambiar", "change": "cambiar"}
_MODO_DEL_AYUDANTE = {"añadir": "anadir", "insertar": "insertar", "cambiar": "cambiar"}
# Si el usuario escribe en una celda, un «ocupado» de Office en un libro ajeno
# se reintenta tras ESPERAS_SI_OCUPADO (s), sin turno del modelo.
ESPERAS_SI_OCUPADO = (10.0, 20.0, 40.0)
# Tope de espera en segundos: `seconds` o QUIETA_TOPE_POR_DEFECTO,
# acotado entre QUIETA_TOPE_MINIMO y QUIETA_TOPE_MAXIMO.
QUIETA_TOPE_POR_DEFECTO = 90.0
QUIETA_TOPE_MINIMO = 10.0
QUIETA_TOPE_MAXIMO = 90.0
#: Lo menos que se espera entre una comparación y la siguiente (s); si la última lectura o foto tardó más, eso.
QUIETA_PASO = 5.0
#: Comparaciones iguales SEGUIDAS para darla por quieta.
QUIETA_IGUALES = 2
# Segundos sin cambiar para darla por quieta (QUIETA_SIN_CAMBIOS).
# Dos comparaciones iguales no bastan: la ventana puede parar y volver a cambiar.
QUIETA_SIN_CAMBIOS = 40.0
#: Lo que acompaña a «lleva N s sin cambiar»: que no cambie no es que haya terminado.
_QUIETA_NO_ES_TERMINAR = ("Que no cambie no quiere decir que haya terminado: antes de darlo por hecho, mira si la "
                          "ventana aún dice que sigue trabajando (respondiendo, «En ejecución», un botón de detener).")
# Un píxel cuenta si cambia más de UMBRAL_DEL_PIXEL (0 a 255).
# Con menos de CAMBIO_MINIMO (fracción) la foto «quedó igual».
ANCHO_PARA_COMPARAR = 192
UMBRAL_DEL_PIXEL = 24
CAMBIO_MINIMO = 0.005
# Una lista con texto vivo (un chat, un reloj) no llena el resumen: lo sobrante va en «y N más»
# y los cambios solo de cifras, en una línea.
CAMBIO_POR_CLASE = 4
TOPE_DEL_CAMBIO = 600
# Máximo de parejas de líneas iguales que se alinean (ALINEAR_HASTA, ver `_tramos`).
# Con más, lo distinto va en un tramo y las iguales se dicen todas.
ALINEAR_HASTA = 4000
# Hasta NUMEROS_EN_LA_FOTO cajas de NUMEROS_AREA_MINIMA px² a NUMEROS_AREA_MAXIMA
# (fracción de la imagen); con menos de NUMEROS_MINIMOS, sin números.
NUMEROS_EN_LA_FOTO = 60
NUMEROS_AREA_MINIMA = 36
NUMEROS_AREA_MAXIMA = 0.35
NUMEROS_MINIMOS = 3
# Borde extra (px) que la caja de una ventana clásica añade a su captura.
# Si la diferencia pasa de BORDE_MAXIMO_DE_LA_CAJA, no se ponen números.
BORDE_MAXIMO_DE_LA_CAJA = 20
# Los números usan la lista leída tras la foto, solo si sigue igual.
# Si la lectura tardó más de LECTURA_PARA_NUMEROS_S, la foto va sin números.
LECTURA_PARA_NUMEROS_S = 3.0
_AMARILLO_DE_LOS_NUMEROS = "#FFD400"
# Sufijo del rótulo de `captura` cuando la foto lleva números. El revisor de diseño
# recibe la imagen limpia y el rótulo sin él.
_CON_LOS_NUMEROS = " con los números de su lista encima"
# Zoom sobre una zona (0 a 1000): ZONA_MINIMA es su tamaño mínimo;
# ZONA_AUMENTO_MAXIMO, el máximo aumento; ZONA_LADO, el lado mayor del recorte (px).
ZONA_MINIMA = 30
# Tras una imagen que no es la foto de una ventana (`tipo` de `Escritorio._pendiente`),
# una `zona` se rechaza, con el motivo de _NO_ES_DE_LA_VENTANA.
_NO_ES_DE_LA_VENTANA = {"pantalla": "la de la pantalla entera", "paginas": "la de las páginas del documento",
                        "imagen": "la imagen que creaste"}
ZONA_AUMENTO_MAXIMO = 4.0
ZONA_LADO = 1600


def _modo_de(valor) -> Tuple[Optional[str], str]:
    """Devuelve `(modo, "")` con lo que mandó el modelo (None si no dijo ninguno),
    o `(None, motivo)` si no es uno de los cuatro.
    """
    if valor in (None, ""):
        return None, ""
    modo = _MODOS.get(_llano(valor))
    if not modo:
        return None, (f"El `modo` «{_linea(valor, 30)}» no existe: reemplazar (lo sustituye), añadir (al final), insertar "
                      f"(donde está su cursor) o cambiar (solo el trozo de `buscar`).")
    return modo, ""


def _separador(antes: str, nuevo: str, varias: bool) -> str:
    """Separador entre lo escrito y lo nuevo: salto en cuadros de varias líneas,
    espacio en los de una; nada si ya lo hay.
    """
    if not antes or not nuevo or antes[-1].isspace() or nuevo[0].isspace():
        return ""
    return "\n" if varias else " "


def _rango_hasta_la_fila(rango: str, fila) -> str:
    """Rango copiado de una hoja que no cupo entera, acabado en `fila` («Hoja1!A1:F20000» con 9000
    da «Hoja1!A1:F9000»). "" si no se entiende: PASTE pega sin `copiar_de`.
    """
    hallado = re.fullmatch(r"(.*!)?(\$?[A-Za-z]{1,3}\$?\d{1,7}):(\$?[A-Za-z]{1,3})\$?\d{1,7}", str(rango or "").strip())
    try:
        fila = int(fila)
    except (TypeError, ValueError):
        return ""
    return f"{hallado.group(1) or ''}{hallado.group(2)}:{hallado.group(3)}{fila}" if hallado and fila > 0 else ""


def _numeros_en_llano(numeros: list) -> str:
    """«1-12», «2, 3 y 5», «1-3 y 7»: los números seguidos, como un tramo."""
    tramos, desde = [], None
    for n, actual in enumerate(numeros):
        desde = actual if desde is None else desde
        if n + 1 < len(numeros) and numeros[n + 1] == actual + 1:
            continue
        tramos.append(str(actual) if desde == actual else f"{desde}-{actual}")
        desde = None
    return ", ".join(tramos[:-1]) + (" y " if len(tramos) > 1 else "") + (tramos[-1] if tramos else "")


def que_se_ve_en_las_fotos(imagenes: list, total: int, de_diapositivas: bool) -> Tuple[list, list]:
    """`(rótulo, números que se ven)` de las fotos de un documento, según su nombre
    (`_h3-9.jpg`: miniaturas de la 3 a la 9; `_p4.jpg`: la 4 a tamaño grande).
    Otro nombre deja rótulo vacío y sin números.
    """
    una, varias = ("diapositiva", "diapositivas") if de_diapositivas else ("página", "páginas")
    rotulos, vistos = [], set()
    for ruta in imagenes:
        nombre = ntpath.basename(str(ruta).replace("/", "\\"))
        hoja = re.search(r"_h(\d+)-(\d+)\.jpe?g$", nombre, re.I)
        suelta = re.search(r"_p(\d+)\.jpe?g$", nombre, re.I)
        if hoja:
            desde, hasta = int(hoja.group(1)), int(hoja.group(2))
            vistos.update(range(desde, hasta + 1))
            rotulos.append(f"las {varias} {desde}-{hasta} de {total}, en miniatura" if hasta > desde
                           else f"la {una} {desde} de {total}, en miniatura")
        elif suelta:
            vistos.add(int(suelta.group(1)))
            rotulos.append(f"la {una} {suelta.group(1)} de {total}, a tamaño grande")
        else:
            rotulos.append("")
    return rotulos, sorted(vistos)


def teclas_fisicas(combinacion) -> Optional[list]:
    """Códigos de tecla de Windows de `ctrl+s`, `enter`, `w+d`…, en orden de pulsación; None si no
    se entiende. A diferencia del canal web, cualquier tecla puede ir con cualquier otra.
    """
    partes = [p.strip().lower() for p in str(combinacion or "").replace(" ", "").split("+") if p.strip()]
    if not partes or len(partes) > 4:
        return None
    codigos = []
    for parte in partes:
        parte = canal_web._ALIAS.get(parte, parte)
        if parte in _VK_DE_MODIFICADOR:
            codigos.append(_VK_DE_MODIFICADOR[parte])
        elif parte in canal_web.TECLAS:
            codigos.append(int(canal_web.TECLAS[parte]["vk"]))
        elif len(parte) == 1 and parte.isascii() and parte.isalnum():
            codigos.append(ord(parte.upper()))
        else:
            return None
    return codigos


def no_es_una_tecla(combinacion: str, ejemplos: str) -> str:
    """Error de KEY para algo que no es una tecla. Si parece texto (sin `+`, de más de una letra),
    la orden es TYPE: sin `target`, escribe donde está el foco.
    """
    frase = f"No entiendo la tecla «{combinacion}». Ejemplos: {ejemplos}."
    if "+" not in combinacion and len(combinacion) > 1:
        frase += (" Si es un TEXTO para escribir, eso es TYPE con el texto en `value`: sin `target`, se escribe con el "
                  "teclado en lo que tiene el foco ahora (el cuadro de renombrar del Explorador, el campo de un diálogo).")
    return frase


def _modificadores(valor) -> Tuple[list, int, str]:
    """Lee `modificadores` de un clic o arrastre: `(códigos de Windows en orden de pulsación,
    bits de CDP, error)`. Sin nada, `([], 0, "")`; lo que no se entienda da error.
    """
    if valor in (None, "", False):
        return [], 0, ""
    if isinstance(valor, (list, tuple)):  # ["ctrl", "shift"]: también llega así de otros modelos.
        valor = "+".join(str(v) for v in valor)
    vks, bits = [], 0
    for parte in [p for p in re.split(r"[+,\s]+", str(valor).strip().lower()) if p]:
        if parte in ("win", "windows", "cmd", "meta", "super"):
            return [], 0, "Con `modificadores` no va la tecla de Windows: solo ctrl, shift o alt."
        tecla = _MODIFICADORES_DEL_CLIC.get(parte)
        if tecla is None:
            return [], 0, (f"`modificadores` «{_linea(valor, 30)}» no se entiende: van ctrl, shift o alt, o dos "
                           f"juntas como ctrl+shift.")
        if tecla[0] not in vks:
            vks.append(tecla[0])
            bits |= tecla[1]
    return vks, bits, ""


def modificadores_en_llano(valor) -> str:
    """Nombre en llano de los modificadores («Ctrl», «Ctrl+Mayús»…); "" si no hay o no se entienden.
    """
    vks, _bits, error = _modificadores(valor)
    return "" if error else "+".join(_NOMBRE_DEL_MODIFICADOR[v] for v in vks)


def _milisegundos(segundos, minimo: int, maximo: int) -> Optional[int]:
    """Convierte `seconds` de un clic o arrastre a ms, acotado entre `minimo` y `maximo`;
    None si no viene o no es mayor que 0.
    """
    if segundos in (None, "") or isinstance(segundos, bool):
        return None
    try:
        valor = float(str(segundos).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if valor != valor or valor <= 0:  # también rechaza NaN
        return None
    return int(round(min(max(valor * 1000.0, float(minimo)), float(maximo))))


def _segundos_en_llano(ms) -> str:
    """2000 → «2 s», 1500 → «1,5 s»."""
    return f"{round(int(ms) / 1000.0, 1):g}".replace(".", ",") + " s"


def clic_en_llano(comando: str, mods=None, segundos=None, valor=None) -> str:
    """Descripción en llano de un clic con `modificadores` o `seconds`, p. ej. «Ctrl+clic»;
    "" si no lleva ninguno.

    Con `valor` de mover la vista (`value: "look"` de un DRAG) no se añaden teclas.
    """
    teclas = "" if comando == "DRAG" and _llano(valor) in _MOVER_LA_VISTA else modificadores_en_llano(mods)
    if comando == "DRAG":
        ms = _milisegundos(segundos, ARRASTRE_MINIMO_MS, ARRASTRE_MAXIMO_MS)
        if not teclas and not ms:
            return ""
        return "arrastrar" + (f" con {teclas}" if teclas else "") + (f" en {_segundos_en_llano(ms)}" if ms else "")
    ms = (_milisegundos(segundos, PULSADO_MINIMO_MS, PULSADO_MAXIMO_MS) if comando in ("CLICK", "RIGHT_CLICK")
          else None)
    if ms:
        return (("mantener el botón derecho" if comando == "RIGHT_CLICK" else "mantener pulsado")
                + (f" con {teclas}" if teclas else "") + f" {_segundos_en_llano(ms)}")
    if teclas and comando in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK"):
        return teclas + {"CLICK": "+clic", "DOUBLE_CLICK": "+doble clic", "RIGHT_CLICK": "+clic derecho"}[comando]
    return ""


def _verbo_del_clic(modo: str, mods: str = "", pulsado: Optional[int] = None, en_punto: bool = False) -> str:
    """Texto de la acción de un clic para el permiso y el resultado («pulsar con Ctrl», «mantener
    pulsado 2 s»). Con `en_punto` no hay preposición: va «en el punto (x, y)».
    """
    con = f" con {mods}" if mods else ""
    if pulsado and modo != "doble":
        verbo = (f"mantener el botón derecho{con} {_segundos_en_llano(pulsado)}" if modo == "derecho"
                 else f"mantener pulsado{con} {_segundos_en_llano(pulsado)}")
        return verbo + ("" if en_punto or modo != "derecho" else " en")
    verbo = {"clic": f"pulsar{con}", "doble": f"hacer doble clic{con}", "derecho": f"abrir{con} el menú contextual"}[modo]
    return verbo + ("" if en_punto else {"clic": "", "doble": " en", "derecho": " de"}[modo])


# Pantalla de bloqueo (LogonUI, también con Ctrl+Alt+Supr). Mientras está,
# la entrada no llega a ningún programa (`Escritorio.bloqueada`).
_GUION_DEL_BLOQUEO = ("if (Get-Process -Name LogonUI -ErrorAction SilentlyContinue) { 'ATLAS_BLOQUEADA' } "
                      "else { 'ATLAS_LIBRE' }")


# En un buscador el texto se queda en el campo y lo que sale son resultados:
# que el texto salga de su campo no demuestra un envío (`_es_buscador`).
_NOMBRE_DE_BUSCADOR = re.compile(r"busca|búsqueda|search|find|filtr|filter|qu[eé] quieres (reproducir|escuchar|ver)"
                                 r"|direcci[oó]n|address|url", re.IGNORECASE)
_NOMBRE_DE_MENSAJE = re.compile(r"mensaje|message|escrib|write|reply|respond|chat|comentario|comment|prompt",
                                re.IGNORECASE)


def _es_buscador(dato: Optional[dict]) -> bool:
    """Dice si el campo es un buscador o barra de direcciones, no un cuadro de mensaje.
    Se decide por su nombre o, si no lo dice, por su papel (`combobox`, `searchbox`).
    """
    if not dato:
        return False
    nombre = str(dato.get("n") or "")
    if _NOMBRE_DE_BUSCADOR.search(nombre):
        return True                 # «Buscar un chat…» es un buscador aunque diga «chat»
    if _NOMBRE_DE_MENSAJE.search(nombre):
        return False
    return str(dato.get("rol") or "").lower() in ("combobox", "searchbox", "search")


def medida_del_png(ruta: str) -> Optional[tuple]:
    """(ancho, alto) de una captura PNG o JPEG, leído de su cabecera;
    None si es otro formato.
    """
    try:
        with open(ruta, "rb") as f:
            cabecera = f.read(24)
            if len(cabecera) >= 24 and cabecera[:8] == b"\x89PNG\r\n\x1a\n":
                ancho, alto = struct.unpack(">II", cabecera[16:24])
                return (int(ancho), int(alto)) if ancho and alto else None
            if cabecera[:2] != b"\xff\xd8":
                return None
            # JPEG: el tamaño va en su marca SOF (C0-CF, salvo C4, C8 y CC), detrás de las anteriores.
            f.seek(2)
            for _ in range(256):
                marca = f.read(2)
                if len(marca) < 2 or marca[0] != 0xFF:
                    return None
                tipo = marca[1]
                if tipo == 0xFF:
                    f.seek(-1, 1)
                    continue
                if tipo == 0x01 or 0xD0 <= tipo <= 0xD8:
                    continue                # marcas sin longitud
                largo = struct.unpack(">H", f.read(2))[0]
                if 0xC0 <= tipo <= 0xCF and tipo not in (0xC4, 0xC8, 0xCC):
                    alto, ancho = struct.unpack(">HH", f.read(5)[1:5])
                    return (int(ancho), int(alto)) if ancho and alto else None
                f.seek(largo - 2, 1)
            return None
    except Exception:
        return None


def _por_ciento(fraccion: float) -> str:
    """«3,2» o «45»: un porcentaje en español, con una cifra decimal por debajo de 10."""
    p = max(0.0, float(fraccion) * 100.0)
    return f"{p:.1f}".replace(".", ",") if p < 10 else f"{p:.0f}"


# Relojes, fechas y tiempos relativos («hace 3 min»): WAIT «quieta» los iguala al comparar.
# El resto de cifras sí cuenta.
_RELOJES = re.compile(
    r"\b\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?\s?m\.?)?"
    r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\bhace\s+(?:\d+|un|una|unos|unas)\s*(?:s|seg|segundos?|min|minutos?|h|horas?|d|d[ií]as?|semanas?|mes(?:es)?|"
    r"a[ñn]os?)\b"
    r"|\b\d+\s*(?:s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|w|weeks?|mo|months?|y|years?)\s+ago\b",
    re.I)


def _sin_relojes(texto: str) -> str:
    """Devuelve `texto` con relojes, fechas y tiempos relativos igualados (`_RELOJES`);
    lo compara WAIT «quieta».
    """
    return _RELOJES.sub("#", texto or "")


def cambio_en_la_foto(ruta_antes: str, ruta_despues: str) -> str:
    """Describe el cambio entre dos capturas de la misma ventana (zonas 0-1000);
    "" si no se pueden comparar. Quien llama asegura la misma ventana.
    Abre ficheros: usar `asyncio.to_thread`.
    """
    try:
        from PIL import Image, ImageChops
    except Exception:
        return ""
    try:
        with Image.open(ruta_antes) as antes, Image.open(ruta_despues) as despues:
            if antes.size != despues.size or min(antes.size) <= 0:
                return ""
            medida = (ANCHO_PARA_COMPARAR, max(1, int(round(antes.size[1] * ANCHO_PARA_COMPARAR / float(antes.size[0])))))
            suave = getattr(Image, "Resampling", Image).BILINEAR  # Pillow 10 lo mueve a Resampling; antes estaba en Image.
            gris_antes = antes.convert("L").resize(medida, suave)
            gris_despues = despues.convert("L").resize(medida, suave)
        mascara = ImageChops.difference(gris_antes, gris_despues).point(lambda v: 255 if v > UMBRAL_DEL_PIXEL else 0)
        fraccion = mascara.histogram()[255] / float(medida[0] * medida[1])
        if fraccion < CAMBIO_MINIMO:
            return "La foto quedó igual (menos del 0,5 %)."
        x0, y0, x1, y1 = mascara.getbbox() or (0, 0, medida[0], medida[1])
        zona = [int(x0 * 1000 // medida[0]), min(1000, -(-x1 * 1000 // medida[0])),
                int(y0 * 1000 // medida[1]), min(1000, -(-y1 * 1000 // medida[1]))]
        return (f"En la foto cambió un {_por_ciento(fraccion)} % (sobre todo x {zona[0]}-{zona[1]}, "
                f"y {zona[2]}-{zona[3]}).")
    except Exception:
        return ""


def _borde_de_la_caja(caja, lado: int, fuera: bool) -> tuple:
    """Línea de un píxel de un lado de `caja` (x0, y0, x1, y1): 0 izquierda, 1 arriba,
    2 derecha, 3 abajo. Por dentro, o por fuera con `fuera`.
    """
    x0, y0, x1, y1 = caja
    if lado == 0:
        return (x0 - 1, y0, x0, y1) if fuera else (x0, y0, x0 + 1, y1)
    if lado == 1:
        return (x0, y0 - 1, x1, y0) if fuera else (x0, y0, x1, y0 + 1)
    if lado == 2:
        return (x1, y0, x1 + 1, y1) if fuera else (x1 - 1, y0, x1, y1)
    return (x0, y1, x1, y1 + 1) if fuera else (x0, y1 - 1, x1, y1)


def _tira_mas_larga(llenas: list) -> Tuple[int, int]:
    """`(desde, hasta)` de la tira continua más larga de True en `llenas`,
    con `hasta` sin incluir; (0, 0) si no hay.
    """
    mejor, desde = (0, 0), None
    for i, llena in enumerate(list(llenas) + [False]):
        if llena and desde is None:
            desde = i
        elif not llena and desde is not None:
            if i - desde > mejor[1] - mejor[0]:
                mejor = (desde, i)
            desde = None
    return mejor


def hoja_en_la_foto(ruta: str, caja, medida=None) -> Optional[Tuple[int, int, int, int]]:
    """Hoja de papel sobre la mesa en `caja` (px de `ruta`): (x0, y0, x1, y1), x1 e y1 excluidos;
    None sin Pillow, si falla, si no hay hoja o si la imagen no mide `medida`. Llamar con
    `asyncio.to_thread`.
    """
    try:
        from PIL import Image, ImageChops
    except Exception:
        return None
    try:
        with Image.open(ruta) as foto:
            if medida and (int(medida[0]), int(medida[1])) != tuple(foto.size):
                return None
            x0, y0 = max(0, int(caja[0])), max(0, int(caja[1]))
            x1, y1 = min(foto.size[0], int(caja[2])), min(foto.size[1], int(caja[3]))
            zona = foto.convert("RGB").crop((x0, y0, x1, y1)) if x1 > x0 and y1 > y0 else None
        a = HOJA_ANILLO
        if zona is None or min(zona.size) < 8 * a:
            return None
        ancho, alto = zona.size
        # La mesa: el color que domina el anillo de dentro (sin su primera línea, que suele ser un borde).
        colores = Counter()
        for tira in ((1, 1, ancho - 1, 1 + a), (1, alto - 1 - a, ancho - 1, alto - 1), (1, 1 + a, 1 + a, alto - 1 - a),
                     (ancho - 1 - a, 1 + a, ancho - 1, alto - 1 - a)):
            crudo = zona.crop(tira).tobytes()
            colores.update(zip(crudo[0::3], crudo[1::3], crudo[2::3]))
        moda = colores.most_common(1)[0][0]
        cerca = [(c, n) for c, n in colores.items() if max(abs(c[i] - moda[i]) for i in range(3)) <= HOJA_UMBRAL]
        en_la_mesa = sum(n for _c, n in cerca)
        if en_la_mesa < HOJA_MESA_UNIFORME * sum(colores.values()):
            return None                             # sin una mesa de un color (una foto, un degradado): nada
        mesa = tuple(int(round(sum(c[i] * n for c, n in cerca) / float(en_la_mesa))) for i in range(3))
        hechas = {}

        def distinto(color, umbral=HOJA_UMBRAL):
            """255 donde algún canal se aparta de `color` más de `umbral`; 0 donde no (una vez por color y umbral)."""
            if (color, umbral) not in hechas:
                r, g, b = ImageChops.difference(zona, Image.new("RGB", zona.size, color)).split()
                hechas[(color, umbral)] = ImageChops.lighter(ImageChops.lighter(r, g), b).point(
                    lambda v: 255 if v > umbral else 0)
            return hechas[(color, umbral)]

        def cuanto(mascara, parte) -> float:
            trozo = mascara.crop(tuple(parte))
            return trozo.histogram()[255] / float(max(1, trozo.size[0] * trozo.size[1]))

        otra = distinto(mesa)
        media = getattr(Image, "Resampling", Image).BOX  # Pillow 10 lo mueve a Resampling; antes estaba en Image.

        def tira(mascara, por_columnas):
            perfil = mascara.resize((mascara.size[0], 1) if por_columnas else (1, mascara.size[1]), media).tobytes()
            tope = max(perfil) if perfil else 0
            if tope < 26:                           # ni la más llena llega al 10 %
                return None
            desde, hasta = _tira_mas_larga([p * 2 >= tope for p in perfil])
            return (desde, hasta) if hasta - desde >= 3 else None

        def candidata(columnas_primero):
            primera = tira(otra, columnas_primero)
            if not primera:
                return None
            d, h = primera
            segunda = tira(otra.crop((d, 0, h, alto) if columnas_primero else (0, d, ancho, h)), not columnas_primero)
            if not segunda:
                return None
            return [d, segunda[0], h, segunda[1]] if columnas_primero else [segunda[0], d, segunda[1], h]

        def papel_de(b) -> tuple:
            """Color que más se repite dentro de `b`, en una muestra de como mucho 160 × 160 puntos.
            Un dibujo grande no le quita el papel si el blanco sigue siendo lo que más hay.
            """
            trozo = zona.crop(tuple(b))
            muestra = trozo.resize((min(160, trozo.size[0]), min(160, trozo.size[1])),
                                   getattr(Image, "Resampling", Image).NEAREST).tobytes()
            return Counter(zip(muestra[0::3], muestra[1::3], muestra[2::3])).most_common(1)[0][0]

        def ajustar(b):
            del_papel = distinto(papel_de(b)).point(lambda v: 255 - v)
            if cuanto(del_papel, b) < 0.6:
                return b                            # sin un papel claro (una foto abierta), tal cual
            de_sombra = distinto(mesa, HOJA_SOMBRA_TONO).point(lambda v: 255 - v)
            limite = (0, 0, ancho, alto)
            for lado in range(4):
                fuera = -1 if lado < 2 else 1
                ensanchada = 0
                while (ensanchada < HOJA_SOMBRA_MAXIMA and b[lado] != limite[lado]
                       and cuanto(del_papel, _borde_de_la_caja(b, lado, True)) >= 0.5):
                    b[lado] += fuera
                    ensanchada += 1
                quitada = 0
                while (not ensanchada and quitada < HOJA_SOMBRA_MAXIMA and b[2] - b[0] > 2 and b[3] - b[1] > 2
                       and cuanto(del_papel, _borde_de_la_caja(b, lado, False)) < 0.5
                       and cuanto(de_sombra, _borde_de_la_caja(b, lado, False)) >= 0.5):
                    b[lado] -= fuera
                    quitada += 1
            return b

        todo = otra.histogram()[255]

        def claridad(color) -> int:
            """Lo claro que es un color, como lo ve el ojo (el peso de cada canal en el gris de una imagen)."""
            return 299 * color[0] + 587 * color[1] + 114 * color[2]

        def vale(b) -> bool:
            w, h = b[2] - b[0], b[3] - b[1]
            toca = int(b[0] <= 2) + int(b[1] <= 2) + int(b[2] >= ancho - 2) + int(b[3] >= alto - 2)
            # Un dibujo sobre una superficie que ya es el papel no es la hoja (ver
            # HOJA_LADOS_MAXIMOS).
            return (w >= 3 and h >= 3 and toca <= HOJA_LADOS_MAXIMOS and w * h >= HOJA_PARTE_MINIMA * ancho * alto
                    and cuanto(otra, b) >= HOJA_LLENA
                    and otra.crop(tuple(b)).histogram()[255] >= HOJA_LO_QUE_HAY * todo
                    and all(cuanto(otra, _borde_de_la_caja(b, lado, False)) >= HOJA_LLENA for lado in range(4))
                    and claridad(papel_de(b)) >= claridad(mesa))

        halladas = []
        for columnas_primero in (True, False):
            b = candidata(columnas_primero)
            if b and b not in halladas:
                halladas.append(b)
        buenas = [b for b in (ajustar(list(b)) for b in halladas) if vale(b)]
        if not buenas:
            return None
        b = max(buenas, key=lambda c: (c[2] - c[0]) * (c[3] - c[1]))
        return x0 + b[0], y0 + b[1], x0 + b[2], y0 + b[3]
    except Exception:
        return None


_NUMERO_DELANTE = re.compile(r"^\[\d+\]\s*")
_ROL_Y_NOMBRE = re.compile(r"^(\S+) «(.*?)»")
_VALOR_DE_LA_LINEA = re.compile(r" = «(.*)»")
_MARCAS_DE_LA_LINEA = re.compile(r" \(([^()]*)\)$")
_CIFRAS = re.compile(r"\d+")
_SU_NUMERO = re.compile(r"^\[(\d+)\]")
# No es una línea de la lista (sus líneas van con 3 espacios, no con 4):
# tratado como tal, escribir daría «Apareció» y «Ya no está» falsos.
_DONDE_SE_ESCRIBE = "✎ DÓNDE SE PUEDE ESCRIBIR"
_LINEA_DEL_BLOQUE = re.compile(r"^ {3}\S")
# Marca de `_recortar` al encoger una lista larga: no es un elemento ni un reloj.
# Un aviso de lista incompleta puede dejar lo que falta en la ventana.
_ENCOGIDO = re.compile(r"^… \(\d+ (?:líneas de texto|«[^»]*») más, aquí en medio")
_NO_SALE_ENTERA = ("La lista se cortó por larga", "la lectura no llegó a todo", "La lectura salió incompleta",
                   "solo se pudo leer por encima")


def _sin_numero(linea: str) -> str:
    """La línea de una lista sin su sangría ni su «[n] »: renumerar la lista no es un cambio."""
    return _NUMERO_DELANTE.sub("", str(linea or "").strip())


def _lineas_para_comparar(texto: str) -> Tuple[list, bool]:
    """Devuelve `(líneas a comparar, ¿la lista no sale entera?)`: sin vacías, sin el bloque
    «✎ DÓNDE SE PUEDE ESCRIBIR» y sin las marcas de lo encogido, que también cuentan como corte.
    """
    lineas, recortada, en_el_bloque = [], False, False
    for cruda in str(texto or "").splitlines():
        if cruda.startswith(_DONDE_SE_ESCRIBE):
            en_el_bloque = True
            continue
        if en_el_bloque and _LINEA_DEL_BLOQUE.match(cruda):
            continue
        en_el_bloque = False
        linea = cruda.strip()
        if not linea:
            continue
        if _ENCOGIDO.match(linea):
            recortada = True
            continue
        if any(aviso in linea for aviso in _NO_SALE_ENTERA):
            recortada = True
        lineas.append(linea)
    return lineas, recortada


def _lo_que_cambio(vieja: str, nueva: str) -> str:
    """Un elemento que sigue (mismo rol y nombre) con otro valor u otras marcas, p. ej. «[5]
    textfield «Asunto» = «Informe» (antes vacío)». `vieja` va sin número; `nueva`, con el suyo.
    """
    suya = _ROL_Y_NOMBRE.match(_sin_numero(nueva))
    numero = _NUMERO_DELANTE.match(nueva.strip())
    cabeza = (numero.group(0) if numero else "") + (suya.group(0) if suya else _sin_numero(nueva))
    antes, ahora = _VALOR_DE_LA_LINEA.search(vieja), _VALOR_DE_LA_LINEA.search(nueva)
    v_antes, v_ahora = (antes.group(1) if antes else ""), (ahora.group(1) if ahora else "")
    if v_antes != v_ahora:
        return (f"{cabeza} = «{_linea(v_ahora, 60)}»" if v_ahora else f"{cabeza} quedó vacío") + (
            f" (antes «{_linea(v_antes, 60)}»)" if v_antes else " (antes vacío)")
    m_antes, m_ahora = _MARCAS_DE_LA_LINEA.search(vieja), _MARCAS_DE_LA_LINEA.search(nueva)
    return (f"{cabeza}: {('(' + m_ahora.group(1) + ')') if m_ahora else 'sin marcas'}"
            f" (antes {('(' + m_antes.group(1) + ')') if m_antes else 'sin marcas'})")


def _corchetes_en_llano(numeros: list) -> str:
    """«[2], [4] y [6]» (como mucho 6, y «…» si hay más): los números de varios elementos iguales de la lista."""
    vistos = [f"[{n}]" for n in numeros[:6]]
    if len(numeros) > 6:
        return ", ".join(vistos) + "…"
    return vistos[0] if len(vistos) == 1 else ", ".join(vistos[:-1]) + " y " + vistos[-1]


def _tramos(sv: list, sn: list) -> list:
    """Tramos de `difflib.SequenceMatcher.get_opcodes` de dos listas, sin lo igual de los extremos.
    Con más de ALINEAR_HASTA parejas posibles, el medio va como un solo tramo: alinear es caro.
    """
    ini, corto = 0, min(len(sv), len(sn))
    while ini < corto and sv[ini] == sn[ini]:
        ini += 1
    fin = 0
    while fin < corto - ini and sv[-1 - fin] == sn[-1 - fin]:
        fin += 1
    medio_v, medio_n = sv[ini:len(sv) - fin], sn[ini:len(sn) - fin]
    tramos = [("equal", 0, ini, 0, ini)] if ini else []
    if medio_v or medio_n:
        cuantas_v = Counter(medio_v)
        if sum(cuantas_v.get(t, 0) * c for t, c in Counter(medio_n).items()) <= ALINEAR_HASTA:
            tramos += [(que, i1 + ini, i2 + ini, j1 + ini, j2 + ini)
                       for que, i1, i2, j1, j2 in difflib.SequenceMatcher(None, medio_v, medio_n).get_opcodes()]
        else:
            tramos.append(("replace", ini, len(sv) - fin, ini, len(sn) - fin))
    if fin:
        tramos.append(("equal", len(sv) - fin, len(sv), len(sn) - fin, len(sn)))
    return tramos


def resumen_del_cambio(antes: str, despues: str, tope: int = CAMBIO_POR_CLASE) -> str:
    """Resume en líneas qué cambió en la lista entre `antes` y `despues`;
    lo que solo cambió de sitio no cuenta. Hasta `tope` por clase y TOPE_DEL_CAMBIO caracteres;
    "" si son iguales.
    """
    if antes == despues:
        return ""
    viejas, recortada_antes = _lineas_para_comparar(antes)
    nuevas, recortada_ahora = _lineas_para_comparar(despues)
    sv, sn = [_sin_numero(l) for l in viejas], [_sin_numero(l) for l in nuevas]
    if sv == sn:
        return "Nada en la lista."
    cuenta_antes, cuenta_ahora = Counter(sv), Counter(sn)
    if cuenta_antes == cuenta_ahora:
        # Mismas líneas en otro orden: la primera que no está donde estaba
        # pasó delante de la que estaba ahí.
        d = next(k for k, (a, b) in enumerate(zip(sv, sn)) if a != b)
        return (f"Cambió el orden de la lista (no apareció ni se fue nada): {_linea(sn[d], 70)} va ahora delante de "
                f"{_linea(sv[d], 70)}.")
    # Líneas que se fueron o son nuevas, alineando las dos listas sin números.
    # `tramo`: el trozo distinto de cada una; un cambio de sitio cae en el mismo.
    idas, puestas, tramo_v, tramo_n = [], [], {}, {}
    for n_tramo, (que, i1, i2, j1, j2) in enumerate(_tramos(sv, sn)):
        if que == "equal":
            continue
        for i in range(i1, i2):
            idas.append(i)
            tramo_v[i] = n_tramo
        for j in range(j1, j2):
            puestas.append(j)
            tramo_n[j] = n_tramo
    # Lo que solo cambió de sitio no cuenta (`Counter`). Si de un texto hay más puestas
    # que llegadas, no se sabe cuál es la nueva: va a `dudosas`.
    sobran_antes, sobran_ahora = cuenta_antes - cuenta_ahora, cuenta_ahora - cuenta_antes
    dudosas, quedan_v, quedan_n = set(), {}, {}
    for j in puestas:
        quedan_n.setdefault(sn[j], []).append(j)
    for i in idas:
        quedan_v.setdefault(sv[i], []).append(i)
    puestas = []
    for texto, suyas in quedan_n.items():
        llegan = sobran_ahora.get(texto, 0)
        if llegan < len(suyas) and llegan:
            dudosas.add(texto)
        puestas.extend(suyas[:llegan])
    idas = sorted(i for texto, suyas in quedan_v.items() for i in suyas[:sobran_antes.get(texto, 0)])
    puestas.sort()
    usadas = set()

    def emparejar(clave_de, pendientes: list, vale_v=None, vale_n=None) -> Tuple[list, list]:
        """Devuelve `(parejas [(i, j)], idas sin pareja)`: cada ida con la primera puesta libre
        de su clave, de preferencia del mismo tramo. Búsqueda O(1) por clave.
        """
        por_tramo, por_clave = {}, {}
        for j in puestas:
            clave = clave_de(sn[j]) if (vale_n is None or vale_n(j)) else ""
            if clave:
                por_tramo.setdefault((tramo_n[j], clave), []).append(j)
                por_clave.setdefault(clave, []).append(j)
        for cola in list(por_tramo.values()) + list(por_clave.values()):
            cola.reverse()                          # se sacan por el final: en el orden de la lista
        parejas, sueltas = [], []
        for i in pendientes:
            clave = clave_de(sv[i]) if (vale_v is None or vale_v(i)) else ""
            hallada = None
            for cola in ((por_tramo.get((tramo_v[i], clave)), por_clave.get(clave)) if clave else ()):
                while cola and cola[-1] in usadas:
                    cola.pop()
                if cola:
                    hallada = cola.pop()
                    break
            if hallada is None:
                sueltas.append(i)
            else:
                usadas.add(hallada)
                parejas.append((i, hallada))
        return parejas, sueltas

    def cifras(linea: str) -> str:
        # Cada tanda de cifras cuenta como una: un reloj que pasa de 9:59 a 10:00 o «columna 9» a «columna 10».
        return _CIFRAS.sub("#", linea)

    def rol_y_nombre(linea: str) -> str:
        suya = _ROL_Y_NOMBRE.match(linea)
        return suya.group(0) if suya and suya.group(2) else ""

    # Lo que solo cambió en sus cifras (un reloj, un contador) se agrupa en una línea.
    de_cifras, sueltas = emparejar(cifras, idas)
    # Un elemento que sigue ahí (mismo rol y nombre) con otro valor u otras marcas es «Cambió», con
    # el antes.
    cambiadas, idas = emparejar(rol_y_nombre, sueltas, vale_v=lambda i: bool(_NUMERO_DELANTE.match(viejas[i])),
                                vale_n=lambda j: bool(_NUMERO_DELANTE.match(nuevas[j])))
    lo_puesto = [j for j in puestas if j not in usadas]
    donde = {}
    for j, texto in enumerate(sn):
        if texto in dudosas or texto in sobran_ahora:
            donde.setdefault(texto, []).append(j)

    def iguales(texto: str) -> str:
        """Sufijo « (hay N iguales: [2], [4] y [6])» con los números de las líneas iguales que hay
        ahora.
        """
        numeros = [m.group(1) for m in (_SU_NUMERO.match(nuevas[j]) for j in donde.get(texto, [])) if m]
        return f" (hay {len(numeros)} iguales: {_corchetes_en_llano(numeros)})" if numeros else ""

    def junto_a_otra(j: int) -> bool:
        # Una línea nueva igual que su vecina: también podría ser la vecina la nueva (no se sabe cuál de las dos).
        return (j > 0 and sn[j - 1] == sn[j]) or (j + 1 < len(sn) and sn[j + 1] == sn[j])

    aparecio, ya_dichas = [], set()
    for j in lo_puesto:
        texto = sn[j]
        con_numero = bool(_NUMERO_DELANTE.match(nuevas[j]))
        if con_numero and (texto in dudosas or junto_a_otra(j)):
            if texto in ya_dichas:
                continue
            ya_dichas.add(texto)
            cuantas = sum(1 for k in lo_puesto if sn[k] == texto)
            aparecio.append((f"otro {_linea(texto, 80)}" if cuantas == 1 else f"{cuantas} más como {_linea(texto, 80)}")
                            + iguales(texto))
        else:
            aparecio.append(nuevas[j])
    partes = []

    def clase(rotulo: str, lineas: list, hacer) -> None:
        if lineas:
            mas = len(lineas) - tope
            partes.append(rotulo + "; ".join(hacer(l) for l in lineas[:tope]) + (f"; y {mas} más" if mas > 0 else ""))

    def cambiada(par: tuple) -> str:
        i, j = par
        if sn[j] in dudosas:
            # Si no se sabe cuál de las iguales es la nueva, se dice sin número
            # y con todas las que hay.
            return _linea(_lo_que_cambio(sv[i], sn[j]) + iguales(sn[j]), 140)
        return _linea(_lo_que_cambio(sv[i], nuevas[j]), 140)
    clase("Apareció: ", aparecio, lambda l: _linea(l, 90))
    clase("Cambió: ", cambiadas, cambiada)
    clase("Ya no sale en la lista (puede seguir ahí, en lo encogido o más abajo): " if (recortada_antes or recortada_ahora)
          else "Ya no está: ", idas, lambda i: _linea(sv[i], 90))
    if de_cifras:
        como = _linea(sn[de_cifras[0][1]], 60)
        partes.append(f"{len(de_cifras)} cifra{'s' if len(de_cifras) > 1 else ''} "
                      f"cambi{'aron' if len(de_cifras) > 1 else 'ó'} "
                      + (f"(como {como})" if "«" in como else f"(como «{como}»)"))
    texto = "\n".join(partes)
    return texto if len(texto) <= TOPE_DEL_CAMBIO else texto[:TOPE_DEL_CAMBIO - 1] + "…"


def _con_numeros(ruta: str, cajas: list) -> str:
    """Dibuja los números de `cajas` sobre una copia de `ruta` y devuelve su ruta,
    o "" si no se pudo. Cajas (número, x0, y0, x1, y1) en px. Llamar con `asyncio.to_thread`.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return ""
    try:
        with Image.open(ruta) as im:
            lienzo = im.convert("RGB")
        dibujo = ImageDraw.Draw(lienzo)
        try:
            letra = ImageFont.load_default(size=13)
        except TypeError:
            letra = ImageFont.load_default()
        ancho, alto = lienzo.size
        for _n, x0, y0, x1, y1 in cajas:
            dibujo.rectangle([x0, y0, max(x0, x1 - 1), max(y0, y1 - 1)], outline=_AMARILLO_DE_LOS_NUMEROS, width=1)
        for n, x0, y0, _x1, _y1 in cajas:
            texto = str(n)
            izq, arriba, der, abajo = dibujo.textbbox((0, 0), texto, font=letra)
            w, h = der - izq + 5, abajo - arriba + 3
            ex, ey = max(0, min(int(x0), ancho - w - 1)), max(0, min(int(y0), alto - h - 1))
            dibujo.rectangle([ex, ey, ex + w, ey + h], fill=_AMARILLO_DE_LOS_NUMEROS, outline="#000000")
            dibujo.text((ex + 3 - izq, ey + 2 - arriba), texto, fill="#000000", font=letra)
        base, _ext = os.path.splitext(ruta)
        if _extension_de_imagen(ruta) == ".jpg":
            destino = base + "_numeros.jpg"
            lienzo.save(destino, "JPEG", quality=90)
        else:
            destino = base + "_numeros.png"
            lienzo.save(destino, "PNG")
        return destino
    except Exception:
        return ""


def _zona_pedida(zona) -> Tuple[Optional[tuple], str]:
    """Lee la `zona` de un SCREENSHOT: `[x, y, ancho, alto]` de 0 a 1000, en enteros.
    Devuelve `(zona, "")`, o `(None, motivo)` si no vale.
    """
    como = "`zona` son cuatro números: [x, y, ancho, alto], de 0 a 1000 sobre la última imagen de esta ventana."
    if isinstance(zona, str):
        zona = re.findall(r"-?\d+(?:[.,]\d+)?", zona)
    if not isinstance(zona, (list, tuple)) or len(zona) != 4:
        return None, "No se amplió nada: " + como
    try:
        x, y, w, h = (float(str(c).replace(",", ".")) for c in zona)
    except (TypeError, ValueError):
        return None, "No se amplió nada: " + como
    if any(c != c for c in (x, y, w, h)) or min(x, y, w, h) < 0 or max(x, y, w, h) > 1000:
        return None, ("No se amplió nada: los números de `zona` van de 0 a 1000 (0,0 es arriba a la izquierda; 1000,1000, "
                      "abajo a la derecha).")
    if w < ZONA_MINIMA or h < ZONA_MINIMA:
        return None, (f"No se amplió nada: esa zona es demasiado pequeña. El ancho y el alto van de {ZONA_MINIMA} en "
                      f"adelante (de 0 a 1000).")
    if x + w > 1000 or y + h > 1000:
        return None, "No se amplió nada: esa zona se sale de la imagen (x + ancho e y + alto no pasan de 1000)."
    return (int(round(x)), int(round(y)), int(round(w)), int(round(h))), ""


def _recortar_zona(ruta: str, zona: tuple, destino: str) -> Tuple[str, float]:
    """Recorta la `zona` (0 a 1000) de `ruta` en `destino`, en JPEG 90.
    Amplía el lado mayor a ZONA_LADO px, con tope ×ZONA_AUMENTO_MAXIMO.
    Devuelve `(destino, aumento)` o `("", 0.0)` si falla; usar con to_thread.
    """
    try:
        from PIL import Image
    except Exception:
        return "", 0.0
    try:
        x, y, w, h = zona
        with Image.open(ruta) as im:
            ancho, alto = im.size
            x0, y0 = int(x * ancho // 1000), int(y * alto // 1000)
            x1 = min(ancho, max(x0 + 1, -(-(x + w) * ancho // 1000)))
            y1 = min(alto, max(y0 + 1, -(-(y + h) * alto // 1000)))
            recorte = im.convert("RGB").crop((x0, y0, int(x1), int(y1)))
        aumento = min(ZONA_AUMENTO_MAXIMO, ZONA_LADO / float(max(recorte.size)))
        medida = (max(1, int(round(recorte.size[0] * aumento))), max(1, int(round(recorte.size[1] * aumento))))
        recorte.resize(medida, getattr(Image, "Resampling", Image).LANCZOS).save(destino, "JPEG", quality=90)
        return destino, aumento
    except Exception:
        return "", 0.0


def _extension_de_imagen(ruta: str) -> str:
    """Extensión real de una imagen por sus primeros bytes: «.png» o «.jpg».
    Si no es ninguna, usa la de su nombre si es de imagen, y si no, «.png».
    No usa splitext: los puntos del nombre darían extensiones falsas.
    """
    try:
        with open(ruta, "rb") as f:
            cabeza = f.read(8)
    except OSError:
        cabeza = b""
    if cabeza.startswith(b"\x89PNG"):
        return ".png"
    if cabeza[:2] == b"\xff\xd8":
        return ".jpg"
    ext = os.path.splitext(ruta)[1].lower()
    return ext if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp") else ".png"


def _base_en_png(ruta: str) -> str:
    """Pasa a PNG, junto a ella, una `base` que no es PNG ni JPEG. Devuelve la ruta, o "" si no se
    deja leer. El MIME sale del contenido real, no de la extensión. Usar con asyncio.to_thread:
    decodifica la imagen.
    """
    try:
        from PIL import Image
        destino = os.path.splitext(ruta)[0] + "_base.png"
        with Image.open(ruta) as im:
            im.seek(0)
            im.convert("RGBA" if ("A" in im.getbands() or "transparency" in im.info) else "RGB").save(destino, "PNG")
        return destino
    except Exception:
        return ""


def _milesima(valor) -> Optional[int]:
    """Una coordenada del agente (0-1000 sobre la captura de la ventana). None si no viene o no es un número."""
    if valor in (None, ""):
        return None
    try:
        numero = float(str(valor).replace(",", "."))
    except ValueError:
        return None
    return int(round(numero)) if 0 <= numero <= 1000 else None


def que_pantalla(valor) -> Optional[int]:
    """Monitor que pide SCREENSHOT si pide la pantalla y no una ventana: 0 son todos los monitores
    y n, solo el monitor n. None si no la pide.
    """
    llano = _llano(valor)
    if llano in ("pantalla", "lapantalla", "todalapantalla", "pantallacompleta", "pantallaentera", "pantallas",
                 "laspantallas", "todaslaspantallas", "todo", "escritorio", "screen", "screens", "fullscreen", "full",
                 "desktop", "all"):
        return 0
    hallado = re.fullmatch(r"(?:la)?(?:pantalla|monitor|screen|display)([1-9])", llano)
    return int(hallado.group(1)) if hallado else None


def es_toda_la_pantalla(valor) -> bool:
    """¿Pide SCREENSHOT la pantalla (entera o uno de sus monitores) y no una ventana?"""
    return que_pantalla(valor) is not None


# Combinaciones del sistema, no de una ventana: no se pulsan desde aquí (ver `Escritorio.tecla`).
_DEL_SISTEMA = ({"alt", "tab"}, {"alt", "escape"}, {"ctrl", "escape"}, {"ctrl", "alt", "delete"}, {"ctrl", "shift", "escape"})
# Con la tecla de Windows solo valen las que colocan la ventana actual.
_WIN_DE_VENTANA = frozenset({"up", "down", "left", "right", "shift"})


def _empaquetada(exe) -> bool:
    """Es una app de la Tienda de Windows (ejecutable en WindowsApps). No se puede lanzar con otras
    banderas, ni con canal directo ni reabriéndola con él.
    """
    return "\\windowsapps\\" in str(exe or "").lower()


def _llano(texto) -> str:
    texto = unicodedata.normalize("NFD", str(texto or "").lower())
    return "".join(c for c in texto if c.isalnum())


def _linea(texto, tope: int) -> str:
    return motor._esc_txt(texto, tope)


# Longitud máxima del texto de la flecha de Atlas, sin el «Atlas · » que le pone el Lienzo.
TOPE_DE_LA_FLECHA = 46


def frase_en_curso(texto) -> str:
    """Texto de la flecha mientras Atlas actúa: una línea de como mucho TOPE_DE_LA_FLECHA letras,
    terminada en «…». No añade «…» si ya acaba en texto cortado.
    """
    t = _linea(texto, TOPE_DE_LA_FLECHA - 1)
    return t if not t or t.endswith(("…", "…»")) else t + "…"


def _titulo_comparable(texto) -> str:
    """Título o ruta en forma comparable: sin mayúsculas ni espacios en los bordes.
    No es `_llano`: «Fotos 2024» y «Fotos (2024)» son carpetas distintas.
    """
    return str(texto or "").strip().casefold()


def _otro_titulo(dicho, leido) -> bool:
    """¿Dicen dos títulos de una misma ventana cosas distintas? Si falta uno, no se sabe: devuelve
    False. Ver `Escritorio._carpeta_del_explorador` y `_rutas_del_explorador`.
    """
    a, b = _titulo_comparable(dicho), _titulo_comparable(leido)
    return bool(a and b and a != b)


def _la_menciona(resumen, ventana: dict) -> bool:
    """¿Nombra el resumen del DONE una ventana abierta sin querer? Ver
    `Escritorio.siguen_abiertas_sin_querer`. El nombre no cuenta tras «carpeta» o «archivo», y
    tras él no valen «quedó», «queda» ni «sigue».
    """
    texto = unicodedata.normalize("NFD", str(resumen or "").lower()).encode("ascii", "ignore").decode("ascii")
    if ventana.get("id") and str(ventana["id"]).lower() in texto:
        return True
    for nombre in (ventana.get("titulo"), ventana.get("programa")):
        n = unicodedata.normalize("NFD", str(nombre or "").lower()).encode("ascii", "ignore").decode("ascii").strip()
        if len(n) < 3:
            continue
        for hallado in re.finditer(r"(?<!\w)" + re.escape(n) + r"(?!\w)", texto):
            antes, despues = texto[:hallado.start()], texto[hallado.end():]
            if re.search(r"\b(?:subcarpetas?|carpetas?|archivos?|ficheros?)\W+(?:\w+\W+)?$", antes):
                continue  # nombre de una carpeta o fichero, no de la ventana
            if (re.search(r"\b(?:ventana|app|aplicacion|programa|visor)\b\W+(?:\w+\W+){0,3}$", antes)
                    or re.match(r"\W+(?:\w+\W+){0,3}?(?:abiert\w*|sin querer|cerr\w*)", despues)):
                return True
    return False


def _para_el_usuario(texto) -> str:
    """Describe una acción para una persona. Cambia «textfield» por «campo de texto» solo cuando va
    delante de un nombre.
    """
    dicho = re.sub(r"\b(" + "|".join(_ROL_PARA_EL_USUARIO) + r")\b(?= «)",
                   lambda m: _ROL_PARA_EL_USUARIO[m.group(1)], str(texto or ""))
    return dicho.replace(" de el ", " del ").replace(" a el ", " al ")


def _sitio(dato: dict, marco: dict) -> str:
    """Dónde cae un elemento dentro de su ventana, dicho en palabras («abajo, en el centro»). "" si no se sabe."""
    try:
        x, y, w, h = (float(dato[k]) for k in ("x", "y", "w", "h"))
        mx, my, mw, mh = (float(marco[k]) for k in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return ""
    if w <= 0 or h <= 0 or mw <= 0 or mh <= 0:
        return ""
    cx, cy = (x + w / 2 - mx) / mw, (y + h / 2 - my) / mh
    if not (-0.02 <= cx <= 1.02 and -0.02 <= cy <= 1.02):
        return "fuera de lo que se ve ahora"
    return (("arriba" if cy < 0.34 else "abajo" if cy > 0.66 else "a media altura") + ", "
            + ("a la izquierda" if cx < 0.34 else "a la derecha" if cx > 0.66 else "en el centro"))


def _donde_se_escribe(elementos: dict, marco: dict) -> list:
    """Líneas de «DÓNDE SE PUEDE ESCRIBIR»: los campos de texto de la ventana, con lo necesario para
    elegir el bueno (nombre, sitio, página y si tiene el cursor).
    """
    campos = [(n, d) for n, d in elementos.items() if d.get("campo")]
    if not campos:
        return []
    # La página más grande es la del programa; otra menor puede estar en un panel suyo. En el árbol
    # son hermanas: no se sabe cuál contiene a cuál.
    mayor = max((d["paginas"][-1][1] for d in elementos.values() if d.get("paginas")), default=0.0)
    lineas = ["✎ DÓNDE SE PUEDE ESCRIBIR en esta ventana (TYPE con su número):"]
    for n, d in campos[:12]:
        trozos = [f"   [{n}] " + (f"«{_linea(d.get('n'), 50)}»" if d.get("n") else "(sin nombre)")]
        if d.get("ayuda") and _llano(d["ayuda"]) != _llano(d.get("n")):
            trozos.append(f"({_linea(d['ayuda'], 60)})")
        if str(d.get("v") or "").strip():
            trozos.append(f"= «{_linea(d['v'], 40)}»")
        sitio = _sitio(d, marco)
        if sitio:
            trozos.append("· " + sitio)
        paginas = d.get("paginas") or ()
        if paginas:
            suya, ocupa = paginas[-1]
            if len(paginas) > 1 or (mayor and ocupa < 0.6 * mayor):
                trozos.append(f"· en OTRA página, abierta en un panel de la ventana («{_linea(suya, 40)}»)")
            else:
                trozos.append(f"· en «{_linea(suya, 40)}»")
        if d.get("foco"):
            trozos.append("· tiene el cursor")
        lineas.append(" ".join(trozos))
    if len(campos) > 12:
        lineas.append(f"   … y {len(campos) - 12} más, en la lista.")
    return lineas


# Última lista de ventanas de la PC: `datos` (con id), `nodo` (node_id o "local") y `defecto` (la
# PC de `transporte.abrir(None)`).
_ABIERTO: Dict[str, Any] = {"t": 0.0, "intento": 0.0, "lineas": [], "tarea": None, "bucle": None, "datos": None,
                            "nodo": None, "defecto": None}
# Lo que una misión dejó delante, por PC (`nodo`): `ventanas`, `suya`, `t` (última acción, hora del
# servidor). Otra misión no lo toma por del usuario.
_DEJADAS: Dict[str, dict] = {}
# Margen en segundos con que se compara su última entrada con la última acción de Atlas: cada una
# llega con su retraso por el túnel.
MARGEN_DE_SU_ENTRADA_S = 2.0
# Su carpeta personal sale de sus temporales (`t.tmp`). Con nombre corto («NOMBRE~1») o temporales
# en otra ruta no se sabe: no se inventa nada.
_SU_CARPETA_EN_TEMP = re.compile(r"^([A-Za-z]:\\Users\\[^\\/~]+)\\AppData\\Local\\Temp(?:\\.*)?$", re.IGNORECASE)
_BAJO_OTRO_USUARIO = re.compile(r"^([A-Za-z]:[\\/]+Users[\\/]+)([^\\/]+)((?:[\\/].*)?)$", re.IGNORECASE)


def carpeta_personal_de(tmp) -> str:
    """Su carpeta personal («C:\\Users\\ana») a partir de sus temporales, o "" si no se puede saber con seguridad."""
    hallado = _SU_CARPETA_EN_TEMP.match(str(tmp or "").strip().rstrip("\\"))
    return hallado.group(1) if hallado else ""


def ruta_con_su_usuario(ruta, carpeta: str) -> str:
    """La misma ruta bajo SU carpeta personal si `ruta` va a la de OTRO usuario de C:\\Users; "" si
    no va a otro usuario o no se sabe la suya. Public, Default y similares no son de otro
    usuario.
    """
    hallado = _BAJO_OTRO_USUARIO.match(str(ruta or "").strip())
    suya = _SU_CARPETA_EN_TEMP.match(str(carpeta or "") + "\\AppData\\Local\\Temp") if carpeta else None
    if not hallado or not suya:
        return ""
    usuario = hallado.group(2)
    if _llano(usuario) in ("public", "default", "default user", "all users") or _llano(usuario) == _llano(
            ntpath.basename(carpeta)):
        return ""
    return carpeta + hallado.group(3).replace("/", "\\")


# Nombre para mostrar de un programa cuyo proceso no se llama igual. "" = se usa el nombre de su
# ventana.
_DE_PROGRAMA = {"winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint", "explorer": "Explorador de archivos",
                "notepad": "Bloc de notas", "code": "VS Code", "msedge": "Edge", "mspaint": "Paint",
                "systemsettings": "Configuración", "screensketch": "Recortes", "windowsterminal": "Terminal",
                "applicationframehost": ""}


def _nombre_de_programa(app) -> str:
    base = re.sub(r"\.exe$", "", str(app or "").strip(), flags=re.IGNORECASE)
    dicho = _DE_PROGRAMA.get(base.lower())
    if dicho is not None:
        return dicho
    return base.capitalize() if base.islower() or base.isupper() else base


def resumir_ventanas(ventanas: list) -> list:
    """Las ventanas abiertas, agrupadas por programa y dichas en corto: «- Brave — «WhatsApp», «Máximo»»."""
    grupos: Dict[str, list] = {}
    for v in ventanas:
        if not isinstance(v, dict):
            continue
        titulo = _linea(v.get("title"), 48)
        programa = _nombre_de_programa(v.get("app_name")) or titulo or "?"
        suyas = grupos.setdefault(programa, [])
        delante = " (la que tiene delante)" if v.get("is_focused") else ""
        if titulo and titulo.lower() != programa.lower():
            suyas.append(f"«{titulo}»{delante}")
        elif delante:
            suyas.append(delante.strip())
    lineas = []
    for programa, titulos in list(grupos.items())[:14]:
        resto = len(titulos) - 3
        lineas.append(f"- {programa}" + (" — " + ", ".join(titulos[:3]) if titulos else "") + (f" y {resto} más" if resto > 0 else ""))
    return lineas


def _nodo_de(t) -> Optional[str]:
    """De qué PC es un transporte: el `node_id` de su sesión del Sentinel, o "local" si es esta misma máquina."""
    if t is None:
        return None
    return getattr(getattr(t, "nodo", None), "node_id", None) or "local"


async def _leer_lo_abierto() -> None:
    """Lee las ventanas de su PC y las deja en `_ABIERTO`. Nunca lanza: si no se pudo, queda lo que hubiera."""
    try:
        from escritorio import transporte
        t, _motivo = await transporte.abrir(None)
        nodo = _nodo_de(t)
        # La PC por defecto se guarda aunque falle la lectura. Si cambió, lo guardado es de otra.
        _ABIERTO["defecto"] = nodo
        if t is None or not t.instalado:
            # Sin PC (o sin agent-desktop) no hay nada que contar, ni lista que una misión pueda aprovechar.
            _ABIERTO.update(t=time.time(), lineas=[], datos=None, nodo=nodo)
            return
        sobre, _fallo = motor._esc_sobre(await t.correr(["list-windows"], None, 8.0))
        datos = sobre.get("data") if isinstance(sobre, dict) and sobre.get("ok") else None
        if isinstance(datos, list):
            _ABIERTO.update(t=time.time(), lineas=resumir_ventanas(datos), nodo=nodo,
                            datos=[v for v in datos if isinstance(v, dict) and v.get("id")])
    except Exception:
        pass


async def abierto_en_la_pc(plazo: float = 1.5, vale: float = 15.0, caduca: float = 600.0,
                           espera_tras: float = 120.0) -> str:
    """Lo que el usuario tiene abierto en su PC. "" si no hay PC o no se sabe. Usa la lectura de los
    últimos `vale` s; solo espera hasta `plazo` si nunca se leyó, si tiene más de `espera_tras` s
    o es de otra PC.
    """
    ahora = time.time()
    # La lista de una misión en otra PC no es la de «su PC»: cuenta como no leída (se espera y se relee).
    leida = _ABIERTO["t"] if _ABIERTO.get("nodo") == _ABIERTO.get("defecto") else 0.0
    bucle = asyncio.get_running_loop()
    tarea = _ABIERTO.get("tarea") if _ABIERTO.get("bucle") is bucle else None
    if ahora - max(leida, _ABIERTO["intento"]) > vale and (tarea is None or tarea.done()):
        _ABIERTO.update(intento=ahora, bucle=bucle)
        tarea = _ABIERTO["tarea"] = asyncio.ensure_future(_leer_lo_abierto())
    if tarea is not None and not tarea.done() and (not leida or ahora - leida > espera_tras
                                                   or _ABIERTO.get("defecto") in (None, "local")):
        try:
            await asyncio.wait_for(asyncio.shield(tarea), timeout=plazo)
        except Exception:
            pass
    return redactar_lo_abierto(caduca)


def redactar_lo_abierto(caduca: float = 600.0) -> str:
    """Texto de `abierto_en_la_pc` con lo que hay en `_ABIERTO`, sin lanzar ni esperar lecturas.
    "" si la lista tiene más de `caduca` s o no es de la PC por defecto.
    """
    hace = time.time() - _ABIERTO["t"]
    if not _ABIERTO["lineas"] or hace > caduca or _ABIERTO.get("nodo") != _ABIERTO.get("defecto"):
        return ""
    cuando = "ahora mismo" if hace < 20 else (f"hace {int(hace)} s" if hace < 120 else f"hace {int(hace // 60)} min")
    return ("## LO QUE TIENE ABIERTO EN SU PC (leído " + cuando + ")\n" + "\n".join(_ABIERTO["lineas"])
            + "\nSi te pide algo con un programa que ya está en esta lista, no digas que lo abres: di lo que vas a hacer en él.")


def _recortar(lineas: list, tope_de_lineas: int) -> tuple:
    """Devuelve `(lista, si se cortó)`, dentro del tope. Corta por abajo, donde suele estar lo
    buscado:
    antes encoge los textos largos y luego los elementos de una misma clase. Lo quitado sigue en
    `target`.
    """
    def cabe(ls):
        return len(ls) <= tope_de_lineas and sum(len(l) + 1 for l in ls) <= _TOPE_CARACTERES

    def encoger(ls, clase, antes, despues, minimo, rotulo):
        sale, i = [], 0
        while i < len(ls):
            suya, j = clase(ls[i]), i + 1
            while suya and j < len(ls) and clase(ls[j]) == suya:
                j += 1
            if suya and j - i >= minimo:
                sale += ls[i:i + antes] + [rotulo(j - i - antes - despues, suya)] + ls[j - despues:j]
            else:
                sale += ls[i:j]
            i = j
        return sale

    def de_texto(linea):
        return "texto" if linea.startswith("    ") and not linea.startswith(("    ▸", "    …")) else ""

    def de_rol(linea):
        hallado = re.match(r"\[\d+\] ([\w-]+)", linea)
        return hallado.group(1) if hallado and hallado.group(1) not in _CAMPOS_DE_TEXTO else ""

    if cabe(lineas):
        return lineas, False
    lineas = encoger(lineas, de_texto, 3, 8, 16, lambda n, _c: f"    … ({n} líneas de texto más, aquí en medio) …")
    if cabe(lineas):
        return lineas, False
    lineas = encoger(lineas, de_rol, 12, 6, 30, lambda n, rol: (
        f"    … ({n} «{rol}» más, aquí en medio: si sabes cómo se llama el que buscas, ponlo en `target`) …"))
    if cabe(lineas):
        return lineas, False
    total = 0
    for i, linea in enumerate(lineas):
        total += len(linea) + 1
        if i >= tope_de_lineas or total > _TOPE_CARACTERES:
            return lineas[:i], True
    return lineas, False


class _Orden:
    """Lo que el motor espera como contexto: quién pide (`orch`) y qué (`orden`, `texto`)."""

    def __init__(self, orch, orden, texto=None):
        self.orch = orch
        self._args = {"orden": orden, "texto": texto}

    def arg(self, nombre, defecto=None):
        valor = self._args.get(nombre)
        return defecto if valor is None else valor


class Escritorio:
    """El escritorio de una máquina durante una misión."""

    # Un programa recién abierto pinta tarde: con menos de POCOS_ELEMENTOS elementos se espera
    # PAUSA_DE_PINTADO s y se relee, hasta cinco veces.
    POCOS_ELEMENTOS = 6
    PAUSA_DE_PINTADO = 1.2
    # Si el usuario no toca el teclado ni el ratón, en modo automático no se le pregunta
    # para usarlos: no hay nada suyo que pueda caer en otra ventana.
    AUSENTE_TRAS_MS = 45000
    # Cada cuántos segundos se mira si el usuario dejó la PC (si la usaba al empezar un juego).
    REMIRAR_SI_SE_QUEDA = 30.0
    # La espera al soltar tiene techo: ESPERA_DEL_LATIDO_S + ESPERA_DEL_FIN_S (7 s), bajo los 12 s
    # de `agente._soltar_aunque_la_paren`.
    ESPERA_DEL_LATIDO_S, ESPERA_DEL_FIN_S = 3.0, 4.0
    #: Cada cuánto se vuelve a mirar si la PC está bloqueada (s): es una orden de PowerShell por el túnel.
    REMIRAR_EL_BLOQUEO = 30.0
    # Profundidad al leer el árbol: `agent-desktop snapshot` baja 10 niveles por defecto; en
    # Chromium puede hacer falta más. Tope: 50.
    HONDURA = 50
    # La primera lista de la misión reutiliza la que leyó el Atlas principal en esa PC,
    # si tiene como mucho REUSAR_LISTA_DE_ATLAS_S segundos (`listar`).
    REUSAR_LISTA_DE_ATLAS_S = 20.0
    # Tras una orden de Office, la cinta y los diálogos se reusan hasta POR_FUERA_VALE_S s desde la
    # última lectura real.
    POR_FUERA_VALE_S = 120.0
    # Sin lista (`_sin_lista`), no se relee tras cada acción: se relee cada RELEER_SIN_LISTA_CADA
    # acciones o tras RELEER_SIN_LISTA_TRAS_S s.
    RELEER_SIN_LISTA_CADA = 5
    RELEER_SIN_LISTA_TRAS_S = 30.0
    # Órdenes del canal directo medidas por misión (peso y tiempo, en el registro `_web`); con esa
    # medida se decide si el canal se deja instalado.
    MEDIR_EL_CANAL = 5

    def __init__(self, transporte, preguntar: Optional[Callable[[str], Awaitable[str]]] = None,
                 modo_de_permisos: Any = None, ve_imagenes: bool = True):
        self.t = transporte
        self._preguntar = preguntar
        self._modo = str(getattr(modo_de_permisos, "value", modo_de_permisos) or "manual").lower()
        self._ve = bool(ve_imagenes)
        # Memoria del motor (`motor._esc_memoria`). `sobres` guarda el JSON de cada respuesta de
        # agent-desktop; `sin_lectura` evita una lectura propia al abrir.
        self._escritorio: Dict[str, Any] = {"lecturas": {}, "avisado": True, "sobres": [], "sin_lectura": True}
        self._loaded_skill_ids = {"escritorio"}
        self._captura_para_el_modelo: Optional[dict] = None
        # Fotos que esperan detrás de esa, en el mismo turno: las demás de un documento
        # (`_pendiente` con `otras`). Hasta FOTOS_AL_MODELO en total.
        self._otras_vistas: list = []
        self.ventana: Optional[dict] = None  # Claves: id, hwnd, app, titulo, modo, puerto, exe, pid.
        self.elementos: Dict[int, dict] = {}
        self.vista: str = ""
        self.capturas: list = []                # rutas (en este servidor) de las capturas de la misión
        self._ventanas: Dict[str, dict] = {}
        self._listado_en = 0.0
        self._del_menu: Dict[tuple, tuple] = {}  # (nombre, amplio) → (cuándo, lo que contestó el menú Inicio)
        self._abiertas_por_mi: set = set()  # programas (exe en minúsculas) que abrió esta misión
        self._en_blanco_al_abrir: set = set()  # Office que abrió la misión, con su documento en blanco
        self._desde = time.time()  # inicio de la misión: lo que ya corría antes es del usuario
        self._concedidos: set = set()
        self._prestados: set = set()  # programas a los que la misión prestó teclado y ratón
        # Programas en los que, en automático y sin preguntar, se usó el teclado o el ratón
        # del usuario mientras estaba en la PC. Van en el parte.
        self.con_el_delante: list = []
        # Pendientes de pasar a `con_el_delante` hasta que el ayudante confirme que actuó
        # (ver `_se_uso_con_el_delante`).
        self._con_el_delante_si_se_usa: set = set()
        # Ayudantes que ya contestaron en esta misión, y su cerrojo. La primera orden a
        # cada ayudante va sola (ver `_al_ayudante`).
        self._ayudante_ya_contesto: set = set()
        self._cerrojos_del_ayudante: Dict[tuple, asyncio.Lock] = {}
        self._prestado_de = 0  # ventana a la que devolver el foco; un menú lo retiene
        self._delante_por_mi = 0  # ventana que dejó delante esa acción (`_de_atlas`)
        self._emergentes: Dict[str, dict] = {}  # ventanas emergentes de una acción (menú, diálogo), por id
        self._anterior = ""                     # la ventana desde la que se pasó a una emergente
        self._anterior_visual = False  # manejo por lo que se ve; para reenviar la foto al volver
        # Lo cambiado en Office, por programa (ver `marcar_cambio_de_office`).
        self._cambios_de_office: Dict[str, dict] = {}
        self._clic_del_sistema = False  # clic propio de Office (la portada): no cambia el diseño
        self._asomadas: set = set()
        self._puntero: Optional[dict] = None
        # Frase de la acción en curso, para el usuario; se fija antes de cada acción y se quita al
        # acabar. La leen `_apuntar` y `_rotulo`.
        self.narracion = ""
        self._lienzo: Optional[tuple] = None  # (id de ventana, ancho, alto) de la última captura
        self._medida_web: Optional[tuple] = None  # (ancho, alto) de la página actual, en píxeles
        self.visual = False  # por coordenadas: tras cada acción va una captura nueva
        self._de_office: Optional[str] = None  # estado del documento tras la última orden de Office
        self._codigo = ""                       # el código del último error de agent-desktop
        self._apodos: Dict[str, str] = {}  # proceso de la ventana → nombre con que se pidió abrirlo
        self._siguiendo = False  # pasando a la ventana nueva de un programa (no se anida)
        self._retenida = ""  # Id de la ventana que queda delante al manejar por vista.
        self._queda: Dict[str, bool] = {}  # id de ventana → ¿se queda delante? (no la usaba el usuario)
        self._queda_mirado: Dict[str, float] = {}  # id de ventana → cuándo se comprobó por última vez
        self._juntando: Optional[list] = None  # Cadena de juego que viaja en `enviar_lo_juntado`.
        self._bloqueo = False  # Último chequeo: la PC estaba bloqueada (`bloqueada`).
        self._bloqueo_mirado = 0.0
        self._llanas: set = set()  # Ventanas leídas solo por encima, sin llegar al fondo.
        self._textos_fuera: list = []  # Texto en llano de la ventana, fuera de sus campos.
        self._textos_campos: list = []          # lo que hay escrito en sus campos de texto (en llano)
        self.ultima_prueba = ""                 # lo que el sistema comprobó tras el último texto enviado
        # Último texto escrito y sin enviar: (texto, veces que sale en la ventana fuera de sus
        # campos).
        self._escrito_sin_enviar: Optional[tuple] = None
        self._donde_sin_enviar = ""  # Dónde se escribió (`_donde_queda`).
        # Lo escrito en esta misión (TYPE y PASTE), para que un KEY enter no envíe ese texto.
        # Guarda los últimos TOPE_DE_ESCRITOS.
        self._escritos: list = []
        # Último texto que el sistema vio salir: (texto, dónde). Lo recoge el agente para no
        # reenviarlo.
        self.ultimo_envio: Optional[tuple] = None
        self._sin_mensajes: set = set()  # Ventanas que no admiten `mensajes`: usan el método normal.
        self._marco: dict = {}  # Caja de la ventana al leerla; indica qué está a la vista.
        self._leido: Optional[list] = None  # (x, y, ancho, alto) al leerla: ancla de posiciones.
        self._leido_medido = False  # Caja medida por el ayudante, no leída de la ventana.
        self._inquieta = False  # Si la ventana se movió en dos lecturas seguidas.
        self._releyendo = False  # Repite la lectura si la ventana se movió durante ella.
        self._sin_ancla: set = set()  # Ventanas con caja distinta a la del ayudante: sin ancla.
        self._miradas: Dict[str, int] = {}  # Id de ventana → relecturas si lleva una página dentro.
        self._puntero_leido: Optional[list] = None  # el ancla de la flecha pendiente
        self._cortes = 0  # Teclado cortado seguido: el usuario volvió a su ventana.
        self._sin_efecto: Dict[str, int] = {}  # Id de ventana → acciones por mensajes seguidas sin efecto.
        self.sin_mirar = False  # Sigue otra acción de la cadena: no se relee entre ambas.
        self._sin_ver = False  # Acción sin lectura posterior al acabar la cadena.
        # Modo de lectura (`ojos`) de la cadena: «al_final», «cada_paso» o "" (por defecto).
        # El agente lo fija y lo quita al acabar la cadena.
        self.ojos = ""
        # Paso que escribe: «escribe» (TYPE o PASTE), «envia» (TYPE con Intro) o «comprueba»; "" si
        # no. Con `ojos: al_final` se leen envíos y comprobaciones.
        self._paso_que_escribe = ""
        # Motivo de la última acción que no hizo el usuario; "" si no fue eso.
        # Cambio de ventana, movida, «Ahora no», uso de la PC o pantalla completa.
        self.motivo_suyo = ""
        self._estaba_ausente = False  # Último chequeo: el usuario no usaba la PC.
        self._presencia_sin_saber = False  # Último chequeo: la PC no indicó si el usuario la usaba.
        self.boton_cortado = False  # Clic mantenido soltado antes de tiempo; lo lee la tarjeta.
        self._suyo_en: Optional[float] = None  # Último toque del usuario a la PC (sin contar el asistente).
        self._ultimo_fisico = 0.0  # Fin de la última acción del usuario con teclado o ratón.
        # Fin de la última orden que pudo generar entrada sin ser `fisico`:
        # cuenta como del asistente (`_anotar_su_entrada`).
        self._ultima_entrada_mia = 0.0
        # Ventana que se pone delante al pulsarla si el asistente la necesita.
        # Solo vale hasta acabar la cadena si el usuario usa la PC.
        self._al_pulsar = ""
        self._al_pulsar_mision = False
        # Última ventana del usuario conocida, sin las del asistente.
        # Si el túnel pierde una orden que retiene, se devuelve el foco (`_tras_pulsar`).
        self._su_ventana = 0
        # Ventanas que una orden dejó delante mientras retenía el foco.
        # Si quedan delante al devolver la suya, no cuenta como recuperada (`o_si_delante`).
        self._dejadas_delante: set = set()
        # Manejadores de las ventanas elegidas; al soltarlas se marcan en `_DEJADAS`.
        # Así `_suya_de_verdad` no toma por del usuario una que no tocó.
        self._manejadas: set = set()
        # Ventanas que abre la misión por `del_programa`, aunque no se elijan.
        # Son de la misión en `_carga_de_devolver` y `_dejar_constancia`.
        self._abiertas_al_abrir: set = set()
        # Lo fija el agente en un paso que crea algo a la vista seguido de otra creación.
        # Ese paso se lee y fotografía igualmente (`_sin_leer_entre_pasos`).
        self.mirar_tras_el_paso = False
        # Ventanas de otro programa nacidas en la última orden; `_sin_querer`, por id: {titulo,
        # programa, al, dudosa}. CLOSE_WINDOW pregunta antes de cerrarlas.
        self._de_otros_pendientes: list = []
        self._sin_querer: Dict[str, dict] = {}
        self._automaticas: list = []            # capturas que se tomaron solas (se borran al terminar)
        self.acciones = 0
        # En modo diseño (`mirar`) cada cambio visible pide una foto (`_mirar_al_acabar`).
        # Al acabar la cadena, una sola (`mirar_si_hace_falta`).
        self.mirar = False
        self._mirar_al_acabar = False
        # Última imagen vista: {ruta, tipo, rotulo, ventana, acciones, huella}.
        # Vale mientras la ventana no cambie y no haya acciones.
        self.vigente: Optional[dict] = None
        # Misión por WhatsApp (`origen`): el usuario puede no estar delante de la PC.
        # Solo entonces, una mirada pone encima la ventana tapada (`captura`).
        self.por_whatsapp = False
        # Rutas en la PC de lo que Office guardó en la misión, según el ayudante.
        # Van al parte; se envían si el usuario las pide.
        self.guardados: list = []
        # Lo guardado en la nube (OneDrive, SharePoint) llega como dirección https, no como ruta
        # local. Va al parte tal cual, no al entregable.
        self.guardados_en_la_nube: list = []
        # Si la última orden de Office cambió el documento: todas sus operaciones si salió bien,
        # o solo las anteriores a la que falló.
        self.office_cambio = False
        # Motivo del rechazo de Office; vacío si salió bien o no llegó a Office.
        # Lo lee PASTE para decidir si pega tras un `copiar_de` fallido.
        self.ultimo_fallo_de_office = ""
        # Programas cuya pregunta de permiso caducó en la misión. No se vuelven a preguntar:
        # cuentan como no (`_autorizar`).
        self._sin_respuesta: set = set()
        # Último estado del documento de Office leído desde dentro. `_de_office` se consume en la
        # lectura siguiente, así que al terminar ya no está disponible.
        self.documento_leido = ""
        # Portapapeles de la misión (`COPY`): solo en memoria, nunca el de Windows.
        # {tipo, texto, filas, textos, origen, referencia, medida, etiqueta}.
        self.portapapeles: Optional[dict] = None
        #: La última respuesta del canal directo (`_accion_web`): de ahí sale cuánto tenía un campo antes de escribirle.
        self._ultima_web: dict = {}
        # Imágenes de la misión: {nombre, ruta_pc, ruta_local, descripcion, medida, base, nota}.
        # Van al parte; `imagen` de Office las acepta por nombre.
        self.imagenes: list = []
        # Última lectura de Office desde fuera (`POR_FUERA_VALE_S`).
        # {hwnd, texto, elementos, cuando, acciones}; cualquier acción externa la invalida.
        self._por_fuera: Optional[dict] = None
        # Última lectura válida: (id de ventana, cuándo, `acciones` en ese momento). Evita releer
        # la ventana tras cada acción (RELEER_SIN_LISTA_CADA).
        self._ultima_lectura: Optional[tuple] = None
        self._medidas_del_canal = 0  # Órdenes del canal directo medidas (`MEDIR_EL_CANAL`).
        # Lectura cortada: lo último de la ventana puede faltar; WAIT «quieta» compara con fotos.
        # Con misión por tiempo, la espera nunca pasa de su fin.
        self._lista_cortada = False
        self.hasta: Optional[float] = None
        # Última foto limpia de cada ventana: {id: {ruta, acciones, huella}}.
        # `ampliar` recorta de ella sin ir a la PC mientras no haya acciones.
        self._ultima_foto: Dict[str, dict] = {}
        # Zona ampliada de `ampliar` (ventana, x, y, ancho, alto, huella).
        # Mientras valga, `x` e `y` van sobre esa imagen; `_punto` las pasa a la ventana.
        self._zona: Optional[tuple] = None
        # Tipo de la última imagen enviada al modelo (`tipo` de `_pendiente`: 'ventana',
        # 'pantalla', 'paginas'…). La `zona` se recorta de esa imagen.
        self._ultima_imagen = ""
        # Duración (s) de la última lectura de `ver`. Si supera LECTURA_PARA_NUMEROS_S,
        # no se relee la foto para los números (`_sigue_igual_tras_la_foto`).
        self._tarda_la_lectura = 0.0
        # Clave de lo leído en cada ventana del Explorador (`_clave_del_explorador`): respuesta del
        # ayudante a `explorador`. Una sola vez por carpeta.
        self._del_explorador: Dict[tuple, dict] = {}
        # Manejadores de explorer.exe que no son carpetas (barra de tareas, escritorio, diálogo de
        # copia). Por manejador: su clase no cambia con el título.
        self._no_son_carpetas: set = set()
        # Programas (en minúsculas) sin ratón ni teclado, con su motivo: «Ahora no» o pantalla
        # completa. Se consulta sin viaje a la PC (`_ya_dijo_que_no`).
        self._no_ahora: Dict[str, str] = {}
        # Respuestas del aviso: [(programa, motivo o «dado», ms que duró)].
        # Solo lo que contestó el ayudante.
        self.avisos: list = []
        # Evita que la PC se suspenda (`mantener_despierta`): momento del último latido
        # y si llegó a activarse.
        self._despierta_en = 0.0
        self._despierta = False
        self._latiendo = 0                      # latidos en camino (`soltar` los espera antes del `fin`)

    # Motor
    def _modelo_del_agente_ve(self) -> bool:
        """El motor toma y guarda la captura siempre. No se enseña a un modelo sin visión: lo
        decide el agente con `_ve`.

        Con un modelo solo de texto se sigue devolviendo la ruta de la captura, para entregarla.
        """
        return True

    async def _ayuda(self, accion, carga, plazo):
        """El ayudante de la PC, con el puntero pendiente pegado a la primera orden que actúa."""
        if self._puntero and (accion in ("texto", "pulsar", "mensajes") or (
                accion == "orden" and any(a in _ACCIONES_DEL_MOTOR for a in (carga.get("args") or [])))):
            carga, self._puntero = dict(carga, puntero=self._puntero), None
            if self._puntero_leido and "leido" not in carga:
                # La flecha apunta a donde se leyó el elemento; el ayudante la mueve con la
                # ventana.
                carga["leido"] = self._puntero_leido
        if accion == "fisico" or (accion == "orden" and carga.get("prestar") and not carga.get("seguir")):
            # El aviso solo va con el teclado o el ratón del usuario. Su cuenta atrás alarga el
            # plazo. Una `seguir` sobre ventana ya delante de Atlas no lo lleva.
            carga, plazo = dict(carga, aviso=self._aviso()), plazo + AVISO_PLAZO_EXTRA_S
        pausa = self._su_pausa(accion, carga)
        if pausa:
            # No quitar el teclado al usuario mientras escribe (ver `ESPERAR_SU_PAUSA`):
            # esperar alarga la orden.
            carga = dict(carga, pausa=pausa)
            plazo += TOPE_DE_SU_PAUSA_MS / 1000.0 if pausa.get("esperar") else 0.0
        return await self._al_ayudante(accion, carga, plazo)

    def _su_pausa(self, accion, carga) -> Optional[dict]:
        """Qué pedir al ayudante para no quitar el teclado al usuario, o None.

        `esperar`: la orden pone delante una ventana.
        `cortar`: ya la tiene Atlas; si el usuario la teclea, devuelve la suya (`devolver_a`).
        """
        if not ESPERAR_SU_PAUSA or not getattr(self.t, "es_windows", False) or not isinstance(carga, dict):
            return None
        if accion == "fisico":
            ventana = int(carga.get("ventana") or 0)
            esperar, cortar = bool(ventana), bool(ventana) and ventana in self._delante_de_atlas()
        elif accion == "orden":
            ventana = int(carga.get("traer") or carga.get("objetivo") or 0)
            seguir = bool(carga.get("seguir"))
            cortar = bool(ventana) and seguir
            se_pone = str(ventana) in (self._escritorio.get("se_ponen_delante") or [])
            esperar = bool(ventana) and ((bool(carga.get("prestar")) and not seguir)
                                         or ((bool(carga.get("quedarse")) or seguir) and se_pone))
        else:
            return None
        if not (esperar or cortar):
            return None
        pausa = {"ms": int(SU_PAUSA_MS), "tope_ms": int(TOPE_DE_SU_PAUSA_MS), "presente_ms": int(self.AUSENTE_TRAS_MS)}
        if esperar:
            pausa["esperar"] = True
        if cortar:
            pausa.update(cortar=True, devolver_a=int(self._prestado_de or 0) or int(getattr(self, "_su_ventana", 0) or 0),
                         reciente_ms=int(TECLEA_AHORA_MS))
        return pausa

    def _delante_de_atlas(self) -> set:
        """Ventanas que Atlas deja delante: `_al_pulsar`, `_delante_por_mi`, `_retenida`.

        La de una acción física dura mientras quede algo retenido. Devolverla sin borrar evita
        cortar la que el usuario recuperó.
        """
        por_mi = int(self._delante_por_mi or 0) if (self._prestado_de or self._al_pulsar) else 0
        return {h for h in (motor._esc_hwnd(self._al_pulsar) if self._al_pulsar else 0, por_mi,
                            motor._esc_hwnd(self._retenida) if self._retenida else 0) if h}

    def _aviso(self) -> dict:
        """Datos del aviso de pantalla (ver BLOQUEAR_SI_LA_USA): cuenta atrás, si frena y qué dice
        (`narracion`).

        Presencia según AUSENTE_TRAS_MS, como al preguntar. `de_atlas`: ventana que Atlas
        retiene, si la hay.
        """
        aviso = {"ms": AVISO_MS, "presente_ms": int(self.AUSENTE_TRAS_MS), "quieto_ms": AVISO_QUIETO_MS,
                 "max_ms": AVISO_MAXIMO_MS, "bloquear": bool(BLOQUEAR_SI_LA_USA), "programa": self._programa(),
                 "que": _linea(getattr(self, "narracion", ""), 60)}
        de_atlas = self._de_atlas()
        if de_atlas:
            aviso["de_atlas"] = de_atlas
        return aviso

    def _de_atlas(self) -> int:
        """Manejador de la que Atlas tiene delante a propósito (`_retenida`, o la que retuvo una
        acción física), o 0.

        Su pantalla completa no es del usuario (`SuyaACompleta`): en Steam devolvería
        `pantalla_completa`.
        """
        if self._retenida:
            return motor._esc_hwnd(self._retenida)
        return int(self._delante_por_mi or 0) if self._prestado_de else 0

    def _cerrojo_del_ayudante(self, cual: str) -> asyncio.Lock:
        """Cerrojo de la primera orden al ayudante `cual` en esta misión.

        Uno por bucle de asyncio: un cerrojo se ata al bucle en el que espera alguien.
        """
        clave = (cual, asyncio.get_running_loop())
        cerrojo = self._cerrojos_del_ayudante.get(clave)
        if cerrojo is None:
            cerrojo = self._cerrojos_del_ayudante[clave] = asyncio.Lock()
        return cerrojo

    async def _al_ayudante(self, accion, carga, plazo):
        """Orden al ayudante de la PC. Hasta su primera respuesta en la misión van de una en una.

        Si `despierta` compila en paralelo, la huella queda sellada sin ayudante. Un
        `por_el_camino` no cuenta como respuesta.
        """
        retiene = accion == "orden" and bool(carga.get("quedarse") or carga.get("seguir"))
        if (accion == "asomar" or retiene) and "de_atlas" not in carga and self._de_atlas():
            # Ver `_de_atlas`. Vale también para una orden que deja delante una ventana que se pone
            # sola: lo que retiene Atlas no es del usuario.
            carga = dict(carga, de_atlas=self._de_atlas())
        if retiene and carga.get("seguir") and self._dejadas_delante and "o_si_delante" not in carga:
            carga = dict(carga, o_si_delante=sorted(self._dejadas_delante))
        cual = motor.escritorio_cual_ayudante(accion)
        if cual not in self._ayudante_ya_contesto:
            async with self._cerrojo_del_ayudante(cual):
                if cual not in self._ayudante_ya_contesto:
                    res = await self.t.ayuda(accion, carga, plazo)
                    if isinstance(res, dict) and not res.get("por_el_camino"):
                        self._ayudante_ya_contesto.add(cual)
                    return self._tras_el_ayudante(accion, carga, res)
        return self._tras_el_ayudante(accion, carga, await self.t.ayuda(accion, carga, plazo))

    # Órdenes que pueden generar entrada (no `fisico`): el vigía puede pulsar Alt al devolver
    # el foco. No cuentan lecturas ni órdenes frenadas por el aviso.
    _PUEDEN_GENERAR_ENTRADA = frozenset({"orden", "texto", "pulsar", "cerrar", "mostrar", "abrir", "asomar", "devolver",
                                         "agrandar"})

    def _tras_el_ayudante(self, accion, carga, res):
        """Devuelve `res` sin cambios y anota cuándo acabó una orden con entrada
        (`_ultima_entrada_mia`).

        En un `foco` anota también cuándo tocó el usuario la PC (`_anotar_su_entrada`).
        """
        if accion == "abrir":
            # Solo las de `del_programa`: otras ventanas nuevas (una llamada, un PDF) acabarían en
            # `_DEJADAS`. Sin `del_programa` o con una carpeta, ninguna.
            for h in motor._esc_json_del_ayudante(res).get("del_programa") or []:
                try:
                    self._abiertas_al_abrir.add(int(h))
                except (TypeError, ValueError):
                    pass
        if accion in self._PUEDEN_GENERAR_ENTRADA and not (accion == "orden" and (
                str(((carga or {}).get("args") or [""])[0]) in motor._ESC_NO_ROBAN
                or motor._esc_aviso_de(res.get("output") if isinstance(res, dict) else "").get("motivo"))):
            self._ultima_entrada_mia = time.time()
        elif accion == "foco":
            self._anotar_su_entrada(motor._esc_json_del_ayudante(res))
        return res

    async def _sin_pisar_su_instalacion(self, hacer, cual: str = "ayudante"):
        """Hasta la primera respuesta del ayudante en la misión, espera a la orden que lo pueda
        estar instalando (`_al_ayudante`).

        `hacer` es una función sin argumentos que devuelve lo que hay que esperar.
        """
        if cual in self._ayudante_ya_contesto:
            return await hacer()
        async with self._cerrojo_del_ayudante(cual):
            return await hacer()

    async def _menu(self, nombre, amplio, abrir=True):
        """Abre un programa desde el menú Inicio de esa máquina, o solo lo busca con `abrir=False`.

        La búsqueda del ejecutable y el motor comparten una caché de 20 s.
        """
        clave = (str(nombre or "").strip().lower(), bool(amplio))
        if not abrir:
            visto = self._del_menu.get(clave)
            if visto and time.time() - visto[0] < 20.0:
                return dict(visto[1])
        dicho = await self.t.menu(nombre, amplio, abrir)
        if not abrir and isinstance(dicho, dict):
            self._del_menu[clave] = (time.time(), dict(dicho))
        return dicho

    async def _dice(self, accion: str, carga: dict, plazo: float = 30.0) -> dict:
        """Una orden al ayudante y su respuesta ya leída (`{}` si no hay ayudante o no contestó)."""
        try:
            return motor._esc_json_del_ayudante(await self._al_ayudante(accion, carga, plazo))
        except Exception:
            return {}

    async def _motor(self, argv: list, texto=None) -> Tuple[str, Optional[dict]]:
        """Ejecuta una orden de agent-desktop con el vigía del foco. Devuelve `(texto, sobre)`."""
        self._escritorio["sobres"] = []
        dicho = await motor.escritorio_ejecutar(_Orden(self, list(argv), texto), self.t.correr, self.t.capturar,
                                                self.t.donde, menu=self._menu, ayuda=self._ayuda)
        sobres = self._escritorio.get("sobres") or []
        return str(dicho or ""), (sobres[-1].get("sobre") if sobres else None)

    # Permisos
    async def _autorizar(self, programa: str, que: str, critica: bool = False, pregunta: str = "",
                         con_aviso: bool = False) -> Tuple[bool, str]:
        """Devuelve `(sí, motivo si no)`. Mirar no pide permiso; actuar sigue el modo de permisos.

        Una pregunta por programa y misión; la de quien llama (`pregunta`) se hace siempre.
        En modo automático no se pregunta.
        """
        programa = (programa or "ese programa").strip()
        clave = programa.lower()
        # «Siempre» vale solo en esta PC: ver `_SIEMPRE`.
        para_siempre = f"{_nodo_de(self.t) or 'local'}|{clave}"
        if self._modo in _MODOS_SOLO_LECTURA:
            return False, ("estás en modo solo lectura: puedo mirar tus ventanas pero no manejarlas. "
                           "Cambia el modo de permisos y vuelve a pedirlo")
        if not critica and (self._modo == "auto" or clave in self._concedidos or para_siempre in _SIEMPRE):
            return True, ""
        propia = bool(pregunta)
        if critica and not propia:
            if clave in self._prestados:
                return True, ""
            if self._modo == "auto":
                if not await self._ausente() and programa not in self.con_el_delante:
                    # Va al parte solo si el ayudante confirma que actuó
                    # (`_se_uso_con_el_delante`). Con «Ahora no» o pantalla completa no se tocó
                    # nada y no se anota.
                    self._con_el_delante_si_se_usa.add(programa)
                self._prestados.add(clave)
                return True, ""
        if self._preguntar is None:
            return (False, "hace falta tu permiso y en esta sesión no hay a quién pedírselo") if critica else (True, "")
        if propia:
            pass  # Quien llama ya pregunta: reabrir no es cosa del teclado.
        elif critica:
            # Ventana que se pone delante sola al pulsarla: no va y viene con cada acción (ver
            # `_retencion_al_pulsar`), y la pregunta no lo promete.
            cuanto = ("su ventana se quedará delante mientras trabajo en ella (al terminar te devuelvo la tuya), y "
                      "lo que teclees mientras tanto puede caer ahí" if self._se_queda_delante() else
                      "su ventana se pone delante sola al pulsarla: si no estás usando la PC, se quedará delante mientras "
                      "trabajo en ella; si la estás usando, mientras hago cada tanda de acciones. Al terminar te devuelvo la "
                      "tuya, y lo que teclees mientras tanto puede caer ahí" if self._se_pone_delante_sola() else
                      "su ventana se pondrá delante unos instantes cada vez que actúe, hasta terminar este encargo, y "
                      "lo que teclees en ese momento puede caer ahí")
            # Si el usuario usa la PC, antes sale un aviso que puede parar, solo si la acción lo
            # lleva (`con_aviso`). La pregunta no promete lo que no sale.
            avisara = (f" Si estás usando la PC, antes te aviso en la pantalla con una cuenta atrás de {AVISO_MS // 1000} s "
                       f"y lo puedes parar con «Ahora no»." if con_aviso else "")
            # En otra PC la pregunta nombra esa PC y va al usuario, no a quien esté delante.
            # En la principal dice «tu teclado y tu ratón de verdad».
            otra = self._otra_pc()
            de_quien = f"el teclado y el ratón de verdad de {otra}" if otra else "tu teclado y tu ratón de verdad"
            pregunta = (f"Para {_para_el_usuario(que)} necesito usar {de_quien} en {programa}: "
                        f"{cuanto}.{avisara} ¿Lo hago?\n1 · sí    2 · no")
        else:
            pregunta = (f"¿Puedo manejar {programa} en {self._otra_pc() or 'tu PC'} para esto? Voy a "
                        f"{_para_el_usuario(que)}. No te quito el "
                        f"teclado: lo verás moverse solo.\n1 · sí    2 · siempre con {programa}    3 · no")
        # Caducado, un permiso cuenta como no el resto de la misión (por programa o por lo pedido).
        # Que no se repita lo impone el sistema, no el prompt.
        caducadas = self.__dict__.setdefault("_sin_respuesta", set())
        sin_respuesta = f"{clave}|{_llano(que)}" if propia else clave
        if sin_respuesta in caducadas:
            sobre = f"si podía {que}" if propia else f"por {programa}"
            return False, (f"ya se le preguntó {sobre} y no contestó a tiempo: en esta misión no se hace (no se le "
                           f"vuelve a preguntar). Sigue con lo que no lo necesite y déjalo pendiente en el DONE")
        crudo = await self._preguntar(pregunta)
        if not str(crudo or "").strip():
            # Si la pregunta caduca, el buzón contesta "" (nunca un sí): cuenta como no. Se informa
            # de que no contestó, para que siga con lo demás.
            caducadas.add(sin_respuesta)
            return False, (f"no contestó a tiempo a la pregunta de permiso para {que} (caducó): no se hizo. Sigue con "
                           f"lo que no lo necesite y déjalo pendiente en el DONE")
        dicho = _llano(crudo)
        if critica:
            si = dicho in ("1", "s", "si", "y", "yes") or dicho.startswith(("si", "dale", "vale", "ok", "claro", "hazlo", "adelante", "autoriz"))
            if si and not propia:
                # Un sí vale para el resto de la misión con ese programa, y cubre también lo que va
                # sin el teclado del usuario.
                self._prestados.add(clave)
                self._concedidos.add(clave)
            return (True, "") if si else (False, "el usuario no dio permiso para usar su teclado y su ratón"
                                          if "teclado" in pregunta else f"el usuario no dio permiso para {que}")
        if dicho == "2" or dicho.startswith("siempre"):
            _SIEMPRE.add(para_siempre)
            self._concedidos.add(clave)
            return True, ""
        if dicho in ("1", "s", "si", "y", "yes") or dicho.startswith(("si", "dale", "vale", "ok", "claro", "hazlo", "adelante", "autoriz", "puedes")):
            self._concedidos.add(clave)
            return True, ""
        return False, f"el usuario no dio permiso para manejar {programa}"

    def _otra_pc(self) -> str:
        """Nombre de la PC de las ventanas de la misión si no es la principal; si no, cadena vacía.

        Lo da `transporte.como_se_llama_la_pc`.
        """
        try:
            from escritorio import transporte
            return transporte.como_se_llama_la_pc(getattr(self.t, "nodo", None))
        except Exception:
            return ""

    def _programa(self) -> str:
        """Nombre del programa de la ventana actual, como se le dice al usuario («Excel», no
        «EXCEL»).
        """
        v = self.ventana or {}
        de_office = oficina.NOMBRES.get(oficina.programa_de(v.get("app")))
        if de_office:
            return de_office
        # Se nombra como lo pidió el usuario («Steam»), no por el proceso de la ventana
        # («steamwebhelper»).
        proceso = _llano(re.sub(r"\.exe$", "", str(v.get("app") or ""), flags=re.IGNORECASE))
        apodo = self._apodos.get(proceso)
        if apodo:
            return apodo
        # Sin apodo, usa el título de la ventana si el proceso lo contiene
        # (steamwebhelper «Steam», RobloxPlayerBeta «Roblox»).
        titulo = str(v.get("titulo") or "").strip()
        if titulo and len(titulo) <= 30 and len(_llano(titulo)) >= 3 and _llano(titulo) in proceso:
            return titulo
        return re.sub(r"\.exe$", "", str(v.get("app") or v.get("titulo") or "ese programa"), flags=re.IGNORECASE)

    async def _pedir(self, que: str) -> Tuple[bool, str]:
        return await self._autorizar(self._programa(), que)

    # Aviso de la pantalla del usuario.
    def _ya_dijo_que_no(self) -> str:
        """Motivo por el que no se puede usar ratón ni teclado en el programa actual («No se hizo:
        …»), o cadena vacía si se puede.

        Tras un «Ahora no» del usuario en la misión no se vuelve a preguntar.
        """
        programa = self._programa()
        motivo = self._no_ahora.get(programa.lower(), "")
        if motivo == "aviso_cancelado":
            return (f"No se hizo: en esta misión él ya pulsó «Ahora no» en el aviso de su pantalla para {programa}, y ahí "
                    f"no se vuelve a usar su ratón ni su teclado. Sigue por otro camino (por dentro, por mensajes) o déjalo "
                    f"pendiente en el DONE.")
        if motivo == "pantalla_completa":
            return (f"No se hizo: en esta misión ya se vio que él tiene un programa a pantalla completa (un juego, un vídeo "
                    f"o una presentación), y en {programa} no se vuelve a intentar con su ratón y su teclado: no se le quita "
                    f"la pantalla. Sigue con lo que va por dentro y deja esto pendiente en el DONE.")
        return ""

    def _por_el_aviso(self, motivo: str, ms=0, devuelto: bool = False) -> str:
        """Anota en el parte por qué el aviso no dejó actuar (`aviso_cancelado`, `esta_usandola`,
        `pantalla_completa`).

        «Ahora no» y la pantalla completa valen para la misión en ese programa.
        """
        programa = self._programa()
        self.avisos.append((programa, motivo, int(ms or 0)))
        self.motivo_suyo = str(motivo or "aviso")  # Lo decidió el usuario o su pantalla.
        frase = _FALLOS_DEL_FISICO.get(motivo) or "el aviso de su pantalla no dejó usar su ratón y su teclado"
        if motivo == "volvio_a_usarla":
            # Sin ventana que devolver no se promete devolución (ver `_ya_no_se_retiene`).
            pendiente = bool(self._prestado_de) and not devuelto
            self._ya_no_se_retiene(devuelto)
            frase += (". Su ventana ya se le devolvió" if devuelto else
                      ". Su ventana se le devuelve al acabar esta cadena" if pendiente else "")
        if motivo in ("aviso_cancelado", "pantalla_completa"):
            self._no_ahora[programa.lower()] = motivo
        elif motivo in ("esta_usandola", "sigue_usandola"):
            # Como `perdio_el_foco` (`_fisico`): a la segunda seguida no se insiste.
            self._cortes += 1
            if self._cortes >= 2:
                frase += (f". ⚠️ Van {self._cortes} veces seguidas: él está usando su PC. NO repitas esto ni nada que "
                          f"necesite su teclado o su ratón: termina con DONE diciendo qué quedó hecho y qué falta, para que "
                          f"lo pida cuando no esté escribiendo")
        return f"No se hizo: {frase}."

    def _ya_no_se_retiene(self, devuelto: bool) -> None:
        """Cuando el usuario vuelve a usar la PC con una ventana de Atlas delante. Sin a quién
        devolverla (`_prestado_de` vacío), esa ventana deja de contar como de Atlas: la siguiente
        acción no la corta.
        """
        v = self.ventana or {}
        if v.get("id"):
            self._queda[v["id"]], self._queda_mirado[v["id"]] = False, time.time()
        if devuelto or not self._prestado_de:
            self._al_pulsar, self._al_pulsar_mision = "", False
            self._prestado_de = self._delante_por_mi = 0
            self._retenida = ""
            self._dejadas_delante.clear()
        else:
            self._al_pulsar_mision = False

    def _aviso_dado(self, ms) -> None:
        """Registra en el parte que se avisó al usuario y se actuó."""
        self.avisos.append((self._programa(), "dado", int(ms or 0)))

    def _se_uso_con_el_delante(self, programa: str) -> None:
        """Anota en el parte la acción con el teclado y el ratón del usuario en `programa`,
        si quedó pendiente.

        Solo tras la respuesta del ayudante: con «Ahora no» el parte afirmaría
        una acción que no se hizo.
        """
        if programa in self._con_el_delante_si_se_usa:
            self._con_el_delante_si_se_usa.discard(programa)
            if programa not in self.con_el_delante:
                self.con_el_delante.append(programa)

    def _con_aviso(self, juicio: dict) -> bool:
        """Indica si la orden de agent-desktop lleva el aviso de la pantalla del usuario: un `foco`
        sin `asoma` lanzado con `prestar`.

        `focus-window` va sin vigía; sin ayudante, por `correr`, sin aviso.
        """
        return (bool(juicio.get("foco")) and not juicio.get("asoma") and juicio.get("sub") != "focus-window"
                and juicio.get("sub") not in motor._ESC_NO_ROBAN and self._escritorio.get("ayudante") is not False)

    async def _ausente(self) -> bool:
        """Si el usuario lleva un rato sin tocar el teclado ni el ratón de esa PC (según Windows).
        """
        dicho = await self._dice("foco", {}, 20.0)
        ultima = self._anotar_su_entrada(dicho)
        if ultima is None:
            # Si la PC no dice cuándo la tocó el usuario (no contesta o el túnel está cortado),
            # no se afirma que la estaba usando (`_su_teclado_un_rato`).
            self._presencia_sin_saber = True
            return False            # no se sabe: se pregunta
        self._presencia_sin_saber = False
        suyo = self._suyo_en if self._suyo_en is not None else ultima
        self._estaba_ausente = (time.time() - suyo) * 1000.0 >= self.AUSENTE_TRAS_MS
        return self._estaba_ausente

    def _anotar_su_entrada(self, dicho) -> Optional[float]:
        """Apunta cuándo tocó el usuario la PC por última vez, según `foco`.
        Devuelve ese momento, o None si la PC no lo dijo.

        Una entrada anterior a la última de Atlas (3 s de margen) es de Atlas.
        """
        try:
            quieto = int(dicho.get("inactivo_ms"))
        except (TypeError, ValueError, AttributeError):
            return None
        ahora = time.time()
        ultima = ahora - quieto / 1000.0  # Última entrada de teclado o ratón en esa PC, de cualquiera.
        if not self._anotar_suya_ms(dicho.get("suya_ms"), ahora):
            mia = max(float(self._ultimo_fisico or 0.0), float(getattr(self, "_ultima_entrada_mia", 0.0) or 0.0))
            if not (mia and ultima <= mia + 3.0):
                self._suyo_en = ultima
        # Apunta la ventana del usuario tras saber cuándo la tocó. Así se sabe si la
        # ventana de delante la dejó una misión anterior (`_suya_de_verdad`).
        self._apuntar_su_ventana(dicho.get("ventana"))
        return ultima

    def _anotar_suya_ms(self, suya, ahora: Optional[float] = None) -> bool:
        """Guarda en `_suyo_en` el `suya_ms` de la PC: hace cuánto tocó el usuario la PC, sin contar
        a Atlas. Lo traen `foco`, `orden` y `fisico`.

        Devuelve False si no vino.
        """
        if isinstance(suya, (int, float)) and not isinstance(suya, bool) and suya >= 0:
            self._suyo_en = (time.time() if ahora is None else ahora) - float(suya) / 1000.0
            return True
        return False

    def _apuntar_su_ventana(self, ventana) -> None:
        """Apunta en `_su_ventana` la última ventana del usuario: nunca una de Atlas.

        A ella se devuelve el foco si se pierde la respuesta de una orden retenida
        (`_tras_pulsar`).
        """
        try:
            h = int(ventana or 0)
        except (TypeError, ValueError):
            return
        if h and h in self._dejadas_por_la_anterior():
            h = int((_DEJADAS.get(_nodo_de(self.t) or "") or {}).get("suya") or 0)
        # Tampoco es del usuario un menú o diálogo abierto por una acción de Atlas
        # (`_emergentes`): al soltar, esa ventana ya no existirá.
        if (h and h not in (motor._esc_hwnd((self.ventana or {}).get("id")), self._de_atlas(),
                            motor._esc_hwnd(self._al_pulsar)) and h not in self._dejadas_delante
                and h not in {motor._esc_hwnd(i) for i in self._emergentes}):
            self._su_ventana = h

    # Ventana del usuario.
    def _dejadas_por_la_anterior(self) -> set:
        """Ventanas de la misión anterior (`_DEJADAS`), si el usuario no ha tocado la PC desde su
        última acción.

        Vacío si no las hay, si la tocó después o si no se sabe cuándo.
        """
        dejadas = _DEJADAS.get(_nodo_de(self.t) or "")
        suyo_en = getattr(self, "_suyo_en", None)
        if not dejadas or suyo_en is None or suyo_en > float(dejadas.get("t") or 0.0) + MARGEN_DE_SU_ENTRADA_S:
            return set()
        return set(dejadas.get("ventanas") or ())

    def _suya_de_verdad(self, h, propia: int = 0) -> int:
        """Devuelve la ventana que debe tener el foco si lo de delante es `h`. Si `h` es de Atlas,
        vale `_su_ventana`, salvo que el usuario la haya usado después; con el usuario delante,
        manda lo de delante.
        """
        try:
            h = int(h or 0)
        except (TypeError, ValueError):
            h = 0
        de_atlas = self._dejadas_por_la_anterior()
        if propia:
            de_atlas |= set(self._dejadas_delante) | {int(propia), int(self._de_atlas() or 0),
                                                       int(motor._esc_hwnd(self._al_pulsar) or 0)}
        de_atlas.discard(0)
        if h and h not in de_atlas:
            return h
        suya = int(self._su_ventana or 0)
        return suya if suya and suya not in de_atlas else h

    def _dejar_constancia(self) -> None:
        """Guarda en `_DEJADAS` las ventanas de la misión, la del usuario y cuándo actuó Atlas por
        última vez. Si no se sabe cuál es la del usuario, borra lo anterior.
        """
        nodo = _nodo_de(self.t) or ""
        ventanas = (set(self._manejadas) | set(self._dejadas_delante) | self._dejadas_por_la_anterior()
                    | {int(self._delante_por_mi or 0)} | set(getattr(self, "_abiertas_al_abrir", None) or ()))
        ventanas.discard(0)
        suya = int(self._su_ventana or 0)
        if not suya or suya in ventanas:
            _DEJADAS.pop(nodo, None)
            return
        cuando = max(float(self._ultimo_fisico or 0.0), float(getattr(self, "_ultima_entrada_mia", 0.0) or 0.0),
                     float(self._desde or 0.0))
        _DEJADAS[nodo] = {"ventanas": sorted(ventanas), "suya": suya, "t": cuando}

    async def listar(self, vale_reciente: bool = False) -> list:
        """Devuelve las ventanas abiertas, recordadas por su id. Con `vale_reciente`, sirve una
        lista de menos de 4 s para no pedirla otra vez por el túnel.
        """
        if vale_reciente and self._ventanas and time.time() - self._listado_en < 4.0:
            return list(self._ventanas.values())
        if not self._listado_en and not vale_reciente:
            de_atlas = await self._lista_de_atlas()
            if de_atlas is not None:
                return de_atlas
        _texto, sobre = await self._motor(["list-windows"])
        datos = (sobre or {}).get("data") if isinstance(sobre, dict) and sobre.get("ok") else None
        ventanas = [v for v in (datos or []) if isinstance(v, dict) and v.get("id")]
        self._ventanas = {str(v["id"]): v for v in ventanas}
        self._listado_en = time.time()
        nodo = _nodo_de(self.t)
        if ventanas and _ABIERTO.get("defecto") in (None, nodo):
            # Guarda la lista en `_ABIERTO` solo si es la PC por defecto (o aún no se sabe
            # cuál es). La de otra PC no se presenta como la del usuario.
            _ABIERTO.update(t=time.time(), lineas=resumir_ventanas(ventanas), datos=[dict(v) for v in ventanas], nodo=nodo)
        return ventanas

    async def _lista_de_atlas(self) -> Optional[list]:
        """Ventanas que leyó el Atlas principal en este turno, sin viaje; None si no vale.

        Recuerda el programa de cada una (`motor._esc_recordar_ventanas`), o `--window-id` en una
        consola no se niega.
        """
        nodo = _nodo_de(self.t)
        tarea = _ABIERTO.get("tarea") if _ABIERTO.get("bucle") is asyncio.get_running_loop() else None
        if tarea is not None and not tarea.done() and _ABIERTO.get("defecto") in (None, nodo):
            # Si la lectura es de otra PC no se espera: no valdría para esta misión.
            try:
                await asyncio.wait_for(asyncio.shield(tarea), timeout=2.0)
            except Exception:
                pass
        datos = _ABIERTO.get("datos")
        edad = time.time() - float(_ABIERTO.get("t") or 0.0)
        if not isinstance(datos, list) or not datos:
            motor.logger.info("[Escritorio] lista de Atlas: ninguna; se pide la de la misión")
            return None
        if _ABIERTO.get("nodo") != nodo:
            motor.logger.info(f"[Escritorio] lista de Atlas: {edad:.1f} s, otra PC; se pide la de la misión")
            return None
        if edad > self.REUSAR_LISTA_DE_ATLAS_S:
            motor.logger.info(f"[Escritorio] lista de Atlas: {edad:.1f} s, vieja; se pide la de la misión")
            return None
        ventanas = [dict(v) for v in datos if isinstance(v, dict) and v.get("id")]
        motor._esc_recordar_ventanas(self._escritorio, ventanas)
        self._ventanas = {str(v["id"]): v for v in ventanas}
        self._listado_en = float(_ABIERTO["t"])
        motor.logger.info(f"[Escritorio] lista de Atlas: {edad:.1f} s, reutilizada ({len(ventanas)} ventanas)")
        return list(ventanas)

    async def ventanas_en_texto(self) -> str:
        return self._texto_de_las_ventanas(await self.listar())

    def _texto_de_las_ventanas(self, ventanas: list) -> str:
        """Devuelve las ventanas en texto, marcando «← la que estás manejando».

        No pide la lista: la misión la rehace tras elegir la ventana del encargo, así el primer
        turno ya la lleva marcada.
        """
        if not ventanas:
            return "(no veo ninguna ventana abierta, o agent-desktop no está instalado en esa máquina)"
        actual = (self.ventana or {}).get("id")
        return "\n".join(
            f"{v['id']} · {v.get('app_name') or '?'} · «{_linea(v.get('title'), 70)}»"
            + (" (minimizada)" if v.get("minimized") else "") + (" ← la que estás manejando" if v["id"] == actual else "")
            for v in ventanas)

    def _buscar(self, ventanas: list, nombre: str) -> Optional[dict]:
        """La ventana de ese programa: por su proceso o, si no, por su título."""
        busco = _llano(nombre)
        if not busco:
            return None
        por_proceso = [v for v in ventanas if busco == _llano(re.sub(r"\.exe$", "", str(v.get("app_name") or ""), flags=re.I))]
        por_parte = [v for v in ventanas if busco in _llano(v.get("app_name"))]
        por_titulo = [v for v in ventanas if busco in _llano(v.get("title"))]
        for grupo in (por_proceso, por_parte, por_titulo):
            con_titulo = [v for v in grupo if str(v.get("title") or "").strip()]
            if con_titulo or grupo:
                return (con_titulo or grupo)[0]
        return None

    def _ya_corria(self, canal: dict) -> bool:
        """Indica si el proceso ya corría antes de la misión: el programa es del usuario y «abrirlo»
        solo trajo su ventana y no se cierra para reabrirlo con el canal. Sin saber cuánto lleva
        vivo, se da por suyo.
        """
        try:
            edad = float(canal.get("edad"))
        except (TypeError, ValueError):
            return True
        return edad > (time.time() - self._desde) + 5.0

    async def abrir(self, nombre: str) -> Tuple[bool, str]:
        """Abre un programa por su nombre (o se queda con su ventana, si ya estaba abierto)."""
        nombre = str(nombre or "").strip().strip('"\'')
        if not nombre:
            return False, "OPEN_APP necesita el nombre del programa en `value` (por ejemplo «Spotify»)."
        hallada = self._buscar(await self.listar(vale_reciente=True), nombre)
        if hallada:
            self._apodos[_llano(re.sub(r"\.exe$", "", str(hallada.get("app_name") or ""), flags=re.I))] = nombre
            ok, dicho = await self.elegir(hallada["id"])
            return ok, f"{nombre} ya estaba abierto. {dicho}"
        argv, juicio = motor.escritorio_juzgar(["launch", nombre], self._escritorio)
        if juicio.get("error"):
            return False, self._traducir(juicio["error"])[1]
        permitido, motivo = await self._autorizar(nombre, f"abrir {nombre}")
        if not permitido:
            return False, motivo
        directo = await self._abrir_a_la_primera(nombre)
        if directo is not None:
            return directo
        texto, _sobre = await self._motor(argv)
        if not texto.startswith("[SUCCESS]"):
            return False, self._traducir(texto)[1]
        self._abiertas_por_mi.add(_llano(nombre))
        hallado = re.search(r"\n  (w-\d+) · ", texto)
        ventana = hallado.group(1) if hallado else ""
        for _ in range(8):
            if ventana:
                break
            await asyncio.sleep(0.8)
            nueva = self._buscar(await self.listar(), nombre)
            ventana = nueva["id"] if nueva else ""
        if not ventana:
            return True, (f"{nombre} se abrió, pero todavía no veo su ventana. Mira las ventanas abiertas con "
                          f"WINDOWS o espera con WAIT.")
        await self.listar()
        ok, dicho = await self.elegir(ventana, recien=True)
        if ok and self.ventana:
            # También se guarda por su proceso («Excel» → EXCEL.EXE),
            # para saber después que la misión abrió esa ventana.
            proceso = _llano(re.sub(r"\.exe$", "", str(self.ventana.get("app") or ""), flags=re.I))
            self._apodos[proceso] = nombre
            if self.ventana.get("ya_corria"):
                # Si ya estaba en marcha, la misión no lo abrió: solo trajo su ventana (ver
                # `_ya_corria`).
                self._abiertas_por_mi.discard(_llano(nombre))
                self._abiertas_por_mi.discard(proceso)
                return ok, f"{nombre} ya estaba en marcha: solo se trajo su ventana. {dicho}"
            self._abiertas_por_mi.add(proceso)
        return ok, f"{nombre} abierto. {dicho}"

    async def _abrir_office_en_blanco(self, nombre: str, appid: str) -> Optional[Tuple[bool, str]]:
        """Abre Word o PowerPoint en blanco (`EN_BLANCO_AL_ABRIR`); None si no aplica o falla: se
        abre por el menú Inicio.

        Deja marcada `_en_blanco_al_abrir`: la primera orden OFFICE sobre ella no hace `nuevo`.
        """
        hallado = re.match(r"microsoft\.office\.([a-z0-9_]+\.exe)", appid, re.I)
        exe = hallado.group(1).lower() if hallado else ""
        opcion = EN_BLANCO_AL_ABRIR.get(exe)
        if not opcion:
            return None
        try:
            # No quita el foco al usuario (`motor.ABRIR_SIN_ACTIVAR`), como el resto de aperturas.
            abierto = await self._dice("abrir", dict({"destino": exe, "argumentos": opcion, "espera": 9000},
                                                     **motor.escritorio_sin_activar()), 45.0)
        except Exception:
            return None
        if not abierto.get("ok"):
            return None
        proceso = _llano(exe[:-4])
        self._abiertas_por_mi.add(_llano(nombre))
        self._abiertas_por_mi.add(proceso)
        hallada = None
        for intento in range(10):
            hallada = self._buscar(await self.listar(), proceso)
            if hallada:
                break
            await asyncio.sleep(0.8 if self.PAUSA_DE_PINTADO else 0)
        if not hallada:
            return True, (f"{nombre} se abrió, pero todavía no veo su ventana. Mira las ventanas abiertas con "
                          f"WINDOWS o espera con WAIT.")
        ok, dicho = await self.elegir(hallada["id"], recien=True)
        if ok and self.ventana:
            self._apodos[proceso] = nombre
            if self.ventana.get("hwnd"):
                self.__dict__.setdefault("_en_blanco_al_abrir", set()).add(self.ventana["hwnd"])
        return ok, f"{nombre} abierto, ya con un documento en blanco (sin su pantalla de inicio). {dicho}"

    async def _abrir_a_la_primera(self, nombre: str) -> Optional[Tuple[bool, str]]:
        """Abre un programa Chromium con su canal de depuración. None si no es Chromium, si no se
        sabe su ejecutable o si es un navegador: se abre por el menú Inicio.
        """
        if not self.t.es_windows or self.t.consola is None:
            return None
        de_office = ""
        try:
            entrada = await self._menu(nombre, False, False)
            if (entrada or {}).get("estado") != "abierto" or not entrada.get("appid"):
                return None
            # Office se reconoce por su `appid` («Microsoft.Office.…») y no es de Chromium. Lo
            # sabido como no Chromium no se vuelve a consultar en este arranque.
            sabido = f"{_nodo_de(self.t)}|{entrada['appid']}"
            if str(entrada["appid"]).lower().startswith("microsoft.office."):
                de_office = str(entrada["appid"])
            elif sabido in _NO_CHROMIUM:
                return None
            else:
                dato = leer_ejecutable(await self.t.consola(guion_del_ejecutable(entrada["appid"], entrada.get("nombre") or nombre)))
        except Exception:
            return None
        if de_office:
            return await self._abrir_office_en_blanco(nombre, de_office)
        exe, puerto = str(dato.get("exe") or ""), int(dato.get("puerto") or 0)
        if dato and (not dato.get("chromium") or not exe):
            # El guion dice si la app es de Chromium y si encontró su ejecutable.
            # Si no contestó, no se registra nada.
            _NO_CHROMIUM[sabido] = time.time()
        base = motor._esc_base(exe)
        if (not dato.get("chromium") or not exe or not puerto or base in NAVEGADORES
                or base in motor._ESC_NO_SE_LANZA or _empaquetada(exe)):
            return None
        # Abre la ventana sin quitarle el teclado al usuario: ver `motor.ABRIR_SIN_ACTIVAR`.
        abierto = await self._dice("abrir", dict({"destino": exe, "espera": 9000,
                                                  "argumentos": f"--remote-debugging-port={puerto} {BANDERAS_DEL_CANAL}"},
                                                 **motor.escritorio_sin_activar()), 45.0)
        if not abierto.get("ok"):
            return None
        self._abiertas_por_mi.add(_llano(nombre))
        self._abiertas_por_mi.add(_llano(base))
        nueva = await self._ventana_con_canal([int(h) for h in (abierto.get("nuevas") or []) if h], exe, {})
        if nueva is None:
            # Si el programa abierto no da su canal, se sigue como con cualquier otro.
            hallada = self._buscar(await self.listar(), nombre)
            if not hallada:
                return True, (f"{nombre} se abrió, pero todavía no veo su ventana. Mira las ventanas abiertas con "
                              f"WINDOWS o espera con WAIT.")
            ok, dicho = await self.elegir(hallada["id"])
            if ok and self.ventana and self.ventana.get("ya_corria"):
                self._abiertas_por_mi.discard(_llano(nombre))
                self._abiertas_por_mi.discard(_llano(base))
                return ok, f"{nombre} ya estaba en marcha: solo se trajo su ventana. {dicho}"
            return ok, f"{nombre} abierto. {dicho}"
        ok, dicho = await self.elegir(nueva["id"], recien=True, conocida=nueva)
        return ok, f"{nombre} abierto. {dicho}"

    async def elegir(self, ventana_id: str, recien: bool = False, conocida: Optional[dict] = None,
                     leer: bool = True) -> Tuple[bool, str]:
        """Elige la ventana e identifica su clase de programa; `conocida` evita volver a
        preguntarla.

        Con `leer=False` no se lee: solo se mira su canal, se asoma si es directo y se restaura
        si está minimizada.
        """
        self._por_fuera = None
        ventana_id = str(ventana_id or "").strip()
        hwnd = motor._esc_hwnd(ventana_id)
        if not hwnd:
            return False, "SWITCH_WINDOW necesita el id de la ventana en `target`, tal como sale en la lista (w-123456)."
        if ventana_id not in self._ventanas and ventana_id not in self._emergentes:
            await self.listar()
        # Un menú o diálogo que abrió una acción puede no salir en la lista.
        # Se identifica por quien lo abrió.
        dato = self._ventanas.get(ventana_id) or self._emergentes.get(ventana_id)
        if dato is None:
            return False, f"No hay ninguna ventana {ventana_id}: mira las que hay con WINDOWS."
        app = str(dato.get("app_name") or "")
        if motor._esc_base(app) in motor._ESC_CONSOLAS:
            return False, (f"{app} es una consola: no se maneja por sus ventanas. Si hay que ejecutar algo, "
                           f"termina y dile a Atlas que eso es de su agente de sistema.")
        if conocida and conocida.get("modo") == "web" and conocida.get("puerto"):
            canal = {"chromium": True, "puerto": conocida["puerto"], "exe": conocida.get("exe"), "pid": conocida.get("pid")}
        else:
            canal = await self._dice("canal", {"ventana": hwnd})
        if canal.get("minimizada"):
            mostrada = await self._dice("mostrar", {"ventana": hwnd})
            if mostrada.get("ok") and not mostrada.get("sigue_minimizada") and ventana_id in self._ventanas:
                # Guarda una copia de la ventana marcada como no minimizada.
                # El diccionario que devuelve `listar` no se toca.
                self._ventanas[ventana_id] = dict(self._ventanas[ventana_id], minimized=False)
        nueva = {"id": ventana_id, "hwnd": hwnd, "app": app, "titulo": str(dato.get("title") or ""), "modo": "nativa",
                 "puerto": 0, "exe": str(canal.get("exe") or ""), "pid": int(canal.get("pid") or dato.get("pid") or 0),
                 "chromium": bool(canal.get("chromium")), "sin_canal": False,
                 # Páginas de Chromium que tiene la ventana.
                 # Se pulsan y escriben por mensajes (`_por_mensajes`).
                 "paginas": int(canal.get("paginas") or 0)}
        if motor._esc_base(app) in NAVEGADORES:
            # Los navegadores (ver NAVEGADORES) se manejan por accesibilidad, no por su canal.
            nueva["chromium"] = False
        elif canal.get("chromium"):
            if canal.get("puerto"):
                nueva.update(modo="web", puerto=int(canal["puerto"]))
            elif _empaquetada(canal.get("exe")):
                # Una app de la Tienda no se puede abrir con canal: va por accesibilidad, y no se intenta reabrir.
                nueva.update(sin_canal=True, empaquetada=True)
            elif (recien or _llano(re.sub(r"\.exe$", "", app, flags=re.I)) in self._abiertas_por_mi) and canal.get("exe"):
                if self._ya_corria(canal):
                    # Si el programa ya estaba en marcha, es del usuario: no se cierra para
                    # reabrirlo. Se maneja como está (su lista y, si lleva página, por mensajes).
                    nueva.update(sin_canal=True, ya_corria=True)
                    self._abiertas_por_mi.discard(_llano(re.sub(r"\.exe$", "", app, flags=re.I)))
                else:
                    # Si la misión lo acaba de abrir no hay nada a medias que perder: se reabre con
                    # su canal.
                    reabierta = await self._reabrir_con_canal(nueva, canal)
                    if reabierta:
                        nueva = reabierta
                    else:
                        nueva["sin_canal"] = True
            else:
                nueva["sin_canal"] = True
        previa = (self.ventana or {}).get("id")
        if previa != ventana_id:
            # Otra ventana: la captura y las medidas anteriores ya no valen.
            # Se parte de la lista.
            if previa and ventana_id in self._emergentes:
                # Si la ventana anterior se manejaba por lo que se ve, al volver a ella se hace
                # igual, con su captura (`_releer_tras_actuar`).
                self._anterior, self._anterior_visual = previa, bool(self.visual)
            self._lienzo, self._medida_web, self.visual, self._de_office = None, None, False, None
            # Solo si la ventana es otra se reinician las coordenadas; la misma conserva la zona
            # ampliada, que caduca si al releer cambia (`_zona_al_dia`).
            self._zona = None
        self.ventana = nueva
        self._manejadas.add(int(hwnd))  # Ver `_DEJADAS`.
        if nueva["modo"] == "web" and hwnd not in self._asomadas:
            # Sin activar la ventana: el teclado sigue en manos del usuario.
            self._asomadas.add(nueva["hwnd"])
            await self._dice("asomar", {"ventana": nueva["hwnd"]}, 20.0)
        if not leer:
            if previa != ventana_id:
                # Lo leído era de otra ventana: no vale para esta.
                self.vista, self.elementos = "", {}
            return True, f"Ventana de {self._programa()} elegida, sin leerla."
        ok, dicho = await self._leer_ya_pintada(recien)
        self._zona_al_dia()
        if ok and (self.ventana or {}).get("hwnd") == hwnd:
            # La medida frente a la pantalla la da `canal` (`Medida` en motor.py). Solo se apunta
            # si la ventana sigue siendo la misma al leerla.
            self._apuntar_la_medida(canal.get("medida"))
        if ok:
            await self._mirar_si_toca()
        return ok, dicho

    async def _leer_ya_pintada(self, recien: bool) -> Tuple[bool, str]:
        """Lee la ventana; si el programa acaba de abrirse, espera a que se pinte: hasta dos
        lecturas iguales seguidas, como mucho seis veces.
        """
        ok, dicho = await self.ver()
        if not ok or not self.ventana or self.ventana["modo"] != "web":
            return ok, dicho
        if not recien and len(self.elementos) >= self.POCOS_ELEMENTOS:
            return ok, dicho
        previo = -1
        for _ in range(6):
            cuantos = len(self.elementos)
            if cuantos >= self.POCOS_ELEMENTOS and cuantos == previo:
                break
            previo = cuantos
            await asyncio.sleep(self.PAUSA_DE_PINTADO)
            ok, dicho = await self.ver()
            if not ok:
                break
        return ok, dicho

    async def _reabrir_con_canal(self, ventana: dict, canal: dict) -> Optional[dict]:
        """Cierra el programa por las buenas y lo vuelve a abrir con su canal. Devuelve la ventana nueva."""
        exe, pid, libre = str(canal.get("exe") or ""), int(canal.get("pid") or 0), int(canal.get("libre") or 0)
        if not exe or not libre:
            return None
        await self._motor(["close-app", ntpath.basename(exe)])
        for _ in range(24):
            if not (await self._dice("canal", {"pid": pid}, 20.0)).get("exe"):
                break
            await asyncio.sleep(0.25)
        else:
            return None  # Si no se cierra, se queda como estaba.
        abierto = await self._dice("abrir", dict({"destino": exe, "espera": 9000,
                                                  "argumentos": f"--remote-debugging-port={libre} {BANDERAS_DEL_CANAL}"},
                                                 **motor.escritorio_sin_activar()), 45.0)
        return await self._ventana_con_canal([int(h) for h in (abierto.get("nuevas") or []) if h], exe, ventana)

    async def _ventana_con_canal(self, candidatas: list, exe: str, previa: dict) -> Optional[dict]:
        """De las ventanas que acaban de salir, la del programa con su canal ya abierto (o None si no lo dio)."""
        for intento in range(6):
            for h in candidatas:
                c = await self._dice("canal", {"ventana": h}, 20.0)
                if c.get("ok") and c.get("puerto"):
                    await self.listar()
                    dato = self._ventanas.get(f"w-{h}") or {}
                    return {"id": f"w-{h}", "hwnd": h, "app": str(dato.get("app_name") or previa.get("app") or ""),
                            "titulo": str(dato.get("title") or previa.get("titulo") or ""), "modo": "web",
                            "puerto": int(c["puerto"]), "exe": exe, "pid": int(c.get("pid") or 0), "chromium": True,
                            "sin_canal": False}
            await asyncio.sleep(1.0 if self.PAUSA_DE_PINTADO else 0)
            nueva = self._buscar(await self.listar(), re.sub(r"\.exe$", "", ntpath.basename(exe), flags=re.I))
            candidatas = [motor._esc_hwnd(nueva["id"])] if nueva else candidatas
        return None

    async def reabrir(self) -> Tuple[bool, str]:
        """Vuelve a abrir el programa con su canal, cerrándolo antes si el usuario lo tenía abierto
        sin canal.
        """
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        if v["modo"] == "web":
            return True, "Esta ventana ya va por el canal directo: no hace falta reabrirla."
        if motor._esc_base(v.get("app")) in NAVEGADORES:
            return False, ("Un navegador no se reabre con canal directo (daría acceso a sus cuentas abiertas): se "
                           "maneja como está. Si lo que hay que hacer es navegar, eso es del navegador de Atlas.")
        if not v.get("chromium"):
            return False, "Este programa no es de los que tienen canal directo: se maneja como está."
        if v.get("empaquetada") or _empaquetada(v.get("exe")):
            return False, (f"{self._programa()} es una app de la Tienda de Windows: no se puede reabrir con canal directo "
                           f"(cerrarla sería perder lo que tenga abierto, para nada). Se maneja como está: por su "
                           f"lista y, donde no llegue, por lo que se ve.")
        programa = self._programa()
        # Cerrar un programa que la misión no abrió siempre se pregunta, también en automático: lo
        # que tenga a medias se perdería.
        permitido, motivo = await self._autorizar(
            programa, f"cerrar {programa} y volver a abrirlo",
            critica=_llano(programa) not in self._abiertas_por_mi,
            pregunta=(f"Para manejar bien {programa} tengo que cerrarlo y volver a abrirlo una vez (lo que esté "
                      f"sonando se corta un momento, y lo que tenga sin guardar se perdería). ¿Lo hago?\n1 · sí    2 · no"))
        if not permitido:
            return False, motivo
        canal = await self._dice("canal", {"ventana": v["hwnd"]})
        nueva = await self._reabrir_con_canal(v, canal)
        if not nueva:
            return False, (f"No pude reabrir {self._programa()} con su canal (no se cerró, o no volvió a abrirse). "
                           f"Sigue manejándolo como está o díselo al usuario.")
        self.ventana = nueva
        self._asomadas.add(nueva["hwnd"])
        await self._dice("asomar", {"ventana": nueva["hwnd"]}, 20.0)
        ok, dicho = await self._leer_ya_pintada(True)
        return ok, f"{self._programa()} reabierto con canal directo. {dicho}"

    # Mirar
    def cabecera(self) -> str:
        v = self.ventana
        # Si el modelo solo lee texto, no recibe imágenes: se le indica para no esperarlas.
        ciego = "" if self._ve else " · tu modelo no mira imágenes: no te llega ninguna captura; guíate por la lista"
        if not v:
            return ("NINGUNA VENTANA ELEGIDA: usa OPEN_APP (un programa, por su nombre) o WINDOWS y SWITCH_WINDOW."
                    + (" (Tu modelo no mira imágenes: no te llega ninguna captura.)" if not self._ve else ""))
        como = ("canal directo: rápido, exacto y sin tocar el foco del usuario" if v["modo"] == "web" else
                "accesibilidad" + (" · es una app de la Tienda de Windows: no tiene canal directo ni se puede reabrir "
                                   "con él (REOPEN no vale); se maneja por su lista y, donde no llegue, por lo que se ve"
                                   if v.get("empaquetada") else
                                   " · es un programa web sin canal directo que él ya tenía abierto: se maneja "
                                   "como está (por su lista y, si lleva una página dentro, por mensajes, sin su "
                                   "teclado). REOPEN sería cerrárselo y volver a abrirlo: no lo uses salvo que no haya "
                                   "otra manera (y se le pregunta)"
                                   if v.get("sin_canal") and (v.get("ya_corria") or _llano(re.sub(
                                       r"\.exe$", "", str(v.get("app") or ""), flags=re.I)) not in self._abiertas_por_mi) else
                                   " · ⚠️ es un programa web SIN canal directo: leerlo es lento y un clic puede "
                                   "fallar o pedir permiso; REOPEN lo arregla (cierra y vuelve a abrir el programa)"
                                   if v.get("sin_canal") else ""))
        # Lo que la ventana muestra ahora (el título de su página): en Spotify, la canción.
        ahora = f" · ahora muestra «{_linea(v['pagina'], 80)}»" if v.get("pagina") else ""
        # Un fichero se da por ruta solo si la lista muestra su nombre con la extensión; si no,
        # DRAG con `to_window`, que se niega si hay dos iguales.
        carpeta = (f" · carpeta: {v['carpeta']} (la ruta de un fichero de aquí es esa carpeta y su nombre solo si la lista "
                   f"lo enseña con su extensión; si no, DRAG con `to_window`: la extensión no se adivina)"
                   if v.get("carpeta") else "")
        programa = oficina.programa_de(v.get("app")) if v["modo"] != "web" else ""
        if programa:
            como += (f" · es {oficina.NOMBRES[programa]}: su documento se lee y se cambia con OFFICE (por dentro y en "
                     f"vivo, sin usar el teclado del usuario); los números de abajo son para su cinta y sus diálogos")
        if self.visual and self._ve:
            # El aviso dice que la captura puede no llegar: una cadena se mira al acabar y la
            # captura puede fallar.
            como += (" · la estás manejando POR LO QUE SE VE: tras cada acción (o al acabar la cadena) recibes una "
                     "captura nueva, si se pudo tomar; las coordenadas `x`,`y` van de 0 a 1000 sobre esa imagen")
        elif self.visual:
            como += (" · no tiene lista que valga (se maneja POR LO QUE SE VE) y tu modelo no mira imágenes: no puedes "
                     "ver lo que pasa en ella; dilo en el DONE")
        elif self.mirar and self._ve:
            como += (" · MODO DISEÑO: tras cada cambio que se ve te llega una foto de cómo quedó; cuéntala en "
                     "`mirada`")
        z = getattr(self, "_zona", None)
        if z and z[0] == v.get("id"):
            # Mientras valga la zona ampliada, `x` e `y` no son de la ventana.
            # Se avisa también en un turno sin imagen nueva.
            como += (f" · tus `x`,`y` van sobre la ZONA AMPLIADA (x {z[1]}-{z[1] + z[3]}, y {z[2]}-{z[2] + z[4]} de la "
                     f"ventana) hasta la próxima foto entera")
        return (f"VENTANA: {v['id']} · {v.get('app') or '?'} · «{_linea(v.get('titulo'), 80)}»{ahora}{carpeta}"
                f"{self._tamano_en_texto()} · {como}{ciego}")

    # Medida
    def _marco_leido(self) -> Optional[tuple]:
        """El ancho y el alto de la ventana en su última lectura por accesibilidad (`_marco`), o None si no los dice."""
        try:
            return int(round(float(self._marco["width"]))), int(round(float(self._marco["height"])))
        except (KeyError, TypeError, ValueError):
            return None

    def _apuntar_la_medida(self, medida) -> None:
        """Apunta la medida frente a la zona útil de la pantalla, con su lectura (`marco`). Solo se
        compara cada medida consigo misma: no cuentan píxeles igual.
        """
        v = self.ventana
        if not v:
            return
        marco = self._marco_leido()
        if not isinstance(medida, dict) or not medida.get("util_ancho") or v.get("modo") == "web" or marco is None:
            v.pop("medida", None)
            return
        v["medida"] = dict(medida, marco=marco)

    def _tamano_en_texto(self) -> str:
        """Texto de tamaño para la cabecera: «ocupa toda su pantalla» o «mide ancho×alto de los
        ancho×alto útiles». Vacío si la lectura no coincide con lo medido o la ventana es de
        tamaño fijo.
        """
        v = self.ventana or {}
        m = v.get("medida")
        if not isinstance(m, dict) or v.get("modo") == "web" or m.get("fija"):
            return ""
        ahora, antes = self._marco_leido(), m.get("marco")
        try:
            if ahora is None or not antes or abs(ahora[0] - antes[0]) > 4 or abs(ahora[1] - antes[1]) > 4:
                return ""
            if m.get("completa"):
                return " · está a pantalla completa"
            if m.get("ocupa") or m.get("maximizada"):
                return " · ocupa toda su pantalla"
            return (f" · mide {int(m['ancho'])}×{int(m['alto'])} de los {int(m['util_ancho'])}×{int(m['util_alto'])} "
                    f"útiles de su pantalla")
        except (KeyError, TypeError, ValueError):
            return ""

    async def _web(self, pasos: list, plazo_ms: int = 15000) -> dict:
        v = self.ventana or {}
        carga = canal_web.carga(v.get("puerto") or 0, pasos, titulo=v.get("titulo") or "", plazo_ms=plazo_ms)
        # Mide el peso de las primeras `MEDIR_EL_CANAL` cargas, para decidir si el canal se deja
        # instalado en la página. No cambia lo enviado.
        peso = -1
        if getattr(self, "_medidas_del_canal", 0) < self.MEDIR_EL_CANAL:
            self._medidas_del_canal = getattr(self, "_medidas_del_canal", 0) + 1
            try:
                peso = len(json.dumps(carga))
            except (TypeError, ValueError):
                peso = 0
        desde = time.monotonic()
        r = canal_web.leer_respuesta(await self._dice("web", carga, plazo_ms / 1000.0 + 12.0))
        if peso >= 0:
            motor.logger.info(f"[Escritorio] canal: {peso / 1024.0:.1f} KB, {time.monotonic() - desde:.2f} s")
        return r

    def _rotulo(self) -> str:
        """Rótulo de la píldora del canal directo: lo que hace mientras narra (`narracion`); si no,
        el habitual.
        """
        narracion = getattr(self, "narracion", "")
        if narracion:
            return _linea(f"Atlas en {self._programa()} · {narracion}", 70)
        return f"Atlas está manejando {self._programa()}"

    def _tomar_vista_web(self, vista: Optional[dict]) -> None:
        self.vista, self.elementos = canal_web.redactar(vista)
        # Si la lista vino cortada, puede faltar su último elemento.
        # En ese caso, la comparación de «quieta» de WAIT compara capturas en vez de listas.
        self._lista_cortada = bool(isinstance(vista, dict) and vista.get("cortado"))
        fuera, en_campos = [], []
        for item in (vista.get("lista") or []) if isinstance(vista, dict) else []:
            if not isinstance(item, dict):
                continue
            es_campo = "t" not in item and str(item.get("rol") or "") in _CAMPOS_WEB
            fuera.extend(str(x) for x in ((item.get("t"),) if "t" in item else (item.get("n"),)) if x)
            if "t" not in item and item.get("v") not in (None, ""):
                (en_campos if es_campo else fuera).append(str(item["v"]))
        self._textos_fuera = [t for t in (_llano(x) for x in fuera) if t]
        self._textos_campos = [t for t in (_llano(x) for x in en_campos) if t]
        if isinstance(vista, dict) and vista.get("titulo"):
            self.ventana["pagina"] = str(vista["titulo"])
        try:
            self._medida_web = (int(vista["ancho"]), int(vista["alto"]))
        except (KeyError, TypeError, ValueError):
            pass

    async def _estado_de_office(self, programa: str) -> str:
        """El documento de la ventana actual, leído por dentro (lo que acaba de devolver una orden, si la hubo)."""
        reciente, self._de_office = self._de_office, None
        if reciente is not None:
            if str(reciente).strip():
                self.documento_leido = str(reciente)  # Lo usa el parte de la misión.
            return reciente
        v = self.ventana or {}
        try:
            dicho = motor._esc_json_del_ayudante(await self.t.ayuda(
                "oficina", {"programa": programa, "ventana": v.get("hwnd") or 0, "operaciones": []}, 40.0))
        except Exception:
            dicho = {}
        estado = str(dicho.get("estado") or "") if isinstance(dicho, dict) else ""
        if estado.strip():
            self.documento_leido = estado
        return estado

    def _corte_desde(self, desde: float) -> bool:
        """Indica si se perdió algún viaje a esta PC desde `desde` (`transporte.ultimo_corte`).
        Siempre False en la misma máquina: no hay túnel.
        """
        from escritorio import transporte
        nodo = getattr(getattr(self.t, "nodo", None), "node_id", None)
        return nodo is not None and transporte.ultimo_corte(nodo) >= desde

    async def ver(self, solo_documento: bool = False) -> Tuple[bool, str]:
        """Deja `vista` y `elementos` al día.

        Con `solo_documento` y una lectura por fuera de Office que aún vale (`_por_fuera`), no se
        lanza agent-desktop: la cinta es la de esa lectura.
        """
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida: usa OPEN_APP o SWITCH_WINDOW."
        desde_la_lectura = time.monotonic()
        if v["modo"] == "web":
            r = await self._web(canal_web.pasos_ver(self._rotulo()))
            if r.get("ok") and r.get("vista"):
                self._tomar_vista_web(r["vista"])
                self._ultima_lectura = (v["id"], time.time(), self.acciones)
                self._tarda_la_lectura = time.monotonic() - desde_la_lectura
                return True, f"Ventana leída: {len(self.elementos)} elementos."
            if r.get("caido"):
                return await self._canal_caido(r.get("error") or "")
            return False, f"No pude leer la ventana: {r.get('error')}"
        argv = ["snapshot", "--window-id", v["id"], "--compact", "--include-bounds"]
        programa = oficina.programa_de(v.get("app"))
        por_fuera, ya_leido = getattr(self, "_por_fuera", None), None
        if (solo_documento and programa and isinstance(por_fuera, dict) and por_fuera.get("hwnd") == v.get("hwnd")
                and time.time() - float(por_fuera.get("cuando") or 0.0) < self.POR_FUERA_VALE_S
                and por_fuera.get("acciones") == self.acciones - 1):
            # Vale solo sin otra acción desde esa lectura. Las que no pasan por `_tras_actuar`
            # (enlaces, ficheros, imágenes) también suman en `acciones`.
            ya_leido = await self._estado_de_office(programa)
            if ya_leido:
                self.elementos = dict(por_fuera["elementos"])
                self.vista = ya_leido + "\n\n" + _POR_FUERA_EN_OFFICE + por_fuera["texto"]
                por_fuera["acciones"] = self.acciones
                return True, _FUERA_SIN_RELEER
        self._por_fuera = None
        # Sin lectura honda para Office (ver HONDURA): la cinta se deja como está, porque es
        # enorme, y su documento va por dentro.
        honda = not programa and v["id"] not in self._llanas
        if programa:
            # El plazo es un tope, no una espera. Sin él, `motor.escritorio_ejecutar` repite la
            # lectura con más plazo; con `--timeout-ms` el motor no la repite.
            argv += ["--timeout-ms", "20000"]
        inicio_lectura = time.time()
        if programa and ya_leido is not None:
            # El documento ya se leyó arriba (lo devolvió la orden): no se pide dos veces.
            (texto, sobre), documento = await self._motor(argv), ya_leido
        elif programa:
            # Documento por dentro y ventana por fuera se piden a la vez: son dos ayudantes
            # distintos.
            (texto, sobre), documento = await asyncio.gather(self._motor(argv), self._estado_de_office(programa))
        else:
            (texto, sobre), documento = await self._motor(argv + (["--max-depth", str(self.HONDURA)] if honda else [])), ""
        datos = (sobre or {}).get("data") if isinstance(sobre, dict) and sobre.get("ok") else None
        if honda and not (isinstance(datos, dict) and isinstance(datos.get("tree"), dict)) and "WINDOW_NOT_FOUND" not in str(texto):
            no_lanzada = "NO se lanzó" in str(texto)
            if no_lanzada or self._corte_desde(inicio_lectura):
                # Un corte o una orden no lanzada no marca la ventana como demasiado grande.
                # «NO se lanzó» se conserva para que el agente no diga «puede que se hiciera».
                self.vista, self.elementos = "", {}
                return False, ("No pude leer la ventana: " + ("la lectura NO se lanzó (se cortó la conexión con su PC, o "
                                                              "no contestó a tiempo)" if no_lanzada else
                                                              "se cortó la conexión con su PC")
                               + ". Vuelve a mirarla en unos segundos.")
            # Si la lectura honda no sale (la ventana no cabe o no dio tiempo), se lee como siempre
            # y la ventana no se reintenta a fondo en la misión.
            self._llanas.add(v["id"])
            texto, sobre = await self._motor(argv)
            datos = (sobre or {}).get("data") if isinstance(sobre, dict) and sobre.get("ok") else None
        cuenta = self._escritorio.pop("cuenta", None)  # Medidas que devolvió el ayudante al lanzar la lectura.
        cuenta = cuenta if isinstance(cuenta, dict) else {}
        if not isinstance(datos, dict) or not isinstance(datos.get("tree"), dict):
            if documento:
                # La ventana no se dejó leer por fuera, pero el documento sí por dentro: con eso se trabaja.
                self.vista, self.elementos = (documento + "\n\n— No pude leer la cinta de la ventana; para el documento "
                                              "no hace falta: OFFICE."), {}
                return True, "Documento leído por dentro."
            self.vista, self.elementos = "", {}
            seguida = await self._seguir_al_programa()
            if seguida:
                return True, seguida
            return False, "No pude leer la ventana: " + self._traducir(texto)[1]
        if cuenta.get("quieta") is False and not self._releyendo:
            # Si la ventana se movió al leerla, las posiciones mezclan antes y después: se relee.
            # Si sigue, lo que depende de la posición espera (`_inquieta`).
            self._releyendo = True
            try:
                return await self.ver()
            finally:
                self._releyendo = False
        self._inquieta = cuenta.get("quieta") is False
        self.vista, self.elementos = self._redactar_nativa(datos, 120 if programa else _TOPE_LINEAS)
        self._anclar(cuenta, datos)
        if (not v.get("paginas") and "paginas" not in cuenta and self._miradas.get(v["id"], 0) < 2
                and any(d.get("paginas") for d in self.elementos.values())):
            # Si la ventana no tiene páginas contadas pero la lectura ya muestra alguna,
            # se vuelve a sondear: como mucho dos veces por ventana.
            self._miradas[v["id"]] = self._miradas.get(v["id"], 0) + 1
            v["paginas"] = int((await self._dice("sondeo", {"ventana": v["hwnd"]}, 20.0)).get("paginas") or 0)
        if v["id"] in self._llanas:
            self.vista += ("\n— Esta ventana es tan grande que solo se pudo leer por encima: lo que esté muy adentro "
                           "puede no salir en la lista. SCREENSHOT enseña lo que falte.")
        if programa:
            # Guarda la lectura de fuera antes de añadirle el documento.
            # La orden OFFICE (`solo_documento`) la reaprovecha mientras nada la invalide.
            self._por_fuera = {"hwnd": v.get("hwnd"), "texto": self.vista, "elementos": dict(self.elementos),
                               "cuando": time.time(), "acciones": self.acciones}
        if documento:
            self.vista = documento + "\n\n" + _POR_FUERA_EN_OFFICE + self.vista
        ventana = datos.get("window") if isinstance(datos.get("window"), dict) else {}
        if ventana.get("title"):
            v["titulo"] = str(ventana["title"])
        if self._sin_lista():
            # Una ventana sin nada que manejar por su lista (un juego, o Steam con cero elementos)
            # se maneja por lo que se ve.
            self.visual = True
        self._ultima_lectura = (v["id"], time.time(), self.acciones)
        self._tarda_la_lectura = time.monotonic() - desde_la_lectura
        if motor._esc_base(v.get("app")) == "explorer":
            # Va después de medir la lectura: preguntar la carpeta no cuenta como parte de ella.
            await self._carpeta_del_explorador()
        return True, f"Ventana leída: {len(self.elementos)} elementos."

    # Segundos antes de repreguntar la carpeta a un Explorador que no contestó.
    REPREGUNTAR_AL_EXPLORADOR_S = 30.0
    # No se guardan `no_la_encuentro`, `sin_carpeta` ni `no_se_que_pestana`, ni lo dado mientras
    # navega: se repregunta pasado REPREGUNTAR_AL_EXPLORADOR_S.
    _EXPLORADOR_SIN_CAMBIOS = frozenset({"pestanas_iguales", "sin_shell"})

    def _clave_del_explorador(self) -> tuple:
        """Clave de lo guardado del Explorador: manejador, título, acciones de la misión y firma de
        la lista de ficheros. Solo el título no basta: de fábrica es el nombre de la carpeta.
        """
        v = self.ventana or {}
        nombres = sorted({str(d.get("n") or "") for d in (getattr(self, "elementos", None) or {}).values()
                          if isinstance(d, dict) and str(d.get("rol") or "") in self._FICHEROS_DEL_EXPLORADOR})
        return v.get("hwnd"), _titulo_comparable(v.get("titulo")), self.acciones, hash(tuple(nombres))

    async def _carpeta_del_explorador(self) -> None:
        """Deja en `ventana["carpeta"]` la carpeta de una ventana de explorer.exe. El título da solo
        el nombre, no la ruta. Las carpetas que no son del disco no se muestran: su ruta no sirve
        para un fichero.
        """
        v = self.ventana
        if not v:
            return
        guardadas = self.__dict__.setdefault("_del_explorador", {})
        no_son = self.__dict__.setdefault("_no_son_carpetas", set())
        if v.get("hwnd") in no_son:
            v.pop("carpeta", None)
            return
        # Se descartan los guardados con menos acciones que las actuales: el contador solo sube.
        for vieja in [k for k in guardadas if len(k) > 2 and k[2] < self.acciones]:
            del guardadas[vieja]
        clave = self._clave_del_explorador()
        dicho = guardadas.get(clave)
        if dicho is None or (dicho.get("_sin_respuesta")
                             and time.time() - dicho["_sin_respuesta"] >= self.REPREGUNTAR_AL_EXPLORADOR_S):
            dicho = await self._dice("explorador", {"ventana": v.get("hwnd") or 0}, 20.0)
            if dicho.get("no_es_explorador"):
                no_son.add(v.get("hwnd"))
                guardadas.pop(clave, None)
                v.pop("carpeta", None)
                return
            if dicho.get("ok") and _otro_titulo(dicho.get("titulo"), v.get("titulo")):
                guardadas.pop(clave, None)          # se vuelve a preguntar en la lectura siguiente
                v.pop("carpeta", None)
                return
            definitiva = dicho.get("ok") or str(dicho.get("error") or "") in self._EXPLORADOR_SIN_CAMBIOS
            guardadas[clave] = dicho if definitiva else {"_sin_respuesta": time.time()}
        carpeta = str(dicho.get("carpeta") or "").strip() if dicho.get("ok") and dicho.get("de_disco") else ""
        if carpeta:
            v["carpeta"] = carpeta
        else:
            v.pop("carpeta", None)

    async def _seguir_al_programa(self) -> str:
        """Si la ventana desapareció y su programa sigue en otra, pasa a ella. Devuelve el texto
        para el agente, o vacío si no aplica.

        Un menú o diálogo que se cierra no cuenta (`_tras_actuar`).
        """
        v = self.ventana
        if not v or self._siguiendo or v["id"] in self._emergentes:
            return ""
        vivas = await self.listar()
        if any(x["id"] == v["id"] for x in vivas):
            return ""
        proceso = re.sub(r"\.exe$", "", str(v.get("app") or ""), flags=re.I)
        nombre = self._apodos.get(_llano(proceso)) or proceso
        otra = self._buscar(vivas, nombre) if nombre else None
        if otra is None:
            return ""
        self._siguiendo = True
        try:
            ok, dicho = await self.elegir(otra["id"], recien=True)
        finally:
            self._siguiendo = False
        if not ok:
            return ""
        if nombre:
            self._apodos[_llano(re.sub(r"\.exe$", "", str(otra.get("app_name") or ""), flags=re.I))] = self._apodos.get(
                _llano(proceso)) or nombre
        return (f"La ventana anterior ya no está: {self._programa()} sigue en otra («{_linea(otra.get('title'), 60)}») y ya "
                f"estás en ella. {dicho}")

    def _por_lo_que_se_ve(self) -> bool:
        """Indica si la ventana clásica se maneja por lo que se ve: un juego, un lienzo o un
        programa sin lista.
        """
        v = self.ventana
        return bool(v and self.visual and v["modo"] != "web")

    def _se_queda_delante(self) -> bool:
        """Indica si la ventana se queda delante hasta el fin de la misión: solo si se maneja por lo
        que se ve y el usuario no usa la PC (`_queda`), porque lo que teclee caería en ella.
        """
        v = self.ventana
        return bool(self._por_lo_que_se_ve() and self._queda.get(v["id"]))

    def _sin_lista(self) -> bool:
        """Indica si la ventana clásica, que no es de Office, no tiene nada que manejar por su
        lista.
        """
        v = self.ventana
        if not v or v["modo"] == "web" or oficina.programa_de(v.get("app")):
            return False
        return not self.elementos or (len(self.elementos) <= 6 and all(
            not d.get("n") or _llano(d["n"]) in _DEL_MARCO for d in self.elementos.values()))

    async def _mirar_si_toca(self) -> None:
        """Si la ventana se maneja por lo que se ve, la captura se toma sola tras cada acción. Si no
        sale, el turno va sin imagen: la lista no cambia en estas ventanas y no delataría una
        captura vieja.
        """
        if self.visual and self.ventana and self._ve:
            self.vigente = None
            await self.captura(avisar=False)

    async def _canal_caido(self, error: str) -> Tuple[bool, str]:
        """El canal dejó de contestar: el programa se cerró o se reinició por su cuenta."""
        v = self.ventana or {}
        vivas = {x["id"] for x in await self.listar()}
        if v.get("id") not in vivas:
            self.ventana, self.vista, self.elementos = None, "", {}
            return False, (f"La ventana de {v.get('app') or 'ese programa'} ya no está (se cerró). Mira las que hay "
                           f"con WINDOWS o vuelve a abrirlo con OPEN_APP.")
        v.update(modo="nativa", puerto=0, sin_canal=True)
        ok, dicho = await self.ver()
        return ok, f"El canal directo dejó de contestar ({error}); sigo por accesibilidad. {dicho}"

    def _redactar_nativa(self, datos: dict, tope_de_lineas: int = _TOPE_LINEAS) -> Tuple[str, dict]:
        """Redacta el árbol de accesibilidad como lista numerada del canal web, con los campos
        editables siempre arriba.

        Guarda el texto y los campos, para ver si un envío salió.
        """
        lectura = str(datos.get("snapshot_id") or "")
        lineas, elementos, refs = [], {}, {}
        vistos = set()
        fuera, en_campos = [], []

        def bajar(nodo: dict, paginas: tuple = (), en_campo: bool = False) -> None:
            if not isinstance(nodo, dict):
                return
            rol = str(nodo.get("role") or "?")
            nombre, valor, ref = nodo.get("name") or nodo.get("placeholder"), nodo.get("value"), str(nodo.get("ref_id") or "")
            if en_campo:
                # Los hijos de un campo de texto son lo escrito en él, no texto de la ventana.
                en_campos.extend(str(x) for x in (nombre, valor) if x not in (None, ""))
                for hijo in nodo.get("children") or []:
                    bajar(hijo, paginas, True)
                return
            if rol == "document" and _llano(nombre) == _PANEL_DE_ATLAS:
                # El panel de Atlas no se lista ni se numera.
                # Escribir en su cuadro hablaría con el usuario, no con la ventana.
                lineas.append("    ▸ Aquí dentro está abierto el panel de Atlas (tu propio chat con el usuario): no se "
                              "maneja desde aquí. Escribir en él sería hablarte a ti misma, no al programa.")
                return
            if rol == "document" and nombre:
                # La página en la que está cada cosa, con lo que ocupa (para saber cuál es la del programa).
                suya = nodo.get("bounds") if isinstance(nodo.get("bounds"), dict) else {}
                try:
                    ocupa = max(0.0, float(suya.get("width") or 0)) * max(0.0, float(suya.get("height") or 0))
                except (TypeError, ValueError):
                    ocupa = 0.0
                paginas = paginas + ((str(nombre), ocupa),)
            es_campo = False
            if ref:
                numero = int(ref.rsplit(":e", 1)[-1]) if ":e" in ref and ref.rsplit(":e", 1)[-1].isdigit() else None
                suyas = nodo.get("available_actions") if isinstance(nodo.get("available_actions"), list) else None
                # Un envoltorio sin nombre que no admite acciones no se lista: en las ventanas
                # hechas con Chromium hay muchos.
                inerte = (rol in _ENVOLTORIOS and not nombre and valor in (None, "") and suyas is not None
                          and all(_llano(a) in ("scrollto", "setfocus") for a in suyas))
                if numero is not None and not inerte:
                    partes = [f"[{numero}] {rol}"]
                    if nombre:
                        partes.append(f"«{_linea(nombre, 90)}»")
                    if valor not in (None, "") and _linea(valor, 60) != _linea(nombre, 60):
                        partes.append(f"= «{_linea(valor, 600 if rol in ('textfield', 'textarea', 'document') else 90)}»")
                    estados = [str(e) for e in (nodo.get("states") or []) if e not in ("readonly", "focusable", "enabled")]
                    if estados:
                        partes.append("(" + ", ".join(estados) + ")")
                    lineas.append(" ".join(partes))
                    caja = nodo.get("bounds") if isinstance(nodo.get("bounds"), dict) else {}
                    elementos[numero] = {"ref": ref, "rol": rol, "n": str(nombre or ""), "x": caja.get("x"),
                                         "y": caja.get("y"), "w": caja.get("width"), "h": caja.get("height"),
                                         # None: la lectura no dice las acciones (distinto de una
                                         # lista vacía).
                                         "acciones": (list(nodo["available_actions"])
                                                      if isinstance(nodo.get("available_actions"), list) else None)}
                    refs[f"e{numero}"] = (rol, _linea(nombre, 60) if nombre else "")
                    es_campo = rol in _CAMPOS_DE_TEXTO or (rol == "combobox" and any(_llano(a) == "setvalue" for a in suyas or []))
                    # Campos donde se puede escribir.
                    elementos[numero].update(campo=es_campo, paginas=paginas, v=str(valor if valor is not None else ""),
                                             foco="focused" in [str(s) for s in (nodo.get("states") or [])],
                                             estados=estados,
                                             ayuda=str(nodo.get("description") or ""))
                    (en_campos if es_campo else fuera).extend(
                        str(x) for x in ((valor,) if es_campo else (nombre, valor)) if x not in (None, ""))
            elif nombre and rol not in ("window", "image"):
                texto = _linea(nombre, 200) + (f": {_linea(valor, 200)}" if valor not in (None, "") else "")
                fuera.extend(str(x) for x in (nombre, valor) if x not in (None, ""))
                if rol in _ROLES_DE_TEXTO:
                    if texto not in vistos:
                        vistos.add(texto)
                        lineas.append("    " + texto)
                elif rol not in _ENVOLTORIOS or nodo.get("children"):
                    lineas.append("    ▸ " + texto)
            for hijo in nodo.get("children") or []:
                bajar(hijo, paginas, es_campo)

        raiz = datos.get("tree") if isinstance(datos.get("tree"), dict) else {}
        bajar(raiz)
        self._textos_fuera = [t for t in (_llano(x) for x in fuera) if t]
        self._textos_campos = [t for t in (_llano(x) for x in en_campos) if t]
        ventana = datos.get("window") if isinstance(datos.get("window"), dict) else {}
        motor._esc_anotar(self._escritorio, lectura, str(datos.get("app") or ventana.get("app_name") or ""),
                          str(ventana.get("title") or ""), refs, str(ventana.get("id") or (self.ventana or {}).get("id") or ""))
        pie = []
        lineas, cortada = _recortar(lineas, tope_de_lineas)
        # Con la lista cortada, lo último escrito puede faltar, y dos listas iguales no prueban que
        # la ventana quedó quieta.
        self._lista_cortada = bool(cortada or datos.get("complete") is False or datos.get("truncated"))
        if cortada:
            pie.append("La lista se cortó por larga: SCROLL, o abre la parte que te interesa.")
        if datos.get("complete") is False or datos.get("truncated"):
            # Una ventana con miles de nodos se corta siempre igual: releerla no trae más.
            pie.append("La ventana es tan grande que la lectura no llegó a todo, y releerla no trae más: lo que no esté "
                       "en la lista, nómbralo en `target` o míralo con SCREENSHOT." if len(elementos) >= 150 else
                       "La lectura salió incompleta (el programa tardó en contestar): WAIT y se vuelve a leer.")
        if not elementos:
            pie.append("No hay elementos que manejar. Si el programa acaba de abrirse, WAIT unos segundos. Si es un "
                       "juego o un lienzo (se dibuja, no tiene botones de verdad), mira con SCREENSHOT y actúa por "
                       "coordenadas (`x`, `y`) y con KEY.")
        elif len(elementos) <= 6 and all(not d.get("n") or _llano(d["n"]) in _DEL_MARCO for d in elementos.values()):
            # Solo elementos de marco: un juego o un lienzo, que dibuja su contenido.
            pie.append("Esta ventana solo enseña su marco: lo de dentro se dibuja (un juego, un lienzo). Mira con "
                       "SCREENSHOT y actúa por coordenadas (`x`, `y`) y con KEY.")
        marco = raiz.get("bounds") if isinstance(raiz.get("bounds"), dict) else (
            ventana.get("bounds") if isinstance(ventana.get("bounds"), dict) else {})
        self._marco = marco
        return "\n".join(_donde_se_escribe(elementos, marco) + lineas + (["— " + " ".join(pie)] if pie else [])), elementos

    # Actuar
    def _elemento(self, objetivo) -> Tuple[Optional[int], Optional[dict], str]:
        try:
            numero = int(str(objetivo).strip().lstrip("[#").rstrip("]"))
        except (TypeError, ValueError):
            # Sin número, se busca por nombre: vale si solo hay uno.
            # `elementos` tiene todos, aunque la lista se haya recortado.
            clave = _llano(objetivo)
            if len(clave) < 2:
                return None, None, "Hace falta el número del elemento en `target` (el que va entre corchetes en la lista)."
            hallados = ([(n, d) for n, d in self.elementos.items() if _llano(d.get("n")) == clave]
                        or [(n, d) for n, d in self.elementos.items() if clave in _llano(d.get("n"))])
            if len(hallados) == 1:
                return hallados[0][0], hallados[0][1], ""
            if not hallados:
                return None, None, (f"No hay ningún elemento que se llame «{_linea(objetivo, 60)}» en la ventana tal como "
                                    f"está ahora: usa un número de la lista de este turno, o SCROLL si está más abajo.")
            return None, None, ("Hay varios elementos con ese nombre: " + "; ".join(
                f"[{n}] {d.get('rol')} «{_linea(d.get('n'), 40)}»" for n, d in hallados[:8]) + ". Usa el número del que quieres.")
        dato = self.elementos.get(numero)
        if dato is None:
            return numero, None, (f"No hay ningún elemento [{numero}] en la ventana tal como está ahora: usa los "
                                  f"números de la lista de este turno.")
        return numero, dato, ""

    def _que_es(self, dato: dict) -> str:
        return f"{dato.get('rol') or 'elemento'} «{_linea(dato.get('n'), 50)}»" if dato.get("n") else str(dato.get("rol") or "elemento")

    def _apuntar(self, dato: dict, texto: str, pulsa: bool = True) -> None:
        """Deja pendiente el puntero para la orden que va a actuar sobre ese elemento (ventana nativa)."""
        try:
            x, y, w, h = float(dato["x"]), float(dato["y"]), float(dato["w"]), float(dato["h"])
        except (KeyError, TypeError, ValueError):
            return
        if w <= 0 or h <= 0 or x < -20000 or y < -20000:
            return
        # El texto describe lo que hace el paso, no solo dónde: «Pulsando «Guardar»…».
        # Si la ventana no se ve en ese punto, no se pinta la flecha (`Apuntar`).
        texto = getattr(self, "narracion", "") or texto
        self._puntero = {"x": int(x + w / 2), "y": int(y + h / 2), "pulsa": bool(pulsa),
                         "texto": _linea(texto, TOPE_DE_LA_FLECHA)}
        try:
            self._puntero["ventana"] = int((self.ventana or {})["hwnd"])
        except (KeyError, TypeError, ValueError):
            pass
        self._puntero_leido = dato.get("leido")

    def _traducir(self, texto: str) -> Tuple[bool, str]:
        """Traduce la respuesta del motor: sin refs ni órdenes de agent-desktop."""
        texto = str(texto or "").strip()
        ok = texto.startswith("[SUCCESS]")
        cuerpo = re.sub(r"^\[(SUCCESS|ERROR|TIMEOUT)\]\s*", "", texto)
        cuerpo = cuerpo.split("\n\n⚠️ En la PC hay")[0]
        lineas = [l for l in cuerpo.split("\n") if l.strip() and not l.lstrip().startswith("👉")
                  and "¿Repetir tal cual?" not in l and "ventanas y superficies ahora" not in l]
        frase = " ".join(l.strip() for l in lineas[:4])
        codigo = re.match(r"([A-Z_]{5,}) en `[\w-]+`: ", frase)
        if codigo and codigo.group(1) in _PISTAS:
            frase = frase[codigo.end():].strip() + " " + _PISTAS[codigo.group(1)]
        frase = re.sub(r"@[\w-]+:e(\d+)", r"[\1]", frase)
        frase = re.sub(r"\s*\([^()]*`[^()]*\)", "", frase)
        frase = re.sub(r"[:;,]?\s*[^.:;]*`[^`]*`[^.;]*", "", frase)
        return ok, " ".join(frase.split()) or ("hecho" if ok else "no se pudo")

    async def _tras_actuar(self, ok: bool, frase: str, antes: str) -> Tuple[bool, str]:
        """Tras una acción relee la ventana, para que el resultado conste en el turno siguiente."""
        # Una acción fuera de Office (clic en la cinta, tecla, ratón, mensajes) deja vieja
        # la última lectura; la siguiente orden de Office la vuelve a leer.
        self._por_fuera = None
        self.acciones += 1
        v = self.ventana
        if getattr(self, "_clic_del_sistema", False):
            # Tras el clic que Office hace solo en su portada, `oficina()` lee la ventana
            # al acabar, con el documento abierto. El foco prestado se devuelve.
            await self._devolver_si_toca()
            return ok, frase
        if ok and self._sin_leer_entre_pasos():
            # Entre acciones de una cadena no se relee en una ventana que se maneja por lo que se
            # ve: el juego sigue. Con `ojos: al_final`, en cualquier ventana.
            self._sin_ver = True
            if not self._por_lo_que_se_ve():
                # Con `al_final`, el foco retenido por un menú se devuelve siempre, aunque el paso
                # siguiente no llegue. Sin préstamo no hace nada.
                await self._devolver_si_toca()
            return ok, frase
        self._sin_ver = False
        # Sin lista (juego o lienzo) no se relee hasta la quinta acción o 30 s
        # (`RELEER_SIN_LISTA_CADA`); tras un fallo, siempre.
        sin_releer = bool(v and v["modo"] != "web" and ok and self._ve and self._sin_releer_lo_que_no_tiene_lista())
        if v and v["modo"] != "web":
            await asyncio.sleep(0.35)
            if not sin_releer:
                frase = await self._releer_tras_actuar(ok, frase)
        await self._devolver_si_toca()
        if self.visual and self.ventana:
            # En una ventana que se maneja por lo que se ve, la captura posterior se toma sola.
            # Un modelo sin visión no recibe capturas (como en `_mirar_si_toca`).
            if self._ve:
                hecha, dicha = await self.captura(avisar=False)
                if sin_releer and dicha.startswith(_SIGUE_EN_OTRA):
                    # Sin relectura, si la acción cerró la ventana y su programa sigue en otra, la
                    # captura ya es de esa: hay que avisarlo igual.
                    frase += " " + dicha
                elif sin_releer and not hecha:
                    # Si la captura no sale (la acción cerró la ventana o no se deja fotografiar),
                    # se relee como siempre, con sus avisos.
                    frase = await self._releer_tras_actuar(ok, frase)
        elif ok and self.vista == antes:
            frase += " · La ventana quedó IGUAL que antes: puede que no hiciera efecto."
        if not self.sin_mirar:
            self._zona_al_dia()
        return ok, frase

    def _sin_leer_entre_pasos(self) -> bool:
        """Aplaza la lectura al final de la cadena si detrás va otra acción (`sin_mirar`) en una
        ventana que se maneja por lo que se ve, o si se pidió `ojos: al_final`.
        """
        ojos = getattr(self, "ojos", "")
        if not self.sin_mirar or ojos == "cada_paso" or getattr(self, "mirar_tras_el_paso", False):
            return False  # Ver `mirar_tras_el_paso`.
        if self._por_lo_que_se_ve():
            return True
        if ojos != "al_final":
            return False
        paso = getattr(self, "_paso_que_escribe", "")
        if paso in ("envia", "comprueba"):
            return False
        return not (getattr(self, "_escrito_sin_enviar", None) and paso != "escribe")

    def _sin_ver_lo_visual(self) -> bool:
        """Indica si la última acción quedó sin relectura en una ventana que se maneja por lo que se
        ve. Entonces lo escrito no se comprueba: su lista no trae el texto.
        """
        return bool(self._sin_ver and self._por_lo_que_se_ve())

    def _zona_al_dia(self) -> None:
        """Quita la zona ampliada si la acción cambió lo que se ve: `x` e `y` vuelven a ser de la
        ventana. Se llama al acabar la cadena, no entre pasos, porque las coordenadas son de la
        imagen vista al decidir.
        """
        z = getattr(self, "_zona", None)
        if z and (z[0] != (self.ventana or {}).get("id") or z[5] != hash(self.vista)):
            self._zona = None

    def _punto(self, x: int, y: int) -> Tuple[int, int, str]:
        """Convierte `x`, `y` (0 a 1000) a coordenadas de la ventana; con zoom (`_zona`) son sobre
        la imagen ampliada: x = zx + x·zw/1000, igual en vertical. Devuelve `(x, y, nota)`, con
        nota vacía sin zona.
        """
        z, v = getattr(self, "_zona", None), self.ventana or {}
        if not z or z[0] != v.get("id"):
            return x, y, ""
        px, py = int(round(z[1] + x * z[3] / 1000.0)), int(round(z[2] + y * z[4] / 1000.0))
        return px, py, f" (el ({x}, {y}) de la zona ampliada)"

    async def _releer_tras_actuar(self, ok: bool, frase: str) -> str:
        """Relee la ventana tras una acción y añade a la frase si cerró, si era un menú ya cerrado o
        si no se pudo releer.
        """
        v = self.ventana
        leida, dicho = await self.ver()
        if leida and dicho.startswith(_SIGUE_EN_OTRA):
            # Si la ventana murió y su programa sigue en otra, el agente pasa a estar en esa otra
            # y debe saberlo.
            frase += " " + dicho + ("" if ok else " Repite ahí lo que ibas a hacer.")
        if not leida and v and v["id"] in self._emergentes:
            # Menú o diálogo ya cerrado (lo normal tras elegir en él): se vuelve a la ventana
            # anterior.
            self._emergentes.pop(v["id"], None)
            vuelta, self._anterior = self._anterior, ""
            era_visual, self._anterior_visual = bool(getattr(self, "_anterior_visual", False)), False
            if vuelta:
                leida, _dicho = await self.elegir(vuelta)
                if leida and era_visual and (self.ventana or {}).get("id") == vuelta:
                    # Al volver a una ventana tras cerrarse un menú o diálogo abierto por error, se
                    # maneja por lo que se ve y `_tras_actuar` toma su captura.
                    self.visual = True
                if leida:
                    frase += " Esa ventana se cerró: vuelves a estar en la de antes, ya releída."
        if not leida:
            frase += f" (y no pude releer la ventana: {dicho})"
        return frase

    def _sin_releer_lo_que_no_tiene_lista(self) -> bool:
        """Permite omitir la relectura tras una acción: solo en ventanas sin lista (`_sin_lista`)
        que no son menús o diálogos, con lectura de menos de RELEER_SIN_LISTA_TRAS_S y de menos
        de RELEER_SIN_LISTA_CADA acciones.
        """
        v, ultima = self.ventana, getattr(self, "_ultima_lectura", None)
        if not v or not ultima or ultima[0] != v.get("id") or v.get("id") in self._emergentes:
            return False
        return bool(self._por_lo_que_se_ve() and self._sin_lista()
                    and time.time() - ultima[1] < self.RELEER_SIN_LISTA_TRAS_S
                    and self.acciones - ultima[2] < self.RELEER_SIN_LISTA_CADA)

    async def _devolver_si_toca(self) -> None:
        """Devuelve al usuario el foco que retuvo un menú o diálogo ya cerrado."""
        if not self._prestado_de:
            return
        if self._retenida and (self.ventana or {}).get("id") == self._retenida:
            return  # Sigue delante hasta el final de la misión (`soltar`).
        if self._al_pulsar and (self.ventana or {}).get("id") == self._al_pulsar:
            return  # Queda delante hasta el final de la misión o de la cadena.
        abiertas = [motor._esc_hwnd(i) for i in self._emergentes]
        # Con `si_delante`, si el usuario ya teclea en otra ventana no se le quita el foco (`Poner`
        # pulsa Alt). Sin respuesta se reintenta al soltar.
        dicho = await self._dice("devolver", self._carga_de_devolver(
            {"ventana": self._prestado_de, "si_cerradas": [h for h in abiertas if h]}), 20.0)
        if self._al_pulsar and not dicho:
            return
        if dicho.get("devuelto") or not dicho.get("quedan"):
            self._emergentes.clear()
        elif not dicho.get("ya_no_estaba"):
            return  # Aún hay un menú o diálogo suyo abierto.
        self._prestado_de = 0
        self._al_pulsar, self._al_pulsar_mision = "", False
        self._dejadas_delante.clear()

    def _carga_de_devolver(self, carga: dict) -> dict:
        """Carga de `devolver`. Solo devuelve el foco si lo que está delante sigue siendo la ventana
        retenida (`si_delante`, también un diálogo suyo) o una que dejó una orden de Atlas
        (`o_si_delante`).
        """
        dejada = motor._esc_hwnd(self._al_pulsar) or int(self._delante_por_mi or 0)
        if not self._al_pulsar or not dejada:
            return carga
        carga = dict(carga, si_delante=dejada)
        if self._dejadas_delante:
            carga["o_si_delante"] = sorted(self._dejadas_delante)
        # Las demás ventanas de la misión solo van si lo retenido es para toda ella
        # (`_al_pulsar_mision`); un préstamo de cadena (`prestar`) no las lleva.
        otras = self._otras_de_la_mision(dejada, carga.get("ventana")) if self._al_pulsar_mision else []
        if otras:
            carga.update(de_la_mision=otras, presente_ms=int(self.AUSENTE_TRAS_MS),
                         sin_el_ms=self._ms_desde_mi_ultima_entrada())
        return carga

    def _otras_de_la_mision(self, dejada: int, suya) -> list:
        """Ventanas de la misión que se devuelven (`de_la_mision`): manejadas, abiertas por Atlas y
        menús o diálogos. Sin la retenida ni la suya. Solo si el usuario no usa la PC ni la tocó
        tras la última acción de Atlas.
        """
        try:
            suya = int(suya or 0)
        except (TypeError, ValueError):
            suya = 0
        otras = (set(self._manejadas) | set(getattr(self, "_abiertas_al_abrir", None) or ())
                 | {motor._esc_hwnd(i) for i in self._emergentes})
        otras -= {0, int(dejada or 0), suya, int(self._su_ventana or 0)} | set(self._dejadas_delante)
        return sorted(int(h) for h in otras if h)

    def _ms_desde_mi_ultima_entrada(self) -> int:
        """Milisegundos desde la última entrada de Atlas en la PC, más el margen
        MARGEN_DE_SU_ENTRADA_S (cubre el viaje de ida y vuelta); 0 si no hubo ninguna. El
        ayudante mide con su reloj (`MiFinHace`) si puede.
        """
        ultima = max(float(self._ultimo_fisico or 0.0), float(getattr(self, "_ultima_entrada_mia", 0.0) or 0.0))
        return int((max(0.0, time.time() - ultima) + MARGEN_DE_SU_ENTRADA_S) * 1000) if ultima else 0

    @staticmethod
    def _admite(dato: dict, cuales) -> Optional[bool]:
        """Si el elemento anuncia alguna de esas acciones. None si la lectura no lo dice."""
        suyas = dato.get("acciones")
        if not isinstance(suyas, list):
            return None
        return any(_llano(a) in cuales for a in suyas)

    @staticmethod
    def _centro(dato: dict) -> Optional[tuple]:
        """El punto de la pantalla donde está ese elemento (su centro). None si no trae su caja."""
        try:
            x, y, w, h = float(dato["x"]), float(dato["y"]), float(dato["w"]), float(dato["h"])
        except (KeyError, TypeError, ValueError):
            return None
        if w <= 0 or h <= 0 or x < -20000 or y < -20000:
            return None
        return int(x + w / 2), int(y + h / 2)

    def _anclar(self, cuenta: dict, datos: dict) -> None:
        """Guarda la caja de la ventana al leerla; las posiciones de sus elementos se anclan a ella
        (`_con_ancla`). Si la lectura pasa por el ayudante, la caja la mide él; si no, la de la
        lectura.
        """
        v = self.ventana or {}
        caja = cuenta.get("caja")
        self._leido_medido = isinstance(caja, list) and len(caja) == 4
        try:
            if self._leido_medido:
                caja = [int(c) for c in caja]
            else:
                ventana = datos.get("window") if isinstance(datos.get("window"), dict) else {}
                suya = ventana.get("bounds") if isinstance(ventana.get("bounds"), dict) else self._marco
                caja = [int(round(float(suya[k]))) for k in ("x", "y", "width", "height")]
        except (KeyError, TypeError, ValueError):
            caja, self._leido_medido = None, False
        if caja and (caja[2] <= 0 or caja[3] <= 0):
            caja, self._leido_medido = None, False
        self._leido = caja
        for dato in self.elementos.values():
            dato["leido"] = caja
        if isinstance(cuenta.get("paginas"), int) and v:
            v["paginas"] = cuenta["paginas"]

    def _mismo(self, viejo: dict, viejos: list) -> Optional[dict]:
        """Busca en la ventana recién releída el equivalente a `viejo`: misma clase y nombre y,
        entre iguales, el mismo puesto. None si no se sabe cuál es.
        """
        clave = (viejo.get("rol"), viejo.get("n"))
        ahora = [d for d in self.elementos.values() if (d.get("rol"), d.get("n")) == clave]
        antes = [d for d in viejos if (d.get("rol"), d.get("n")) == clave]
        puesto = next((k for k, d in enumerate(antes) if d is viejo), None)
        if puesto is not None and len(ahora) == len(antes):
            return ahora[puesto]
        return ahora[0] if len(ahora) == 1 and viejo.get("n") else None

    def _reanclar(self, pasos: list, viejos: list) -> Optional[list]:
        """Devuelve los pasos con cada punto (`_de`, y `_a` en un arrastre) en la posición actual de
        su elemento. None si alguno no se encuentra con seguridad.
        """
        nuevos = []
        for paso in pasos:
            paso = dict(paso)
            for marca, kx, ky in (("_de", "x", "y"), ("_a", "a_x", "a_y")):
                if not isinstance(paso.get(marca), dict):
                    continue
                suyo = self._mismo(paso[marca], viejos)
                centro = self._centro(suyo) if suyo else None
                if centro is None:
                    return None
                paso[marca], paso[kx], paso[ky] = suyo, centro[0], centro[1]
            nuevos.append(paso)
        return nuevos

    async def _con_ancla(self, accion: str, carga: dict, pasos: list, plazo: float) -> Tuple[dict, str]:
        """Envía al ayudante una orden anclada a la ventana (`mensajes` o `fisico`). Los puntos de
        un elemento (`_de`) viajan con la caja de cuando se leyó (`leido`). Ante
        `cambio_de_tamano` se relee y se repite una vez.
        """
        v = self.ventana
        de_elementos = any(isinstance(p.get("_de"), dict) for p in pasos)
        nota, intento = "", 0
        while True:
            intento += 1
            leido = next((p["_de"].get("leido") for p in pasos if isinstance(p.get("_de"), dict)), None)
            if intento == 1 and de_elementos and self._inquieta:
                dicho = {"ok": False, "motivo": "cambio_de_tamano"}  # Se movió mientras se leía: releer.
            else:
                envio = dict(carga, pasos=[_al_ayudante(p, bool(carga.get("al_dialogo"))) for p in pasos])
                if leido and v["id"] not in self._sin_ancla:
                    envio["leido"] = leido
                try:
                    bruto = await self._ayuda(accion, envio, plazo)
                    # Un corte del camino no significa «no lo admite»: se devuelve como
                    # `por_el_camino` y quien llama no repite nada.
                    if isinstance(bruto, dict) and bruto.get("por_el_camino"):
                        dicho = {"ok": False, "motivo": "por_el_camino", "error": str(bruto.get("error") or "")}
                    else:
                        dicho = motor._esc_json_del_ayudante(bruto)
                except Exception:
                    dicho = {}
            if dicho.get("motivo") != "cambio_de_tamano" or dicho.get("hechos") or not de_elementos or intento >= 3:
                break
            if intento == 2:
                # Si tras releer sigue sin casar, la ventana cambia de tamaño (caja medida por el
                # ayudante) o mide distinto (caja de la lectura). Queda sin ancla.
                if self._leido_medido:
                    break
                self._sin_ancla.add(v["id"])
                continue
            viejos = list(self.elementos.values())
            leida, _dicho = await self.ver()
            if not leida or (self.ventana or {}).get("id") != v["id"]:
                return {"ok": False, "motivo": "ya_no_esta"}, ""
            if self._inquieta:
                return {"ok": False, "motivo": "se_mueve"}, ""
            pasos = self._reanclar(pasos, viejos)
            if pasos is None:
                return {"ok": False, "motivo": "ya_no_esta"}, ""
            nota = " (La ventana había cambiado de tamaño o de sitio: se releyó y se actuó sobre lo que hay ahora.)"
        if dicho.get("ok") and dicho.get("movida") and not nota:
            nota = " (La ventana se había movido desde que se leyó: se actuó donde está ahora.)"
        return dicho, nota

    async def _fisico(self, pasos: list, que: str, hecho: str, con_lienzo: bool = False,
                      ya_autorizado: bool = False, al_dialogo: bool = False) -> Tuple[bool, str]:
        """Acción física (ratón y teclado reales), último camino: pone la ventana delante y devuelve
        foco y ratón. `al_dialogo` solo si cada punto cae en el campo del diálogo modal; no se
        usa en juegos (`_juntando`).
        """
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        if not self.t.es_windows:
            return False, "En esa máquina no puedo usar el ratón ni el teclado de verdad."
        no_ahora = self._ya_dijo_que_no()  # «Ahora no» vale para toda la misión: sin viaje.
        if no_ahora:
            self.motivo_suyo = "ya_dijo_que_no"  # Lo decidió el usuario.
            return False, no_ahora
        if not ya_autorizado and self._por_lo_que_se_ve() and (v["id"] not in self._queda or (
                not self._queda[v["id"]]
                and time.time() - self._queda_mirado.get(v["id"], 0.0) >= self.REMIRAR_SI_SE_QUEDA)):
            # Se mira en la primera acción si el usuario usa la PC. Si la usa, se vuelve a mirar
            # cada `REMIRAR_SI_SE_QUEDA` para quedarse delante al dejarla.
            self._queda[v["id"]] = await self._ausente()
            self._queda_mirado[v["id"]] = time.time()
        if not ya_autorizado:
            permitido, motivo = await self._autorizar(self._programa(), que, critica=True, con_aviso=True)
            if not permitido:
                return False, motivo
        if self._juntando is not None:
            # Se encola: va con el resto de la cadena en un solo viaje (`enviar_lo_juntado`).
            self._juntando.append({"pasos": list(pasos), "que": que, "con_lienzo": con_lienzo})
            return True, f"En cola: {que} (va en un solo viaje con el resto de la cadena)."
        antes = self.vista
        carga = {"ventana": v["hwnd"], "pasos": pasos, "devolver_a": int(self._prestado_de or 0)}
        if al_dialogo:
            carga["al_dialogo"] = True
        # Lo que se ve (juego, lienzo, sin lista) se queda delante hasta el final de la misión:
        # devolver el foco tras cada tecla pausa muchos juegos.
        de_la_retenida = bool(self._retenida) and v["id"] in self._emergentes
        por_lo_que_se_ve = self._se_queda_delante()
        # Si es para toda la misión o detrás va otra de la cadena, la ventana puesta delante al
        # pulsarla se devuelve al acabar (`acabar_la_cadena`, `soltar`).
        en_auto = self._modo == "auto"
        mision = bool(self._al_pulsar) and self._al_pulsar == v["id"] and self._al_pulsar_mision
        al_pulsar = bool(self._al_pulsar) and self._al_pulsar == v["id"] and (
            (mision and not en_auto) or (not mision and self.sin_mirar))
        quedarse = por_lo_que_se_ve or de_la_retenida or al_pulsar
        sigue_si_no_esta = en_auto and not quedarse and not por_lo_que_se_ve and (
            mision or not (self._al_pulsar and self._al_pulsar == v["id"]))
        if quedarse:
            carga["retener"] = True
        elif sigue_si_no_esta:
            carga.update(quedarse=True, presente_ms=int(self.AUSENTE_TRAS_MS))
            if mision:
                carga["seguir"] = True
                if self._dejadas_delante:
                    carga["o_si_delante"] = sorted(self._dejadas_delante)
        if con_lienzo and self._lienzo and self._lienzo[0] == v["id"]:
            carga.update(lienzo_w=self._lienzo[1], lienzo_h=self._lienzo[2])
        # El tiempo que un paso mantiene pulsado un botón (`pulsado`) también cuenta en el plazo.
        esperas = sum(float(p.get("ms") or 0) + float(p.get("pulsado") or 0) * max(1, int(p.get("veces") or 1))
                      for p in pasos if isinstance(p, dict)) / 1000.0
        dicho, nota = await self._con_ancla("fisico", carga, pasos, 30.0 + esperas)
        if dicho.get("motivo") in _NO_ANCLADA and not dicho.get("hechos"):
            # No llegó a tocar nada (ni a poner la ventana delante), y la ventana ya está releída.
            self.motivo_suyo = str(dicho["motivo"])  # El usuario está moviendo la ventana.
            return False, f"No se hizo: {_NO_ANCLADA[dicho['motivo']]}."
        hecho += nota
        if not dicho:
            return False, _NO_CONTESTO_EL_AYUDANTE
        if dicho.get("motivo") == "por_el_camino":
            if carga.get("quedarse"):
                # La ventana puede haber quedado delante sin que aquí se sepa: se trata como una
                # orden que retiene y pierde su respuesta (`_tras_pulsar`).
                self._tras_pulsar({}, sin_respuesta=True)
            return False, _PUEDE_QUE_SE_HICIERA
        if dicho.get("motivo") in motor._ESC_POR_EL_AVISO and not dicho.get("hechos"):
            # Si el aviso no dejó actuar, no cuenta como entrada del usuario. Con `devuelto` ya no
            # queda nada que devolver.
            if dicho.get("devuelto"):
                self._prestado_de = 0
            return False, self._por_el_aviso(str(dicho["motivo"]), dicho.get("aviso_ms"),
                                             devuelto=bool(dicho.get("devuelto")))
        if dicho.get("avisado"):
            self._aviso_dado(dicho.get("aviso_ms"))
        hechos = dicho.get("hechos")
        if dicho.get("ok") or (isinstance(hechos, int) and hechos > 0):
            self._se_uso_con_el_delante(self._programa())
        self._anotar_suya_ms(dicho.get("suya_ms"))  # Cuándo lo tocó el usuario por última vez, antes de actuar.
        nota_quedada = self._tras_quedarse(v, carga, dicho)
        # Devuelve la ventana del usuario, no la que Atlas tenía delante al empezar. Un menú que
        # queda abierto con el usuario delante se deja tal cual.
        self._prestado_de = (self._suya_de_verdad(dicho.get("suyo"), int(v.get("hwnd") or 0) if dicho.get("quedado") else 0)
                             if dicho.get("retenido") else 0)
        self._delante_por_mi = int(v.get("hwnd") or 0) if dicho.get("retenido") else 0      # ver `_de_atlas`
        if nota_quedada:
            hecho += " " + nota_quedada
        if por_lo_que_se_ve and not de_la_retenida:
            self._retenida = v["id"] if dicho.get("retenido") else ""
        self._ultimo_fisico = time.time()
        self._apuntar_de_otros(dicho.get("de_otros"), dicho.get("de_otros_dudoso"))
        if dicho.get("portapapeles") == "perdido":
            hecho += (" (Para pegarlo usé el portapapeles y no pude reponer lo que el usuario tenía copiado: ya no "
                      "está ahí. Díselo.)")
        if dicho.get("cortada"):
            hecho += (" (La tecla se soltó antes de tiempo: su ventana dejó de estar delante a mitad. Mira cómo quedó "
                      "antes de repetir.)")
        if dicho.get("boton_cortado"):
            # Un botón mantenido se vigila como una tecla (`Mantener`): si el usuario mueve el
            # ratón o cambia de ventana, el puntero vuelve antes de soltar.
            self.boton_cortado = True
            hecho += (" (El botón se soltó antes de tiempo: él movió el ratón o cambió de ventana a mitad, y el puntero "
                      "volvió a su sitio antes de soltarlo. Mira cómo quedó antes de repetir.)")
        if not dicho.get("ok"):
            motivo = _FALLOS_DEL_FISICO.get(str(dicho.get("motivo")),
                                            str(dicho.get("error") or dicho.get("motivo") or "no se pudo"))
            if dicho.get("arrastre_cortado"):
                # Un arrastre cortado vuelve al punto de partida antes de soltar: el trayecto se
                # recorre por tramos.
                motivo = ("el usuario cambió de ventana a mitad del arrastre: el puntero volvió al punto de partida y se "
                          "soltó ahí, para no dejarlo caer en otra ventana ni a mitad de camino (lo normal es que no se "
                          "haya movido nada). Mira la ventana antes de repetir")
            if dicho.get("motivo") in ("perdio_el_foco", "cambio_de_tamano") or dicho.get("arrastre_cortado"):
                # Si el usuario cambió de ventana o la movió a mitad, el paso no se da por fallido:
                # no hay que rehacerlo. Ver `agente._apuntar_el_paso`.
                self.motivo_suyo = "arrastre_cortado" if dicho.get("arrastre_cortado") else str(dicho["motivo"])
            if dicho.get("motivo") == "perdio_el_foco":
                # Tras dos interrupciones seguidas (el usuario vuelve a su ventana), no se insiste.
                self._cortes += 1
                if self._cortes >= 2:
                    motivo += (f". ⚠️ Van {self._cortes} veces seguidas: él está usando su PC. NO repitas esto ni nada "
                               f"que necesite su teclado o su ratón: termina con DONE diciendo qué quedó hecho y qué "
                               f"falta, para que lo pida cuando no esté escribiendo")
            return await self._tras_actuar(False, f"No se hizo: {motivo}.", antes)
        self._cortes = 0
        nuevas = [int(h) for h in (dicho.get("nuevas") or []) if h]
        if nuevas:
            # Si la acción dejó abierto un menú o diálogo, el foco se queda en ese programa:
            # devolverlo lo cerraría. Por eso se pasa a esa ventana.
            rotulos = dicho.get("rotulos") if isinstance(dicho.get("rotulos"), list) else []
            if await self._pasar_a(nuevas[0], str(rotulos[0]) if rotulos else ""):
                self.acciones += 1
                return True, hecho + self._YA_ESTAS_EN_ELLA
        return await self._tras_actuar(True, hecho, antes)

    _YA_ESTAS_EN_ELLA = (" Se abrió un menú o un diálogo de ese programa: ya estás en él (lo tienes leído abajo). "
                         "Cuando se cierre vuelves a la ventana de antes.")

    def _tras_quedarse(self, v: dict, carga: dict, dicho: dict) -> str:
        """Trata una acción física que pudo quedar delante (`quedarse`): si `quedado`, la ventana
        sigue delante hasta soltar; si no, ya se devolvió. Devuelve el texto para el modelo la
        primera vez que se queda.
        """
        if not carga.get("quedarse"):
            return ""
        if dicho.get("quedado"):
            empieza = not (self._al_pulsar == v["id"] and self._al_pulsar_mision)
            self._al_pulsar, self._al_pulsar_mision = str(v["id"]), True
            if dicho.get("recuperada"):
                self._dejadas_delante.clear()
            return (f"({self._programa()}: él no está usando la PC, así que su ventana se queda delante mientras trabajas en "
                    f"ella, y al terminar se le devuelve la suya.)" if empieza else "")
        if self._al_pulsar == v["id"]:
            self._al_pulsar, self._al_pulsar_mision = "", False
            self._dejadas_delante.clear()
        return ""

    async def _pasar_a(self, hwnd: int, titulo: str = "") -> bool:
        """Pasa a la ventana que acaba de abrir una acción (menú o diálogo).
        Si no se puede leer, se queda en la anterior.
        """
        self._por_fuera = None  # La acción abrió algo encima: la cinta anterior ya no vale.
        v = self.ventana or {}
        clave = f"w-{int(hwnd)}"
        if clave == v.get("id"):
            return False
        self._emergentes[clave] = {"id": clave, "app_name": v.get("app") or "", "pid": v.get("pid"), "title": titulo}
        guardado = (self.ventana, self.vista, self.elementos, self._anterior, self._lienzo, self._medida_web, self.visual,
                    self._anterior_visual)
        try:
            pasado, _dicho = await self.elegir(clave)
        except Exception:
            pasado = False
        if pasado and self.elementos:
            return True
        self._emergentes.pop(clave, None)
        (self.ventana, self.vista, self.elementos, self._anterior, self._lienzo, self._medida_web, self.visual,
         self._anterior_visual) = guardado
        return False

    def _superficie_nueva(self, sobre) -> Optional[dict]:
        """Ventana nueva del programa (un diálogo recién abierto), según agent-desktop.
        None si no hay ninguna o hay varias y no se sabe cuál.
        """
        datos = sobre.get("data") if isinstance(sobre, dict) and isinstance(sobre.get("data"), dict) else {}
        actual = (self.ventana or {}).get("id")
        nuevas = [s for s in (datos.get("surfaces") or [])
                  if isinstance(s, dict) and s.get("type") == "window" and motor._esc_hwnd(s.get("id"))
                  and str(s["id"]) != actual and str(s["id"]) not in self._ventanas and str(s["id"]) not in self._emergentes]
        return nuevas[0] if len(nuevas) == 1 else None

    def _va_por_mensajes(self, dato: Optional[dict] = None) -> bool:
        """Indica si la ventana actual admite actuar por mensajes, sin ponerla delante.
        Con Chromium, solo si esa vía no falló ya en ella.
        Con elemento, debe estar a la vista: el clic por mensajes cae donde está.
        """
        v = self.ventana
        if not v or v["modo"] == "web" or not v.get("paginas") or v["id"] in self._sin_mensajes:
            return False
        if dato is None:
            return True
        return self._centro(dato) is not None and _sitio(dato, self._marco) != "fuera de lo que se ve ahora"

    def _consta_en_un_campo(self, texto) -> bool:
        """¿Está ese texto en alguno de los campos de la ventana tal como se acaba de leer?"""
        clave = _llano(texto)[:48]
        return len(clave) < 3 or any(clave in t for t in self._textos_campos)

    async def _por_mensajes(self, pasos: list, que: str, hecho: str, dato: Optional[dict] = None,
                            con_lienzo: bool = False) -> Optional[Tuple[bool, str]]:
        """Actúa por mensajes sobre la ventana de la página (orden `mensajes`), sin ponerla delante.
        Devuelve None si no lo admite; esa ventana no vuelve a probar por mensajes.
        """
        v = self.ventana
        permitido, motivo = await self._pedir(que)
        if not permitido:
            return False, motivo
        antes = self.vista
        carga = {"ventana": v["hwnd"], "pasos": pasos}
        if con_lienzo and self._lienzo and self._lienzo[0] == v["id"]:
            carga.update(lienzo_w=self._lienzo[1], lienzo_h=self._lienzo[2])
        if dato is not None:
            self._apuntar(dato, que)
        # Un clic mantenido (`pulsado`) alarga la orden, y su plazo también.
        mantenido = sum(float(p.get("pulsado") or 0) * max(1, int(p.get("veces") or 1)) for p in pasos) / 1000.0
        dicho, nota = await self._con_ancla("mensajes", carga, pasos, 30.0 + mantenido)
        self._puntero = None
        if dicho.get("motivo") in _NO_ANCLADA:
            # Si la ventana cambió antes de actuar, no se actúa con seguridad.
            # No descarta la vía por mensajes ni pasa al camino que quita la ventana al usuario.
            self.motivo_suyo = str(dicho["motivo"])  # El usuario está moviendo la ventana.
            if dicho.get("hechos"):
                return await self._tras_actuar(False, "Se paró a mitad: la ventana cambió de tamaño mientras se actuaba. "
                                                      "Mira cómo quedó antes de repetir.", antes)
            return False, f"No se hizo: {_NO_ANCLADA[dicho['motivo']]}."
        if dicho.get("motivo") == "por_el_camino":
            # Si la orden se perdió por el túnel (ver `_con_ancla`), devuelve
            # `_PUEDE_QUE_SE_HICIERA` en vez de None o de sacar la ventana de la vía por mensajes.
            return False, _PUEDE_QUE_SE_HICIERA
        if not dicho.get("ok"):
            self._sin_mensajes.add(v["id"])
            return None
        resultado = await self._tras_actuar(True, hecho + nota, antes)
        if any(p.get("que") in ("clic", "texto") for p in pasos):  # La rueda no cuenta: llegar al final es normal.
            # Si dos clics o textos seguidos dejan la ventana igual, el programa ignora los
            # mensajes:
            # se vuelve al camino habitual. Una tecla suelta no cuenta.
            self._sin_efecto[v["id"]] = self._sin_efecto.get(v["id"], 0) + 1 if self.vista == antes else 0
            if self._sin_efecto[v["id"]] >= 2:
                self._sin_mensajes.add(v["id"])
        return resultado

    async def _clic_fisico(self, dato: dict, modo: str, que: str, vks: Optional[list] = None,
                           pulsado: Optional[int] = None) -> Tuple[bool, str]:
        centro = self._centro(dato)
        if centro is None:
            return False, ("Ese elemento no trae su posición en la pantalla: mira la ventana con SCREENSHOT y pulsa "
                           "por coordenadas (`x`, `y`).")
        return await self._fisico([self._paso_de_clic({"que": "clic", "x": centro[0], "y": centro[1], "_de": dato,
                                                       "boton": "der" if modo == "derecho" else "izq",
                                                       "veces": 2 if modo == "doble" else 1}, vks, pulsado)],
                                  que, f"Hecho con el ratón: {que}.")

    @staticmethod
    def _paso_de_clic(paso: dict, vks: Optional[list], pulsado: Optional[int]) -> dict:
        """Paso `clic` con las teclas (`mods`) y el botón (`pulsado`) mantenidos; sin ellos, el paso
        habitual.
        """
        if vks:
            paso["mods"] = list(vks)
        if pulsado:
            paso["pulsado"] = int(pulsado)
        return paso

    def _con_captura(self) -> bool:
        """Indica si hay una captura de esta ventana sobre la que dar coordenadas."""
        return bool(self._lienzo and self.ventana and self._lienzo[0] == self.ventana["id"])

    async def _clic_en(self, x, y, modo: str, mods=None, segundos=None) -> Tuple[bool, str]:
        """Pulsa donde se ve: `x` e `y` van de 0 a 1000 sobre la captura de la ventana."""
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        vks, bits, error = _modificadores(mods)
        if error:
            return False, error
        pulsado = _milisegundos(segundos, PULSADO_MINIMO_MS, PULSADO_MAXIMO_MS) if modo != "doble" else None
        px, py = _milesima(x), _milesima(y)
        if px is None or py is None:
            return False, ("Las coordenadas `x` e `y` van de 0 a 1000 sobre la captura de la ventana (0,0 es arriba a "
                           "la izquierda; 1000,1000, abajo a la derecha).")
        if not self._con_captura():
            return False, ("Para pulsar por coordenadas tienes que haber mirado la ventana: SCREENSHOT primero, y da "
                           "`x` e `y` sobre esa imagen.")
        px, py, de_la_zona = self._punto(px, py)  # Tras un zoom, las coordenadas son de la zona ampliada.
        verbo = _verbo_del_clic(modo, modificadores_en_llano(mods), pulsado, en_punto=True)
        que = f"{verbo} en el punto ({px}, {py}) de la ventana{de_la_zona}"
        self.visual = True
        if v["modo"] == "web":
            permitido, motivo = await self._pedir(que)
            if not permitido:
                return False, motivo
            ancho, alto = self._medida_web or (0, 0)
            if not ancho or not alto:
                return False, "Todavía no sé el tamaño de esa ventana: WAIT un segundo y repite."
            return await self._accion_web(canal_web.pasos_clic_en(px * ancho / 1000.0, py * alto / 1000.0, modo, self._rotulo(),
                                                                  mods=bits, ms=pulsado or 0),
                                          f"Hecho: {que}.", self.vista, plazo_ms=15000 + (pulsado or 0))
        # Alt nunca va por mensajes, aunque `MODS_POR_MENSAJES` esté activo.
        # El ayudante solo traduce Ctrl y Mayús (MK_CONTROL, MK_SHIFT).
        if (modo in ("clic", "doble") and (not vks or (MODS_POR_MENSAJES and 0x12 not in vks))
                and self._va_por_mensajes()):
            por_dentro = await self._por_mensajes(
                [self._paso_de_clic({"que": "clic", "x": px, "y": py, "rel": True, "veces": 2 if modo == "doble" else 1},
                                    vks, pulsado)],
                que, f"Hecho: {que}.", con_lienzo=True)
            if por_dentro is not None:
                return por_dentro
        no_se_hace = await self._su_teclado_un_rato(vks, bool(pulsado), que,
                                                    raton_largo=(pulsado or 0) > PULSADO_CON_EL_DELANTE_MS)
        if no_se_hace:
            return False, no_se_hace
        return await self._fisico([self._paso_de_clic({"que": "clic", "x": px, "y": py, "rel": True,
                                                       "boton": "der" if modo == "derecho" else "izq",
                                                       "veces": 2 if modo == "doble" else 1}, vks, pulsado)],
                                  que, f"Hecho con el ratón: {que}.", con_lienzo=True)

    async def _accion_web(self, pasos: list, hecho: str, antes: str, plazo_ms: int = 15000) -> Tuple[bool, str]:
        mostraba = (self.ventana or {}).get("pagina")
        r = await self._web(pasos, plazo_ms)
        self._ultima_web = r
        if r.get("vista"):
            self._tomar_vista_web(r["vista"])
        if r.get("caido"):
            return await self._canal_caido(r.get("error") or "")
        muestra = (self.ventana or {}).get("pagina")
        if r.get("ok") and muestra and muestra != mostraba:
            # Lee lo que muestra la ventana (`pagina`) tras la acción, sin un turno extra de
            # búsqueda. En un reproductor, es la canción que suena.
            hecho += f" La ventana muestra ahora «{_linea(muestra, 80)}»."
        return await self._tras_actuar(bool(r.get("ok")), hecho if r.get("ok") else f"No se hizo: {r.get('error')}", antes)

    async def _accion_nativa(self, argv: list, que: str, texto=None, dato: Optional[dict] = None,
                             rotulo: str = "", rehacer: Optional[Callable] = None) -> Tuple[bool, str]:
        """Ejecuta una acción por el motor de accesibilidad. Deja su código de error en
        `self._codigo`. `rehacer(ok, frase)` corrige la respuesta antes de la relectura; si no se
        pasa, no se corrige.
        """
        antes = self.vista
        self._codigo = ""
        argv, juicio = motor.escritorio_juzgar(argv, self._escritorio)
        if juicio.get("error"):
            return False, self._traducir(juicio["error"])[1]
        critica = False
        if juicio.get("clase") != "lectura":
            critica = juicio.get("clase") == "critica"
            no_ahora = self._ya_dijo_que_no() if critica else ""  # «Ahora no» vale para toda la misión.
            if no_ahora:
                self.motivo_suyo = "ya_dijo_que_no"  # Lo decidió el usuario.
                return False, no_ahora
            permitido, motivo = await self._autorizar(
                self._programa(), (motor.escritorio_describir(argv, texto, self._escritorio)
                                   .replace("Escritorio · ", "").split(" · ⚠️")[0]) if critica else que, critica=critica,
                con_aviso=critica and self._con_aviso(juicio))
            if not permitido:
                return False, motivo
        if dato is not None:
            self._apuntar(dato, rotulo or que)
        al_pulsar = self._retencion_al_pulsar(argv, juicio)
        if al_pulsar:
            self._escritorio["retener_delante"] = al_pulsar
        try:
            dicho, sobre = await self._motor(argv, texto)
        finally:
            self._escritorio.pop("retener_delante", None)
        cuenta = self._escritorio.get("cuenta")
        if isinstance(cuenta, dict):
            self._anotar_suya_ms(cuenta.get("suya_ms"))  # Cuándo lo tocó el usuario por última vez, antes de actuar.
            self._apuntar_su_ventana(cuenta.get("suyo"))
            self._apuntar_de_otros(cuenta.get("de_otros"), cuenta.get("de_otros_dudoso"))
        sin_respuesta = bool(self._escritorio.pop("retener_sin_respuesta", False))
        nota_al_pulsar = self._tras_pulsar(cuenta, sin_respuesta=sin_respuesta) if al_pulsar else ""
        self._puntero = None
        # Aviso de la pantalla del usuario durante la orden; lo deja el motor con
        # `_esc_apuntar_aviso`.
        avisado, avisado_ms = self._escritorio.pop("aviso_fisico", ""), self._escritorio.pop("aviso_ms", 0)
        devuelto = bool(self._escritorio.pop("aviso_devuelto", False))  # su ventana, ya devuelta
        if avisado in motor._ESC_POR_EL_AVISO:
            return False, self._por_el_aviso(avisado, avisado_ms, devuelto=devuelto)     # no se lanzó: nada que releer
        if avisado == "dado":
            self._aviso_dado(avisado_ms)
        ok, frase = self._traducir(dicho)
        if rehacer is not None:
            ok, frase = rehacer(ok, frase)
        if ok and nota_al_pulsar:
            frase += " " + nota_al_pulsar
        if not ok:
            error = sobre.get("error") if isinstance(sobre, dict) and isinstance(sobre.get("error"), dict) else {}
            escrito = re.search(r"\b([A-Z]+(?:_[A-Z]+)+) en `", str(dicho))
            self._codigo = str(error.get("code") or (escrito.group(1) if escrito else ""))
            if motor._esc_no_se_deja_pulsar(error) or (not error and motor._esc_no_se_deja_pulsar(dicho)):
                self._codigo = "NO_SE_DEJO_PULSAR"      # no envió nada: vale el camino siguiente (el ratón)
            elif motor._esc_ref_no_unica(error) or (not error and motor._esc_ref_no_unica(dicho)):
                # Ref no única (`identity_not_unique`): no se envía nada. TYPE sigue por teclado en
                # el foco (`_escribir_en_su_foco`); un clic sigue igual.
                self._codigo = self.REF_NO_UNICA
        if critica and (ok or (sobre is not None and self._codigo not in self._NO_LLEGO_A_HACERSE + (self.REF_NO_UNICA,))):
            self._se_uso_con_el_delante(self._programa())
        if ok:
            # Si la acción abrió un diálogo (un «Guardar como», un aviso), el foco pasa a él.
            nueva = self._superficie_nueva(sobre)
            if nueva and await self._pasar_a(motor._esc_hwnd(nueva.get("id")), str(nueva.get("title") or "")):
                self.acciones += 1
                return True, frase + self._YA_ESTAS_EN_ELLA
        return await self._tras_actuar(ok, frase, antes)

    def _retencion_al_pulsar(self, argv: list, juicio: dict) -> Optional[dict]:
        """Pedido al motor (`retener_delante`) para una ventana clásica que se pone delante sola;
        None si no aplica. Modos: `seguir`, `prestar` (vuelve al acabar la cadena) y `quedarse`
        (hasta `soltar`).
        """
        v = self.ventana
        if not v or v.get("modo") == "web" or juicio.get("sub") not in motor._ESC_ACTIVAN:
            return None
        hwnd = motor._esc_hwnd(v.get("id"))
        if not hwnd or motor._esc_objetivo(argv, juicio, self._escritorio) != hwnd:
            return None
        if self._no_ahora.get(self._programa().lower()):
            return None  # «Ahora no» o pantalla completa: sin préstamo ni quedarse.
        if self._modo != "auto" and self._programa().lower() not in self._prestados:
            # Fuera del modo automático, solo se queda con la ventana si el usuario
            # aceptó que Atlas use su teclado. Si no, la ventana va y vuelve.
            return None
        pedido = {"ventana": str(v["id"]), "presente_ms": int(self.AUSENTE_TRAS_MS)}
        if self._al_pulsar and self._al_pulsar == v["id"]:
            return dict(pedido, seguir=True)
        if self._se_pone_delante_sola() and self.sin_mirar:
            return dict(pedido, prestar=True)
        return dict(pedido, quedarse=True)

    def _se_pone_delante_sola(self) -> bool:
        """Si el vigía ha visto que la ventana actual se pone delante sola al pulsarla
        (`se_ponen_delante`).
        """
        v = self.ventana or {}
        return bool(v) and v.get("modo") != "web" and str(motor._esc_hwnd(v.get("id"))) in (
            self._escritorio.get("se_ponen_delante") or [])

    def _tras_pulsar(self, cuenta, sin_respuesta: bool = False) -> str:
        """Texto al empezar a quedarse delante; vacío si nada. `retenido` vuelve a `suyo` al acabar:
        toda la misión si el usuario está fuera, o la cadena si no. Si se perdió la respuesta, es
        préstamo de la cadena.
        """
        cuenta = cuenta if isinstance(cuenta, dict) else {}
        v = self.ventana or {}
        hwnd = motor._esc_hwnd(v.get("id"))
        if "presente" not in cuenta:
            if sin_respuesta and hwnd:
                if not self._prestado_de and self._su_ventana and self._su_ventana != hwnd:
                    self._prestado_de = self._su_ventana
                self._delante_por_mi = hwnd
                self._al_pulsar, self._al_pulsar_mision = str(v.get("id") or ""), False
            return ""  # El motor no la lanzó (Chromium, mensajes, sin respuesta).
        empieza = self._al_pulsar != v.get("id")
        if cuenta.get("recuperada"):
            self._al_pulsar, self._al_pulsar_mision = "", False
            self._prestado_de = self._delante_por_mi = 0
            self._dejadas_delante.clear()
            empieza = True
        suyo, delante = int(cuenta.get("suyo") or 0), int(cuenta.get("delante") or 0)
        if (not cuenta.get("retenido") and delante and delante not in (suyo, hwnd)
                and int(cuenta.get("robos") or 0) > int(cuenta.get("devueltos") or 0)):
            self._dejadas_delante.add(delante)
        if not cuenta.get("retenido"):
            return ""
        # Ventana suya de verdad: si Atlas dejó lo que está delante, la última del usuario
        # conocida (o la propia, si él está fuera de la PC).
        suyo = self._suya_de_verdad(suyo, hwnd if cuenta.get("presente") is False else 0)
        if not self._prestado_de and suyo and suyo != hwnd:
            self._prestado_de = suyo
        self._delante_por_mi = hwnd
        self._al_pulsar = str(v.get("id") or "")
        mision = not (cuenta.get("presente") or cuenta.get("avisado"))
        self._al_pulsar_mision = mision if empieza else (self._al_pulsar_mision and mision)
        if not empieza:
            return ""
        if self._al_pulsar_mision:
            return (f"({self._programa()} se pone delante sola al pulsarla y él no está usando la PC: se queda delante "
                    f"mientras trabajas en ella, y al terminar se le devuelve su ventana.)")
        return (f"({self._programa()} se pone delante sola al pulsarla y él está usando la PC: se queda delante hasta acabar "
                f"esta cadena de acciones, y luego se le devuelve su ventana.)")

    async def acabar_la_cadena(self) -> None:
        """Devuelve al usuario la ventana prestada para la cadena, si él usaba la PC.
        La que se quedó toda la misión se devuelve al soltar; sin préstamo no hace nada.
        """
        if self._al_pulsar and not self._al_pulsar_mision:
            await self._devolver_lo_retenido()

    # Ventanas abiertas sin querer. Lo que sale de una acción que abre algo a propósito
    # (ABREN_A_PROPOSITO) no cuenta como sin querer.
    ABREN_A_PROPOSITO = frozenset({"OPEN_APP", "OPEN_LINK", "REOPEN", "DOUBLE_CLICK", "DROP_FILE", "SWITCH_WINDOW"})
    # Procesos que no dicen nada al usuario: el marco de las apps de la Tienda
    # (Fotos, Calculadora).
    _PROCESOS_SIN_NOMBRE = frozenset({"applicationframehost"})

    def _apuntar_de_otros(self, lista, dudoso=False) -> None:
        """Apunta las ventanas de otro programa nacidas durante una orden (las de `de_otros`), sin
        repetir. `dudoso`: hubo entrada en la PC durante la orden; pudo abrirlas el usuario.
        """
        for w in lista if isinstance(lista, list) else []:
            try:
                ident = f"w-{int(w.get('ventana') or 0)}"
            except (AttributeError, TypeError, ValueError):
                continue
            if ident == "w-0" or ident in self._sin_querer or any(p["id"] == ident for p in self._de_otros_pendientes):
                continue
            programa = re.sub(r"\.exe$", "", str(w.get("programa") or ""), flags=re.IGNORECASE)
            self._de_otros_pendientes.append({
                "id": ident, "titulo": _linea(w.get("titulo"), 80),
                "programa": "" if _llano(programa) in self._PROCESOS_SIN_NOMBRE else programa, "dudosa": bool(dudoso)})

    def lo_abierto_sin_querer(self, comando: str, que: str = "") -> str:
        """Texto sobre las ventanas abiertas sin querer; vacío si no hay ninguna.
        Nacer en la orden no prueba que la abriera Atlas; su cierre se pregunta.
        Si hubo entrada en la PC (`dudosa`), solo posibilidad.
        """
        pendientes, self._de_otros_pendientes = self._de_otros_pendientes, []
        if not pendientes or str(comando or "").strip().upper() in self.ABREN_A_PROPOSITO:
            return ""

        def cuales(ventanas) -> str:
            dichas = []
            for w in ventanas:
                de = f" ({w['programa']})" if w["programa"] and _llano(w["programa"]) not in _llano(w["titulo"]) else ""
                dichas.append(f"«{w['titulo']}»{de}, con `target` \"{w['id']}\"")
            return "; ".join(dichas)
        for w in pendientes:
            self._sin_querer[w["id"]] = dict({"titulo": w["titulo"], "programa": w["programa"], "al": que},
                                             **({"dudosa": True} if w.get("dudosa") else {}))
        claras, dudosas = [w for w in pendientes if not w.get("dudosa")], [w for w in pendientes if w.get("dudosa")]
        partes = []
        if claras:
            partes.append(f"⚠️ {'Al ' + que if que else 'Con esa acción'} se abrió una ventana de otro programa: "
                          f"{cuales(claras)}. Parece que la abrió tu acción: si no la querías, ciérrala con CLOSE_WINDOW (se "
                          f"le preguntará antes al usuario, por si fuera suya) y cuéntalo en el DONE; si era lo que buscabas, "
                          f"pasa a ella con SWITCH_WINDOW.")
        if dudosas:
            partes.append(f"⚠️ Mientras corría tu acción{' (' + que + ')' if que else ''} se abrió una ventana de otro "
                          f"programa: {cuales(dudosas)}; puede que no fuera por ella: a la vez se usó el ratón o el teclado de "
                          f"la PC, y pudo abrirla el usuario. Si fue tu acción y no la querías, ciérrala con CLOSE_WINDOW (se "
                          f"le preguntará antes al usuario); si no, déjala como está.")
        return " ".join(partes)

    async def siguen_abiertas_sin_querer(self, resumen: str) -> list:
        """Ventanas abiertas sin querer que el resumen no menciona; [] si no se sabe.
        Las `dudosa` se excluyen: pudo abrirlas el usuario.
        """
        sin_contar = {k: w for k, w in self._sin_querer.items()
                      if not w.get("dudosa") and not _la_menciona(resumen, dict(w, id=k))}
        if not sin_contar:
            return []
        try:
            vivas = {str(x.get("id")) for x in await self.listar()}
        except Exception:
            return []
        return [dict(w, id=k) for k, w in sin_contar.items() if k in vivas]

    # Errores en los que agent-desktop no hizo nada: otro camino no repite nada.
    # NO_SE_DEJO_PULSAR: el elemento no se dejó pulsar; el clic va con ratón.
    _NO_LLEGO_A_HACERSE = ("ACTION_NOT_SUPPORTED", "POLICY_DENIED", "NO_SE_DEJO_PULSAR")
    # REF_NO_UNICA: no hizo nada, pero no pasa al ratón como los anteriores.
    # Solo TYPE lo aprovecha (`_escribir_en_su_foco`).
    REF_NO_UNICA = "REF_NO_UNICA"

    async def _si_salio_lo_escrito(self, frase: str) -> str:
        """Tras un clic o una tecla: si lo escrito sin Intro ya no está en su campo,
        comprueba en la ventana si se envió.
        """
        pendiente = self._escrito_sin_enviar
        if not pendiente or self._sin_ver or not self.ventana:
            return frase
        texto, antes = pendiente
        clave = _llano(texto)[:48]
        if len(clave) < 3 or any(clave in t for t in self._textos_campos):
            return frase                         # sigue en su campo: esta acción no lo envió
        if (self._veces_en_la_ventana(texto) or 0) <= antes:
            # Un mensaje tarda un instante en pintarse en su conversación: se mira otra vez antes de decir que no.
            await asyncio.sleep(1.2 if self.PAUSA_DE_PINTADO else 0)
            await self.ver()
            if any(clave in t for t in self._textos_campos):
                return frase
        self._escrito_sin_enviar = None
        if (self._veces_en_la_ventana(texto) or 0) > antes:
            self.ultima_prueba = ("✓ Comprobado por el sistema: tras esa acción, el texto que estaba escrito salió de su "
                                  "campo y aparece en la ventana. Se envió.")
            self.ultimo_envio = (str(texto), self._donde_sin_enviar or self._donde_queda(None))
        else:
            self.ultima_prueba = ("⚠️ El texto que estaba escrito ya no está en su campo, pero el sistema NO lo ve en la "
                                  "ventana: mira con SCREENSHOT dónde quedó antes de darlo por enviado.")
        return frase + " " + self.ultima_prueba

    async def clic(self, objetivo, modo: str = "clic", x=None, y=None, mods=None, segundos=None) -> Tuple[bool, str]:
        """Hace un clic; si sale lo escrito sin Intro, lo comprueba el sistema.
        En modo diseño se mira tras un clic en Office y tras otros que cambien color o estilo.
        Como mucho, una foto por turno.
        """
        self.boton_cortado = False  # Marca de este clic: la pone `_fisico` y la lee su tarjeta.
        self.__dict__["_selecciono"] = False  # Si se seleccionó en el Explorador sin abrir.
        # Antes de pulsar: después la ventana se relee y los números cambian (o la ventana es otra, un diálogo).
        cinta = self._en_la_cinta(objetivo)
        fuera_de_office = bool(self.mirar and self.ventana) and not self._es_de_office()
        programa = oficina.programa_de((self.ventana or {}).get("app")) if cinta else ""
        # Los clics que no cambian el documento no dejan revisión pendiente:
        # portada de Office, cerrar, aceptar, habilitar y la pestaña de una hoja.
        if programa and (getattr(self, "_clic_del_sistema", False) or not self._clic_que_cambia(objetivo)):
            programa = ""
        documento = self._documento_actual() if programa else None  # Se toma antes del clic: tras él puede ser un diálogo
        ok, frase = await self._clic(objetivo, modo, x, y, mods=mods, segundos=segundos)
        if ok and (cinta or fuera_de_office):
            self._mirar_al_acabar = True
        if ok and programa:
            # Los clics en la cinta de Office también cuentan para la revisión previa al DONE
            # (`agente._revision_pendiente`).
            self.marcar_cambio_de_office(programa, documento)
            self.apuntar_lo_hecho_en_office(programa, ["cinta"], documento)
        return ok, (await self._si_salio_lo_escrito(frase)) if ok else frase

    def _clic_que_cambia(self, objetivo) -> bool:
        """Si un clic en ese elemento de Office puede cambiar el documento; no lo hacen
        los de `_CLICS_QUE_NO_CAMBIAN`, la portada ni las pestañas.
        """
        try:
            _numero, dato, _fallo = self._elemento(objetivo)
        except Exception:
            return True
        if not dato:
            return True
        return not (_llano(dato.get("n")) in _CLICS_QUE_NO_CAMBIAN
                    or str(dato.get("rol") or "").lower() in _ROLES_QUE_NO_CAMBIAN)

    # `_cambios_de_office`: por programa, {cambiado, mirado, id, titulo}.
    # `_office_cambiado` y `_diseno_mirado` se mantienen para sus lectores.

    def _documento_actual(self) -> dict:
        """La ventana del documento que se está manejando: la actual o, si es un diálogo suyo, la de la que salió."""
        v = self.ventana or {}
        ident, titulo = str(v.get("id") or ""), str(v.get("titulo") or "")
        if ident and ident in self._emergentes and self._anterior:
            ident = str(self._anterior)
            titulo = str((self._ventanas.get(ident) or {}).get("title") or "")
        return {"id": ident, "titulo": titulo}

    def marcar_cambio_de_office(self, programa: str, documento: Optional[dict] = None) -> None:
        """Marca un cambio de diseño de `programa` sin mirar, en `documento` o el que se maneja.
        `veces` sube con cada cambio. El revisor vuelve si cambió tras su última crítica, aunque
        se mirara con `fotos`.
        """
        cambios = self.__dict__.setdefault("_cambios_de_office", {})
        veces = int((cambios.get(programa) or {}).get("veces") or 0) + 1
        cambios[programa] = dict(documento or self._documento_actual(), cambiado=True, mirado=False, veces=veces)
        self.__dict__["_ultimo_cambiado"] = self.__dict__["_ultimo_de_office"] = programa
        self.marcar_toque_de_office(programa, cambios[programa])

    # `toques`: operaciones que cambiaron algo dentro del documento.
    # Si ya existía, su letra y colores son del usuario, no un fallo del agente.

    @staticmethod
    def _clave_de_office(programa: str, documento: Optional[dict]) -> str:
        return f"{programa}|{str((documento or {}).get('id') or '')}"

    def marcar_toque_de_office(self, programa: str, documento: Optional[dict] = None) -> None:
        """Algo cambió DENTRO del documento de `programa` (el de `documento`, o el que se maneja), sea o no su diseño."""
        toques = self.__dict__.setdefault("_toques_de_office", {})
        clave = self._clave_de_office(programa, documento or self._documento_actual())
        toques[clave] = int(toques.get(clave) or 0) + 1

    def toques_de_office(self, programa: str, ident: Optional[str] = None) -> int:
        """Cuántas veces cambió algo dentro del documento de `programa` en la misión (0 si nunca).
        Con `ident`, el de esa ventana; sin ella, el último que cambió su diseño.
        """
        if ident is None:
            ident = self.documento_cambiado(programa)
        return int(self.__dict__.get("_toques_de_office", {}).get(self._clave_de_office(programa, {"id": ident})) or 0)

    def documento_cambiado(self, programa: str) -> str:
        """La ventana (su id) del último documento de `programa` que cambió su diseño, o "" si no se sabe."""
        return str((self.__dict__.get("_cambios_de_office", {}).get(programa) or {}).get("id") or "")

    def apuntar_lo_hecho_en_office(self, programa: str, operaciones: list, documento: Optional[dict] = None,
                                   creado: bool = False) -> None:
        """Anota las operaciones que cambian un documento de Office, y si lo creó la misión.
        No cuentan leer, mirar, abrir, crear en blanco ni guardar.
        """
        clave = self._clave_de_office(programa, documento or self._documento_actual())
        hecho = self.__dict__.setdefault("_hecho_en_office", {}).setdefault(clave, [])
        for o in operaciones or []:
            op = str((o.get("op") if isinstance(o, dict) else o) or "")
            if op and oficina.toca_el_documento([{"op": op}]) and op not in hecho:
                hecho.append(op)
        if creado:
            self.__dict__.setdefault("_creados_en_office", set()).add(clave)

    def lo_hecho_en_office(self, programa: str, ident: Optional[str] = None) -> Tuple[list, bool]:
        """Devuelve `(operaciones, si se creó en la misión)` del documento de `programa`: el de la
        ventana `ident` o, sin ella, el último que cambió su diseño.
        """
        if ident is None:
            ident = self.documento_cambiado(programa)
        clave = self._clave_de_office(programa, {"id": ident})
        return (list(self.__dict__.get("_hecho_en_office", {}).get(clave) or []),
                clave in self.__dict__.get("_creados_en_office", set()))

    def marcar_mirado_de_office(self, programa: str) -> None:
        """Marca mirado el documento que se maneja de `programa`; los demás siguen sin mirar."""
        cambios = self.__dict__.setdefault("_cambios_de_office", {})
        actual, previo = self._documento_actual(), cambios.get(programa)
        if previo and previo.get("cambiado") and previo.get("id") and actual["id"] and previo["id"] != actual["id"]:
            return
        cambios[programa] = dict(previo or dict(actual, cambiado=False), mirado=True)
        self.__dict__["_ultimo_de_office"] = programa

    def revisiones_pendientes(self) -> list:
        """Los programas con un documento cambiado y sin mirar, en el orden en que cambiaron."""
        return [p for p, c in self.__dict__.get("_cambios_de_office", {}).items() if c.get("cambiado") and not c.get("mirado")]

    def mirado_de_office(self, programa: str) -> bool:
        return bool((self.__dict__.get("_cambios_de_office", {}).get(programa) or {}).get("mirado"))

    def veces_cambiado(self, programa: str) -> int:
        """Cuántas veces cambió en esta misión el diseño del documento de `programa` (0 si nunca)."""
        return int((self.__dict__.get("_cambios_de_office", {}).get(programa) or {}).get("veces") or 0)

    @property
    def _office_cambiado(self) -> str:
        return self.__dict__.get("_ultimo_cambiado", "")

    @_office_cambiado.setter
    def _office_cambiado(self, programa) -> None:
        if programa:
            self.marcar_cambio_de_office(str(programa))
        else:
            self.__dict__["_ultimo_cambiado"] = ""

    @property
    def _diseno_mirado(self) -> bool:
        return self.mirado_de_office(self.__dict__.get("_ultimo_de_office", ""))

    @_diseno_mirado.setter
    def _diseno_mirado(self, valor) -> None:
        cambio = self.__dict__.setdefault("_cambios_de_office", {}).get(self.__dict__.get("_ultimo_de_office", ""))
        if cambio is not None:
            cambio["mirado"] = bool(valor)

    async def volver_al_documento_cambiado(self, programa: str) -> Tuple[bool, str]:
        """Lleva a la ventana del documento `programa` que cambió.
        `(True, "")` si ya está o se llevó a ella, o si no se sabe cuál fue.
        `(False, motivo)` si ese documento ya no está abierto; no usa otro en su lugar.
        """
        cambio = self.__dict__.get("_cambios_de_office", {}).get(programa) or {}
        objetivo = str(cambio.get("id") or "")
        if not objetivo or (self.ventana or {}).get("id") == objetivo:
            return True, ""
        nombre = f"«{_linea(cambio.get('titulo'), 60)}»" if cambio.get("titulo") else "el que cambiaste"
        try:
            abiertas = await self.listar()
        except Exception as e:
            return False, f"no pude ver si el documento {nombre} sigue abierto ({_linea(e, 120)})"
        if not any(str(v.get("id")) == objetivo for v in abiertas):
            return False, f"el documento {nombre} ya no está abierto"
        ok, dicho = await self.elegir(objetivo)
        return (True, "") if ok else (False, f"no pude pasar al documento {nombre}: {_linea(dicho, 160)}")

    def _es_de_office(self) -> bool:
        """¿La ventana actual es la de Word, Excel o PowerPoint en su PC (no una página web)?"""
        v = self.ventana
        return bool(v) and v.get("modo") != "web" and bool(oficina.programa_de(v.get("app")))

    def _en_la_cinta(self, objetivo) -> bool:
        """Devuelve si el elemento es de la cinta, un menú o un diálogo de Office y no el documento.
        El documento se cambia con OFFICE.
        """
        if not self._es_de_office() or objetivo in (None, ""):
            return False
        try:
            _numero, dato, _fallo = self._elemento(objetivo)
            grande = float(dato.get("w") or 0) * float(dato.get("h") or 0) >= 60000 if dato else False
        except Exception:
            return False
        if not dato:
            return False
        rol = str(dato.get("rol") or "").lower()
        if rol in ("document", "cell", "dataitem", "gridcell", "row", "rowheader", "columnheader"):
            return False
        return not (grande and rol in ("textfield", "textarea", "text", "edit", "pane", "group"))

    async def _clic(self, objetivo, modo: str = "clic", x=None, y=None, mods=None, segundos=None) -> Tuple[bool, str]:
        # Pasa los modificadores (Ctrl, Mayús, Alt) y la pulsación mantenida al clic.
        # `segundos` vale en CLICK y RIGHT_CLICK; un doble clic no se mantiene.
        vks, bits, error = _modificadores(mods)
        if error:
            return False, error
        pulsado = _milisegundos(segundos, PULSADO_MINIMO_MS, PULSADO_MAXIMO_MS) if modo != "doble" else None
        if objetivo in (None, "") and (x not in (None, "") or y not in (None, "")):
            return await self._clic_en(x, y, modo, mods=mods, segundos=segundos)
        numero, dato, fallo = self._elemento(objetivo)
        if dato is None:
            return False, fallo
        v, que = self.ventana, self._que_es(dato)
        verbo = _verbo_del_clic(modo, modificadores_en_llano(mods), pulsado)
        if modo == "clic" and not pulsado and vks in ([], [0x11]) and self._es_fichero_del_explorador(dato):
            # En el Explorador, el clic solo selecciona (`_seleccionar_en_el_explorador`); con Ctrl
            # suma. Con Mayús o Alt, el clic es el normal.
            seleccionado = await self._seleccionar_en_el_explorador(dato, que, anadir=bool(vks))
            if seleccionado is not None:
                return seleccionado
        if v["modo"] == "web":
            # Por el canal directo, Ctrl va dentro del evento de ratón (CDP), no en el teclado.
            permitido, motivo = await self._pedir(f"{verbo} {que}")
            if not permitido:
                return False, motivo
            return await self._accion_web(canal_web.pasos_clic(numero, modo, self._rotulo(), _linea(dato.get("n"), 40),
                                                               mods=bits, ms=pulsado or 0),
                                          f"Hecho: {verbo} {que}.", self.vista, plazo_ms=15000 + (pulsado or 0))
        # Con modificadores, el clic va por mensajes solo si `MODS_POR_MENSAJES` está activo.
        # Alt nunca va: el ayudante no lo traduce.
        if (modo in ("clic", "doble") and (not vks or (MODS_POR_MENSAJES and 0x12 not in vks))
                and self._va_por_mensajes(dato)):
            # Lleva una página dentro: el clic va por mensajes a su ventana, sin ponerla delante ni mover su ratón.
            centro = self._centro(dato)
            paso = self._paso_de_clic({"que": "clic", "x": centro[0], "y": centro[1], "veces": 2 if modo == "doble" else 1,
                                       "_de": dato}, vks, pulsado)
            por_dentro = await self._por_mensajes([paso], f"{verbo} {que}", f"Hecho: {verbo} {que}.", dato)
            if por_dentro is not None:
                return por_dentro
        # Por accesibilidad, un clic es «pulsar» y nada más: ni teclas mantenidas ni botón mantenido.
        sin_cambiar = ""
        if modo == "clic" and not vks and not pulsado and self._admite(dato, _SE_PULSAN) is not False:
            # En lo que se elige o se activa, una ventana releída idéntica significa que el clic
            # no hizo nada; ver _AL_RATON_SI_NADA_CAMBIA.
            clase = self._como_se_elige(dato)
            antes = ((self._marcas(), list((self.elementos or {}).values()), (self.ventana or {}).get("id"),
                      str(getattr(self, "vista", "") or ""))
                     if clase else (frozenset(), [], None, ""))
            ok, frase = await self._accion_nativa(["click", dato["ref"]], f"{verbo} {que}", dato=dato,
                                                  rotulo=_linea(dato.get("n"), 40))
            juicio = (await self._quedo_elegido(dato, clase, antes[0], antes[1], vista=antes[3])
                      if ok and clase and "SIN comprobar" in frase and (self.ventana or {}).get("id") == antes[2] else "")
            if juicio in ("ya_lo_estaba", "sin_efecto"):
                # Con la ventana idéntica, el ratón repite el clic solo si no molesta
                # (`_al_raton_sin_molestarle`); si no, lo ya elegido sigue según su lista.
                raton = await self._al_raton_sin_molestarle(dato, f"{verbo} {que}")
                if raton is not None:
                    return raton
                frase += (" Releída la ventana: quedó elegido (ya lo estaba antes del clic)." if juicio == "ya_lo_estaba"
                          else " Releída la ventana, su lista no dice si quedó elegido: míralo antes de seguir.")
                return ok, frase
            if juicio == "no":
                # Si accesibilidad no lo deja elegido, se pulsa con el ratón.
                # Tras releer, el número de la lectura previa puede ser otro elemento.
                sin_cambiar = "Por accesibilidad no cambió nada; lo pulsé con el ratón. "
            elif ok or self._codigo not in self._NO_LLEGO_A_HACERSE:
                if juicio == "si":
                    frase += " Releída la ventana: quedó elegido."
                elif juicio == "no_se":
                    frase += " Releída la ventana, su lista no dice si quedó elegido: míralo antes de seguir."
                return ok, frase
        no_se_hace = await self._su_teclado_un_rato(vks, bool(pulsado), f"{verbo} {que}",
                                                    raton_largo=(pulsado or 0) > PULSADO_CON_EL_DELANTE_MS)
        if no_se_hace:
            return False, no_se_hace
        ok, frase = await self._clic_fisico(dato, modo, f"{verbo} {que}", vks=vks, pulsado=pulsado)
        return ok, (sin_cambiar + frase) if ok else frase

    _PARADAS_DE_LA_TANDA = {
        "ventana": "la ventana se cerró o la bloquea un diálogo que se abrió",
        "suya": "él cambió de ventana mientras tanto: está usando la PC",
        "se_pone_delante": ("esa ventana se pone delante sola al pulsarla y él está usando la PC (o no se sabe): botón a "
                            "botón se la quitaría cada vez. Repite lo que falta en una cadena: irá con el aviso de su "
                            "pantalla"),
        "sola": "no pudo ir de un viaje (solo se lanzó el primero)",
    }

    def tanda_de_botones_posible(self) -> bool:
        """Puede ir en una tanda de clics (`pulsar_botones`) en una ventana clásica manejada
        por su lista, sin Office ni Chromium, en Windows, fuera de solo lectura y sin «Ahora no».
        """
        v = self.ventana
        hwnd = motor._esc_hwnd((v or {}).get("id"))
        sonda = (self._escritorio.get("sondeos") or {}).get(str(hwnd)) or {}
        por_mensaje = bool(sonda.get("botones")) and f"pulsar:{hwnd}" not in (self._escritorio.get("sin_mensajes") or [])
        return bool(v and v.get("modo") != "web" and not v.get("paginas") and v.get("hwnd") and not por_mensaje
                    and getattr(self.t, "es_windows", False) and not self._por_lo_que_se_ve() and not self._es_de_office()
                    and self._escritorio.get("ayudante") is not False and self._modo not in _MODOS_SOLO_LECTURA
                    and not self._escrito_sin_enviar and not self._ya_dijo_que_no())

    def boton_de_una_tanda(self, dato) -> bool:
        """Devuelve si el elemento puede ir en una tanda: un botón (no interruptor ni pestaña)
        con ref y sin aviso de no pulsable por accesibilidad.
        """
        return bool(isinstance(dato, dict) and str(dato.get("rol") or "").lower() == "button" and dato.get("ref")
                    and self._admite(dato, _SE_PULSAN) is not False)

    async def pulsar_botones(self, datos: list) -> Tuple[bool, str, Optional[int]]:
        """Pulsa por accesibilidad los botones `datos` de la ventana actual, en un viaje.
        Devuelve `(ok, frase, cuántos)`; `cuántos` es None si se pierde la respuesta.
        Para en el primer fallo.
        """
        nombres = [_linea(d.get("n") or d.get("rol") or "botón", 30) for d in datos]
        lista = ", ".join(f"«{n}»" for n in nombres)
        total, cuenta = len(datos), {"hechos": 0, "fallo_en": None, "sin_respuesta": False}
        ventana_de_la_tanda = (self.ventana or {}).get("id")

        def rehacer(ok: bool, frase: str) -> Tuple[bool, str]:
            hecho = self._escritorio.get("lote_hecho")
            if isinstance(hecho, dict) and hecho.get("sin_respuesta"):
                cuenta.update(hechos=None, sin_respuesta=True)
                return False, (f"No se sabe cuántos de los {total} botones se pulsaron ({lista}): la respuesta de su PC no "
                               f"volvió y pudieron pulsarse todos. Mira la ventana (está releída abajo) antes de repetir "
                               f"nada.")
            if isinstance(hecho, dict) and "hechos" in hecho:
                hechos, parada = max(0, min(total, int(hecho.get("hechos") or 0))), str(hecho.get("parada") or "")
            else:
                hechos, parada = (1 if ok else 0), "sola"
            cuenta["hechos"] = hechos
            if ok and hechos >= total:
                return True, f"Pulsados los {total} botones seguidos, de un viaje: {lista}."
            pulsados = ", ".join(f"«{n}»" for n in nombres[:hechos]) or "ninguno"
            siguiente = nombres[min(hechos, total - 1)]
            if not ok:
                cuenta["fallo_en"] = min(hechos, total - 1)  # el que falló; los anteriores sí se pulsaron
                return False, (f"Se pulsaron {hechos} de {total} ({pulsados}); al pulsar «{siguiente}» falló: {frase} "
                               f"Los de después no se pulsaron: mira la ventana (está releída abajo) antes de seguir.")
            motivo = self._PARADAS_DE_LA_TANDA.get(parada) or "se paró a mitad"
            return False, (f"Se pulsaron {hechos} de {total} ({pulsados}) y la tanda se paró antes de «{siguiente}»: "
                           f"{motivo}. Los de después no se pulsaron: mira la ventana (está releída abajo) antes de seguir.")

        self._escritorio["lote"] = [["click", str(d["ref"])] for d in datos]
        antes_sin_mirar, self.sin_mirar = self.sin_mirar, True  # para el foco se trata como cadena (`_retencion_al_pulsar`)
        try:
            ok, frase = await self._accion_nativa(["click", str(datos[0]["ref"])], f"pulsar {total} botones seguidos ({lista})",
                                                  dato=datos[0], rotulo=f"{total} botones", rehacer=rehacer)
        finally:
            self.sin_mirar = antes_sin_mirar
            self._escritorio.pop("lote", None)
            self._escritorio.pop("lote_hecho", None)
        if not ok and cuenta["fallo_en"] is not None and self._codigo in self._NO_LLEGO_A_HACERSE:
            ok, frase, con_el_raton = await self._el_de_la_tanda_con_el_raton(datos, cuenta["fallo_en"], nombres,
                                                                             ventana_de_la_tanda)
            cuenta["hechos"] += con_el_raton
        if (cuenta["hechos"] or cuenta["sin_respuesta"]) and self.mirar:
            self._mirar_al_acabar = True        # en modo diseño, como un clic fuera de Office (`clic`)
        return ok, frase, cuenta["hechos"]

    async def _el_de_la_tanda_con_el_raton(self, datos: list, i: int, nombres: list, ventana) -> Tuple[bool, str, int]:
        """Pulsa con el ratón el botón `i` de una tanda que agent-desktop no envió
        (`_NO_LLEGO_A_HACERSE`), solo si sigue igual tras releer la ventana.
        Devuelve `(ok, frase, 1 si se pulsó)`; `ok` solo en el último.
        """
        total = len(datos)
        pulsados = ", ".join(f"«{n}»" for n in nombres[:i]) or "ninguno"
        resto = ", ".join(f"«{n}»" for n in nombres[i + 1:])
        antes = f"Se pulsaron {i} de {total} ({pulsados}) de un viaje; «{nombres[i]}» no se deja pulsar por accesibilidad"
        despues = (f" Los de después ({resto}) no se pulsaron: mándalos en otra cadena, mirando antes la ventana (está "
                   f"releída abajo)." if resto else "")
        clave = _llano(datos[i].get("n"))
        hallados = [d for d in (self.elementos or {}).values()
                    if str(d.get("rol") or "").lower() == "button" and clave and _llano(d.get("n")) == clave]
        if (self.ventana or {}).get("id") != ventana or len(hallados) != 1:
            return False, (f"{antes}, y en la ventana releída ya no lo encuentro igual: no lo pulsé con el ratón (mira la "
                           f"ventana, está releída abajo).{despues}"), 0
        dato = hallados[0]
        que = f"pulsar {self._que_es(dato)}"
        no_se_hace = await self._su_teclado_un_rato([], False, que)
        if no_se_hace:
            return False, f"{antes}. {no_se_hace}{despues}", 0
        ok, dicho = await self._clic_fisico(dato, "clic", que)
        if not ok:
            return False, f"{antes}, y con el ratón tampoco salió: {dicho}{despues}", 0
        if not resto:
            return True, (f"Pulsados los {total} botones: {i} de un viaje por accesibilidad, y «{nombres[i]}», que así no se "
                          f"dejaba, con el ratón. {dicho}"), 1
        return False, f"{antes}, y con el ratón sí: {dicho}{despues}", 1

    def _marcas(self) -> frozenset:
        """Las marcas de estado de la ventana tal como se leyó (`selected`, `checked`…): `(rol, nombre, marca)`."""
        return frozenset((str(d.get("rol") or ""), str(d.get("n") or ""), str(e))
                         for d in (self.elementos or {}).values() for e in (d.get("estados") or ())
                         if str(e) in _MARCAS_DE_ESTADO)

    @staticmethod
    def _marcado(dato) -> bool:
        """¿Lleva ese elemento alguna marca de estado (`selected`, `checked`…) en su lectura?"""
        return isinstance(dato, dict) and any(str(e) in _MARCAS_DE_ESTADO for e in (dato.get("estados") or ()))

    def _como_se_elige(self, dato) -> str:
        """Cómo se elige o activa el elemento: "interruptor" (`_INTERRUPTORES`, `_SE_ALTERNAN`;
        pulsarlo lo cambia), "radio" (`_SE_ELIGEN`; si ya está marcado se queda) o ""
        (lo demás, nunca una casilla).
        """
        rol = str((dato or {}).get("rol") or "").lower()
        if rol == "checkbox":
            return ""
        if rol in _INTERRUPTORES or rol in _SE_ALTERNAN:
            return "interruptor"
        if rol in _SE_ELIGEN:
            return "radio"
        if self._admite(dato, ("toggle",)):
            return "interruptor"
        return "radio" if self._admite(dato, ("select",)) else ""

    async def _quedo_elegido(self, dato: dict, clase: str, marcas: frozenset, viejos: list, vista: str = "") -> str:
        """Devuelve si quedó elegido el propio elemento tras un clic (`_como_se_elige`):
        "si", "no", "no_se" (su lista no lo dice) o "" (no se pudo releer).
        Con la ventana idéntica, "ya_lo_estaba" o "sin_efecto".
        """
        rol = str(dato.get("rol") or "").lower()
        antes = self._marcado(dato)
        al_raton = rol in _AL_RATON_SI_NADA_CAMBIA and bool(vista) and self._se_ve_en_su_ventana(dato)
        ahora = None if getattr(self, "_sin_ver", True) else self._mismo(dato, viejos)
        if (ahora is not None and self._marcado(ahora)
                and (not antes or (clase == "radio" and not (al_raton and self._igual_que_antes(marcas, vista))))):
            return "si"
        await asyncio.sleep(0.5 if self.PAUSA_DE_PINTADO else 0)
        try:
            leida, _dicho = await self.ver()
        except Exception:
            return ""
        if not leida:
            return ""
        quieta = bool(marcas) and self._marcas() == marcas
        igual = al_raton and self._igual_que_antes(marcas, vista)  # el clic no cambió nada
        ahora = self._mismo(dato, viejos)
        if ahora is None:
            # Si el elemento ya no está, solo da «no» un interruptor con marcas quietas.
            # Con «no», su caja llevaría el ratón a lo que hay debajo.
            return "no" if rol in _INTERRUPTORES and quieta else ""
        if self._marcado(ahora):
            if antes and clase == "interruptor" and quieta:
                return "no"
            return "ya_lo_estaba" if antes and igual else "si"
        if antes:
            return "si"
        de_su_papel = any(str(d.get("rol") or "").lower() == rol and self._marcado(d)
                          for d in list(viejos) + list((self.elementos or {}).values()))
        if de_su_papel or (clase == "interruptor" and quieta):
            return "no"
        return "sin_efecto" if igual else "no_se"

    def _igual_que_antes(self, marcas: frozenset, vista: str) -> bool:
        """Devuelve si la ventana se lee igual que antes del clic: su lista entera (`vista`)
        y sus marcas de estado (`_quedo_elegido`).
        """
        return bool(vista) and str(getattr(self, "vista", "") or "") == vista and self._marcas() == marcas

    def _se_ve_en_su_ventana(self, dato) -> bool:
        """Devuelve si el elemento se puede pulsar con el ratón: no si su lista lo marca
        `offscreen`, si no tiene caja o si su centro cae fuera de la ventana (`_sitio`).
        Sin caja de ventana, vale su lista.
        """
        if not isinstance(dato, dict) or "offscreen" in [str(e) for e in (dato.get("estados") or ())]:
            return False
        return self._centro(dato) is not None and _sitio(dato, self._marco) != "fuera de lo que se ve ahora"

    async def _al_raton_sin_molestarle(self, dato: dict, que: str) -> Optional[Tuple[bool, str]]:
        """Pulsa con el ratón tras un clic por accesibilidad que no cambió nada (`ya_lo_estaba`
        o `sin_efecto`), si no molesta (`_ya_dijo_que_no`). Devuelve `(True, frase)` si pulsó;
        None si no.
        """
        if self._ya_dijo_que_no() or not getattr(self.t, "es_windows", False):
            return None
        if self._modo != "auto" and (self._programa() or "ese programa").strip().lower() not in self._prestados:
            return None
        previo = self.motivo_suyo
        ok, frase = await self._clic_fisico(dato, "clic", que)
        if not ok:
            self.motivo_suyo = previo           # el clic por accesibilidad sí se hizo: no es un fallo por él
            return None
        return True, "Por accesibilidad no cambió nada; lo pulsé con el ratón. " + frase

    async def _su_teclado_un_rato(self, vks: list, largo: bool, que: str, raton_largo: bool = False) -> str:
        """Mantiene pulsadas teclas o el ratón del usuario (`raton_largo`).
        Con él presente, Ctrl, Mayús o Alt solo en un clic corto (0,15 s); el botón, 300 ms,
        y un arrastre, 600 ms. Ausente, sin límite.
        """
        if not ((vks and largo) or raton_largo):
            return ""
        if self._modo in _MODOS_SOLO_LECTURA or not self.t.es_windows:
            return ""
        self._presencia_sin_saber = False
        if await self._ausente():
            return ""
        if vks and largo:
            teclas = "+".join(_NOMBRE_DEL_MODIFICADOR.get(v, "") for v in vks)
            falta = f"mantener {teclas} pulsada en SU teclado un rato"
            riesgo = f"lo que tecleara mientras tanto saldría con {teclas} (Ctrl+W cierra, Ctrl+Q sale)"
            ahora = ""
        else:
            falta = "tener abajo el botón de SU ratón un rato"
            riesgo = ("al mover el ratón mientras tanto arrastraría lo que haya debajo (un fichero podría acabar en otra "
                      "carpeta o en la Papelera)")
            ahora = " Un clic normal, o un arrastre sin `seconds`, sí se pueden hacer ahora."
        # Cuando no se hace por él (o no se sabe si está), no se apunta como paso: no hay que
        # rehacerlo.
        self.motivo_suyo = "sin_saber_si_esta" if getattr(self, "_presencia_sin_saber", False) else "esta_usandola"
        if getattr(self, "_presencia_sin_saber", False):
            return (f"No se hizo ({_para_el_usuario(que)}): hace falta {falta}, y no se pudo saber si él está usando la "
                    f"PC (su PC no contestó a tiempo). Si la estuviera usando, {riesgo}. No se lo preguntes: prueba otra "
                    f"vez en un momento y, si sigue sin saberse, déjalo para cuando no esté (dilo en el DONE).{ahora}")
        return (f"No se hizo ({_para_el_usuario(que)}): hace falta {falta}, y él está usando la PC ahora mismo: "
                f"{riesgo}. No se lo preguntes: déjalo para cuando no esté (dilo en el DONE: que lo haga él, o que te lo "
                f"vuelva a pedir cuando no esté usando la PC).{ahora}")

    async def _escribir_en(self, x, y, texto: str, enter: bool) -> Tuple[bool, str]:
        """Escribe en el punto (x, y) de la captura o, sin punto, en el cursor de la ventana,
        incluso en ventanas sin lista.
        """
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        texto = str(texto if texto is not None else "")
        if len(texto) > motor._ESC_MAX_TEXTO:
            return False, f"El texto pasa de {motor._ESC_MAX_TEXTO} caracteres: escríbelo por partes."
        px, py = _milesima(x), _milesima(y)
        con_punto = px is not None and py is not None
        if (x not in (None, "") or y not in (None, "")) and not con_punto:
            return False, ("Las coordenadas `x` e `y` van de 0 a 1000 sobre la captura de la ventana (0,0 es arriba a "
                           "la izquierda; 1000,1000, abajo a la derecha).")
        if con_punto and not self._con_captura():
            return False, ("Para escribir en un punto tienes que haber mirado la ventana: SCREENSHOT primero, y da `x` "
                           "e `y` sobre esa imagen.")
        de_la_zona = ""
        if con_punto:
            px, py, de_la_zona = self._punto(px, py)  # Tras un zoom, las coordenadas son de la zona ampliada.
        donde = (f"en el punto ({px}, {py}) de la ventana{de_la_zona}" if con_punto
                 else "en lo que tiene el foco de la ventana (donde está su cursor)")
        hecho = f"escrito «{_linea(texto, 40)}» {donde}" + (" y enviado con Intro" if enter else "")
        if con_punto:
            self.visual = True
        if v["modo"] == "web":
            permitido, motivo = await self._pedir(f"escribir {donde}")
            if not permitido:
                return False, motivo
            punto = (None, None)
            if con_punto:
                ancho, alto = self._medida_web or (0, 0)
                if not ancho or not alto:
                    return False, "Todavía no sé el tamaño de esa ventana: WAIT un segundo y repite."
                punto = (px * ancho / 1000.0, py * alto / 1000.0)
            return await self._accion_web(canal_web.pasos_escribir_en(punto[0], punto[1], texto, enter, self._rotulo()),
                                          f"Hecho: {hecho}.", self.vista)
        if con_punto and texto and "\n" not in texto and self._va_por_mensajes():
            por_pasos = [{"que": "clic", "x": px, "y": py, "rel": True}, {"que": "espera", "ms": 150},
                         {"que": "texto", "texto": texto}]
            if enter:
                por_pasos += [{"que": "espera", "ms": 200}, {"que": "tecla", "vk": 0x0D}]
            por_dentro = await self._por_mensajes(por_pasos, f"escribir {donde}", f"Hecho: {hecho}.", con_lienzo=True)
            if por_dentro is not None:
                return por_dentro
        pasos = []
        if con_punto:
            pasos += [{"que": "clic", "x": px, "y": py, "rel": True}, {"que": "espera", "ms": 150}]
        # Sin punto y con lista, las letras y el Intro van al foco si es un campo escribible
        # (`FocoEscribible`), no a la lista.
        comprobado = bool(not con_punto and (texto or enter) and not self._por_lo_que_se_ve() and not self._sin_lista())
        if comprobado:
            pasos.append({"que": "campo"})
        if texto:
            pasos.append({"que": "pegar", "texto": texto} if ("\n" in texto or len(texto) > 120) else {"que": "texto", "texto": texto})
        if enter:
            pasos += [{"que": "espera", "ms": 120}, {"que": "tecla", "vks": [0x0D]}]
        if not pasos:
            return False, "TYPE necesita el texto en `value`."
        ok, dicho = await self._fisico(pasos, f"escribir {donde}", f"Hecho con el teclado: {hecho}. (Si ahí había texto "
                                       f"seleccionado, lo sustituye; si no, lo que hubiera sigue: para sustituirlo, antes KEY "
                                       f"ctrl+a.)", con_lienzo=con_punto)
        if not ok and comprobado and _FALLOS_DEL_FISICO["sin_campo_con_foco"] in dicho:
            dicho += (" Mira la ventana: abre antes el campo donde va el texto (en el Explorador, F2 sobre el fichero o la "
                      "carpeta) y repite TYPE sin `target`, o escribe en su punto (SCREENSHOT y TYPE con `x`, `y`).")
        return ok, dicho

    def _donde_queda(self, objetivo=None) -> str:
        """Describe dónde se escribe: la página del campo (en Claude, la conversación abierta),
        la ventana o su título; "" si no hay ventana.
        """
        v = self.ventana or {}
        if not v:
            return ""
        dato = None
        if objetivo not in (None, ""):
            try:
                _numero, dato, _fallo = self._elemento(objetivo)
            except Exception:
                dato = None
        paginas = (dato or {}).get("paginas") or ()
        nombre = (paginas[-1][0] if paginas else "") or v.get("pagina") or v.get("titulo") or ""
        return f"«{_linea(nombre, 60)}»" if nombre else ""

    def _veces_en_la_ventana(self, texto) -> Optional[int]:
        """Cuenta las veces que sale el texto en la ventana, fuera de sus campos;
        None si es tan corto que el recuento no dice nada.
        """
        clave = _llano(texto)[:48]
        if len(clave) < 3:
            return None
        return sum(t.count(clave) for t in self._textos_fuera)

    def _prueba_del_envio(self, texto, antes: Optional[int]) -> str:
        """Tras pulsar Intro, mira en lo que el sistema ve de la ventana si el texto salió.
        Lo confirma la ventana, no el modelo, que puede afirmar un envío falso.
        """
        ahora = self._veces_en_la_ventana(texto)
        if antes is None or ahora is None:
            return ""
        clave = _llano(texto)[:48]
        if ahora > antes:
            prueba = "✓ Comprobado por el sistema: tras el Intro ese texto aparece en la ventana, fuera del campo. Se envió."
        elif any(clave in t for t in self._textos_campos):
            prueba = ("⚠️ Comprobado por el sistema: el texto SIGUE en el campo y no aparece en la ventana. El Intro no "
                      "lo envió: busca su botón de enviar, o la tecla que use ese programa.")
        else:
            prueba = ("⚠️ El sistema NO ve ese texto en la ventana tras el Intro (puede que el programa no enseñe sus "
                      "mensajes en la lista, o que se escribiera en otro sitio). Mira con SCREENSHOT dónde quedó antes "
                      "de darlo por enviado.")
        self.ultima_prueba = prueba
        return " " + prueba

    async def escribir(self, objetivo, texto: str, enter: bool = False, x=None, y=None, modo=None,
                       buscar=None) -> Tuple[bool, str]:
        """Escribe el texto y, con Intro, mira en la ventana si salió. Sin Intro (o si el Intro
        no llegó), queda apuntado para mirarlo después. `modo` y `buscar`: ver `_escribir`.
        """
        modo, malo = _modo_de(modo)
        if malo:
            return False, malo
        antes = self._veces_en_la_ventana(texto) if self.ventana else None
        # Toma la posición antes de escribir: tras el Intro la ventana se relee y los números
        # cambian. Sirve para contar si un envío se repite o se corta.
        donde = self._donde_queda(objetivo) if self.ventana else ""
        buscador = bool(self.ventana) and objetivo not in (None, "") and _es_buscador(self._elemento(objetivo)[1])
        # Escribir en un documento o en un cuadro de varias líneas cambia lo que se ve en pantalla.
        varias = (bool(self.ventana) and objetivo not in (None, "")
                  and str((self._elemento(objetivo)[1] or {}).get("rol") or "") in _DE_VARIAS_LINEAS)
        # Lo que sostiene un envío se lee aunque se pida `ojos: al_final`; ver
        # `_sin_leer_entre_pasos`.
        self._paso_que_escribe = "envia" if enter else "escribe"
        try:
            ok, frase = await self._escribir(objetivo, texto, enter, x, y, modo=modo, buscar=buscar)
        finally:
            self._paso_que_escribe = ""
        # Sin lectura posterior, solo lo visual (juegos, lienzos).
        # Con `ojos: al_final` y lista, se apunta igual para el Intro o «Enviar».
        sin_ver = self._sin_ver_lo_visual()
        if ok and varias:
            self._mirar_al_acabar = True
        if ok:
            self._apuntar_escrito(texto)
        self._escrito_sin_enviar = None
        if buscador:
            # En un buscador, lo escrito se queda en su campo: no se apunta como pendiente de
            # enviar, no se comprueba como un mensaje y no cuenta como enviado.
            return ok, frase + (" (Es un buscador: lo escrito se queda en su campo; mira en la lista si salieron "
                                "los resultados.)" if ok and enter else "")
        if antes is not None and self.ventana and not sin_ver and str(texto or "").strip() and (
                (ok and not enter) or (not ok and enter and self._consta_en_un_campo(texto))):
            self._escrito_sin_enviar = (str(texto), antes)
            self._donde_sin_enviar = donde
            if not ok:
                self._apuntar_escrito(texto)    # el Intro no llegó, pero el texto sí quedó en su campo
        if ok and enter and antes is not None and not sin_ver and self.ventana:
            if (self._veces_en_la_ventana(texto) or 0) <= antes:
                # Un mensaje tarda un instante en pintarse en su conversación: se mira otra vez antes de decir que no.
                await asyncio.sleep(1.2 if self.PAUSA_DE_PINTADO else 0)
                await self.ver()
            prueba = self._prueba_del_envio(texto, antes)
            frase += prueba
            if prueba.strip().startswith("✓"):
                self.ultimo_envio = (str(texto), donde)
        return ok, frase

    async def _escribir(self, objetivo, texto: str, enter: bool = False, x=None, y=None, modo=None,
                        buscar=None) -> Tuple[bool, str]:
        """Escribe sin pisar lo que hay: `modo` reemplazar, añadir, insertar (en el cursor del
        usuario) o cambiar (solo el trozo `buscar`). Sin `modo`, reemplaza en una línea y
        añade en varias (`_DE_VARIAS_LINEAS`).
        """
        if objetivo in (None, ""):
            if modo not in (None, "insertar"):
                return False, ("Con `modo` di en `target` el campo (su número en la lista): sin él se escribe donde esté "
                               "el cursor, que es insertar.")
            return await self._escribir_en(x, y, texto, enter)
        numero, dato, fallo = self._elemento(objetivo)
        if dato is None:
            return False, fallo
        if dato.get("rol") == "password" or "contrase" in _llano(dato.get("n")) or "password" in _llano(dato.get("n")):
            return False, ("Ese campo es de contraseña: Atlas no escribe contraseñas. Pídele al usuario que la "
                           "ponga él (HUMAN_INTERVENTION) y sigue cuando te diga que ya está.")
        v, que, texto = self.ventana, self._que_es(dato), str(texto if texto is not None else "")
        if len(texto) > motor._ESC_MAX_TEXTO:
            return False, f"El texto pasa de {motor._ESC_MAX_TEXTO} caracteres: escríbelo por partes."
        varias = str(dato.get("rol") or "") in _DE_VARIAS_LINEAS
        # Sin `modo`: en cuadros de varias líneas se añade; en el resto, se reemplaza.
        # En el canal directo, la página decide: marca todo cuadro como `textbox`.
        pedido = modo
        modo = modo or ("añadir" if varias else None)
        buscar = str(buscar or "")
        if modo == "cambiar" and not buscar:
            return False, "Con `modo: cambiar` di en `buscar` el trozo exacto que hay ahora y que se cambia."
        if v["modo"] == "web":
            permitido, motivo = await self._pedir(f"escribir en {que}")
            if not permitido:
                return False, motivo
            hecho = {None: "escrito en", "reemplazar": "escrito en", "añadir": "añadido al final de",
                     "insertar": "insertado en el cursor de", "cambiar": f"cambiado «{_linea(buscar, 30)}» en"}[modo]
            ok, frase = await self._accion_web(
                canal_web.pasos_escribir(numero, texto, enter=enter, rotulo=self._rotulo(), modo=modo or "", buscar=buscar),
                f"Hecho: {hecho} {que}" + (" y enviado con Intro." if enter else "."), self.vista)
            if ok and pedido is None and ((self._ultima_web or {}).get("c") or {}).get("modo") == "añadir":
                frase = frase.replace("Hecho: escrito en", "Hecho: añadido al final de", 1)
            return ok, frase + (self._nota_del_cursor(pedido) if ok else "")
        # Office no se escribe por su ventana: la página de Word y las celdas de Excel van por dentro.
        programa = oficina.programa_de(v.get("app"))
        escribible = self._admite(dato, {"setvalue"})
        # Solo en la página de Word: un campo de un diálogo (como «Nombre de archivo») se rellena
        # como cualquier otro.
        grande = float(dato.get("w") or 0) * float(dato.get("h") or 0) >= 60000
        la_pagina = dato.get("rol") == "document" or (
            dato.get("rol") in ("textfield", "textarea", "text") and escribible is False and grande)
        if programa == "word" and texto and escribible is not True and la_pagina:
            if modo == "reemplazar":
                return False, ("En la página de Word, TYPE no sustituye el documento entero: para cambiar un trozo, "
                               "`modo: cambiar` con `buscar`; para lo demás, OFFICE.")
            if modo == "cambiar":
                return await self.oficina([{"op": "reemplazar", "buscar": buscar, "texto": texto, "todo": False}])
            ok, frase = await self.oficina([{"op": "escribir", "texto": texto,
                                             "donde": "cursor" if modo == "insertar" else "final"}])
            return ok, frase + (" (Quedó " + ("donde tenía el cursor" if modo == "insertar" else "al final del documento")
                                + ". Para títulos, tablas, reemplazar o copiar de otro documento, usa OFFICE directamente.)"
                                if ok else "")
        celda = str(dato.get("n") or "").strip().upper()
        if programa == "excel" and dato.get("rol") in ("cell", "dataitem", "gridcell") and re.fullmatch(r"[A-Z]{1,3}[0-9]{1,7}", celda):
            if modo not in (None, "reemplazar"):
                return False, ("En una celda de Excel, TYPE la sustituye entera: para añadir o cambiar un trozo, léela "
                               "(OFFICE `leer`) y escríbela completa.")
            return await self.oficina([{"op": "celdas", "rango": celda, "filas": [[texto]]}])
        if enter and pedido is None and varias and str(dato.get("v") or "").strip():
            # Con Intro y sin `modo`, en un cuadro de varias líneas con texto no se escribe ni
            # envía nada: puede ser un borrador del usuario.
            return False, (f"{que[0].upper() + que[1:]} ya tiene texto escrito (puede ser un borrador suyo): no se escribió "
                           f"ni se envió nada. Si lo tuyo va solo, TYPE con `modo: reemplazar` (lo sustituye y se dice); si "
                           f"va detrás de lo que hay, `modo: añadir`.")
        # Añadir por mensajes solo en una línea: Fin va al final de la línea del clic, no del
        # cuadro. Ahí, `_escribir_sin_pisar` o Ctrl+Fin.
        if (texto and "\n" not in texto and (modo in (None, "reemplazar") or (modo == "añadir" and not varias))
                and self._va_por_mensajes(dato)):
            # Por mensajes: un clic (tres si ya hay texto), el texto y el Intro si toca.
            # Al añadir, Fin y un espacio si iría pegado.
            centro = self._centro(dato)
            habia = str(dato.get("v") or "")
            if modo == "añadir":
                por_pasos = [{"que": "clic", "x": centro[0], "y": centro[1], "veces": 1, "_de": dato},
                             {"que": "espera", "ms": 120}, {"que": "tecla", "vk": 0x23}, {"que": "espera", "ms": 60},
                             {"que": "texto", "texto": _separador(habia, texto, varias) + texto}]
            else:
                por_pasos = [{"que": "clic", "x": centro[0], "y": centro[1], "veces": 3 if habia.strip() else 1,
                              "_de": dato},
                             {"que": "espera", "ms": 150}, {"que": "texto", "texto": texto}]
            if enter:
                por_pasos += [{"que": "espera", "ms": 200}, {"que": "tecla", "vk": 0x0D}]
            # Sin Intro ni añadir, se mira en la lectura si el campo muestra el texto
            # (también con `ojos: al_final`). Si no, se escribe por el camino habitual.
            previo = self._paso_que_escribe
            if not enter and modo != "añadir":
                self._paso_que_escribe = "comprueba"
            try:
                por_dentro = await self._por_mensajes(por_pasos, f"escribir en {que}", f"Hecho: escrito en {que}"
                                                      + (" y enviado con Intro." if enter else "."), dato)
            finally:
                self._paso_que_escribe = previo
            # Si el campo no lo muestra, se escribe por el camino habitual.
            # Con Intro o al añadir no se reintenta: se enviaría o añadiría dos veces.
            if por_dentro is not None and (not por_dentro[0] or enter or modo == "añadir"
                                           or self._consta_en_un_campo(texto)):
                return por_dentro
        if escribible is not False and modo in ("añadir", "insertar", "cambiar"):
            sin_pisar = await self._escribir_sin_pisar(dato, texto, modo, buscar, varias)
            if sin_pisar is not None:
                return (await self._intro_en(dato, que, *sin_pisar)) if (enter and sin_pisar[0]) else sin_pisar
        elif escribible is not False:
            ok, frase = await self._accion_nativa(["set-value", dato["ref"]] if texto else ["clear", dato["ref"]],
                                                  f"escribir en {que}", texto=texto or None, dato=dato,
                                                  rotulo="escribe: «" + _linea(texto, 30) + "»")
            if not ok and self._codigo == self.REF_NO_UNICA:
                # Si la referencia no es única, no se escribe por ella: se escribe con el teclado
                # en el campo que tiene el foco.
                return await self._escribir_en_su_foco(dato, que, texto, enter, frase)
            if ok or self._codigo not in self._NO_LLEGO_A_HACERSE:
                if ok and enter:
                    return await self._intro_en(dato, que, ok, frase)
                return ok, frase
        if modo in ("insertar", "cambiar"):
            # Con el teclado del usuario, el clic movería su cursor: `insertar` y `cambiar` no se
            # hacen ahí.
            return False, ("En ese campo, " + ("insertar donde él tiene el cursor" if modo == "insertar" else
                                               "cambiar solo un trozo") + " no se puede sin usar su teclado a ciegas: "
                           "no se hizo. Usa `modo: añadir` (al final) o `reemplazar` (lo sustituye entero), o díselo.")
        centro = self._centro(dato)
        if centro is None:
            return False, ("Ese elemento no admite escribir de fondo y no trae su posición en la pantalla: mira la "
                           "ventana con SCREENSHOT, pulsa donde va el texto por coordenadas y escribe con KEY.")
        al_final = modo == "añadir" or (modo is None and float(dato.get("h") or 0) >= 70)
        pasos = [{"que": "clic", "x": centro[0], "y": centro[1], "_de": dato}, {"que": "espera", "ms": 120},
                 {"que": "tecla", "vks": [0x11, 0x23] if al_final else [0x11, 0x41]}]      # Ctrl+Fin · Ctrl+A
        if texto:
            # Lo largo o con saltos de línea se pega de una vez: tecleado, un Intro a mitad enviaría medio mensaje.
            pasos.append({"que": "pegar", "texto": texto} if ("\n" in texto or len(texto) > 120) else {"que": "texto", "texto": texto})
        elif not al_final:
            pasos.append({"que": "tecla", "vks": [0x2E]})                                   # Supr: vaciar
        if enter:
            pasos += [{"que": "espera", "ms": 120}, {"que": "tecla", "vks": [0x0D]}]
        return await self._fisico(pasos, f"escribir en {que}",
                                  "Hecho con el teclado: escrito " + ("al final de" if al_final else "en") + f" {que}"
                                  + (" y enviado con Intro." if enter else "."))

    # Largo máximo de un texto tecleado letra a letra (`_escribir_en_su_foco`).
    # Sin portapapeles, cada letra cuesta unos 10 ms.
    TECLEO_EN_SU_FOCO = 400

    async def _escribir_en_su_foco(self, dato: dict, que: str, texto: str, enter: bool, frase: str) -> Tuple[bool, str]:
        """Escribe con el teclado en el campo con foco, sustituyendo su texto (Ctrl+A) y, con
        Intro, lo envía. Sin el paso `campo` que lo comprueba, Ctrl+A y Supr borrarían ficheros.
        """
        if not dato.get("campo"):
            return False, frase
        sin_fiar = (f"Por accesibilidad no se dejaba escribir en {que}: al leer la ventana había otro elemento igual y no se "
                    f"distingue de él (no se escribió nada).")
        dato = self._mismo(dato, []) or dato
        centro = self._centro(dato)
        if centro is None or "\n" in texto or len(texto) > self.TECLEO_EN_SU_FOCO:
            # Teclea en partes de hasta 120 letras, sin saltos: no usa el portapapeles.
            # TYPE sin `target` pega lo más largo o con saltos (`_escribir_en`).
            return False, (sin_fiar + " Si ese campo tiene el cursor (el cuadro de renombrar del Explorador, el campo de "
                           "un diálogo), TYPE sin `target` escribe con el teclado en lo que tiene el foco" + (
                               "; un texto largo, por partes de hasta 120 letras y sin saltos de línea (lo más largo se "
                               "pegaría con su portapapeles)." if centro is not None else "."))
        pasos = [] if dato.get("foco") else [{"que": "clic", "x": centro[0], "y": centro[1], "_de": dato},
                                             {"que": "espera", "ms": 120}]
        pasos += [{"que": "campo", "x": centro[0], "y": centro[1], "_de": dato},
                  {"que": "tecla", "vks": [0x11, 0x41]},                                    # Ctrl+A: lo sustituye
                  {"que": "texto", "texto": texto} if texto else {"que": "tecla", "vks": [0x2E]}]    # o Supr: vaciarlo
        if enter:
            pasos += [{"que": "espera", "ms": 120}, {"que": "tecla", "vks": [0x0D]}]
        hecho = ((f"escrito «{_linea(texto, 40)}»" if texto else "vaciado") + " en lo que tenía el foco"
                 + ("" if dato.get("foco") else " tras pulsar en él") + f" ({que}: el sistema comprobó que el cursor "
                 "estaba en ese campo)" + (" y enviado con Intro" if enter else ""))
        ok, dicho = await self._fisico(pasos, f"escribir en {que}", f"Hecho con el teclado: {hecho}. (Por accesibilidad no "
                                       f"se dejaba: había otro elemento igual en la ventana.)", al_dialogo=True)
        if ok:
            return ok, dicho
        if dicho in (_PUEDE_QUE_SE_HICIERA, _NO_CONTESTO_EL_AYUDANTE):
            # Puede que sí haya llegado: el túnel se cortó o el ayudante no contestó.
            # No se da por fallido, para no repetir un Intro que enviaría dos veces.
            return False, f"Por accesibilidad no se dejaba escribir en {que}; se intentó con el teclado: {dicho}"
        if _FALLOS_DEL_FISICO["sin_campo_con_foco"] in dicho:
            dicho += (" Si ves dónde está, mira la ventana con SCREENSHOT y escribe en su punto (TYPE con `x`, `y`), o "
                      "díselo en el DONE.")
        return False, sin_fiar + " Con el teclado tampoco: " + dicho

    def _nota_del_cursor(self, pedido: Optional[str]) -> str:
        """Nota sobre el contenido previo del campo: sus caracteres y, sin `modo`, si la página
        añade o sustituye (`canal_web._js_cursor`). En un cuadro de varias líneas se añade; en
        uno de una, se sustituye.
        """
        c = (self._ultima_web or {}).get("c") or {}
        antes = c.get("antes")
        if not isinstance(antes, int) or isinstance(antes, bool):
            return ""
        hecho = str(c.get("modo") or pedido or "")
        if hecho == "añadir" and pedido is None:
            return (f" (Es un cuadro de varias líneas: lo nuevo quedó al final, detrás de los {antes} caracteres que ya "
                    f"tenía, sin borrarlos.)") if antes else ""
        if hecho == "reemplazar":
            return f" (Tenía {antes} caracteres, que se sustituyeron.)" if antes else ""
        return f" (Antes tenía {antes} caracteres.)"

    async def _intro_en(self, dato: dict, que: str, ok: bool, frase: str) -> Tuple[bool, str]:
        """Pulsa Intro en el campo indicado tras escribir de fondo.
        La ventana se relee y el campo se busca de nuevo, porque pudo moverse.
        """
        dato = self._mismo(dato, []) or dato
        centro = self._centro(dato)
        pasos = ([{"que": "clic", "x": centro[0], "y": centro[1], "_de": dato}, {"que": "espera", "ms": 100}]
                 if centro else [])
        # Intro dirigido a ese campo (`al_dialogo`): en un diálogo modal, el ayudante lo mantiene
        # delante si el clic cae en él. Sin punto de clic, no.
        ok2, frase2 = await self._fisico(pasos + [{"que": "tecla", "vks": [0x0D]}], f"pulsar Intro en {que}",
                                         "Intro pulsado.", al_dialogo=bool(centro))
        if not ok2:
            # El texto ya está puesto: no se reescribe, porque cada intento quita la ventana.
            frase2 = ("El TEXTO YA ESTÁ escrito en el campo; lo que no se hizo es el Intro: " + frase2
                      + " No vuelvas a escribirlo: cuando se pueda, `KEY enter` sobre ese campo.")
        return ok2, frase + " " + frase2

    async def _campo_clasico(self, dato: dict, modo: str, texto: str = "", buscar: str = "") -> dict:
        """Lee (`leer`) o escribe con `modo` en un campo de ventana propia, por mensaje y sin tocar
        el foco; no borra lo demás. Devuelve {} si el campo no es de ese tipo.
        """
        v = self.ventana or {}
        if not v.get("hwnd") or not dato.get("ref"):
            return {}
        try:
            return await motor._esc_por_mensaje(self.t.correr, self._ayuda, self._escritorio, "texto", dato["ref"],
                                                v["hwnd"], texto, extra={"modo": modo, "buscar": buscar})
        except Exception:
            return {}

    async def _valor_entero(self, dato: dict) -> Optional[str]:
        """Valor completo de un elemento (`get <ref> --property value`), del sobre.
        La frase del motor lo corta a 4.000 caracteres. None si no lo dice.
        """
        if not dato.get("ref"):
            return None
        try:
            _dicho, sobre = await self._motor(["get", dato["ref"], "--property", "value"])
        except Exception:
            return None
        datos = sobre.get("data") if isinstance(sobre, dict) and sobre.get("ok") else None
        valor = datos.get("value") if isinstance(datos, dict) else None
        return valor if isinstance(valor, str) else None

    async def _escribir_sin_pisar(self, dato: dict, texto: str, modo: str, buscar: str,
                                  varias: bool) -> Optional[Tuple[bool, str]]:
        """Cambia un trozo de un campo clásico sin borrar lo demás. Prueba por mensaje; si no, lee
        el valor (`get`) y lo pone entero con `set-value`. None si hay que teclear (solo al
        añadir, sin poder leer).
        """
        que = self._que_es(dato)
        permitido, motivo = await self._pedir(f"escribir en {que}")
        if not permitido:
            return False, motivo
        antes_de = self.vista
        dicho = await self._campo_clasico(dato, _MODO_DEL_AYUDANTE[modo], texto, buscar)
        if dicho.get("motivo") == "contrasena":
            return False, "Ese campo es de contraseña: Atlas no escribe contraseñas."
        if dicho.get("motivo") == "no_esta":
            return False, f"«{_linea(buscar, 40)}» no está en {que} tal como está ahora: no se cambió nada."
        if dicho.get("motivo") == "por_el_camino":
            # Puede que ya esté escrito: leerlo y ponerlo entero con lo nuevo lo duplicaría.
            return False, _PUEDE_QUE_SE_HICIERA
        verbo = {"añadir": "añadido al final de", "insertar": "insertado donde tenía el cursor en",
                 "cambiar": f"cambiado «{_linea(buscar, 30)}» en"}[modo]
        if dicho.get("ok") and not dicho.get("igual"):
            # Si el resultado no es el esperado, no se da por hecho: el texto puede estar en otro
            # sitio. No se reintenta: podría quedar dos veces.
            frase = (f"⚠️ Se le mandó a {que}, pero quedó DISTINTO de lo esperado (tenía {dicho.get('antes')} caracteres; "
                     f"ahora {dicho.get('letras')}): no lo doy por hecho. Mira cómo quedó (la lista o SCREENSHOT) antes de "
                     f"seguir, y no lo repitas a ciegas.")
            return await self._tras_actuar(False, frase + motor._esc_nota_del_foco(dicho.get("foco")), antes_de)
        if dicho.get("ok"):
            frase = f"Hecho, sin tocar su foco: {verbo} {que} (tenía {dicho.get('antes')} caracteres; ahora {dicho.get('letras')})."
            return await self._tras_actuar(True, frase + motor._esc_nota_del_foco(dicho.get("foco")), antes_de)
        if modo == "insertar":
            return False, ("En ese campo no se sabe dónde tiene él el cursor sin usar su teclado: no se hizo. Usa `modo: "
                           "añadir` (al final) o `cambiar` (con `buscar`).")
        actual = await self._valor_entero(dato)
        if actual is None:
            return None if modo == "añadir" else (False, (
                f"No pude leer lo que tiene {que}, y cambiar un trozo sin verlo sería a ciegas: no se hizo."))
        if modo == "cambiar":
            if buscar not in actual:
                return False, f"«{_linea(buscar, 40)}» no está en {que} tal como está ahora: no se cambió nada."
            nuevo = actual.replace(buscar, texto, 1)
        else:
            nuevo = actual + _separador(actual, texto, varias or "\n" in actual) + texto
        if len(nuevo) > motor._ESC_MAX_TEXTO:
            return False, f"Con lo que ya tiene pasaría de {motor._ESC_MAX_TEXTO} caracteres: no se hizo."
        ok, frase = await self._accion_nativa(["set-value", dato["ref"]], f"escribir en {que}", texto=nuevo, dato=dato,
                                              rotulo="escribe: «" + _linea(texto, 30) + "»")
        return ok, frase + (f" ({verbo[0].upper() + verbo[1:]} {que}: tenía {len(actual)} caracteres; ahora "
                            f"{len(nuevo)}.)" if ok else "")

    async def tecla(self, combinacion: str, objetivo=None, segundos=None, modo=None) -> Tuple[bool, str]:
        """Pulsa una tecla o un atajo. Un Intro suelto que envíe lo escrito lo comprueba el sistema.
        """
        ok, frase = await self._tecla(combinacion, objetivo, segundos, modo)
        return ok, (await self._si_salio_lo_escrito(frase)) if ok else frase

    # Textos escritos por la misión que se recuerdan para la guarda del Intro;
    # cuántos van al canal directo.
    TOPE_DE_ESCRITOS = 50
    ESCRITOS_AL_CANAL = 20
    # Campos donde un Intro envía lo escrito. Los documentos no: en ellos, como en Office, un Intro
    # parte la línea y no envía nada (`_campo_del_intro`).
    _CAMPOS_DEL_INTRO = _CAMPOS_DE_TEXTO | frozenset({"combobox"})

    def _apuntar_escrito(self, texto) -> None:
        """Texto escrito o pegado por la misión: un KEY enter puede enviarlo (`_tecla`)."""
        texto = str(texto if texto is not None else "")
        if not texto.strip():
            return
        escritos = self.__dict__.setdefault("_escritos", [])
        escritos.append(texto)
        del escritos[:-self.TOPE_DE_ESCRITOS]

    def _escrito_por_la_mision(self, valor) -> bool:
        """Indica si el campo tiene contenido de la misión: igual a uno de sus textos o a un trozo,
        aunque lo corte. Vacío también vale.

        También si, sin lo suyo, no queda nada: solo cuentan trozos de 3 letras o más.
        """
        llano = _llano(valor)
        if not llano:
            return True
        escritos = [x for x in (_llano(e) for e in self.__dict__.get("_escritos") or []) if x]
        if any(llano == suyo or llano in suyo for suyo in escritos):
            return True
        resto = llano
        for suyo in sorted((x for x in escritos if len(x) >= 3), key=len, reverse=True):
            resto = resto.replace(suyo, "")
        return not resto

    def _campo_del_intro(self, dato: Optional[dict]) -> Optional[dict]:
        """Campo donde caería un Intro: el nombrado, o el único con el cursor. None si no se sabe.

        Los editores de varias líneas (campos de 70 o más de alto) no cuentan: ahí el Intro parte
        la línea.
        """
        def del_intro(d: dict) -> bool:
            rol = str(d.get("rol") or "")
            if rol == "document" or "\n" in str(d.get("v") or "") or float(d.get("h") or 0) >= 70:
                return False
            return rol in self._CAMPOS_DEL_INTRO or bool(d.get("campo"))
        if dato is not None:
            return dato if del_intro(dato) else None
        con_foco = [d for d in (self.elementos or {}).values() if isinstance(d, dict) and d.get("foco") and del_intro(d)]
        return con_foco[0] if len(con_foco) == 1 else None

    async def _tecla(self, combinacion: str, objetivo=None, segundos=None, modo=None) -> Tuple[bool, str]:
        """Pulsa una tecla o atajo; con `segundos`, la mantiene. Un `enter` suelto no se pulsa si su
        campo tiene texto ajeno, salvo `modo: enviar_lo_suyo`; en el canal directo lo mira
        `canal_web.pasos_tecla`.
        """
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        combinacion = str(combinacion or "").strip()
        if not combinacion:
            return False, "KEY necesita la tecla en `value` (enter, escape, ctrl+s…)."
        try:
            mantener = max(0.0, min(15.0, float(str(segundos or 0).replace(",", "."))))
        except ValueError:
            mantener = 0.0
        cuanto = f" mantenida {mantener:g} s" if mantener else ""
        partes = {{"control": "ctrl", "windows": "win", "super": "win", "cmd": "win", "meta": "win"}.get(p, p)
                  for p in (canal_web._ALIAS.get(x, x) for x in combinacion.lower().replace(" ", "").split("+") if x)}
        if ("win" in partes and not (partes - {"win"}) <= _WIN_DE_VENTANA) or partes == {"win"} or partes in _DEL_SISTEMA:
            # Win+D (minimiza todo) y Win+R (abre «Ejecutar», una consola) son del sistema:
            # no se pulsan desde aquí.
            return False, ("Esa combinación es del SISTEMA, no de la ventana (minimiza todo, cambia de ventana, abre "
                           "«Ejecutar» o bloquea la PC): no se pulsa desde aquí. Para abrir un programa, OPEN_APP; para "
                           "pasar a otra ventana, SWITCH_WINDOW; para una captura de toda la pantalla, SCREENSHOT con "
                           '`value: "pantalla"`. Si el encargo es justo eso (bloquear la PC, minimizarlo todo), termina '
                           "y di que es del agente de sistema de Atlas.")
        numero, dato = None, None
        if objetivo not in (None, ""):
            numero, dato, fallo = self._elemento(objetivo)
            if dato is None:
                return False, fallo
        # En Word, Excel o PowerPoint un Intro parte un párrafo o baja de celda: no envía nada.
        # Por eso el contenido de un documento no cuenta como texto ajeno.
        solo_intro = (partes == {"enter"} and not mantener and _llano(modo) != "enviarlosuyo"
                      and not oficina.programa_de(v.get("app")))
        if solo_intro and v["modo"] != "web":
            campo = self._campo_del_intro(dato)
            valor = str((campo or {}).get("v") or "")
            if campo is not None and valor.strip() and not self._escrito_por_la_mision(valor):
                nombre = str(campo.get("n") or "").strip()
                # `reemplazar` solo sirve en un campo de una línea; en uno de varias borraría lo
                # demás.
                solo = ("TYPE con `modo: añadir` pone lo tuyo detrás de lo que hay" if
                        str(campo.get("rol") or "") in _DE_VARIAS_LINEAS else
                        "si lo tuyo va solo, TYPE con `modo: reemplazar` y `key: Enter`")
                return False, (f"El campo{(' «' + _linea(nombre, 50) + '»') if nombre else ''} tiene texto que no "
                               f"escribiste tú (puede ser un borrador suyo): no se pulsó Intro. Si el Intro tiene que ir "
                               f"igualmente (aceptar lo que ya pone un diálogo, o enviar lo que él dejó escrito), repite "
                               f"KEY con `modo: \"enviar_lo_suyo\"`; {solo}.")
        if v["modo"] == "web":
            pasos = canal_web.pasos_tecla(combinacion, numero, self._rotulo(), ms=int(mantener * 1000),
                                          guarda=(list((self.__dict__.get("_escritos") or [])[-self.ESCRITOS_AL_CANAL:])
                                                  if solo_intro else None))
            if not pasos:
                return False, no_es_una_tecla(combinacion, "enter, escape, tab, ctrl+a, shift+tab, f5")
            permitido, motivo = await self._pedir(f"pulsar {combinacion}")
            if not permitido:
                return False, motivo
            return await self._accion_web(pasos, f"Hecho: tecla {combinacion}{cuanto}.", self.vista,
                                          15000 + int(mantener * 1000))
        # En una ventana clásica una tecla es del teclado de verdad: la ventana se pone delante un instante.
        codigos = teclas_fisicas(combinacion)
        if codigos is None:
            return False, no_es_una_tecla(combinacion, "enter, escape, tab, ctrl+s, alt+f4, f5, flechas (up, down, left, "
                                                       "right), una letra, o dos a la vez (w+d)")
        if len(codigos) == 1 and not mantener and self._va_por_mensajes(dato):
            # Una tecla suelta va por mensajes; un atajo con Ctrl/Alt/Mayús no, porque un mensaje
            # no cambia el estado del teclado.
            centro = self._centro(dato) if dato is not None else None
            por_pasos = ([{"que": "clic", "x": centro[0], "y": centro[1], "_de": dato}, {"que": "espera", "ms": 120}]
                         if centro else [])
            por_dentro = await self._por_mensajes(por_pasos + [{"que": "tecla", "vk": codigos[0]}], f"pulsar {combinacion}",
                                                  f"Hecho: tecla {combinacion}.", dato)
            if por_dentro is not None:
                return por_dentro
        pasos = []
        centro = self._centro(dato) if dato is not None else None
        if centro:
            pasos += [{"que": "clic", "x": centro[0], "y": centro[1], "_de": dato}, {"que": "espera", "ms": 100}]
        pasos.append({"que": "tecla", "vks": codigos, "ms": int(mantener * 1000) or 30})
        # Un Intro en un campo de una línea va a él, aun con un diálogo modal delante.
        # Otra tecla o clic con el diálogo delante se para.
        al_campo = bool(centro and partes == {"enter"} and not mantener and self._campo_del_intro(dato) is not None)
        return await self._fisico(pasos, f"pulsar {combinacion}{cuanto}", f"Hecho: tecla {combinacion}{cuanto}.",
                                  al_dialogo=al_campo)

    async def desplazar(self, objetivo=None, direccion: str = "abajo") -> Tuple[bool, str]:
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        abajo = _llano(direccion) not in ("arriba", "up", "subir")
        numero, dato = None, None
        if objetivo not in (None, ""):
            numero, dato, fallo = self._elemento(objetivo)
            if dato is None:
                return False, fallo
        antes = self.vista
        if v["modo"] == "web":
            r = await self._web(canal_web.pasos_desplazar(numero, abajo, rotulo=self._rotulo()))
            if r.get("vista"):
                self._tomar_vista_web(r["vista"])
            ok = bool(r.get("ok"))
            return ok, ("Desplazado." + (" La ventana quedó igual: no hay más en esa dirección." if self.vista == antes else "")
                        if ok else f"No se pudo desplazar: {r.get('error')}")
        if self._va_por_mensajes(dato):
            # Se desplaza con la rueda por mensajes, sobre el elemento o el centro de la ventana.
            # `scroll` por accesibilidad agota la espera: no se usa.
            centro = self._centro(dato) if dato is not None else None
            paso = ({"que": "rueda", "x": centro[0], "y": centro[1], "_de": dato} if centro
                    else {"que": "rueda", "x": 500, "y": 500, "rel": True})
            por_dentro = await self._por_mensajes([dict(paso, dy=5 if abajo else -5)], "desplazar la ventana", "Desplazado.")
            if por_dentro is not None:
                return por_dentro[0], por_dentro[1].replace(
                    " · La ventana quedó IGUAL que antes: puede que no hiciera efecto.",
                    " La ventana quedó igual: no hay más en esa dirección.")
        if dato is None:
            dato = next((d for d in self.elementos.values() if "Scroll" in (d.get("acciones") or [])), None)
            if dato is None:
                # Sin nada que anuncie el desplazamiento (lienzo, juego), se usa la rueda real.
                if self._va_por_mensajes():
                    por_dentro = await self._por_mensajes(
                        [{"que": "rueda", "x": 500, "y": 500, "rel": True, "dy": 5 if abajo else -5}],
                        "desplazar la ventana", "Desplazado.")
                    if por_dentro is not None:
                        return por_dentro
                return await self._fisico([{"que": "rueda", "x": 500, "y": 500, "rel": True, "dy": 5 if abajo else -5}],
                                          "desplazar la ventana con la rueda", "Desplazado con la rueda del ratón.")
        dicho, _sobre = await self._motor(["scroll", dato["ref"], "--direction", "down" if abajo else "up", "--amount", "5"])
        ok, frase = self._traducir(dicho)
        await self.ver()
        return ok, frase + (" La ventana quedó igual: no hay más en esa dirección." if ok and self.vista == antes else "")

    async def elegir_opcion(self, objetivo, opcion: str) -> Tuple[bool, str]:
        """Elige una opción de una lista desplegable o de un menú."""
        numero, dato, fallo = self._elemento(objetivo)
        if dato is None:
            return False, fallo
        v, opcion = self.ventana, str(opcion or "").strip()
        if not opcion:
            return False, "SELECT necesita el texto de la opción en `value`."
        if v["modo"] == "web":
            return False, ("En esta ventana las opciones se eligen pulsándolas: CLICK en el desplegable y, en el "
                           "turno siguiente, CLICK en la opción que aparezca.")
        orden = "menu" if dato.get("rol") in ("menu", "menuitem", "menubar", "menubutton") else "select"
        return await self._accion_nativa([orden, dato["ref"], opcion], f"elegir «{opcion}» en {self._que_es(dato)}", dato=dato)

    async def bloqueada(self, ya: bool = False) -> bool:
        """Devuelve si la PC está en la pantalla de bloqueo de Windows: teclas y clics no llegan
        entonces.

        Mira LogonUI; el resultado vale `REMIRAR_EL_BLOQUEO` segundos (`ya` mira ahora). Sin
        poder mirar, False.
        """
        if not ya and time.time() - self._bloqueo_mirado < self.REMIRAR_EL_BLOQUEO:
            return self._bloqueo
        self._bloqueo_mirado = time.time()
        consola = getattr(self.t, "consola", None)
        if not consola or not getattr(self.t, "es_windows", False):
            self._bloqueo = False
            return False
        try:
            dicho = str(await consola(_GUION_DEL_BLOQUEO) or "")
        except Exception:
            dicho = ""
        self._bloqueo = "ATLAS_BLOQUEADA" in dicho
        return self._bloqueo

    async def enviar_lo_juntado(self) -> Tuple[bool, str]:
        """Envía al ayudante de la PC, en una sola orden y sin huecos, las acciones en cola
        (`_juntando`). Devuelve (True, "") si no hay nada.
        """
        juntos, self._juntando = list(self._juntando or []), None
        if not juntos:
            return True, ""
        pasos = [p for j in juntos for p in j["pasos"]]
        que = "; ".join(j["que"] for j in juntos)
        return await self._fisico(pasos, que, f"Hecho en un solo viaje ({len(juntos)} acciones): {que}.",
                                  any(j["con_lienzo"] for j in juntos), ya_autorizado=True)

    async def esperar(self, segundos, quieta: bool = False) -> Tuple[bool, str]:
        if quieta and self._juntando is None:
            # Con `quieta` espera a que la ventana deje de cambiar (`_esperar_quieta`).
            # En cadenas de un solo viaje no se mide: ahí va la espera de siempre.
            return await self._esperar_quieta(segundos)
        try:
            segundos = max(0.5, min(15.0, float(str(segundos or "2").replace(",", "."))))
        except ValueError:
            segundos = 2.0
        if self._juntando is not None:
            # En una cadena que va en un solo viaje, la espera la hace el ayudante de la PC.
            ms, pasos = int(segundos * 1000), []
            while ms > 0:
                pasos.append({"que": "espera", "ms": min(ms, 10000)})
                ms -= 10000
            self._juntando.append({"pasos": pasos, "que": f"esperar {segundos:g} s", "con_lienzo": False})
            return True, f"En cola: esperar {segundos:g} s (va en un solo viaje con el resto de la cadena)."
        antes = self.vista
        await asyncio.sleep(segundos)
        if not self.ventana:
            return True, f"Esperé {segundos:g} s."
        if self._sin_leer_entre_pasos():
            self._sin_ver = True  # detrás va otra acción: se mira al acabar la cadena
            return True, f"Esperé {segundos:g} s."
        ok, dicho = await self.ver()
        siguio = dicho if ok and dicho.startswith(_SIGUE_EN_OTRA) else ""
        if ok and self.visual:
            if not siguio:
                await self._mirar_si_toca()         # al seguir al programa, su ventana nueva ya se fotografió
            # Solo lleva captura si la hay: a un modelo sin ojos no se le toma ninguna, y la de
            # ahora puede no salir.
            foto = (" Tienes la captura de cómo está ahora." if self._captura_para_el_modelo else
                    " (La captura de ahora no salió: no tienes imagen de cómo está.)" if self._ve else "")
            return ok, f"Esperé {segundos:g} s." + (" " + siguio if siguio else "") + foto
        return ok, f"Esperé {segundos:g} s. " + (siguio or ("La ventana cambió." if ok and self.vista != antes else
                                                            "La ventana sigue igual." if ok else dicho))

    def _quieta_por_fotos(self) -> bool:
        """Indica si WAIT «quieta» compara fotos y no la lista: ventana que se maneja por lo que se
        ve, lectura por encima (`_llanas`) o lista cortada (`_lista_cortada`).
        """
        v = self.ventana or {}
        return bool(self.visual or v.get("id") in self._llanas or getattr(self, "_lista_cortada", False))

    async def _sin_medir_quieta(self, segundos: float, porque: str) -> Tuple[bool, str]:
        """Espera normal (como mucho 15 s) e informa de por qué «quieta» no se pudo medir."""
        ok, dicho = await self.esperar(max(0.5, min(15.0, float(segundos))))
        return ok, f"«Quieta» no se puede medir aquí ({porque}): fue una espera normal. {dicho}"

    async def _foto_para_quieta(self) -> Tuple[str, str]:
        """Foto para WAIT «quieta», con las reglas de la mirada. Devuelve `(ruta, "")` o `("", por
        qué no)`.
        """
        try:
            hecha, dicho = await self.captura(avisar=False, mirada=True)
        except Exception as e:
            hecha, dicho = False, f"{type(e).__name__}: {e}"
        ruta = str((self._captura_para_el_modelo or {}).get("ruta") or "") if hecha else ""
        if ruta and os.path.isfile(ruta):
            return ruta, ""
        if dicho == _MIRADA_TAPADA:
            return "", "su ventana está tapada por otra, y no se le pone encima de lo que él tiene delante"
        return "", "no salió su foto" + (f": {_linea(dicho, 160)}" if dicho else "")

    def _tirar_la_foto(self, ruta: str) -> None:
        """Borra una foto automática que nadie va a ver (las de WAIT «quieta» ya comparadas)."""
        if ruta in self._automaticas and ruta != str((self._captura_para_el_modelo or {}).get("ruta") or ""):
            self._automaticas.remove(ruta)
            try:
                os.remove(ruta)
            except OSError:
                pass

    async def _esperar_quieta(self, segundos) -> Tuple[bool, str]:
        """Espera a que la ventana quede quieta (WAIT «quieta») con tope `segundos`
        (QUIETA_TOPE_MINIMO a QUIETA_TOPE_MAXIMO). Quieta tras QUIETA_SIN_CAMBIOS s sin cambio y
        QUIETA_IGUALES comparaciones iguales.
        """
        try:
            tope = float(str(segundos).replace(",", ".")) if segundos not in (None, "") else QUIETA_TOPE_POR_DEFECTO
        except (TypeError, ValueError):
            tope = QUIETA_TOPE_POR_DEFECTO
        tope = QUIETA_TOPE_POR_DEFECTO if tope != tope else max(QUIETA_TOPE_MINIMO, min(QUIETA_TOPE_MAXIMO, tope))
        if getattr(self, "hasta", None):
            tope = min(tope, float(self.hasta) - time.time())
        v = self.ventana
        if tope <= 0:
            return True, "No esperé: a la misión ya no le queda tiempo."
        if not v:
            return await self._sin_medir_quieta(tope, "no hay ninguna ventana elegida")
        ident, inicio = v["id"], time.monotonic()
        paso, iguales, comparadas = QUIETA_PASO, 0, 0
        # Desde el fin de la lectura o foto en que se vio el último cambio (o el inicio de la
        # espera). Es un mínimo: el cambio pudo ser antes.
        quieta_desde = [inicio]

        def van() -> float:
            return time.monotonic() - inicio

        def lleva() -> float:
            return time.monotonic() - quieta_desde[0]

        por_fotos = self._quieta_por_fotos()
        if not por_fotos:
            antes = _sin_relojes(self.vista or "")
            while van() < tope:
                await asyncio.sleep(max(0.0, min(paso, tope - van())))
                desde = time.monotonic()
                ok, dicho = await self.ver()
                paso = max(QUIETA_PASO, time.monotonic() - desde)
                if not ok or (self.ventana or {}).get("id") != ident:
                    return ok, f"Esperé {van():.0f} s. {dicho}"
                if self._quieta_por_fotos():
                    por_fotos = True  # lista cortada al crecer: compara fotos
                    break
                ahora = _sin_relojes(self.vista or "")
                comparadas += 1
                if ahora == antes:
                    iguales += 1
                else:
                    iguales, quieta_desde[0] = 0, time.monotonic()
                antes = ahora
                if iguales >= QUIETA_IGUALES and lleva() >= QUIETA_SIN_CAMBIOS:
                    return True, (f"Lleva {lleva():.0f} s sin cambiar (comparé su lista: {iguales + 1} lecturas "
                                  f"seguidas salieron iguales en {van():.0f} s de espera). {_QUIETA_NO_ES_TERMINAR} "
                                  f"La ventana está releída abajo.")
            if not por_fotos:
                return True, self._quieta_sin_confirmar(van(), iguales, lleva(), comparadas,
                                                        "comparé su lista en cada lectura", "")
        porque = ("se maneja por lo que se ve" if self.visual else
                  "su lista sale cortada y lo último puede no estar en ella")
        # Las fotos de la espera son de ahora. Si una falla, no vale la anterior como «tal como
        # está» (ver `tomar_las_vistas`).
        self.vigente = None
        desde = time.monotonic()
        referencia, fallo = await self._foto_para_quieta()
        if not referencia:
            return await self._sin_medir_quieta(tope - van(), fallo)
        paso = max(QUIETA_PASO, time.monotonic() - desde)
        # `referencia`: la foto de cuando se vio el último cambio; `foto`, la última que salió (la de ahora).
        iguales, comparadas, quieta, ultimo_cambio, foto = 0, 0, False, "", referencia
        quieta_desde[0] = time.monotonic()
        while van() < tope:
            await asyncio.sleep(max(0.0, min(paso, tope - van())))
            desde = time.monotonic()
            nueva, fallo = await self._foto_para_quieta()
            paso = max(QUIETA_PASO, time.monotonic() - desde)
            if not nueva or (self.ventana or {}).get("id") != ident:
                if foto != referencia:
                    self._tirar_la_foto(foto)  # la foto intermedia no la verá nadie: se borra
                foto = nueva
                break
            cambio = await asyncio.to_thread(cambio_en_la_foto, referencia, nueva)
            comparadas += 1
            if foto != referencia:
                self._tirar_la_foto(foto)  # foto intermedia: ni de ahora ni de referencia; se borra
            if cambio.startswith("La foto quedó igual"):
                iguales += 1
            else:
                iguales, ultimo_cambio, quieta_desde[0] = 0, cambio, time.monotonic()
                self._tirar_la_foto(referencia)
                referencia = nueva
            foto = nueva
            if iguales >= QUIETA_IGUALES and lleva() >= QUIETA_SIN_CAMBIOS:
                quieta = True
                break
        if referencia != foto:
            self._tirar_la_foto(referencia)
        n = van()
        if quieta:
            dicho = (f"Lleva {lleva():.0f} s sin cambiar (comparé fotos de la ventana, porque {porque}: {iguales + 1} "
                     f"seguidas salieron iguales en {n:.0f} s de espera). {_QUIETA_NO_ES_TERMINAR}")
        elif not foto:
            dicho = f"Esperé {n:.0f} s y dejé de poder compararla: {fallo}."
        elif (self.ventana or {}).get("id") != ident:
            # Si la ventana se fue pero su programa sigue en otra, ya se está en esa
            # (ver `_seguir_al_programa`).
            dicho = (f"Esperé {n:.0f} s. {_SIGUE_EN_OTRA}: {self._programa()} sigue en otra "
                     f"(«{_linea((self.ventana or {}).get('titulo'), 60)}») y ya estás en ella.")
        else:
            dicho = self._quieta_sin_confirmar(n, iguales, lleva(), comparadas,
                                               f"comparé fotos de la ventana, porque {porque}", ultimo_cambio)
        # Deja al día la lista y la última foto para el turno siguiente.
        # Si ya no queda tiempo (`hasta`), no se relee: la misión tiene que acabar.
        sin_tiempo = bool(getattr(self, "hasta", None)) and time.time() >= float(self.hasta)
        ok, leido = (True, "") if sin_tiempo else await self.ver()
        pendiente = str((self._captura_para_el_modelo or {}).get("ruta") or "")
        if pendiente and pendiente in (foto, referencia):
            # Va como la ventana de ahora (las coordenadas valen sobre ella) solo si es la última
            # salida y el modelo mira imágenes; si no, no se pone.
            if ok and foto and pendiente == foto and self._ve and (self.ventana or {}).get("id") == ident:
                self._pendiente(foto, "ventana",
                                f"la ventana de {self._programa()} («{_linea(self.ventana.get('titulo'), 60)}»)")
                dicho += " Tienes la captura de cómo está ahora."
            else:
                self._captura_para_el_modelo = None
        if not ok or leido.startswith(_SIGUE_EN_OTRA):
            dicho += " " + leido
        return ok, dicho

    @staticmethod
    def _quieta_sin_confirmar(n: float, iguales: int, lleva: float, comparadas: int, como: str,
                              ultimo_cambio: str) -> str:
        """Mensaje de WAIT «quieta» al llegar al tope sin QUIETA_SIN_CAMBIOS s sin cambiar.

        Si no hubo ninguna comparación (la primera lectura o foto gastó el tope), lo dice.
        """
        if not comparadas:
            return (f"Esperé {n:.0f} s y no dio tiempo a compararla ni una vez (se acabó el tope): no sé si sigue "
                    f"cambiando.")
        if iguales:
            return (f"Se acabó el tope a los {n:.0f} s: lleva {lleva:.0f} s sin cambiar ({como}), y para darla por "
                    f"quieta hacen falta {QUIETA_SIN_CAMBIOS:.0f} s seguidos.")
        return f"Sigue cambiando tras {n:.0f} s ({como})." + (f" {ultimo_cambio}" if ultimo_cambio else "")

    async def ponerse_al_dia(self) -> None:
        """Hace la lectura y la captura pendientes al acabar una cadena sin mirar entre acciones."""
        if not self._sin_ver:
            return
        self._sin_ver = False
        if self.ventana:
            await self.ver()
            await self._mirar_si_toca()

    async def mirar_si_hace_falta(self) -> str:
        """Tras una cadena, foto si cambió algo visible en modo diseño (una por turno). No con
        ventanas de lo que se ve, ni sin ojos, ni con imagen pendiente. Devuelve el aviso para el
        agente ("" casi siempre).
        """
        pedida, self._mirar_al_acabar = self._mirar_al_acabar, False
        if not (pedida and self.mirar and self._ve and self.ventana) or self.visual or self._captura_para_el_modelo:
            return ""
        try:
            hecha, dicho = await self.captura(avisar=False, mirada=True)
        except Exception:
            return ""
        # Si la foto no salió no se avisa, salvo que la ventana tapaba el trabajo del usuario
        # (`_MIRADA_TAPADA`).
        return dicho if not hecha and dicho == _MIRADA_TAPADA else ""

    async def _captura_de_la_pantalla(self, avisar: bool, monitor: int = 0) -> Tuple[bool, str]:
        """Captura la pantalla entera con todas sus ventanas. Para dar coordenadas, usar la captura
        de una ventana. `monitor` 0 son todos, colocados como el usuario los tiene; 1, 2… solo
        ese.
        """
        dicho, ruta, cuantas = "", "", 0
        if self.t.es_windows:
            ruta_pc = self.t.temporal(f"atlas_pantalla_{int(time.time() * 1000)}.png")
            foto = await self._dice("pantalla", {"ruta": ruta_pc, "monitor": int(monitor or 0)}, 30.0)
            cuantas = len(foto.get("monitores") or [])
            if foto.get("motivo") == "sin_monitor":
                return False, (f"Esa PC tiene {cuantas} pantalla(s): no hay pantalla {monitor}. Con `value: \"pantalla\"` "
                               f"van todas en una imagen.")
            if foto.get("ok"):
                ruta, _fallo = await (getattr(self.t, "traer_foto", None) or self.t.traer)(ruta_pc)
        for _intento in range(0 if ruta else 2):
            self._captura_para_el_modelo = None
            dicho, _sobre = await self._motor(["screenshot"])
            ruta = str((self._captura_para_el_modelo or {}).get("ruta") or "")
            if ruta:
                break
            await asyncio.sleep(1.0 if self.PAUSA_DE_PINTADO else 0)
        if not ruta:
            return False, "No pude tomar la captura de la pantalla: " + self._traducir(dicho)[1]
        self._zona = None
        (self.capturas if avisar else self._automaticas).append(ruta)
        de_que = f"la pantalla {monitor}" if monitor else "TODA la pantalla"
        self._pendiente(ruta, "pantalla", de_que + (
            f" (sus {cuantas} pantallas, colocadas como él las tiene)" if cuantas > 1 and not monitor else ""))
        if cuantas > 1 and not monitor:
            de_que += (f" (esa PC tiene {cuantas} pantallas: van todas en la imagen, colocadas como él las tiene; "
                       f"`value: \"pantalla 2\"` fotografía solo la segunda)")
        return True, (f"Captura de {de_que} tomada" + (
            ": la tienes delante en el turno siguiente; cuéntala en `mirada`. (Para pulsar algo por coordenadas elige "
            "antes su ventana: las coordenadas van sobre la captura de una ventana.)" if self._ve else
            ", pero tu modelo no mira imágenes: guíate por WINDOWS y por la lista de cada ventana."))

    async def captura(self, avisar: bool = True, pantalla: Optional[int] = None,
                      mirada: bool = False, numeros=None) -> Tuple[bool, str]:
        """Foto de la ventana, o de la pantalla con `pantalla` o sin ventana. Las coordenadas valen
        sobre ella. Con `numeros`, solo la copia del modelo lleva números (`_con_numeros`).
        """
        v = self.ventana
        if pantalla is not None or not v:
            return await self._captura_de_la_pantalla(avisar, int(pantalla or 0))
        ruta, completa = "", ""
        if v["modo"] == "web":
            ruta_pc = self.t.temporal(f"atlas_escritorio_{int(time.time() * 1000)}.png")
            r = await self._web(canal_web.pasos_captura(ruta_pc), 20000)
            if not r.get("ok"):
                return False, f"No pude tomar la captura: {r.get('error')}"
            ruta, fallo = await (getattr(self.t, "traer_foto", None) or self.t.traer)(ruta_pc)
            if not ruta:
                return False, self._traducir(fallo or "")[1]
        else:
            tapada = True
            if mirada:
                # Foto no pedida: no asoma la ventana sobre el usuario (`_ausente` no basta).
                # Tapada, solo se asoma si vino por WhatsApp y el usuario no toca la PC.
                sonda = await self._dice("sondeo", {"ventana": v["hwnd"]}, 20.0)
                tapada = bool(sonda.get("tapada"))
                if tapada and not (self.por_whatsapp and await self._ausente()):
                    return False, _MIRADA_TAPADA
            # Dos intentos: una ventana recién abierta a veces falla a la primera.
            # Tapada, se asoma sin activarla: Chromium no pinta lo que queda tapado.
            asomo = await self._dice("asomar", {"ventana": v["hwnd"]}, 20.0) if tapada else {}
            if asomo.get("no_asomada"):
                # Si el usuario tiene algo a pantalla completa, la ventana tapada no se le pone
                # encima, y no se dice que sí.
                completa = (" (Su ventana está tapada y él tiene algo a pantalla completa: no se la puse encima, así que la "
                            "foto puede no enseñar lo de dentro.)")
            elif asomo.get("estaba_tapada"):
                await asyncio.sleep(0.7 if self.PAUSA_DE_PINTADO else 0)
            dicho = ""
            for _intento in range(2):
                self._captura_para_el_modelo = None
                dicho, _sobre = await self._motor(["screenshot", "--window-id", v["id"]])
                ruta = str((self._captura_para_el_modelo or {}).get("ruta") or "")
                if ruta:
                    break
                await asyncio.sleep(1.0 if self.PAUSA_DE_PINTADO else 0)
            if not ruta:
                if "WINDOW_NOT_FOUND" in dicho:
                    seguida = await self._seguir_al_programa()
                    if seguida:
                        hecha = True
                        if avisar or not self._captura_para_el_modelo:
                            hecha, _dicho = await self.captura(avisar, mirada=mirada, numeros=numeros)
                        # Solo tiene sentido decir que la captura está delante si el modelo mira
                        # imágenes.
                        return hecha, seguida + ((" Tienes su captura delante." if self._ve else
                                                  " (Su captura se tomó, pero tu modelo no mira imágenes.)")
                                                 if hecha else "")
                return False, "No pude tomar la captura de esa ventana: " + self._traducir(dicho)[1]
        medida = medida_del_png(ruta)
        if medida:
            self._lienzo = (v["id"], medida[0], medida[1])
        # Una foto entera fija las coordenadas, salvo en medio de una cadena.
        # Los pasos van sobre la imagen vista al decidirlos (`_zona_al_dia`).
        if not self.sin_mirar:
            self._zona = None
        self._ultima_foto[v["id"]] = {"ruta": ruta, "acciones": self.acciones, "huella": hash(self.vista)}
        (self.capturas if avisar else self._automaticas).append(ruta)
        programa, titulo = self._programa(), _linea(v.get("titulo"), 60)
        if mirada:
            self._pendiente(ruta, "mirada", f"{programa} («{titulo}»)")
            return True, f"Foto de cómo quedó {programa} tomada." + completa
        rotulo = f"la ventana de {programa} («{titulo}»)"
        sin_numeros = numeros is False or str(numeros).strip().lower() in ("false", "no", "0")
        marcada = (await self._con_sus_numeros(ruta, medida)
                   if (medida and self._ve and not self.visual and not sin_numeros) else "")
        # La caja de la superficie de trabajo sale de la lista, no de una estimación. La hoja sobre
        # la mesa se mide en esta misma foto.
        superficie = await self._superficie_de_la_foto()
        if marcada:
            self._pendiente(marcada, "ventana_numerada", rotulo + _CON_LOS_NUMEROS, limpia=ruta, superficie=superficie)
            return True, (f"Captura de {programa} tomada, con los números de su lista encima: la tienes delante en el turno "
                          f"siguiente; cuéntala en `mirada`. Lo que lleve número, púlsalo con `target`; `x` e `y` (0-1000) "
                          f"sobre esta imagen, solo para lo que no lo lleva." + completa)
        self._pendiente(ruta, "ventana", rotulo, superficie=superficie)
        return True, (f"Captura de {programa} tomada" + (": la tienes delante en el turno siguiente; cuéntala en "
                                                          "`mirada`. Si lo que necesitas pulsar no está en la lista, "
                                                          "da `x` e `y` (0-1000) sobre esta imagen." if self._ve else
                                                          ", pero tu modelo no mira imágenes: guíate por la lista.")
                      + completa)

    def _pendiente(self, ruta: str, tipo: str, rotulo: str = "", otras: Optional[list] = None, limpia: str = "",
                   superficie: str = "") -> None:
        """Deja una imagen pendiente para el modelo. `tipo`: 'ventana', 'mirada', 'pantalla' o
        'paginas'. `otras` van detrás (hasta FOTOS_AL_MODELO); una imagen nueva sin `otras` las
        descarta.
        """
        self._captura_para_el_modelo = {"ruta": ruta, "tipo": tipo, "rotulo": rotulo}
        self._ultima_imagen = tipo
        if limpia and limpia != ruta:
            self._captura_para_el_modelo["limpia"] = limpia
        if superficie:
            self._captura_para_el_modelo["superficie"] = superficie
        self._otras_vistas = [{"ruta": str(o.get("ruta") or ""), "tipo": str(o.get("tipo") or tipo),
                               "rotulo": str(o.get("rotulo") or "")}
                              for o in (otras or []) if isinstance(o, dict) and o.get("ruta")][:FOTOS_AL_MODELO - 1]

    def tomar_las_vistas(self) -> list:
        """Imágenes del turno para el modelo: `[{ruta, tipo, rotulo}]`. Si no hay pendiente, la
        vigente (la última vista, si nada ha cambiado). Tras un timeout, la vigente deja de valer
        si no sale otra foto.
        """
        pendiente, self._captura_para_el_modelo = self._captura_para_el_modelo, None
        otras, self._otras_vistas = list(self.__dict__.get("_otras_vistas") or []), []
        actual = (self.ventana or {}).get("id")
        ruta = str((pendiente or {}).get("ruta") or "")
        if ruta:
            vista = {"ruta": ruta, "tipo": str(pendiente.get("tipo") or "ventana"),
                     "rotulo": str(pendiente.get("rotulo") or "")}
            if pendiente.get("limpia"):
                vista["limpia"] = str(pendiente["limpia"])  # imagen limpia: sin números, o la entera de un zoom
            if pendiente.get("superficie"):
                vista["superficie"] = str(pendiente["superficie"])
            otras = [dict(o) for o in otras if o.get("ruta")][:FOTOS_AL_MODELO - 1]
            self.vigente = dict(vista, ventana=actual, acciones=self.acciones, huella=hash(self.vista), otras=otras)
            return [vista] + otras
        v = self.vigente
        if (v and v.get("ventana") == actual and v.get("acciones") == self.acciones and v.get("huella") == hash(self.vista)
                and os.path.isfile(str(v.get("ruta") or ""))):
            return ([dict({"ruta": v["ruta"], "tipo": v["tipo"], "rotulo": v["rotulo"]},
                          **({"limpia": v["limpia"]} if v.get("limpia") else {}),
                          **({"superficie": v["superficie"]} if v.get("superficie") else {}))]
                    + [dict(o) for o in (v.get("otras") or []) if os.path.isfile(str(o.get("ruta") or ""))])
        return []

    def tomar_captura(self) -> str:
        """Ruta de la primera imagen del turno (`tomar_las_vistas`), o "" si no hay."""
        vistas = self.tomar_las_vistas()
        return vistas[0]["ruta"] if vistas else ""

    def _ajuste_a_la_foto(self, ancho, alto) -> Optional[tuple]:
        """Devuelve `(escala, dx, dy, lx, ly)` para llevar una caja de la lista a la foto de `ancho`
        x `alto` px, o None si la medida no casa. La x en la foto es (x leída − lx) · escala −
        dx.
        """
        v = self.ventana or {}
        try:
            if v.get("modo") == "web":
                pagina = self._medida_web
                if not pagina or not pagina[0]:
                    return None
                return float(ancho) / float(pagina[0]), 0.0, 0.0, 0.0, 0.0
            leido = self._leido
            if not isinstance(leido, (list, tuple)) or len(leido) != 4:
                return None
            lx, ly, lw, lh = (float(c) for c in leido)
            sobra_x, sobra_y = lw - ancho, lh - alto
            if not (0 <= sobra_x <= BORDE_MAXIMO_DE_LA_CAJA and 0 <= sobra_y <= BORDE_MAXIMO_DE_LA_CAJA):
                return None
            dx = sobra_x / 2.0
            return 1.0, dx, max(0.0, sobra_y - dx), lx, ly
        except (TypeError, ValueError):
            return None

    def _caja_en_la_captura(self, dato, en_px: bool = False) -> Optional[Tuple[int, int, int, int]]:
        """Caja del elemento en la captura de `_lienzo`, en milésimas (0-1000): `(x0, y0, x1, y1)`.
        None si no hay captura o no casa la medida.
        Con `en_px`, va en píxeles de esa imagen (x1 e y1 sin incluir).
        """
        if not self._con_captura() or not isinstance(dato, dict):
            return None
        try:
            ancho, alto = float(self._lienzo[1]), float(self._lienzo[2])
        except (TypeError, ValueError, IndexError):
            return None
        ajuste = self._ajuste_a_la_foto(ancho, alto) if ancho > 0 and alto > 0 else None
        if ajuste is None:
            return None
        escala, dx, dy, lx, ly = ajuste
        try:
            x, y = (float(dato["x"]) - lx) * escala - dx, (float(dato["y"]) - ly) * escala - dy
            w, h = float(dato["w"]) * escala, float(dato["h"]) * escala
        except (KeyError, TypeError, ValueError):
            return None
        x0, y0, x1, y1 = max(0.0, x), max(0.0, y), min(ancho, x + w), min(alto, y + h)
        if w <= 0 or h <= 0 or x1 <= x0 or y1 <= y0:
            return None
        if en_px:
            return int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
        return (int(round(x0 * 1000 / ancho)), int(round(y0 * 1000 / alto)), int(round(x1 * 1000 / ancho)),
                int(round(y1 * 1000 / alto)))

    def _superficie(self, punto=None) -> Optional[Tuple[dict, tuple]]:
        """Superficie de trabajo de la ventana actual: `(elemento, caja en 0-1000)`, o None.
        Solo en ventanas clásicas que no son de Office.
        Con `punto`, lo más pequeño que lo contiene si es grande; sin él, lo más grande.
        """
        v = self.ventana or {}
        if not v or v.get("modo") == "web" or self._es_de_office():
            return None
        t, halladas = TOLERANCIA_DEL_FINAL, []
        for dato in (self.elementos or {}).values():
            if (str(dato.get("rol") or "").lower() in _ROLES_DE_TEXTO
                    or "offscreen" in [str(e) for e in (dato.get("estados") or ())]):
                continue
            caja = self._caja_en_la_captura(dato)
            if not caja:
                continue
            x0, y0, x1, y1 = caja
            if punto is not None and not (x0 - t <= punto[0] <= x1 + t and y0 - t <= punto[1] <= y1 + t):
                continue
            halladas.append(((x1 - x0) * (y1 - y0) / 1e6, dato, caja))
        if punto is not None:
            area, dato, caja = min(halladas, key=lambda h: h[0]) if halladas else (0.0, None, None)
            return (dato, caja) if SUPERFICIE_MINIMA <= area <= SUPERFICIE_MAXIMA else None
        grandes = [h for h in halladas if SUPERFICIE_MINIMA <= h[0] <= SUPERFICIE_MAXIMA]
        return max(grandes, key=lambda h: h[0])[1:] if grandes else None

    def _superficie_en_palabras(self) -> str:
        """Frase con dónde se trabaja, en las coordenadas del modelo; vacía si no hay nada que
        decir. La hoja de la captura se dice en todas; la superficie, solo en las que se manejan
        por lo que se ve.
        """
        hallada = self._superficie()
        if not hallada:
            return ""
        dato, (x0, y0, x1, y1) = hallada
        hoja = self._hoja(dato)
        if hoja:
            return (f"La hoja donde se trabaja va de x {hoja[0]} a {hoja[2]} y de y {hoja[1]} a {hoja[3]} sobre esta imagen "
                    f"(medida en la imagen, dentro de su superficie): lo que dibujes o arrastres ahí, que empiece y acabe "
                    f"dentro.")
        if not self._por_lo_que_se_ve():
            return ""
        nombre = f" («{_linea(dato.get('n'), 60)}»)" if str(dato.get("n") or "").strip() else ""
        return (f"Su superficie de trabajo{nombre} va de x {x0} a {x1} y de y {y0} a {y1} sobre esta imagen (sale de su lista, "
                f"no de la foto): lo que dibujes o arrastres ahí, que empiece y acabe dentro.")

    async def _superficie_de_la_foto(self) -> str:
        """Frase de dónde se trabaja para la captura recién tomada, con la hoja medida en otro hilo.
        Si algo falla, vacía: la captura vale igual.
        """
        try:
            await self._medir_la_hoja()
            return self._superficie_en_palabras()
        except Exception:
            return ""

    # Máximo de hojas que guarda la caché (`_hojas_medidas`).
    HOJAS_EN_LA_CACHE = 16

    def _hojas_medidas(self) -> dict:
        """Caché de `hoja_en_la_foto` por (foto, caja de la superficie en px, medida de la foto).
        Cada captura se mide una vez. Leerla no la modifica.
        """
        return self.__dict__.setdefault("_hojas", {})

    def _guardar_la_hoja(self, clave: tuple, px) -> None:
        """Guarda la hoja medida con `clave`; si ya hay HOJAS_EN_LA_CACHE, quita antes la más vieja.
        Leer la caché no la vacía: `_medir_la_hoja` la llena desde otro hilo.
        """
        hojas = self._hojas_medidas()
        while clave not in hojas and len(hojas) >= self.HOJAS_EN_LA_CACHE:
            hojas.pop(next(iter(hojas)))
        hojas[clave] = px

    def _clave_de_la_hoja(self, dato) -> Optional[tuple]:
        """Clave de la caché de hojas: (ruta de la última foto, caja de `dato` en px, medida).
        None sin captura de esta ventana, sin su fichero o sin la caja de `dato`.
        """
        v = self.ventana or {}
        if not isinstance(dato, dict) or not self._con_captura():
            return None
        ruta = str(((getattr(self, "_ultima_foto", None) or {}).get(v.get("id")) or {}).get("ruta") or "")
        caja = self._caja_en_la_captura(dato, en_px=True)
        if not ruta or not caja or not os.path.isfile(ruta):
            return None
        try:
            medida = (int(self._lienzo[1]), int(self._lienzo[2]))
        except (TypeError, ValueError, IndexError):
            return None
        return ruta, tuple(caja), medida

    def _hoja(self, dato) -> Optional[Tuple[int, int, int, int]]:
        """Hoja sobre la mesa dentro de la superficie `dato`, en milésimas (0-1000) de la captura:
        `(x0, y0, x1, y1)`, o None.
        Sale de la caché que llena `_medir_la_hoja`; si no estaba, la mide aquí.
        """
        clave = self._clave_de_la_hoja(dato)
        if not clave:
            return None
        hojas = self._hojas_medidas()
        if clave not in hojas:
            self._guardar_la_hoja(clave, hoja_en_la_foto(*clave))
        px = hojas[clave]
        if not px:
            return None
        ancho, alto = float(clave[2][0]), float(clave[2][1])
        return (int(round(px[0] * 1000 / ancho)), int(round(px[1] * 1000 / alto)), int(round(px[2] * 1000 / ancho)),
                int(round(px[3] * 1000 / alto)))

    async def _medir_la_hoja(self, punto=None) -> None:
        """Mide la hoja de la superficie (la de bajo `punto`, si se da) y la guarda en la caché,
        para que `_hoja` no abra la foto en el bucle.
        Corre en otro hilo: Pillow abre la imagen entera.
        """
        hallada = self._superficie(punto)
        clave = self._clave_de_la_hoja(hallada[0]) if hallada else None
        if clave and clave not in self._hojas_medidas():
            self._guardar_la_hoja(clave, await asyncio.to_thread(hoja_en_la_foto, *clave))

    def _cajas_en_la_foto(self, ancho: int, alto: int) -> list:
        """Cajas de la lista en la foto (`ancho` x `alto` px): `[(número, x0, y0, x1, y1)]`, o [] si
        no casa. Área entre NUMEROS_AREA_MINIMA y NUMEROS_AREA_MAXIMA, sin textos;
        NUMEROS_EN_LA_FOTO como mucho.
        """
        ajuste = self._ajuste_a_la_foto(ancho, alto)
        if ajuste is None:
            return []
        escala, dx, dy, lx, ly = ajuste
        area_maxima = NUMEROS_AREA_MAXIMA * ancho * alto
        halladas = []
        for orden, (numero, dato) in enumerate(self.elementos.items()):
            rol = str(dato.get("rol") or "").lower()
            if rol in _ROLES_DE_TEXTO:
                continue
            try:
                x = (float(dato["x"]) - lx) * escala - dx
                y = (float(dato["y"]) - ly) * escala - dy
                w, h = float(dato["w"]) * escala, float(dato["h"]) * escala
                numero = int(numero)
            except (KeyError, TypeError, ValueError):
                continue
            if w <= 0 or h <= 0 or x < -1 or y < -1 or x + w > ancho + 1 or y + h > alto + 1:
                continue
            if not (NUMEROS_AREA_MINIMA <= w * h <= area_maxima):
                continue
            campo = bool(dato.get("campo")) or rol in _CAMPOS_DE_TEXTO or rol in _CAMPOS_WEB
            prioridad = 0 if campo else 1 if self._admite(dato, _SE_PULSAN) is not False else 2
            caja = (numero, max(0, int(round(x))), max(0, int(round(y))), min(int(ancho), int(round(x + w))),
                    min(int(alto), int(round(y + h))))
            halladas.append((prioridad, orden, caja))
        halladas.sort(key=lambda h: (h[0], h[1]))
        return [caja for _p, _o, caja in halladas[:NUMEROS_EN_LA_FOTO]]

    async def _con_sus_numeros(self, ruta: str, medida: tuple) -> str:
        """Copia de la captura `ruta` con los números encima; "" si no salen NUMEROS_MINIMOS cajas o
        falla. Se pinta solo si la lista tras la foto sale igual (`_sigue_igual_tras_la_foto`).
        """
        cajas = self._cajas_en_la_foto(int(medida[0]), int(medida[1]))
        if len(cajas) < NUMEROS_MINIMOS or not await self._sigue_igual_tras_la_foto():
            return ""
        cajas = self._cajas_en_la_foto(int(medida[0]), int(medida[1]))
        if len(cajas) < NUMEROS_MINIMOS:
            return ""
        marcada = await asyncio.to_thread(_con_numeros, ruta, cajas)
        if marcada:
            self._automaticas.append(marcada)
        return marcada

    def _firma_de_la_lectura(self) -> tuple:
        """Lo que debe salir igual en dos lecturas para que una foto entre ellas case con la lista:
        texto, posición de la ventana (o medida de la página, en el canal) y caja de cada
        elemento.
        """
        v = self.ventana or {}
        return (v.get("id"), self.vista, tuple(self._medida_web or ()) if v.get("modo") == "web" else tuple(self._leido or ()),
                tuple((n, d.get("x"), d.get("y"), d.get("w"), d.get("h")) for n, d in (self.elementos or {}).items()))

    async def _sigue_igual_tras_la_foto(self) -> bool:
        """Relee la ventana tras su foto y dice si sale igual (`_firma_de_la_lectura`).
        No relee en `_llanas`, `_lista_cortada`, Office, ni si la última lectura tardó más de
        LECTURA_PARA_NUMEROS_S.
        """
        v = self.ventana or {}
        if (not v or v.get("id") in self._llanas or getattr(self, "_lista_cortada", False)
                or oficina.programa_de(v.get("app"))
                or float(getattr(self, "_tarda_la_lectura", 0.0) or 0.0) > LECTURA_PARA_NUMEROS_S):
            return False
        antes = self._firma_de_la_lectura()
        try:
            leida, _dicho = await self.ver()
        except Exception:
            return False
        return bool(leida) and self._firma_de_la_lectura() == antes

    async def ampliar(self, zona) -> Tuple[bool, str]:
        """Amplía una zona de la última imagen (`zona` [x, y, ancho, alto], de 0 a 1000)
        hasta ×ZONA_AUMENTO_MAXIMO.
        Las x, y siguientes van sobre la ampliada, hasta la siguiente foto entera.
        """
        v = self.ventana
        if not self._ve:
            return False, "No se amplió nada: tu modelo no mira imágenes. Guíate por la lista de la ventana."
        if not v:
            return False, ("No se amplió nada: `zona` va sobre la última imagen de una ventana, y no hay ninguna elegida "
                           "(SWITCH_WINDOW).")
        pedida, fallo = _zona_pedida(zona)
        if pedida is None:
            return False, fallo
        otra = _NO_ES_DE_LA_VENTANA.get(getattr(self, "_ultima_imagen", ""))
        if otra:
            return False, (f"No se amplió nada: la última imagen que te llegó es {otra}, y `zona` va sobre la foto de una "
                           f"ventana. Pide antes SCREENSHOT de la ventana, sin `zona`, y da la zona sobre esa foto.")
        z = self._zona if (self._zona and self._zona[0] == v["id"]) else None
        if z:
            # Sobre la zona ampliada que tiene delante: se lleva a su sitio en la ventana.
            x, y, w, h = pedida
            pedida = (int(round(z[1] + x * z[3] / 1000.0)), int(round(z[2] + y * z[4] / 1000.0)),
                      max(1, int(round(w * z[3] / 1000.0))), max(1, int(round(h * z[4] / 1000.0))))
        base = self._ultima_foto.get(v["id"]) or {}
        nueva = not (base.get("acciones") == self.acciones and base.get("huella") == hash(self.vista)
                     and os.path.isfile(str(base.get("ruta") or "")))
        if nueva:
            hecha, dicho = await self.captura(avisar=False, numeros=False)
            if (self.ventana or {}).get("id") != v["id"]:
                return False, ("No se amplió nada: la zona era de la ventana de antes. " + str(dicho or "")
                               + " Si necesitas ver algo de cerca, pide la zona otra vez sobre esta foto.")
            base = (self._ultima_foto.get(v["id"]) or {}) if hecha else {}
            if not hecha or not os.path.isfile(str(base.get("ruta") or "")):
                return False, "No se amplió nada: no pude tomar la foto de la que sale la zona. " + str(dicho or "")
        x, y, w, h = pedida
        destino = f"{os.path.splitext(str(base['ruta']))[0]}_zona_{int(time.time() * 1000)}.jpg"
        ruta, aumento = await asyncio.to_thread(_recortar_zona, str(base["ruta"]), pedida, destino)
        if not ruta:
            return False, "No se amplió nada: no pude recortar esa zona de la foto."
        self._automaticas.append(ruta)
        programa, titulo = self._programa(), _linea(v.get("titulo"), 60)
        veces = f"{aumento:.1f}".rstrip("0").rstrip(".").replace(".", ",")
        cuanto = f"ampliada ×{veces}" if aumento > 1.05 else "a su tamaño (ya era grande)"
        self._pendiente(ruta, "zoom", f"la zona x {x}-{x + w}, y {y}-{y + h} de {programa} («{titulo}»), {cuanto}",
                        limpia=str(base["ruta"]))
        self._zona = (v["id"], x, y, w, h, hash(self.vista))
        return True, (f"Zona x {x}-{x + w}, y {y}-{y + h} de {programa} {cuanto}"
                      + (" (dentro de la zona ampliada que tenías delante)" if z else "")
                      + (" (de una foto nueva: la de antes ya no era la de ahora)" if nueva else "")
                      + ": la tienes delante en el turno siguiente; cuéntala en `mirada`. Si das `x` e `y` en el turno "
                        "siguiente, van sobre ESA imagen ampliada.")

    async def agrandar(self) -> Tuple[bool, str]:
        """Maximiza la ventana que se maneja a la zona útil de su pantalla, sin activarla.
        Una ya abierta por el usuario, solo si él no usa la PC. Pasa por el modo de permisos.
        """
        v = self.ventana
        if not v:
            return False, ("MAXIMIZE agranda la ventana que estás manejando: elige antes una (OPEN_APP, o WINDOWS y "
                           "SWITCH_WINDOW).")
        hwnd = motor._esc_hwnd(v.get("id")) or int(v.get("hwnd") or 0)
        programa = self._programa()
        proceso = _llano(re.sub(r"\.exe$", "", str(v.get("app") or ""), flags=re.I))
        de_la_mision = proceso in self._abiertas_por_mi or v.get("id") in self._emergentes
        if not de_la_mision and self._modo not in _MODOS_SOLO_LECTURA and not await self._ausente():
            # Una ventana que ya estaba abierta antes del encargo no se agranda si el usuario la
            # está usando.
            porque = ("su PC no dijo si la está usando, y sin saberlo no se le toca" if self._presencia_sin_saber
                      else "él está usando la PC")
            return False, (f"No la agrandé: la ventana de {programa} es suya (ya estaba abierta antes de este encargo) y "
                           f"{porque}. Trabaja con ella como está.")
        permitido, motivo = await self._autorizar(programa, f"agrandar la ventana de {programa} a toda su pantalla")
        if not permitido:
            return False, f"No la agrandé: {motivo}."
        carga = {"ventana": hwnd}
        if self._de_atlas():
            carga["de_atlas"] = self._de_atlas()  # lo que retiene Atlas no es su pantalla completa
        # `_dice` devuelve {} también si la orden se perdió por el túnel: eso no es un «no».
        # Con ese corte, la respuesta dice que no se sabe si se agrandó.
        try:
            res = await self._al_ayudante("agrandar", carga, 20.0)
        except Exception as e:
            res = {"ok": False, "error": str(e)}
        dicho = motor._esc_json_del_ayudante(res)
        if not dicho and isinstance(res, dict) and res.get("por_el_camino"):
            # Tras agrandar, las medidas anteriores no valen: lo de dentro cambia de sitio.
            # Se vuelven a medir.
            self._zona, self._lienzo, self._medida_web = None, None, None
            self._por_fuera = None
            self.acciones += 1
            return False, (f"La orden de agrandar no llegó a su PC, o su respuesta no volvió ({_linea(res.get('error'), 200)}): "
                           f"no sé si la ventana de {programa} se agrandó. Mira la ventana antes de seguir (si cambió de "
                           f"tamaño, lo que había dentro cambió de sitio).")
        if not dicho:
            return False, "No la agrandé: el ayudante de su PC no contestó (o no está). Trabaja con ella como está."
        antes = dicho.get("antes") if isinstance(dicho.get("antes"), dict) else {}
        if dicho.get("ya"):
            self._apuntar_la_medida(antes)
            return True, f"La ventana de {programa} ya ocupaba toda su pantalla: no hacía falta agrandarla."
        if not dicho.get("ok"):
            porque = {"sin_ventana": "esa ventana ya no existe",
                      "minimizada": "está minimizada",
                      "pantalla_completa": ("él tiene algo a pantalla completa (un juego, un vídeo o una presentación), y "
                                            "su pantalla no se toca"),
                      "fija": "esa ventana no cambia de tamaño (un diálogo o una ventana de tamaño fijo)",
                      "no_se_dejo": "Windows no dejó cambiarle el tamaño (puede ser un programa con más permisos)",
                      "sin_monitor": "no se pudo saber en qué pantalla está"}.get(str(dicho.get("motivo") or ""),
                                                                                    "no se pudo")
            return False, f"No la agrandé: {porque}. Trabaja con ella como está."
        despues = dicho.get("despues") if isinstance(dicho.get("despues"), dict) else {}

        def medida(m) -> str:
            try:
                return f"{int(m['ancho'])}×{int(m['alto'])}"
            except (KeyError, TypeError, ValueError):
                return ""
        de_a = f" (de {medida(antes)} a {medida(despues)})" if medida(antes) and medida(despues) else ""
        foco = dicho.get("foco") if isinstance(dicho.get("foco"), dict) else {}
        robos, devueltos = int(foco.get("robos") or 0), int(foco.get("devueltos") or 0)
        como = ("sin ponerla delante ni quitarle el foco" if not robos else
                "se puso delante un instante y el foco ya volvió a él" if devueltos >= robos else
                "pero se puso delante y no pude devolverle el foco: lo que teclee puede caer ahí")
        # Lo que se dice sale de la medida posterior, no de `ok`: SetWindowPos da TRUE
        # aunque el programa limite su tamaño.
        hecho = True
        dentro = (" Lo que estaba dentro cambió de sitio: los números son los de la lista de este turno, y las `x`,`y` de "
                  "una captura de antes ya no valen.")
        if despues.get("ocupa"):
            frase = f"Ventana de {programa} agrandada a toda su pantalla{de_a}, {como}." + dentro
        elif medida(antes) and medida(antes) == medida(despues):
            hecho = False
            frase = (f"No la agrandé: la ventana de {programa} sigue midiendo {medida(despues)} ({como}); ese programa no "
                     f"se deja más grande. Trabaja con ella como está.")
        elif "ocupa" in despues:
            frase = (f"Ventana de {programa} agrandada{de_a}, {como}. No llega a ocupar toda su pantalla: ese programa no "
                     f"se deja más grande." + dentro)
        else:
            frase = f"Ventana de {programa} agrandada, {como}; no pude medir cuánto ocupa ahora." + dentro
        self._zona, self._lienzo, self._medida_web = None, None, None
        self._por_fuera = None
        self.acciones += 1
        if v.get("modo") != "web":
            await asyncio.sleep(0.35)
        frase = await self._releer_tras_actuar(hecho, frase)
        if self.visual and self.ventana and self._ve:
            await self.captura(avisar=False)        # la foto de ahora: las coordenadas van sobre ella
        # La medida solo se aplica si la ventana sigue siendo la misma: una relectura puede
        # cambiar de ventana, y la medida no debe ir a la otra.
        if (self.ventana or {}).get("id") == v.get("id"):
            self._apuntar_la_medida(despues)
        return hecho, frase

    async def cerrar(self, ventana_id: str = "") -> Tuple[bool, str]:
        """Cierra una ventana (la actual, si no se dice otra)."""
        ventana_id = str(ventana_id or (self.ventana or {}).get("id") or "").strip()
        if not motor._esc_hwnd(ventana_id):
            return False, "CLOSE_WINDOW necesita la ventana en `target` (w-123456), o tener una elegida."
        if ventana_id not in self._ventanas:
            await self.listar()
        app = str((self._ventanas.get(ventana_id) or {}).get("app_name") or "esa ventana")
        programa = re.sub(r"\.exe$", "", app, flags=re.I)
        # Cerrar una ventana que no abrió la misión pide confirmación, aunque sea en automático.
        # Las que abrió la misión se cierran sin preguntar.
        de_la_mision = _llano(programa) in self._abiertas_por_mi or ventana_id in self._emergentes
        pregunta = "" if de_la_mision else (
            f"¿Cierro la ventana de {programa}? Parece que se abrió con una acción mía, pero no lo sé seguro: si es tuya y "
            f"tiene algo sin guardar o a medias, se podría perder.\n1 · sí    2 · no" if ventana_id in self._sin_querer else
            f"¿Cierro la ventana de {programa}? No la abrí yo: si tiene algo sin guardar o a medias, se podría perder.\n"
            f"1 · sí    2 · no")
        permitido, motivo = await self._autorizar(programa, f"cerrar la ventana de {app}", critica=not de_la_mision,
                                                  pregunta=pregunta)
        if not permitido:
            return False, motivo
        dicho, _sobre = await self._motor(["close-window", "--window-id", ventana_id])
        ok, frase = self._traducir(dicho)
        if ok:
            self._sin_querer.pop(ventana_id, None)  # Al cerrarla, el DONE ya no la busca.
        if ok and self.ventana and self.ventana["id"] == ventana_id:
            vivas = {x["id"] for x in await self.listar()}
            if ventana_id not in vivas:
                self.ventana, self.vista, self.elementos = None, "", {}
            else:
                await self.ver()
        return ok, frase

    async def abrir_enlace(self, destino: str) -> Tuple[bool, str]:
        """Abre un enlace de un programa, como `spotify:track:…`, `ms-settings:display` o `mailto:`.
        """
        destino = str(destino or "").strip().strip('"')
        if re.match(r"^([A-Za-z]:[\\/]|\\\\[^\\]|~[\\/]|%[A-Za-z_()0-9]+%)", destino):
            return await self._abrir_ruta(destino)
        hallado = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]{1,40}):\S", destino)
        if not hallado or len(hallado.group(1)) < 2 or hallado.group(1).lower() in _ESQUEMAS_FUERA:
            return False, ("OPEN_LINK abre una dirección de programa (`spotify:…`, `ms-settings:…`, `mailto:…`, `https://…`) "
                           "o una RUTA completa de la PC (una carpeta o un documento: `C:\\Users\\…\\informe.docx`). Un "
                           "programa instalado se abre con OPEN_APP y su nombre.")
        permitido, motivo = await self._autorizar(self._programa() if self.ventana else hallado.group(1),
                                                  f"abrir {destino[:80]}")
        if not permitido:
            return False, motivo
        antes = self.vista
        # Abre sin quitar el teclado al usuario, como OPEN_APP. Ver `_abrir_ruta`.
        abierto = await self._dice("abrir", dict({"destino": destino, "espera": 2500}, **motor.escritorio_sin_activar()),
                                   30.0)
        if not abierto.get("ok"):
            return False, f"No se pudo abrir {destino[:80]}: {abierto.get('error') or 'la PC no contestó'}"
        await asyncio.sleep(1.2)
        pasado = await self._a_la_ventana_del_enlace(hallado.group(1), abierto)
        if self.ventana:
            if not pasado:
                await self.ver()
            if self.visual:
                await asyncio.sleep(1.5 if self.PAUSA_DE_PINTADO else 0)      # que la página de destino llegue a pintarse
                await self._mirar_si_toca()
        self.acciones += 1
        # Solo se menciona la captura si la hay: a un modelo sin visión no se le adjunta.
        return True, f"Abierto {destino[:80]}." + (
            (f" Estás en la ventana de {self._programa()}." if pasado else "")
            + ((" Tienes la captura de cómo quedó." if self._captura_para_el_modelo else "")
               if self.ventana and self.visual else
               " La ventana cambió." if self.ventana and not pasado and self.vista != antes else ""))

    async def _a_la_ventana_del_enlace(self, esquema: str, abierto: dict) -> bool:
        """Tras abrir un enlace de otro programa que el de la ventana actual, pasa a la del programa
        de su esquema (`steam://…` → Steam). Sin ventana, a la que el enlace abrió.
        """
        esquema = _llano(esquema)
        de_nombre = len(esquema) >= 4          # `ms`, `tel`… no nombran un programa
        if self.ventana and de_nombre and esquema in _llano(self.ventana.get("app")):
            return False                        # ya se está en su ventana (Spotify y `spotify:…`)
        vivas = await self.listar()
        suyas = [x for x in vivas if de_nombre and esquema in _llano(x.get("app_name"))]
        nacidas = {f"w-{int(h)}" for h in (abierto.get("nuevas") or []) if h}
        if suyas:
            elegida = next((x for x in suyas if str(x.get("title") or "").strip()), suyas[0])
        elif not self.ventana:
            elegida = next((x for x in vivas if x["id"] in nacidas), None)
        else:
            elegida = None
        if not elegida or elegida["id"] == (self.ventana or {}).get("id"):
            return False
        if suyas:
            self._apodos.setdefault(_llano(re.sub(r"\.exe$", "", str(elegida.get("app_name") or ""), flags=re.I)),
                                    esquema.capitalize())
        # Sin `recien`: reabrir por canal un programa que el enlace acaba de poner en marcha lo
        # cortaría.
        ok, _dicho = await self.elegir(elegida["id"])
        return bool(ok)

    async def _abrir_ruta(self, ruta: str) -> Tuple[bool, str]:
        """Abre una carpeta o un fichero por su ruta y pasa a su ventana. Guiones e instaladores no:
        los gestiona el agente de sistema.
        Un programa por su ruta siempre se pregunta, en cualquier modo.
        """
        # Si la ruta es de otro usuario del equipo, mira en el mismo viaje la ruta bajo la carpeta
        # personal y la sugiere («¿quisiste decir…?»).
        suya = carpeta_personal_de(getattr(self.t, "tmp", ""))
        alternativa = ruta_con_su_usuario(ruta, suya)
        hay = (await self._dice("existe", {"rutas": [ruta] + ([alternativa] if alternativa else [])}, 20.0)).get("rutas")
        dato = hay[0] if isinstance(hay, list) and hay and isinstance(hay[0], dict) else {}
        if not (dato.get("fichero") or dato.get("carpeta")):
            otra = hay[1] if alternativa and isinstance(hay, list) and len(hay) > 1 and isinstance(hay[1], dict) else {}
            if otra.get("fichero") or otra.get("carpeta"):
                return False, (f"No existe en esa PC: {ruta}. ¿Quisiste decir {otra.get('ruta') or alternativa}? Su "
                               f"carpeta personal en esta PC es {suya}: no supongas otro nombre de usuario. No se abrió "
                               f"nada; si es esa, OPEN_LINK con ella.")
            return False, (f"No existe en esa PC: {ruta}. Hace falta la ruta completa y exacta: si solo tienes el "
                           f"nombre, pregúntaselo a Atlas con CONSULTAR.")
        real = str(dato.get("ruta") or ruta)
        nombre = ntpath.basename(real.rstrip("\\/")) or real
        extension = ntpath.splitext(real)[1].lower() if dato.get("fichero") else ""
        if extension in _NO_SE_ABREN:
            return False, (f"{nombre} es un guion o un instalador: no se ejecuta desde aquí. Termina y dile a Atlas que "
                           f"ejecutarlo es trabajo de su agente de sistema.")
        if extension in _SE_PREGUNTAN:
            permitido, motivo = await self._autorizar(
                nombre, f"ejecutar {nombre}", critica=True,
                pregunta=f"¿Ejecuto {real} en tu PC? Es un programa: hará lo que él quiera con tu usuario.\n1 · sí    2 · no")
        else:
            permitido, motivo = await self._autorizar(nombre, f"abrir {real}")
        if not permitido:
            return False, motivo
        # Abre sin quitar el teclado al usuario, como OPEN_APP: la ventana queda detrás de la que
        # tenga él.
        abierto = await self._dice("abrir", dict({"destino": real, "espera": 6000}, **motor.escritorio_sin_activar()),
                                   40.0)
        if not abierto.get("ok"):
            return False, f"No se pudo abrir {real}: {abierto.get('error') or 'la PC no contestó'}"
        self.acciones += 1
        # Es la ventana que el ayudante vio nacer o, si no dio ninguna, la que se titula como lo
        # abierto. Las del Explorador no cuentan.
        nacidas = {f"w-{int(x)}" for x in (abierto.get("nuevas") or []) if x}
        titulo = _llano(ntpath.splitext(nombre)[0] if dato.get("fichero") else nombre)
        actual = (self.ventana or {}).get("id")
        for _intento in range(4):
            ventanas = await self.listar()
            hallada = next((v for v in ventanas if v["id"] in nacidas), None)
            if hallada is None and titulo:
                hallada = next((v for v in ventanas if titulo in _llano(v.get("title")) and v["id"] != actual), None)
            if hallada:
                ok, dicho = await self.elegir(hallada["id"], recien=True)
                return ok, f"Abierto {nombre}. {dicho}"
            await asyncio.sleep(0.8 if self.PAUSA_DE_PINTADO else 0)
        return True, (f"Abierto {nombre}, pero todavía no veo una ventana nueva: puede haberse abierto en una que ya "
                      f"estaba. Mira las que hay con WINDOWS.")

    async def arrastrar(self, objetivo=None, destino=None, x=None, y=None, a_x=None, a_y=None,
                        boton: str = "", mods=None, segundos=None, a_ventana=None) -> Tuple[bool, str]:
        """Arrastra de un punto a otro de la ventana. `boton` "right" usa el derecho; `mods` (Ctrl
        copia en vez de mover); `segundos`, la duración. Con `a_ventana`, un fichero del
        Explorador pasa a otra ventana por dentro.
        """
        self.__dict__["_movio"] = ""  # Lo último movido en el Explorador, para la tarjeta.
        ok, frase = await self._arrastrar(objetivo, destino, x, y, a_x, a_y, boton, mods=mods, segundos=segundos,
                                          a_ventana=a_ventana)
        if ok:
            self._mirar_al_acabar = True
        return ok, frase

    async def _arrastrar(self, objetivo=None, destino=None, x=None, y=None, a_x=None, a_y=None,
                         boton: str = "", mods=None, segundos=None, a_ventana=None) -> Tuple[bool, str]:
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida."
        if str(a_ventana or "").strip():
            return await self._del_explorador_a(str(a_ventana).strip(), objetivo, destino, boton, (x, y, a_x, a_y), mods,
                                                segundos)
        vks, bits, error = _modificadores(mods)
        if error:
            return False, error
        ms = _milisegundos(segundos, ARRASTRE_MINIMO_MS, ARRASTRE_MAXIMO_MS)
        derecho = _llano(boton) in ("right", "derecho", "derecha", "der")
        mirar = _llano(boton) in _MOVER_LA_VISTA
        if (not (derecho or mirar) and destino not in (None, "") and v["modo"] != "web"
                and motor._esc_base(v.get("app")) == "explorer"):
            # En el Explorador, mover un fichero se hace por dentro (`_mover_en_el_explorador`);
            # sin origen, se mueve lo seleccionado.
            sin_fuente = objetivo in (None, "") and _llano(boton) in _LO_SELECCIONADO
            fuente = None if sin_fuente else self._elemento(objetivo)[1] if objetivo not in (None, "") else None
            if sin_fuente or self._es_fichero_del_explorador(fuente):
                return await self._mover_aqui(fuente, destino, vks)
        por_numero = objetivo not in (None, "") and destino not in (None, "")
        puntos = [_milesima(c) for c in (x, y, a_x, a_y)]
        por_punto = all(p is not None for p in puntos)
        de_la_zona = ""
        if por_punto and not mirar:
            # Tras un zoom, los puntos van sobre la zona ampliada (ver `_punto`).
            # Mover la vista no se aplica: es relativo y quedaría corto ahí.
            desde_p, hasta_p = self._punto(puntos[0], puntos[1]), self._punto(puntos[2], puntos[3])
            puntos = [desde_p[0], desde_p[1], hasta_p[0], hasta_p[1]]
            de_la_zona = " (sobre la zona ampliada)" if desde_p[2] else ""
        if mirar:
            # Mueve la vista en movimiento relativo, como un juego que captura el ratón; no admite
            # `modificadores`. Se para si la ventana deja de estar delante.
            if vks:
                return False, ('Con `value: "look"` (mover la vista) no van `modificadores`: no se hizo nada. Repítelo '
                               "sin ellos.")
            if not por_punto:
                return False, ('Para mover la vista (`value: "look"`) da el movimiento con `x`,`y` y `to_x`,`to_y` '
                               "sobre la captura: de (500, 500) a (700, 500) es girar a la derecha.")
            if not self._con_captura():
                return False, "Para mover la vista tienes que haber mirado la ventana: SCREENSHOT primero."
            que = (f"mover la vista del punto ({puntos[0]}, {puntos[1]}) al ({puntos[2]}, {puntos[3]}){de_la_zona}"
                   + (f" en {_segundos_en_llano(ms)}" if ms else ""))
            self.visual = True
            giro = {"que": "girar", "x": puntos[0], "y": puntos[1], "a_x": puntos[2], "a_y": puntos[3], "rel": True}
            if ms:
                giro["ms"] = ms
            return await self._fisico([giro], que, f"Hecho con el ratón: {que}.", con_lienzo=True)
        de_un_elemento = ""
        if not por_numero and not por_punto:
            mezcla = self._un_extremo_de_la_lista(objetivo, destino, puntos)
            if mezcla is None:
                return False, ("DRAG necesita los dos extremos: `target` y `to_target` (dos elementos de la lista), `x`,`y` "
                               "y `to_x`,`to_y` (de 0 a 1000 sobre la captura), o uno de cada (un elemento y un punto).")
            if isinstance(mezcla, str):
                return False, mezcla
            puntos, de_un_elemento, de_la_zona = mezcla
            por_punto = True
        if por_numero:
            n1, d1, f1 = self._elemento(objetivo)
            n2, d2, f2 = self._elemento(destino)
            if d1 is None or d2 is None:
                return False, f1 or f2
            que = f"arrastrar {self._que_es(d1)} hasta {self._que_es(d2)}"
        else:
            if not self._con_captura():
                return False, ("Para arrastrar por coordenadas tienes que haber mirado la ventana: SCREENSHOT primero, "
                               "y da los puntos sobre esa imagen.")
            nota = de_un_elemento
            # El inicio se lleva dentro de la superficie solo con el izquierdo, en ventanas por lo
            # que se ve; en las de lista, solo de la mesa a la hoja.
            if not (de_un_elemento or derecho or v["modo"] == "web"):
                await self._medir_la_hoja((puntos[2], puntos[3]))
                puntos, nota = self._empezar_dentro(puntos, por_su_lista=not self._por_lo_que_se_ve())
            que = f"arrastrar del punto ({puntos[0]}, {puntos[1]}) al ({puntos[2]}, {puntos[3]}){de_la_zona}{nota}"
            self.visual = True
        if derecho:
            que += " con el botón derecho"
        if vks:
            que += f" con {modificadores_en_llano(mods)} pulsada"
        if ms:
            que += f" en {_segundos_en_llano(ms)}"
        if v["modo"] == "web":
            # Por el canal directo, Ctrl va dentro de cada evento de ratón (CDP), no en el teclado.
            permitido, motivo = await self._pedir(que)
            if not permitido:
                return False, motivo
            if por_numero:
                desde, hasta = {"el": n1}, {"el": n2}
            else:
                ancho, alto = self._medida_web or (0, 0)
                if not ancho or not alto:
                    return False, "Todavía no sé el tamaño de esa ventana: WAIT un segundo y repite."
                desde = {"x": round(puntos[0] * ancho / 1000.0), "y": round(puntos[1] * alto / 1000.0)}
                hasta = {"x": round(puntos[2] * ancho / 1000.0), "y": round(puntos[3] * alto / 1000.0)}
            return await self._accion_web(canal_web.pasos_arrastrar(desde, hasta, self._rotulo(), derecho=derecho,
                                                                    mods=bits, ms=ms or 0),
                                          f"Hecho: {que}.", self.vista, plazo_ms=15000 + (ms or 0))
        if por_numero:
            c1, c2 = self._centro(d1), self._centro(d2)
            if not c1 or not c2:
                return False, ("Alguno de esos elementos no trae su posición en la pantalla: mira la ventana con "
                               "SCREENSHOT y arrastra por coordenadas.")
            paso = {"que": "arrastrar", "x": c1[0], "y": c1[1], "a_x": c2[0], "a_y": c2[1], "_de": d1, "_a": d2}
        else:
            paso = {"que": "arrastrar", "x": puntos[0], "y": puntos[1], "a_x": puntos[2], "a_y": puntos[3], "rel": True}
        if derecho:
            # Trayecto en movimiento relativo, como la cámara de un juego que captura el ratón.
            # En un programa normal, el ayudante afina hasta el punto.
            paso.update(boton="der", suelto=True)
        # Si el usuario tiene la ventana delante, no se hace con teclas mantenidas ni con un
        # trayecto largo:
        # quedarían pulsadas en su teclado o su ratón.
        if vks:
            paso["mods"] = list(vks)
        if ms:
            paso["ms"] = ms
        no_se_hace = await self._su_teclado_un_rato(vks, True, que, raton_largo=(ms or 0) > TRAYECTO_CON_EL_DELANTE_MS)
        if no_se_hace:
            return False, no_se_hace
        return await self._fisico([paso], que, f"Hecho con el ratón: {que}.", con_lienzo=not por_numero)

    def _un_extremo_de_la_lista(self, objetivo, destino, puntos: list):
        """Arrastre entre un elemento de la lista (`target`) y las coordenadas (`x`,`y`). Devuelve
        (puntos, nota, nota de la zona): None si no es ese caso; texto si no se puede.
        """
        sin = (None, "")
        desde = (objetivo not in sin and destino in sin and puntos[0] is None and puntos[1] is None
                 and puntos[2] is not None and puntos[3] is not None)
        hasta = (destino not in sin and objetivo in sin and puntos[2] is None and puntos[3] is None
                 and puntos[0] is not None and puntos[1] is not None)
        if not (desde or hasta):
            return None
        if not self._con_captura():
            return ("Para arrastrar desde un punto o hasta uno tienes que haber mirado la ventana: SCREENSHOT primero, y da "
                    "el punto sobre esa imagen.")
        _numero, dato, fallo = self._elemento(objetivo if desde else destino)
        if dato is None:
            return fallo
        caja = self._caja_en_la_captura(dato)
        if caja is None:
            return (f"{self._que_es(dato)} no trae su sitio en la captura: da ese extremo también con `x`,`y` (de 0 a 1000 "
                    f"sobre la imagen).")
        cx, cy = (caja[0] + caja[2]) // 2, (caja[1] + caja[3]) // 2
        px, py, de_la_zona = self._punto(*(puntos[2:] if desde else puntos[:2]))
        puntos = [cx, cy, px, py] if desde else [px, py, cx, cy]
        return puntos, f" ({'desde' if desde else 'hasta'} el centro de {self._que_es(dato)})", de_la_zona

    def _empezar_dentro(self, puntos: list, por_su_lista: bool = False) -> Tuple[list, str]:
        """Si el final cae en una superficie grande (`_superficie`) y el inicio fuera, lo lleva a su
        borde. Coordenadas 0-1000.

        No se corrige si el inicio toca otro elemento o un borde suyo (TOLERANCIA_DEL_FINAL).
        """
        hallada = self._superficie((puntos[2], puntos[3]))
        if not hallada:
            return puntos, ""
        dato, superficie = hallada
        x, y, t = puntos[0], puntos[1], TOLERANCIA_DEL_FINAL
        hoja = self._hoja(dato)
        if hoja and not (hoja[0] - t <= puntos[2] <= hoja[2] + t and hoja[1] - t <= puntos[3] <= hoja[3] + t):
            hoja = None                     # el final no cae en la hoja: como si no la hubiera
        if por_su_lista:
            sx0, sy0, sx1, sy1 = superficie
            if not (hoja and sx0 <= x <= sx1 and sy0 <= y <= sy1):
                return puntos, ""           # por su lista, solo de su mesa a su hoja
            if ((x - sx0 <= t and sx0 > t) or (y - sy0 <= t and sy0 > t) or (sx1 - x <= t and sx1 < 1000 - t)
                    or (sy1 - y <= t and sy1 < 1000 - t)):
                return puntos, ""  # pegado a un borde interior, como un divisor
        x0, y0, x1, y1 = hoja or superficie
        if x0 <= x <= x1 and y0 <= y <= y1:
            return puntos, ""
        if max(x0 - x, x - x1, y0 - y, y - y1) <= t:
            return puntos, ""  # pegado a su borde (suele ser el tirador)
        for otro in (self.elementos or {}).values():
            if otro is dato or "offscreen" in [str(e) for e in (otro.get("estados") or ())]:
                continue
            caja = self._caja_en_la_captura(otro)
            if not caja or not (caja[0] <= x <= caja[2] and caja[1] <= y <= caja[3]):
                continue
            if not (caja[0] <= x0 + t and caja[1] <= y0 + t and caja[2] >= x1 - t and caja[3] >= y1 - t):
                return puntos, ""  # empieza en otro elemento (paleta, tirador): es intencionado
        m = MARGEN_DE_LA_SUPERFICIE
        nx = min(max(x, x0 + m), x1 - m) if x1 - x0 > 2 * m else (x0 + x1) // 2
        ny = min(max(y, y0 + m), y1 - m) if y1 - y0 > 2 * m else (y0 + y1) // 2
        nombre = ("la hoja donde se trabaja" if hoja else f"«{_linea(dato.get('n'), 60)}»" if str(dato.get("n") or "").strip()
                  else "la superficie de trabajo")
        return [nx, ny, puntos[2], puntos[3]], f" (el arrastre empezaba fuera de {nombre}, en ({x}, {y}): empecé en su borde)"

    # Lo que es un fichero en la lista del Explorador (iconos, lista o detalles).
    # Incluye option, que es como Windows lo expone.
    _FICHEROS_DEL_EXPLORADOR = frozenset({"listitem", "dataitem", "item", "row", "option"})
    # Extensiones de imagen que se insertan en Word, Excel o PowerPoint
    # (OFFICE `imagen`).
    _IMAGENES_PARA_OFFICE = frozenset({".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".gif", ".bmp", ".dib", ".tif", ".tiff",
                                       ".emf", ".wmf", ".webp", ".svg"})
    _NO_SE_LEE_EL_EXPLORADOR = {
        "no_la_encuentro": "Windows no me la da entre las ventanas del Explorador",
        "no_se_que_pestana": "tiene varias pestañas y no sé cuál es la que está a la vista",
        "pestanas_iguales": "tiene varias pestañas con el mismo nombre y son carpetas distintas",
        "sin_carpeta": "no está enseñando una carpeta",
        "sin_shell": "Windows no deja preguntarle (falta Shell.Application)",
    }

    async def _cambio_de_carpeta(self, donde: str) -> str:
        """Devuelve un texto que dice que no se hizo nada: la ventana cambió de carpeta después de
        leerla. Descarta lo guardado y la relee.
        """
        hwnd = (self.ventana or {}).get("hwnd")
        guardadas = self.__dict__.get("_del_explorador") or {}
        for vieja in [k for k in guardadas if k and k[0] == hwnd]:
            del guardadas[vieja]
        releida = False
        try:
            releida, _leido = await self.ver()
        except Exception:
            releida = False
        return ("La ventana del Explorador cambió de carpeta desde que la leíste"
                + (f" (ahora está en «{_linea(donde, 120)}»)" if donde else "") + ": "
                + ("ya la tienes leída de nuevo abajo; busca el fichero en esa lista y repite."
                   if releida else "mírala de nuevo (WAIT) y repite con lo que veas.")
                + " No se hizo nada.")

    def _es_fichero_del_explorador(self, dato: Optional[dict]) -> bool:
        """Indica si el elemento es un fichero o carpeta de la lista del Explorador (rol
        `_FICHEROS_DEL_EXPLORADOR`, con nombre). Barras, menús y el árbol (treeitem) no cuentan.
        """
        v = self.ventana or {}
        return bool(dato and v and v.get("modo") != "web" and motor._esc_base(v.get("app")) == "explorer"
                    and v.get("hwnd") not in self.__dict__.get("_no_son_carpetas", set())
                    and str(dato.get("rol") or "") in self._FICHEROS_DEL_EXPLORADOR and str(dato.get("n") or "").strip())

    def _no_se_hizo_en_el_explorador(self, dicho: dict, que: str) -> str:
        """Explica por qué no se hizo nada en el Explorador, según la respuesta de `explorador`."""
        error, nombre = str(dicho.get("error") or ""), _linea(dicho.get("fichero"), 80)
        nada = " No se hizo nada."
        if error == "no_esta":
            return f"No encuentro «{nombre}» en esa carpeta del Explorador: mira su lista.{nada}"
        if error == "varios":
            varios = ", ".join(str(x) for x in (dicho.get("varios") or [])[:5])
            return (f"En esa carpeta hay varios que se llaman «{nombre}» ({varios}) y con las extensiones ocultas no sé cuál "
                    f"es el de la lista: no lo elijo a ciegas. Dilo en el DONE.{nada}")
        if error == "destino_no_es_carpeta":
            return f"«{nombre or _linea(dicho.get('destino'), 80)}» no es una carpeta: solo llevo ficheros a una carpeta.{nada}"
        if error == "ya_existe":
            return (f"En «{ntpath.basename(str(dicho.get('destino') or ''))}» ya hay uno que se llama «{nombre}»: no lo piso. "
                    f"Cuéntaselo en el DONE (o cámbiale antes el nombre a uno de los dos).{nada}")
        if error == "ya_esta_ahi":
            return f"«{nombre}» ya está en esa carpeta.{nada}"
        if error == "dentro_de_si":
            return f"«{nombre}» no se puede llevar dentro de sí misma.{nada}"
        if error == "nada_seleccionado":
            return f"No hay nada seleccionado en esa ventana del Explorador: di el fichero en `target`.{nada}"
        if error == "demasiados":
            # Si hay más seleccionados que el tope (50), se dice cuántos hay en vez de
            # mover solo los primeros.
            return (f"En esa ventana del Explorador hay {_linea(dicho.get('seleccionados'), 12)} seleccionados, y muevo "
                    f"como mucho {_linea(dicho.get('tope') or 50, 12)} de una vez: selecciona menos y repite, o cuéntaselo "
                    f"en el DONE.{nada}")
        if error == "sin_comprobar":
            # Sin la carpeta ni el título leídos no se sabe dónde se seleccionaría.
            return (f"No sé en qué carpeta está ahora esa ventana del Explorador (no la pude leer): mírala de nuevo (WAIT) y "
                    f"repite.{nada}")
        if error == "sin_carpeta_de_disco":
            return f"Esa ventana del Explorador no enseña una carpeta del disco (Inicio, Este equipo, una búsqueda).{nada}"
        if error == "fallo":
            # Si al fallar ya quedó algo en el destino (`a_medias`, una copia cortada),
            # se dice. No se afirma que no se hizo nada.
            medias = str(dicho.get("a_medias") or "")
            if medias:
                return (f"No se pudo {que}: Windows dijo «{_linea(dicho.get('detalle'), 160)}». ⚠️ Quedó una copia a medias "
                        f"en «{_linea(medias, 160)}» (no la borro): cuéntaselo en el DONE. Si lo repites, ahí ya hay uno con "
                        f"ese nombre y no lo piso.")
            return f"No se pudo {que}: Windows dijo «{_linea(dicho.get('detalle'), 160)}».{nada}"
        porque =(self._NO_SE_LEE_EL_EXPLORADOR.get(error) or (f"contestó «{_linea(error, 120)}»" if error else
                                                                "no contestó"))
        return f"No pude {que} en esa ventana del Explorador: {porque}.{nada}"

    async def _seleccionar_en_el_explorador(self, dato: dict, que: str, anadir: bool) -> Optional[Tuple[bool, str]]:
        """Selecciona un fichero o carpeta de la lista del Explorador por dentro (`SelectItem`);
        None si la ventana no es una carpeta del Explorador.

        Solo actúa en la carpeta leída; con `anadir` (Ctrl) suma.
        """
        v = self.ventana or {}
        accion = f"seleccionar {que}" + (" sumándolo a lo seleccionado" if anadir else "")
        permitido, motivo = await self._pedir(accion)
        if not permitido:
            return False, motivo
        antes = self.vista
        carga: Dict[str, Any] = {"ventana": v.get("hwnd") or 0, "seleccionar": str(dato.get("n") or "").strip(),
                                 "carpeta": str(v.get("carpeta") or "")}
        if not v.get("carpeta"):
            # Sin carpeta (Inicio, Este equipo, búsquedas): se compara el título (`otra_carpeta`).
            # Sin título leído no se selecciona (`sin_comprobar`).
            carga["titulo_leido"] = str(v.get("titulo") or "")
        if anadir:
            carga["anadir"] = True
        dicho = await self._dice("explorador", carga, 30.0)
        if dicho.get("no_es_explorador"):
            self.__dict__.setdefault("_no_son_carpetas", set()).add(v.get("hwnd"))
            return None
        if not dicho:
            return False, ("No sé si quedó seleccionado: la PC no contestó a tiempo. Mira la ventana (WAIT) antes de "
                           "repetir.")
        donde = str(dicho.get("carpeta") or "") if dicho.get("de_disco") else str(dicho.get("nombre") or "")
        if dicho.get("error") == "otra_carpeta" or (not v.get("carpeta") and _otro_titulo(dicho.get("titulo"),
                                                                                           v.get("titulo"))):
            return False, await self._cambio_de_carpeta(donde)
        if not dicho.get("ok"):
            return False, self._no_se_hizo_en_el_explorador(dicho, "seleccionarlo")
        hecho = str(dicho.get("seleccionado") or "")
        marcados = {str(r).rstrip("\\/").casefold() for r in (dicho.get("seleccion") or [])}
        nombre = ntpath.basename(hecho.rstrip("\\/")) or str(dato.get("n") or "")
        # Usa `seleccionado_ok`: la lista `seleccion` se corta en 50. Sin ese campo (ayudante
        # antiguo) se usa la lista.
        comprobado = dicho.get("seleccionado_ok")
        esta = comprobado if isinstance(comprobado, bool) else hecho.rstrip("\\/").casefold() in marcados
        if not hecho or not esta:
            return await self._tras_actuar(False, (f"Pedí seleccionar «{nombre}», pero el Explorador no lo da por "
                                                   f"seleccionado: mira la ventana antes de seguir."), antes)
        self.__dict__["_selecciono"] = True  # marca la tarjeta como «Seleccionó» (`agente._etiqueta`)
        total = int(dicho.get("seleccionados") or len(marcados))
        frase = (f"Seleccioné «{nombre}» sin abrirlo" + (f" (sumado a lo que ya estaba: {total} seleccionados)"
                                                          if anadir and total > 1 else "")
                 + ". Comprobado: el Explorador lo da por seleccionado. Para abrirlo, DOUBLE_CLICK.")
        return await self._tras_actuar(True, frase, antes)

    async def _mover_aqui(self, fuente: Optional[dict], destino, vks: list) -> Tuple[bool, str]:
        """Arrastra a una carpeta de la misma lista un fichero, o lo seleccionado si `fuente` es
        None; con Ctrl copia. Ver `_mover_en_el_explorador`.
        """
        nada = " No se hizo nada."
        if vks not in ([], [0x11]):
            return False, ("En el Explorador, DRAG mueve un fichero a una carpeta, y con `modificadores: ctrl` lo copia; con "
                           "Mayús o Alt no se hace." + nada)
        _numero, hasta, fallo = self._elemento(destino)
        if hasta is None:
            return False, fallo
        if not self._es_fichero_del_explorador(hasta):
            return False, (f"{self._que_es(hasta)} no es una carpeta de la lista del Explorador: para mover un fichero, "
                           f"`to_target` es una carpeta de esa lista. Si la carpeta está en otro sitio, ábrela en otra ventana "
                           f"(OPEN_LINK con su ruta) y arrastra con `to_window`." + nada)
        de = str(fuente.get("n") or "").strip() if fuente else None
        return await self._mover_en_el_explorador(de, str(hasta.get("n") or "").strip(), "", bool(vks),
                                                  f"«{_linea(hasta.get('n'), 60)}»")

    async def _mover_en_el_explorador(self, de: Optional[str], a_nombre: str, a_ruta: str, copiar: bool,
                                      donde_va: str) -> Tuple[bool, str]:
        """Mueve un fichero a una carpeta de la misma lista (`a_nombre`) o a la de otra ventana
        (`a_ruta`); con `copiar` (Ctrl) copia.

        Nunca pisa un fichero con el mismo nombre: no se hace y se dice.
        """
        v = self.ventana or {}
        nada = " No se hizo nada."
        lo = f"«{_linea(de, 60)}»" if de else "lo seleccionado"
        accion = f"{'copiar' if copiar else 'mover'} {lo} a {donde_va}"
        if not v.get("carpeta"):
            return False, ("Esa ventana del Explorador no enseña una carpeta del disco (Inicio, Este equipo, una búsqueda): "
                           "de ahí no muevo nada. Ábrela en su carpeta (OPEN_LINK con su ruta) y repite." + nada)
        permitido, motivo = await self._pedir(accion)
        if not permitido:
            return False, motivo
        antes = self.vista
        mover: Dict[str, Any] = {"copiar": bool(copiar)}
        if de:
            mover["nombres"] = [de]
        else:
            mover["seleccion"] = True
        mover.update({"a_ruta": a_ruta} if a_ruta else {"a_nombre": a_nombre})
        # Plazo de espera largo: una copia grande puede tardar.
        dicho = await self._dice("explorador", {"ventana": v.get("hwnd") or 0, "carpeta": str(v["carpeta"]),
                                                "mover": mover}, 120.0)
        if not dicho:
            return await self._tras_actuar(False, (f"No sé si se pudo {accion}: la PC no contestó a tiempo. Mira la lista "
                                                   f"(ya releída) antes de repetir nada."), antes)
        if dicho.get("no_es_explorador"):
            return False, "Esa ventana es de explorer.exe pero no es una carpeta: de ahí no se mueve nada." + nada
        if dicho.get("error") == "otra_carpeta":
            return False, await self._cambio_de_carpeta(str(dicho.get("carpeta") or "") if dicho.get("de_disco")
                                                       else str(dicho.get("nombre") or ""))
        movidos = [m for m in (dicho.get("movidos") or []) if isinstance(m, dict)]
        if not dicho.get("ok") and not movidos:
            return False, self._no_se_hizo_en_el_explorador(dicho, accion)
        if not movidos:
            return await self._tras_actuar(False, (f"No sé si se pudo {accion}: la PC no dijo qué movió. Mira la lista "
                                                   f"(ya releída) antes de repetir nada."), antes)
        origen =ntpath.basename(str(v.get("carpeta") or "").rstrip("\\/")) or "su carpeta"
        hasta = ntpath.basename(str(dicho.get("destino") or a_ruta or "").rstrip("\\/")) or a_nombre or "esa carpeta"
        bien, mal = [], []
        for m in movidos:
            nombre = ntpath.basename(str(m.get("de") or "").rstrip("\\/"))
            if m.get("llego") and (copiar or not m.get("sigue_en_origen")):
                bien.append(f"«{nombre}»")
            else:
                mal.append(f"«{nombre}» " + (f"no aparece en «{hasta}»" if not m.get("llego") else f"sigue también en «{origen}»"))
        partes = []
        if bien:
            esta = "está" if len(bien) == 1 else "están"
            partes.append(f"Sin ratón: {'copiado' if copiar else 'movido'} {', '.join(bien[:5])}"
                          + (f" y {len(bien) - 5} más" if len(bien) > 5 else "") + f" a «{hasta}»: "
                          + (f"ya {esta} allí y el original sigue en «{origen}»" if copiar
                             else f"ya {esta} dentro y no queda en «{origen}»") + " (comprobado en las dos carpetas).")
            self.__dict__["_movio"] = (f"{'Copió' if copiar else 'Movió'} {bien[0]}" + (" y más" if len(bien) > 1 else "")
                                       + f" a «{_linea(hasta, 40)}»")
        if mal:
            partes.append("⚠️ Al mirarlo después: " + "; ".join(mal) + ".")
        # Con lo seleccionado (`de` None) cuenta lo que había (`seleccionados`); si se movieron
        # menos, el resto sigue en el origen.
        faltan = 0
        if de is None and dicho.get("ok"):
            try:
                faltan = max(0, int(dicho.get("seleccionados") or 0) - len(movidos))
            except (TypeError, ValueError):
                faltan = 0
        if faltan:
            partes.append(f"⚠️ Había {len(movidos) + faltan} seleccionados y {'copié' if copiar else 'moví'} {len(movidos)}: "
                          f"{faltan} {'sigue' if faltan == 1 else 'siguen'} en «{origen}» sin "
                          f"{'copiar' if copiar else 'mover'}.")
        # Los accesos de Windows a otras carpetas (uniones, como «Mi música» dentro
        # de Documentos) no se copian: no son carpetas de verdad.
        saltados = [f"«{_linea(s, 60)}»" for m in movidos for s in (m.get("saltados") or [])]
        if saltados:
            partes.append(f"No copié {', '.join(saltados[:5])}" + (f" ni {len(saltados) - 5} más" if len(saltados) > 5 else "")
                          + ": son accesos de Windows a otras carpetas, no carpetas de verdad.")
        if not dicho.get("ok"):
            medias = str(dicho.get("a_medias") or "")
            partes.append(f"⚠️ Con «{_linea(dicho.get('fichero'), 80)}» se paró: {_linea(dicho.get('detalle'), 160)}."
                          + (f" De ese quedó una copia a medias en «{_linea(medias, 160)}» (no la borro): cuéntaselo en el "
                             f"DONE." if medias else "") + " Lo de detrás no se hizo.")
        return await self._tras_actuar(bool(bien) and not mal and not faltan and bool(dicho.get("ok")), " ".join(partes),
                                       antes)

    async def _rutas_del_explorador(self, nombres=None, seleccion: bool = False) -> Tuple[list, str]:
        """Rutas de lo que hay en la ventana del Explorador: las de `nombres` (tal como salen en su
        lista) o lo seleccionado.

        Siempre con lectura nueva. Si no se sabe con seguridad, devuelve `([], por qué no)`.
        """
        v = self.ventana or {}
        carga: Dict[str, Any] = {"ventana": v.get("hwnd") or 0}
        if nombres:
            carga["nombres"] = [str(n) for n in nombres][:20]
        dicho = await self._dice("explorador", carga, 30.0)
        consulta = " Si no está en ninguna otra ventana, CONSULTAR su ruta: no la inventes."
        if dicho.get("no_es_explorador"):
            return [], ("Esa ventana es de explorer.exe pero no es una carpeta (la barra de tareas o el escritorio): de ahí no "
                        "se lleva ningún fichero." + consulta)
        if not dicho.get("ok"):
            error = str(dicho.get("error") or "")
            porque = (self._NO_SE_LEE_EL_EXPLORADOR.get(error) or (f"contestó «{_linea(error, 120)}»" if error else
                                                                    "no contestó"))
            return [], f"No pude saber qué hay en esa ventana del Explorador: {porque}." + consulta
        donde = str(dicho.get("carpeta") or "") if dicho.get("de_disco") else str(dicho.get("nombre") or "esa carpeta")
        # Comprueba que la ventana sigue con el título y la carpeta leídos; si no, relee. Así no se
        # busca en una carpeta que el modelo no vio.
        ahora, leida = (str(dicho.get("carpeta") or "") if dicho.get("de_disco") else ""), str(v.get("carpeta") or "")
        if (_otro_titulo(dicho.get("titulo"), v.get("titulo"))
                or _otro_titulo(ahora.rstrip("\\/"), leida.rstrip("\\/"))):
            return [], await self._cambio_de_carpeta(donde)
        if seleccion:
            rutas = [str(r) for r in (dicho.get("seleccion") or []) if str(r).strip()]
            if not rutas:
                return [], (f"No hay nada seleccionado en esa ventana del Explorador ({donde}): di el fichero en `target` "
                            f"(su número en la lista o su nombre).")
            return rutas, ""
        rutas = []
        for hallada in dicho.get("rutas") or []:
            hallada = hallada if isinstance(hallada, dict) else {}
            nombre = str(hallada.get("nombre") or "")
            suyas = [str(r) for r in (hallada.get("rutas") or []) if str(r).strip()]
            if not suyas:
                return [], (f"No encuentro «{_linea(nombre, 80)}» en esa carpeta del Explorador ({donde})"
                            + (" (es muy grande: solo miré los 5.000 primeros)" if dicho.get("sin_mirar_todo") else "")
                            + ": mira la lista de la ventana." + consulta)
            if len(suyas) > 1:
                return [], (f"En esa carpeta hay varios que se llaman «{_linea(nombre, 80)}»: "
                            + ", ".join(ntpath.basename(r) for r in suyas[:5])
                            + ". Di cuál con su ruta entera (esa carpeta y su nombre, con su extensión): en la ventana de "
                              "destino, OFFICE `imagen` o DROP_FILE.")
            rutas.append(suyas[0])
        if not rutas or (nombres and len(rutas) != len(nombres)):
            return [], "No pude saber la ruta de ese fichero en el Explorador." + consulta
        return rutas, ""

    async def _a_otra_carpeta(self, a_ventana: str, objetivo, destino, valor, puntos: tuple, mods,
                              segundos) -> Tuple[bool, str]:
        """Mueve lo de esta lista (o lo seleccionado) a la carpeta de otra ventana del Explorador;
        con Ctrl copia.

        `to_target` no se admite: es un número de una lista que el modelo no vio.
        """
        v = self.ventana
        nada = " No se hizo nada."
        if a_ventana == v["id"]:
            return False, ("Esa es la misma ventana del Explorador: para moverlo a una carpeta de su lista, DRAG con "
                           "`to_target` (la carpeta) y sin `to_window`." + nada)
        seleccion = _llano(valor) in _LO_SELECCIONADO
        vks, _bits, error = _modificadores(mods)
        if (error or vks not in ([], [0x11]) or destino not in (None, "") or segundos not in (None, "")
                or any(p not in (None, "") for p in puntos) or (_llano(valor) and not seleccion)
                or (seleccion and objetivo not in (None, "")) or (not seleccion and objetivo in (None, ""))):
            return False, ('Hacia otra ventana del Explorador se lleva un fichero de esta lista (su número o su nombre en '
                           '`target`, o `value: "seleccion"`) a la carpeta que enseña esa ventana; con `modificadores: ctrl`, '
                           'se copia. Sin `to_target`, `x`,`y` ni `seconds`.' + nada)
        dato = None
        if not seleccion:
            _numero, dato, fallo = self._elemento(objetivo)
            if dato is None:
                return False, fallo
            if not self._es_fichero_del_explorador(dato):
                return False, f"{self._que_es(dato)} no es un fichero de la lista del Explorador." + nada
        otra = await self._dice("explorador", {"ventana": motor._esc_hwnd(a_ventana)}, 30.0)
        # Antes de mover, la otra ventana debe tener el título de la lista, para no soltar el
        # fichero en una carpeta que nadie eligió.
        vista = (self._ventanas.get(a_ventana) or self._emergentes.get(a_ventana) or {}).get("title")
        if otra.get("ok") and _otro_titulo(otra.get("titulo"), vista):
            return False, (f"Esa ventana del Explorador cambió de carpeta desde que la viste (ahora «"
                           f"{_linea(otra.get('titulo'), 80)}»): mira WINDOWS y repite." + nada)
        carpeta = str(otra.get("carpeta") or "").strip() if otra.get("ok") and otra.get("de_disco") else ""
        if not carpeta:
            return False, ("No sé a qué carpeta del disco lleva esa otra ventana del Explorador (Inicio, Este equipo o una "
                           "búsqueda no valen): ábrela en su carpeta (OPEN_LINK con su ruta) y repite." + nada)
        return await self._mover_en_el_explorador(
            None if seleccion else str(dato.get("n") or "").strip(), "", carpeta, bool(vks),
            f"«{ntpath.basename(carpeta.rstrip(chr(92) + '/')) or carpeta}» (la carpeta de la otra ventana del Explorador)")

    async def _del_explorador_a(self, a_ventana: str, objetivo, destino, valor, puntos: tuple, mods,
                                segundos) -> Tuple[bool, str]:
        """DRAG con `to_window`: DEL EXPLORADOR A WORD O A UN CHAT, POR DENTRO.

        «Pon en mi Word la foto que tengo abierta en el Explorador» pedía su ruta (CONSULTAR) o su ratón: DRAG solo arrastra
        dentro de UNA ventana. Lo que pedía su ejemplo ya tenía camino por dentro (OFFICE `imagen`; soltar en la
        página de un programa de canal directo); faltaba saber la ruta. Así:
        1. El origen tiene que ser una carpeta del Explorador, y lo que se lleva, un fichero de su lista (`objetivo`) o lo
           que él tiene seleccionado (`valor` «seleccion»). Las rutas salen del propio Explorador (`_rutas_del_explorador`,
           que se niega si la ventana ya no está en la carpeta que se leyó) y se comprueban (`existe`): una carpeta no se
           lleva.
        2. El destino se mira ANTES de pasar a él: a otra ventana del Explorador se mueve (o se copia, con Ctrl) a la
           carpeta que enseña, sin pasar a ella (`_a_otra_carpeta`), y a Word, Excel o PowerPoint solo una imagen; lo demás (un .pdf) no se decide solo. `destino`
           (`to_target`) solo vale en Excel (la celda) y en PowerPoint (el número de la diapositiva): hacia otro programa
           sería un número de una lista que el modelo aún no ha visto, sin el emparejamiento de `_resolver` (en uno clásico,
           un clic de verdad en lo que lleve ese número), y se niega. Lo que se niega
           no deja hecho nada, ni el cambio de ventana.
        3. Se pasa al destino (`elegir`). Office: OFFICE `imagen` con su ruta, por dentro y sin su ratón (en Word donde está
           su cursor; en Excel en la celda de `destino`, si la hay; en PowerPoint en la diapositiva a la vista, o en la de
           `destino`). Otro programa: `soltar_fichero`. En uno de canal directo, por dentro, dentro de su página; en uno
           clásico NO es por dentro: es el pegado de DROP_FILE, que pone su ventana delante y usa su portapapeles y su
           teclado (Ctrl+V), con permiso si el modo lo pide; y el resultado lo dice.

        Nada de arrastre de verdad entre ventanas: eso queda para después de la prueba en vivo."""
        v = self.ventana
        nada = " No se hizo nada."
        if v["modo"] == "web" or motor._esc_base(v.get("app")) != "explorer":
            return False, ("Entre ventanas solo se lleva un fichero del Explorador; para lo demás, COPY y PASTE con "
                           "`to_window`." + nada)
        seleccion = _llano(valor) in _LO_SELECCIONADO
        # Si el destino es otra ventana del Explorador, se trata antes que lo demás:
        # ahí Ctrl sí hace una copia.
        conocida = self._ventanas.get(a_ventana) or self._emergentes.get(a_ventana)
        if a_ventana == v["id"] or (conocida is not None
                                    and motor._esc_base(str(conocida.get("app_name") or "")) == "explorer"):
            return await self._a_otra_carpeta(a_ventana, objetivo, destino, valor, puntos, mods, segundos)
        como = ('Con `to_window` lo que se lleva es un fichero de la lista del Explorador: su número o su nombre en `target`, '
                'o `value: "seleccion"` para lo que él tenga seleccionado; sin `x`,`y`, `modificadores` ni `seconds`.')
        if ((_llano(valor) and not seleccion) or (seleccion and objetivo not in (None, "")) or mods not in (None, "")
                or segundos not in (None, "") or any(p not in (None, "") for p in puntos)
                or (not seleccion and objetivo in (None, ""))):
            return False, como + nada
        # El destino, sin pasar todavía a él.
        if a_ventana not in self._ventanas and a_ventana not in self._emergentes:
            await self.listar()
        suya = self._ventanas.get(a_ventana) or self._emergentes.get(a_ventana)
        if suya is None:
            return False, f"No hay ninguna ventana {a_ventana}: mira las que hay con WINDOWS." + nada
        app = str(suya.get("app_name") or "")
        if a_ventana == v["id"] or motor._esc_base(app) == "explorer":
            return await self._a_otra_carpeta(a_ventana, objetivo, destino, valor, puntos, mods, segundos)
        programa = oficina.programa_de(app)
        celda, diapositiva = str(destino if destino is not None else "").strip(), 0
        if programa == "excel" and celda and not re.fullmatch(r"(?:[^!]{1,60}!)?\$?[A-Za-z]{1,3}\$?\d{1,7}", celda):
            return False, ("En Excel, `to_target` es la celda donde va la esquina de la imagen («B4» o «Hoja1!B4»); sin él, "
                           "va junto a sus datos." + nada)
        if programa == "powerpoint" and celda:
            if not celda.isdigit() or int(celda) < 1:
                return False, ("En PowerPoint, `to_target` es el número de la diapositiva; sin él, va en la que tiene a la "
                               "vista." + nada)
            diapositiva = int(celda)
        if celda and not programa:
            # Fuera de Office, `to_target` no se admite: el número de la lista no se puede resolver
            # aquí.
            destino_llano = re.sub(r"\.exe$", "", app, flags=re.IGNORECASE) or "esa ventana"
            return False, (f"Hacia {destino_llano}, `to_target` no va con `to_window` (solo en Excel, la celda, y en "
                           f"PowerPoint, el número de la diapositiva): sería un número de una lista que todavía no has "
                           f"visto. Repite sin él, o pasa antes a esa ventana y suéltalo allí con DROP_FILE y `target`."
                           + nada)
        if seleccion:
            rutas, fallo = await self._rutas_del_explorador(seleccion=True)
        else:
            _numero, dato, fallo = self._elemento(objetivo)
            if dato is None:
                return False, fallo
            if str(dato.get("rol") or "") not in self._FICHEROS_DEL_EXPLORADOR or not str(dato.get("n") or "").strip():
                return False, (f"{self._que_es(dato)} no es un fichero de la lista del Explorador. " + como + nada)
            rutas, fallo = await self._rutas_del_explorador(nombres=[str(dato["n"]).strip()])
        if fallo:
            return False, fallo
        hay = (await self._dice("existe", {"rutas": rutas}, 20.0)).get("rutas")
        if not isinstance(hay, list) or len(hay) != len(rutas) or not all(isinstance(h, dict) for h in hay):
            return False, "No pude comprobar esos ficheros en la PC: repite, o dilo en el DONE."
        carpetas = [str(h.get("ruta")) for h in hay if h.get("carpeta")]
        if carpetas:
            return False, (f"«{ntpath.basename(carpetas[0].rstrip(chr(92) + '/'))}» es una carpeta: entre ventanas solo se "
                           f"llevan ficheros (mover o copiar carpetas es del agente de sistema)." + nada)
        faltan = [str(h.get("ruta")) for h in hay if not h.get("fichero")]
        if faltan:
            return False, ("No existe en esa PC como fichero: " + "; ".join(faltan[:3]) + " (lo de Inicio o de una búsqueda "
                           "puede no ser un fichero de verdad: ábrelo en su carpeta)." + nada)
        reales = [str(h["ruta"]) for h in hay]
        lo = (", ".join(f"«{ntpath.basename(r)}» ({r})" for r in reales[:3])
              + (f" y {len(reales) - 3} más" if len(reales) > 3 else ""))
        if programa:
            otros = [r for r in reales if ntpath.splitext(r)[1].lower() not in self._IMAGENES_PARA_OFFICE]
            if otros:
                extension = ntpath.splitext(otros[0])[1].lower()
                return False, (f"«{ntpath.basename(otros[0])}» ({otros[0]}) "
                               + (f"es un {extension}" if extension else "no tiene extensión")
                               + f": a {oficina.NOMBRES[programa]} solo llevo yo una imagen. Según el encargo, ábrelo "
                                 f"(OFFICE abrir), trae su contenido (COPY y PASTE) o adjúntalo (DROP_FILE)." + nada)
        ok, dicho = await self.elegir(a_ventana)
        if not ok:
            return False, f"No pude pasar a esa ventana: {dicho}" + nada
        if programa:
            ops = []
            for r in reales:
                op = {"op": "imagen", "ruta": r}
                if programa == "word":
                    op["donde"] = "cursor"
                elif programa == "excel" and celda:
                    op["celda"] = celda
                elif programa == "powerpoint" and diapositiva:
                    op["diapositiva"] = diapositiva
                ops.append(op)
            hecho, frase = await self.oficina(ops, programa)
            nombre = oficina.NOMBRES[programa]
            if not hecho:
                return False, f"{lo}: no se pudo poner en {nombre}. {frase}"
            nota = (" (En Word va donde está su cursor: para otro sitio, OFFICE `imagen` con `tras` y esa ruta.)"
                    if programa == "word" and celda else "")
            return True, f"Sin ratón: {lo} puesto en {nombre} con OFFICE imagen. {frase}{nota}"
        hecho, frase = await self.soltar_fichero("|".join(reales), None)
        if not hecho:
            return False, f"{lo}: {frase}"
        if (self.ventana or {}).get("modo") == "web":
            return True, f"Sin ratón: {lo} soltado en {self._programa()}, dentro de su página. {frase}"
        return True, (f"{lo}: {frase} (No fue por dentro: para pegarlo se puso su ventana delante y se usaron su "
                      f"portapapeles y su teclado, Ctrl+V.)")

    async def soltar_fichero(self, rutas, objetivo=None) -> Tuple[bool, str]:
        """Deja ficheros de la PC en la ventana (adjuntar, subir, abrir).

        En canal directo se suelta en su página o selector, sin tocar el foco. En uno clásico se
        pega con Ctrl+V (usa portapapeles y teclado).
        """
        ok, frase = await self._soltar_fichero(rutas, objetivo)
        if ok:
            self._mirar_al_acabar = True
        return ok, frase

    async def _soltar_fichero(self, rutas, objetivo=None) -> Tuple[bool, str]:
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida: abre antes el programa donde hay que soltarlo."
        lista = [r.strip().strip('"') for r in re.split(r"[|\n]+", str(rutas or "")) if r.strip().strip('"')]
        if not lista or len(lista) > 20:
            return False, "DROP_FILE necesita en `value` la ruta completa del fichero (varias, separadas por |)."
        hay = (await self._dice("existe", {"rutas": lista}, 20.0)).get("rutas")
        if not isinstance(hay, list) or len(hay) != len(lista):
            return False, "No pude comprobar esos ficheros en la PC: repite, o dilo en el DONE."
        faltan = [str(h.get("ruta")) for h in hay if not (h.get("fichero") or h.get("carpeta"))]
        if faltan:
            return False, ("No existe en esa PC: " + "; ".join(faltan[:4]) + ". Hace falta la ruta completa y exacta: "
                           "si solo tienes el nombre, pregúntaselo a Atlas con CONSULTAR.")
        reales = [str(h["ruta"]) for h in hay]
        nombres = ", ".join(ntpath.basename(r.rstrip("\\/")) for r in reales[:3]) + ("…" if len(reales) > 3 else "")
        numero, dato = None, None
        if objetivo not in (None, ""):
            numero, dato, fallo = self._elemento(objetivo)
            if dato is None:
                return False, fallo
        donde = f" sobre {self._que_es(dato)}" if dato else ""
        que = f"soltar {nombres} en {self._programa()}{donde}"
        comprueba = " Comprueba en la ventana que el programa lo recibió."
        if v["modo"] == "web":
            permitido, motivo = await self._pedir(que)
            if not permitido:
                return False, motivo
            return await self._accion_web(canal_web.pasos_soltar_ficheros(reales, numero, self._rotulo()),
                                          f"Hecho: {que}." + comprueba, self.vista, 25000)
        pasos = []
        centro = self._centro(dato) if dato is not None else None
        if centro:
            pasos += [{"que": "clic", "x": centro[0], "y": centro[1], "_de": dato}, {"que": "espera", "ms": 150}]
        pasos.append({"que": "pegar", "ficheros": reales, "ms": 900})
        return await self._fisico(pasos, que, f"Hecho: {nombres} copiado y pegado en {self._programa()}{donde}." + comprueba)

    async def _clic_de_oficina(self, objetivo) -> bool:
        """Pulsa un control de la portada de OFFICE, como «Libro en blanco». No se relee tras el
        clic: la orden hace su propia lectura.
        """
        self._por_fuera = None  # Se limpia aquí, sin depender de `_tras_actuar`.
        self._clic_del_sistema = True
        # La narración de la flecha es la de este clic, no la de la orden de OFFICE que lo lanza.
        narracion, nombre = getattr(self, "narracion", ""), (self.elementos.get(objetivo) or {}).get("n")
        self.narracion = frase_en_curso(f"Pulsando «{_linea(nombre, 40)}»") if nombre else ""
        try:
            pulsado, _dicho = await self.clic(objetivo)
        finally:
            self._clic_del_sistema = False
            self.narracion = narracion
        return pulsado

    async def oficina(self, operaciones, programa: str = "") -> Tuple[bool, str]:
        """Aplica una lista de operaciones al documento de Word, Excel o PowerPoint, por dentro."""
        from core import documentos
        self.office_cambio = False  # Lo fija esta orden, no la anterior.
        self.ultimo_fallo_de_office = ""  # Lo lee PASTE (`_puede_ir_lo_copiado`).
        v = self.ventana
        pedido = oficina.programa_de(programa)
        actual = oficina.programa_de((v or {}).get("app")) if v and v["modo"] != "web" else ""
        if pedido and pedido != actual:
            proceso = {"excel": "excel", "word": "winword", "powerpoint": "powerpnt"}[pedido]
            hallada = self._buscar(await self.listar(vale_reciente=True), proceso)
            if not hallada:
                return False, (f"{oficina.NOMBRES[pedido]} no está abierto en esa PC: ábrelo con OPEN_APP y repite (si "
                               f"lo que quieres es un documento nuevo, empieza las operaciones con `nuevo`).")
            ok, dicho = await self.elegir(hallada["id"])
            if not ok:
                return False, dicho
            v, actual = self.ventana, pedido
        if not actual:
            return False, ("OFFICE trabaja sobre Word, Excel o PowerPoint: abre el programa con OPEN_APP (o pasa a su "
                           "ventana con SWITCH_WINDOW) y repite.")
        operaciones = self._con_sus_rutas(operaciones)
        if oficina.hace_falta_cargar_disenos(operaciones):
            # Los diseños se cargan en un hilo aparte: el generador de Word tarda en importar
            # python-docx y este bucle atiende la conversación.
            await asyncio.to_thread(oficina.disenos_de_atlas)
        ops, fallo = oficina.normalizar(actual, operaciones)
        if fallo:
            return False, fallo
        # La `fotos` de Excel pide permiso (`oficina.pide_permiso`):
        # le cambia un momento su página. La de Word y la de PowerPoint solo exportan una copia.
        if oficina.pide_permiso(actual, ops):
            permitido, motivo = await self._pedir(oficina.describir(actual, ops))
            if not permitido:
                return False, motivo
        # Con la portada de Word a la vista, `nuevo` iría detrás: se pulsa «Documento en blanco» y
        # se quita `nuevo`.
        portada_pulsada = creado_al_abrir = False
        # Si se abrió con un documento en blanco (`_abrir_office_en_blanco`), el primer `nuevo` es
        # ese documento; vale mientras la ventana esté intacta.
        intacto = v.get("hwnd") in getattr(self, "_en_blanco_al_abrir", ())
        if intacto:
            self._en_blanco_al_abrir.discard(v.get("hwnd"))
        if intacto and ops and ops[0].get("op") == "nuevo":
            ops = ops[1:]
            portada_pulsada = creado_al_abrir = True
            if not ops:
                self.acciones += 1
                await self.ver()
                return True, (f"Documento en blanco listo: {oficina.NOMBRES[actual]} se abrió ya con él.")
        elif ops and ops[0].get("op") == "nuevo":
            portada = next((n for n, d in self.elementos.items() if _llano(d.get("n")) in oficina.EN_BLANCO), None)
            if portada is not None:
                pulsado = await self._clic_de_oficina(portada)
                if pulsado:
                    portada_pulsada = True
                    await asyncio.sleep(1.2 if self.PAUSA_DE_PINTADO else 0)
                    ops = ops[1:]
                    v = self.ventana or v
                    if not ops:
                        self.acciones += 1
                        await self.ver()
                        return True, (f"Documento en blanco creado desde la pantalla de inicio de "
                                      f"{oficina.NOMBRES[actual]}.")
        antes = self.vista
        # Si la misión abrió el programa, una celda en edición es una tecla perdida,
        # no una escritura del usuario: el ayudante puede cancelarla.
        mio = _llano(re.sub(r"\.exe$", "", str(v.get("app") or ""), flags=re.I)) in self._abiertas_por_mi
        # `paginas` no va al ayudante: se eligen aquí. Él exporta hasta `ultima_pagina`: todas
        # pueden pasar del plazo de la orden.
        pdf_en_la_pc, paginas = "", []
        for o in ops:
            if o.get("op") in oficina.SACAN_FOTOS:
                pdf_en_la_pc = self.t.temporal(f"atlas_fotos_{int(time.time() * 1000)}.pdf")
                o["ruta"] = pdf_en_la_pc
                paginas = list(o.get("paginas") or [])
                o["ultima_pagina"] = max(paginas) if paginas else documentos.MAX_PAGINAS_EN_MINIATURAS
        carga = {"programa": actual, "ventana": v["hwnd"], "operaciones": ops, "soltar_edicion": mio}
        if VIGIA_EN_OFFICE:
            carga["vigilar"] = True
        # La vista de Excel es del usuario: solo se lleva la hoja hasta lo escrito si sigue donde
        # la dejó la orden anterior (`VistaSuya` en oficina.py).
        vistas = self.__dict__.setdefault("_vistas_de_excel", {})
        if actual == "excel" and isinstance(vistas.get(v["hwnd"]), dict):
            carga["vista"] = dict(vistas[v["hwnd"]])
        self._narrar_en(carga, actual, ops, v)
        try:
            (dicho, espera, res), _puntero = await asyncio.gather(self._a_office(carga, mio),
                                                                  self._senalar_el_documento(actual, ops))
        except Exception as e:
            res, espera = {"ok": False, "error": str(e)}, ""
            dicho = motor._esc_json_del_ayudante(res)
        await self._tras_el_vigia_de_office(dicho, actual)
        en_blanco_nuevo = False
        if dicho.get("error") == "arrancando" and not dicho.get("hechos"):
            # Recién abierto, el programa muestra su pantalla de inicio, que no se localiza por
            # dentro; si ahí aparece «Libro en blanco», se pulsa y se repite.
            en_blanco = next((n for n, d in self.elementos.items() if _llano(d.get("n")) in oficina.EN_BLANCO), None)
            if en_blanco is not None:
                pulsado = await self._clic_de_oficina(en_blanco)
                if pulsado:
                    en_blanco_nuevo = True  # documento creado en esta misión, para el revisor de diseño
                    await asyncio.sleep(1.2 if self.PAUSA_DE_PINTADO else 0)
                    if ops and ops[0].get("op") == "nuevo":
                        ops = ops[1:]          # el documento en blanco ya está: no se crea otro
                    v = self.ventana or v
                    carga = dict(carga, ventana=v["hwnd"], operaciones=ops)
                    self._narrar_en(carga, actual, ops, v)
                    try:
                        res = await self.t.ayuda("oficina", carga, 150.0)
                    except Exception as e:
                        res = {"ok": False, "error": str(e)}
                    dicho = motor._esc_json_del_ayudante(res)
                    await self._tras_el_vigia_de_office(dicho, actual)
        if not dicho and isinstance(res, dict) and res.get("no_hay"):
            return False, ("En esa PC no pude preparar el ayudante de Office"
                           + (f" ({_linea(res.get('error'), 200)})" if res.get("error") else "")
                           + ": sin él no se puede escribir en el documento. Dilo en el DONE.")
        if not dicho and isinstance(res, dict) and res.get("por_el_camino"):
            # Un corte no es «sin ayudante»: la orden pudo llegar y el ayudante seguir ahí. Mirar
            # antes de repetir.
            self._por_fuera = None
            return False, (f"La orden no llegó a su PC, o su respuesta no volvió ({_linea(res.get('error'), 200)}): "
                           f"no sé si {oficina.NOMBRES.get(actual, 'Office')} llegó a cambiar. Mira el documento antes "
                           f"de repetir nada.")
        ok, texto, estado = oficina.redactar(actual, ops, dicho)
        texto += espera
        if not ok:
            self._por_fuera = None  # Puede haber cambios: se lee el documento.
        if not ok and isinstance(dicho, dict):
            self.ultimo_fallo_de_office = str(dicho.get("error") or "")
        # Las rutas salen de las frases de salida de OFFICE, sin tocar el ayudante. Solo rutas de
        # disco: las https de la nube van en `guardados_en_la_nube`.
        guardados = self.__dict__.setdefault("guardados", [])
        en_la_nube = self.__dict__.setdefault("guardados_en_la_nube", [])
        for hecho in (dicho.get("hechos") or []) if isinstance(dicho, dict) else []:
            guardado = _GUARDADO_EN.match(str(hecho).strip())
            ruta_guardada = guardado.group(1).strip() if guardado else ""
            if not ruta_guardada:
                continue
            if _RUTA_DE_DISCO.match(ruta_guardada):
                if ruta_guardada not in guardados:
                    guardados.append(ruta_guardada)
            elif re.match(r"^https?://", ruta_guardada, re.I) and ruta_guardada not in en_la_nube:
                en_la_nube.append(ruta_guardada)
        # Si alguna operación cambia lo que se ve (las anteriores al fallo, si la orden falló), se
        # toma una foto al acabar. Cargar `celdas` no la pide.
        try:
            hechas = ops if ok else ops[:max(0, int(dicho.get("fallo_en") if isinstance(dicho, dict) else None))]
        except (TypeError, ValueError):
            hechas = []
        if any(o.get("op") in oficina.CAMBIAN_EL_ASPECTO for o in hechas):
            self._mirar_al_acabar = True
        # Cuenta como cambio toda operación salvo leer, fotografiar o guardar (`celdas` también).
        # Así se pide la foto final aunque la orden falle a mitad.
        self.office_cambio = any(o.get("op") not in oficina.SOLO_MIRAN and o.get("op") != "guardar" for o in hechas)
        llegaron = False
        if ok and pdf_en_la_pc:
            try:
                # El total de páginas lo dice la PC, con su tope. De ese número sale la lista de
                # las que no se ven; no se calcula aquí.
                en_total = min(int(dicho.get("paginas_total") or 0), 100000) if isinstance(dicho, dict) else 0
            except (TypeError, ValueError, OverflowError):
                en_total = 0
            extra, llegaron = await self._fotos_del_pdf(pdf_en_la_pc, actual, paginas, en_total)
            texto += extra
        # Marca `agente._revision_pendiente` si cambió el diseño (en Excel, también formato,
        # gráficos y tablas). Con `nuevo`, es la ventana nueva.
        marcar = isinstance(dicho, dict) and bool(dicho.get("hechos")) and oficina.cambia_el_diseno(actual, hechas)
        ultima = next((o.get("op") for o in reversed(ops) if o.get("op") not in ("leer", "revisar")), "")
        mirado = isinstance(dicho, dict) and bool(dicho.get("hechos")) and ultima in oficina.SACAN_FOTOS and llegaron
        if actual == "excel" and isinstance(dicho, dict) and isinstance(dicho.get("vista"), dict):
            vistas[v["hwnd"]] = dict(dicho["vista"])
        if isinstance(dicho, dict) and dicho.get("edicion_cancelada"):
            texto += (" (Excel tenía una celda en edición con una tecla perdida y no atendía: se canceló esa "
                      "edición, sin escribir nada.)")
        self._de_office = estado
        self.acciones += 1
        if any(o.get("op") in oficina.CAMBIAN_DE_DOCUMENTO for o in ops):
            await self._seguir_al_documento(actual, str((dicho or {}).get("documento") or ""))
        if marcar:
            self.marcar_cambio_de_office(actual)
        elif isinstance(dicho, dict) and bool(dicho.get("hechos")) and oficina.toca_el_documento(hechas):
            # Un cambio que no es de diseño, como un `ajustar` tras una crítica,
            # también hace que el revisor vuelva a mirar (`agente._revision_pendiente`).
            self.marcar_toque_de_office(actual)
        if isinstance(dicho, dict) and bool(dicho.get("hechos")):
            self.apuntar_lo_hecho_en_office(actual, hechas, creado=en_blanco_nuevo or creado_al_abrir or any(
                o.get("op") == "nuevo" for o in hechas))
        if mirado:
            self.marcar_mirado_de_office(actual)
        # Lee por fuera solo si cambió el documento, se pulsó la portada, se guardó, falló la orden
        # o cambió la hoja (`hoja`). Lo de dentro no cambia la cinta.
        _leida, como = await self.ver(solo_documento=ok and not en_blanco_nuevo and not portada_pulsada and not any(
            o.get("op") in oficina.CAMBIAN_DE_DOCUMENTO or o.get("op") in ("guardar", "hoja") for o in ops))
        # Solo tras una lectura real: sin ella el estado no recoge formatos, anchos ni imágenes, y
        # el aviso saldría siempre.
        if ok and not oficina.solo_mira(ops) and self.vista == antes and como != _FUERA_SIN_RELEER:
            texto += " · La ventana se lee IGUAL que antes: comprueba el documento en lo que tienes abajo."
        return ok, texto

    async def _tras_el_vigia_de_office(self, dicho, programa: str) -> None:
        """Trata lo que contó el vigía del foco. Si no pudo devolverse la ventana (`sin_devolver`),
        pide `devolver`; si la tomó el usuario (`cedida`), no hace nada. `si_nada_suyo_desde`
        evita pulsar Alt tras tocar la PC.
        """
        foco = dicho.get("foco") if isinstance(dicho, dict) else None
        if not isinstance(foco, dict):
            return
        self._apuntar_su_ventana(foco.get("suyo"))
        try:
            robos, devueltos = int(foco.get("robos") or 0), int(foco.get("devueltos") or 0)
            suyo, delante = int(foco.get("suyo") or 0), int(foco.get("delante") or 0)
            de_office, fin = int(foco.get("de_office") or 0), int(foco.get("fin_ms_utc") or 0)
        except (TypeError, ValueError):
            return
        if robos <= 0:
            return
        nombre = oficina.NOMBRES.get(programa, "Office")

        def veces(n: int) -> str:
            return f"{n} vez" if n == 1 else f"{n} veces"
        dicho_al_registro = (f"{nombre} se puso delante sola {veces(robos)} durante la orden de OFFICE; el vigía le "
                             f"devolvió su ventana {veces(devueltos)}")
        if foco.get("cedida"):
            dicho_al_registro += "; luego la tomó él"
        if foco.get("sin_devolver") and suyo and delante and delante != suyo:
            # Cuenta como ventana suya solo la que el usuario ha tocado (`_suya_de_verdad`),
            # no la que dejó delante la misión anterior sin tocarla.
            carga = {"ventana": self._suya_de_verdad(suyo), "si_delante": de_office or delante}
            if fin > 0:
                carga["si_nada_suyo_desde"] = fin
            vuelta = await self._dice("devolver", carga, 15.0)
            dicho_al_registro += ("; el ayudante del escritorio se la devolvió" if vuelta.get("devuelto") else
                                  "; él ya estaba en otra" if vuelta.get("ya_no_estaba") else
                                  "; tampoco se la pudo devolver el ayudante del escritorio")
        motor.logger.info(f"[Escritorio] {dicho_al_registro}")

    @staticmethod
    def _narrar_en(carga: dict, programa: str, ops: list, v: dict) -> None:
        """Añade a la carga un rótulo por operación, para que el ayudante lo escriba en la flecha.
        Solo se narra en la ventana que maneja Atlas; una orden que solo mira no lleva rótulos.
        """
        carga.pop("narrar", None)
        try:
            ventana = int(v["hwnd"])
        except (KeyError, TypeError, ValueError):
            return  # Sin ventana propia no hay dónde narrar; la orden sigue.
        if not ops or oficina.solo_mira(ops):
            return
        carga["narrar"] = {"rotulos": [frase_en_curso(r) for r in oficina.rotulos_en_curso(programa, ops)],
                           "ventana": ventana}

    async def _a_office(self, carga: dict, mio: bool) -> Tuple[dict, str, Any]:
        """Envía una orden al ayudante de Office; devuelve `(respuesta, nota de espera, en bruto)`.
        Si Excel está ocupado con un libro ajeno a la misión, reintenta sin gastar turno
        (`ESPERAS_SI_OCUPADO`).
        """
        async def una():
            try:
                res = await self.t.ayuda("oficina", carga, 150.0)
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            return motor._esc_json_del_ayudante(res), res

        dicho, res = await una()
        if dicho.get("error") != "ocupado" or dicho.get("hechos") or mio or await self._ausente():
            return dicho, "", res
        esperado = 0.0
        for segundos in ESPERAS_SI_OCUPADO:
            await asyncio.sleep(segundos if self.PAUSA_DE_PINTADO else 0)
            esperado += segundos
            dicho, res = await una()
            if dicho.get("error") != "ocupado" or dicho.get("hechos"):
                break
        nombre = oficina.NOMBRES.get(str(carga.get("programa") or ""), "Office")
        if dicho.get("error") == "ocupado":
            return dicho, (f" (Esperé {esperado:.0f} s a que él terminara y {nombre} sigue ocupado: no se tocó su "
                           f"celda.)"), res
        return dicho, (f" ({nombre} estaba ocupado —él tenía una celda en edición o un cuadro abierto—: se esperó "
                       f"{esperado:.0f} s, sin tocar lo suyo, y se repitió.)"), res

    # Tope de imágenes por misión (`TOPE_DE_IMAGENES`): cada una gasta cuota del generador.
    TOPE_DE_IMAGENES = 6
    # Plazo de espera al generador, en segundos. No es salida del modelo:
    # el corte de las herramientas no le afecta.
    PLAZO_DEL_GENERADOR = 90
    # Extensiones que pueden ser la `base` de una imagen que se modifica.
    _DE_IMAGEN = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})

    def _con_sus_rutas(self, operaciones):
        """Pone la ruta de la PC a una imagen de esta misión nombrada por el modelo («portada»).
        Solo en `imagen`: en otras, el nombre apuntaría a la imagen y la pisaría. Un nombre
        exacto de otra manda.
        """
        por_pedido, por_nombre = {}, {}
        for i in self.__dict__.get("imagenes") or []:
            ruta_pc = str(i.get("ruta_pc") or "")
            if not ruta_pc:
                continue
            pedido = str(i.get("pedido") or "").strip().lower()
            if pedido:
                por_pedido[pedido] = por_pedido[pedido + ntpath.splitext(ruta_pc)[1].lower()] = ruta_pc
            nombre = str(i.get("nombre") or "").strip().lower()
            if nombre:
                por_nombre[nombre] = por_nombre[os.path.splitext(nombre)[0]] = ruta_pc
        hechas = dict(por_pedido, **por_nombre)
        if not hechas or not isinstance(operaciones, (list, dict)):
            return operaciones

        def de_imagen(o) -> bool:
            # Para `imagen` y `ajustar_imagen`, `ruta` es una imagen (la que se vuelve a poner
            # al llevarla a otra diapositiva de PowerPoint), nunca un documento.
            op = str(o.get("op") or o.get("operacion") or o.get("operación") or "").strip().lower()
            return oficina._ALIAS_DE_OP.get(op, op) in ("imagen", "ajustar_imagen")
        lista = [operaciones] if isinstance(operaciones, dict) else operaciones
        return [dict(o, ruta=hechas[str(o.get("ruta") or "").strip().lower()])
                if isinstance(o, dict) and de_imagen(o) and str(o.get("ruta") or "").strip().lower() in hechas else o
                for o in lista]

    async def imagen(self, descripcion, nombre="", formato="", base="", al_generar=None) -> Tuple[bool, str]:
        """Genera una imagen en `Imágenes\\Atlas` para que el modelo la juzgue en su turno siguiente.
        Con `base` modifica esa foto sin tocarla, sin motores de respaldo; `gui=None` no sale a
        los chats.
        """
        from core.image_service import generar_imagen_universal
        from core.paths import app_root
        from escritorio.transporte import nombre_para_la_pc
        descripcion = " ".join(str(descripcion or "").split())
        if not descripcion:
            return False, ("IMAGE necesita `value`: la descripción de la imagen (qué se ve, su estilo y los colores del "
                           "documento donde va).")
        hechas = self.__dict__.setdefault("imagenes", [])
        generadas = int(self.__dict__.get("_generadas") or 0)
        if max(generadas, len(hechas)) >= self.TOPE_DE_IMAGENES:
            return False, (f"Ya creaste {max(generadas, len(hechas))} imágenes en esta misión, que es el tope: "
                           + (f"usa una de ellas ({', '.join(str(i.get('nombre')) for i in hechas)}) o " if hechas else "")
                           + "dilo en el DONE.")
        llevar = getattr(self.t, "llevar", None)
        if llevar is None:
            return False, "En esa máquina no sé dejar ficheros, así que no puedo crear una imagen para ella."
        if getattr(self.t, "nodo", None) is not None and not getattr(self.t, "es_windows", True):
            # Antes de generar se comprueba que la PC sea Windows: allí no se pueden dejar
            # ficheros, y generar la imagen sería gastar cuota sin poder colocarla.
            return False, ("Esa PC no es Windows, y allí todavía no sé dejar ficheros: no creo la imagen (no la podría "
                           "poner en el documento). Sigue sin ella y dilo en el DONE.")
        permitido, motivo = await self._autorizar(
            "Imágenes", "crear una imagen y guardarla en tu carpeta Imágenes",
            pregunta=(f"¿Puedo crear una imagen para esto y guardarla en tu carpeta Imágenes (en «Imágenes\\Atlas»)? "
                      f"Es: «{_linea(descripcion, 140)}». No toca nada más de tu PC.\n1 · sí    2 · siempre    3 · no"))
        if not permitido:
            return False, motivo
        base, base_local = str(base or "").strip().strip('"'), ""
        if base:
            propia = next((i for i in reversed(hechas) if base.lower() in (str(i.get("ruta_pc") or "").lower(),
                                                                           str(i.get("nombre") or "").lower(),
                                                                           str(i.get("pedido") or "").lower())), None)
            if propia:
                base_local = str(propia.get("ruta_local") or "")
            elif os.path.splitext(base.replace("\\", "/"))[1].lower() not in self._DE_IMAGEN:
                return False, f"`base` tiene que ser una imagen (png, jpg, webp…): «{_linea(base, 120)}» no lo parece."
            else:
                existe = await self._dice("existe", {"rutas": [base]}, 20.0)
                fila = (existe.get("rutas") or [{}])[0] if isinstance(existe.get("rutas"), list) else {}
                if fila.get("fichero") is False:
                    return False, (f"En su PC no existe {base}: si es una foto suya y no sabes dónde está, CONSULTAR su "
                                   f"ruta.")
                try:
                    # Trae la base sin borrarla (`borrar=False`). Un transporte que no lo admita no
                    # la trae.
                    base_local, fallo = await self.t.traer(base, borrar=False)
                except TypeError:
                    base_local, fallo = "", "esta máquina no sabe traer un fichero sin borrarlo"
                if not base_local:
                    return False, f"No pude traer {base} para modificarla: {_linea(fallo, 200)}"
            if base_local and os.path.splitext(base_local)[1].lower() not in (".png", ".jpg", ".jpeg"):
                # Las bases webp, gif o bmp se pasan a PNG (ver `_base_en_png`): el motor las
                # recibía como «image/jpeg».
                convertida = await asyncio.to_thread(_base_en_png, base_local)
                if not convertida:
                    return False, f"No pude leer {base} como imagen para modificarla."
                base_local = convertida
        if not str(nombre or "").strip():
            llano = unicodedata.normalize("NFD", descripcion.lower()).encode("ascii", "ignore").decode("ascii")
            nombre = "imagen_" + "_".join(re.findall(r"[0-9a-z]+", llano)[:4])
        # Los puntos del nombre se conservan (`figura_1.1.png` → `figura_1.1`): solo se quita
        # una extensión de imagen al final.
        crudo = os.path.basename(str(nombre).strip().replace("\\", "/")).strip(" .")
        if os.path.splitext(crudo)[1].lower() in self._DE_IMAGEN:
            crudo = os.path.splitext(crudo)[0]
        pedido = os.path.splitext(nombre_para_la_pc(crudo + ".png"))[0]
        clave = (pedido.lower(), descripcion, base.lower(), str(formato or "").strip().lower())
        sin_llevar = self.__dict__.setdefault("_sin_llevar", {})
        guardada = sin_llevar.get(clave)
        if guardada and os.path.isfile(guardada["local"]):
            # Si ya se generó y no llegó a la PC, se lleva esa sin generar otra.
            local, nota = guardada["local"], guardada["nota"]
        else:
            if al_generar is not None:
                try:
                    al_generar()
                except Exception:
                    pass
            carpeta = os.path.join(app_root(), "workspace", "escritorio", "imagenes")
            # En el servidor el nombre no lleva puntos: el generador solo añade .png o .jpg si
            # `splitext` no ve extensión.
            servidor = pedido.replace(".", "_")
            extra = {"sin_respaldo_si_hay_base": True} if base_local else {}
            res = await generar_imagen_universal(
                prompt=descripcion, titulo=pedido, ruta_destino=os.path.join(carpeta, f"{servidor}_{int(time.time() * 1000)}"),
                ruta_imagen_base=base_local or None, timeout=self.PLAZO_DEL_GENERADOR, gui=None,
                proporcion=str(formato or "").strip() or None, **extra)
            if not getattr(res, "exito", False) or not getattr(res, "ruta_archivo", None):
                error = _linea(getattr(res, 'error', '') or 'sin detalle', 220)
                if base_local:
                    # Si el generador no acepta la base, no se genera otra imagen en su lugar:
                    # los motores de respaldo no miran la foto y no darían la suya retocada.
                    return False, (f"No pude retocar {base}: el generador no la aceptó ({error}). No hice otra en su lugar "
                                   f"(sería una imagen distinta, no la suya retocada). Puedes intentarlo otra vez, o seguir "
                                   f"sin ella y decirlo en el DONE.")
                return False, (f"El generador no pudo crear la imagen ({error}). Puedes intentarlo otra vez con otra "
                               f"descripción, o seguir sin ella y decirlo en el DONE.")
            self._generadas = generadas + 1
            local, nota = str(res.ruta_archivo), str(getattr(res, "nota", "") or "")
        # Se guarda con el ayudante (`guardar`), que no pisa su primera instalación
        # (`_al_ayudante`).
        ruta_pc, fallo = await self._sin_pisar_su_instalacion(lambda: llevar(local, pedido + _extension_de_imagen(local)))
        if not ruta_pc:
            sin_llevar[clave] = {"local": local, "nota": nota}
            return False, (f"La imagen se creó, pero no pude dejarla en su PC: {_linea(fallo, 220)}. Sin ella en su PC no "
                           f"se puede colocar en el documento. Un IMAGE igual (el mismo `target` y la misma descripción) "
                           f"vuelve a intentar llevar esta, sin crearla otra vez.")
        sin_llevar.pop(clave, None)
        medida = await asyncio.to_thread(medida_del_png, local)
        hechas.append({"nombre": ntpath.basename(ruta_pc), "ruta_pc": ruta_pc, "ruta_local": local, "pedido": pedido,
                       "descripcion": descripcion, "medida": medida, "base": base, "nota": nota})
        self.acciones += 1
        tam = f"{medida[0]} × {medida[1]} px, " if medida else ""
        if self._ve:
            self._pendiente(local, "imagen", rotulo=f"la imagen «{ntpath.basename(ruta_pc)}» que acabas de crear")
            # Minúscula a propósito: la bitácora la cambia por «la viste en el turno N»
            # (`agente._ya_vista`).
            cola = " Júzgala antes de colocarla: la tienes delante en el turno siguiente."
        else:
            # Un modelo sin vista de imágenes no recibe la imagen (`agente._imagenes_del_turno`),
            # así que no se le dice que la tiene delante.
            cola = (" (Tu modelo no mira imágenes: no la puedes juzgar; colócala si el encargo la pide y di en el DONE "
                    "que nadie la miró.)")
        return True, (f"Imagen {'modificada' if base else 'creada'}: «{ntpath.basename(ruta_pc)}» ({tam}en su PC: {ruta_pc})."
                      + (f" {nota}" if nota else "")
                      + f" Para ponerla, OFFICE con la operación `imagen` y `ruta`: {ruta_pc}." + cola)

    # COPY guarda el origen entero en el portapapeles de la misión.
    # PASTE lo escribe en el destino. El del usuario no se lee ni se toca.
    def _guardar_copia(self, texto: str, origen: str, referencia: dict, textos=None, filas=None, desde: int = 0,
                       total: int = 0, formulas: bool = False, nota: str = "") -> Tuple[bool, str]:
        """Lo copiado, al portapapeles de la misión; y lo que se le dice al agente."""
        textos = [[str(c) for c in f] for f in textos if isinstance(f, (list, tuple))] if isinstance(textos, list) else []
        filas = [list(f) for f in filas if isinstance(f, (list, tuple))] if isinstance(filas, list) else []
        texto = str(texto or "") or "\n".join("\t".join(f) for f in textos)
        total = max(int(total or 0), int(desde or 0) + len(texto))
        programa = self._programa()
        if textos:
            columnas = max(len(f) for f in textos)
            medida = (f"{len(textos)} fila{'s' if len(textos) != 1 else ''} × {columnas} "
                      f"columna{'s' if columnas != 1 else ''}")
            etiqueta = f"{len(textos)} fila{'s' if len(textos) != 1 else ''} de {programa}"
        else:
            medida = f"{len(texto)} caracteres" + (f" (del {desde + 1} al {desde + len(texto)} de {total})"
                                                   if desde or total > len(texto) else "")
            etiqueta = f"{len(texto)} caracteres de {programa}"
        if not texto.strip():
            return False, f"En {origen} no hay nada que copiar (está vacío): no se guardó nada."
        self.portapapeles = {"tipo": "tabla" if textos else "texto", "texto": texto, "textos": textos or None,
                             "filas": filas or None, "origen": origen, "referencia": dict(referencia), "medida": medida,
                             "etiqueta": etiqueta}
        resto = total - desde - len(texto)
        sigue = f" Quedan {resto} caracteres: COPY con `desde: {desde + len(texto)}` para el resto." if resto > 0 else ""
        return True, (f"Copiado de {origen}: {medida}{', con fórmulas' if formulas else ''}.{nota}{sigue} Está en tu "
                      f"portapapeles de la misión (lo tienes abajo, en «LO QUE TIENES COPIADO»): PASTE lo pega. Su "
                      f"portapapeles no se tocó.")

    async def copiar(self, objetivo=None, valor=None, desde=None) -> Tuple[bool, str]:
        """Copia al portapapeles de la misión lo que dice `valor` (o `objetivo`), entero. Office lo
        lee con su ayudante (`leer`, `crudo`); el canal directo con `canal_web.pasos_copiar`.
        """
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana elegida: pasa a la de donde se copia (SWITCH_WINDOW u OPEN_APP) y repite."
        que = " ".join(str(valor if valor is not None else "").split())
        try:
            inicio = max(0, int(float(desde or 0)))
        except (TypeError, ValueError, OverflowError):
            inicio = 0
        programa = oficina.programa_de(v.get("app")) if v["modo"] != "web" else ""
        if programa:
            return await self._copiar_de_office(programa, que, inicio)
        numero, dato = None, None
        if objetivo not in (None, ""):
            numero, dato, fallo = self._elemento(objetivo)
            if dato is None:
                return False, fallo
            if dato.get("rol") == "password" or "contrase" in _llano(dato.get("n")) or "password" in _llano(dato.get("n")):
                return False, "Ese campo es de contraseña: Atlas no lo copia ni lo lee."
        nombre = self._programa()
        if v["modo"] == "web":
            r = await self._web(canal_web.pasos_copiar(numero, _llano(que) in ("seleccion", "loseleccionado"), inicio,
                                                       TOPE_DE_COPIA), 20000)
            if r.get("caido"):
                return await self._canal_caido(r.get("error") or "")
            if not r.get("ok"):
                return False, f"No se copió: {r.get('error')}."
            p = r.get("p") or {}
            de_donde = {"seleccion": "lo seleccionado", "tabla": "una tabla", "pagina": "la página"}.get(
                str(p.get("que")), self._que_es(dato) if dato else "la página")
            nota = ""
            if p.get("que") == "tabla" and isinstance(p.get("filas_total"), int):
                # Una tabla se cuenta por filas: si no cabe entera, se indica hasta qué fila llegó
                # y cómo seguir con `desde`.
                hasta, todas = int(p.get("hasta_fila") or 0), int(p["filas_total"])
                if p.get("cortado"):
                    nota = (f" Llega hasta la fila {hasta} de {todas}: no cabe más de una vez; pega esto y luego COPY con "
                            f"`desde: {hasta}` para seguir (en una tabla, `desde` cuenta filas).")
                elif int(p.get("desde_fila") or 0):
                    nota = f" (Desde la fila {int(p['desde_fila']) + 1} hasta la {hasta}, la última de {todas}.)"
            return self._guardar_copia(str(p.get("texto") or ""), f"{nombre} ({de_donde})", {"programa": "web"},
                                       textos=p.get("filas"), desde=int(p.get("desde") or 0), total=int(p.get("total") or 0),
                                       nota=nota)
        seleccion = _llano(que) in ("seleccion", "loseleccionado")
        if dato is None:
            return False, ("En un programa así, di qué se copia con `target` (el número del campo o del elemento en la "
                           "lista; lo que ya sale en la lista lo tienes delante)"
                           + (": con `value: \"seleccion\"` se copia solo lo que él tiene seleccionado en ese campo."
                              if seleccion else "."))
        if seleccion:
            # La selección de un programa clásico solo se lee en un campo con ventana propia.
            # Si no se sabe qué hay seleccionado, no se copia otra cosa.
            leido = await self._campo_clasico(dato, "leer")
            cursor, todo = leido.get("cursor"), leido.get("texto")
            if not (leido.get("ok") and isinstance(todo, str) and isinstance(cursor, list) and len(cursor) == 2):
                return False, (f"En {self._que_es(dato)} no se puede saber qué tiene seleccionado sin usar su teclado: no "
                               f"se copió nada. COPY con ese `target` y sin `value` lo copia entero.")
            i, j = max(0, int(cursor[0])), min(len(todo), int(cursor[1]))
            if j <= i:
                return False, (f"En {self._que_es(dato)} no tiene nada seleccionado ahora mismo: no se copió nada. COPY "
                               f"con ese `target` y sin `value` lo copia entero.")
            return self._guardar_copia(todo[i:j], f"{nombre} ({self._que_es(dato)}, lo que tenía seleccionado)",
                                       {"programa": "nativa"})
        texto = await self._valor_entero(dato)
        if texto is None:
            leido = await self._campo_clasico(dato, "leer")
            texto = leido.get("texto") if leido.get("ok") and isinstance(leido.get("texto"), str) else None
        if texto is None:
            texto = str(dato.get("v") or dato.get("n") or "")
        total = len(texto)
        return self._guardar_copia(texto[inicio:inicio + TOPE_DE_COPIA], f"{nombre} ({self._que_es(dato)})",
                                   {"programa": "nativa"}, desde=min(inicio, total), total=total)

    async def _copiar_de_office(self, programa: str, que: str, inicio: int) -> Tuple[bool, str]:
        """COPY en Word, Excel o PowerPoint: `leer` con `crudo`, y lo leído vuelve entero en `datos` (`oficina.XlCrudo`)."""
        v, clave = self.ventana, _llano(que)
        op: Dict[str, Any] = {"op": "leer"}
        if programa == "excel":
            if que and clave not in ("todo", "todalahoja", "hoja"):
                op["rango"] = que
        elif programa == "word":
            op["tope"] = TOPE_DE_COPIA
            if clave in ("seleccion", "loseleccionado"):
                op["seleccion"] = True
            elif que and clave not in ("todo", "todoeldocumento"):
                trozos = [t.strip() for t in re.split(r"\s*(?:…|\.\.\.)\s*", que) if t.strip()]
                op["buscar"] = trozos[0]
                if len(trozos) > 1:
                    op["hasta"] = trozos[-1]
            if inicio:
                op["desde"] = inicio
        else:
            hallado = re.search(r"\d{1,4}", que)
            if hallado and clave not in ("todo",):
                op["diapositiva"] = int(hallado.group(0))
        ops, fallo = oficina.normalizar(programa, [op])
        if fallo:
            return False, fallo
        ops[0]["crudo"] = True
        mio = _llano(re.sub(r"\.exe$", "", str(v.get("app") or ""), flags=re.I)) in self._abiertas_por_mi
        dicho, espera, res = await self._a_office({"programa": programa, "ventana": v["hwnd"], "operaciones": ops}, mio)
        if not dicho and isinstance(res, dict) and res.get("no_hay"):
            return False, "En esa PC no pude preparar el ayudante de Office: sin él no se puede copiar del documento."
        if not dicho and isinstance(res, dict) and res.get("por_el_camino"):
            # Copiar solo lee, así que repetirlo tras un corte del túnel es seguro.
            return False, (f"La orden no llegó a su PC, o su respuesta no volvió ({_linea(res.get('error'), 200)}): no se "
                           f"copió nada. Repite COPY.")
        ok, texto, _estado = oficina.redactar(programa, ops, dicho)
        datos = dicho.get("datos") if isinstance(dicho.get("datos"), dict) else {}
        if not ok or not datos:
            return False, "No se copió: " + (texto if not ok else "el ayudante de Office no devolvió lo leído.") + espera
        nombre, documento = oficina.NOMBRES[programa], str(datos.get("libro") or datos.get("documento") or
                                                            dicho.get("documento") or "")
        ref = {"programa": programa, "documento": documento}
        if programa == "excel":
            ref["rango"] = str(datos.get("rango") or "")
            nota = (f" Cortado en la fila {datos.get('hasta_fila')} de {datos.get('filas_total')}: no cabe más de una vez; "
                    f"pega esto y copia el resto desde la fila siguiente." if datos.get("cortado") else "")
            if datos.get("cortado"):
                ref["rango"] = _rango_hasta_la_fila(ref["rango"], datos.get("hasta_fila"))
            return self._guardar_copia("", f"{nombre} «{documento}» ({ref['rango'] or datos.get('rango')})", ref,
                                       textos=datos.get("textos"), filas=datos.get("filas"),
                                       formulas=bool(datos.get("formulas")), nota=nota + espera)
        ref.update({k: op[k] for k in ("buscar", "hasta", "seleccion", "diapositiva") if k in op})
        texto, desde, total = str(datos.get("texto") or ""), int(datos.get("desde") or 0), int(datos.get("total") or 0)
        # Word a Word pega el trozo copiado en su sitio (`inicio`, `fin`, `huella`)
        # sin buscarlo otra vez. Si se copió solo una parte, se pega esa.
        ref["parcial"] = desde > 0 or total > desde + len(texto)
        if all(k in datos for k in ("inicio", "fin", "huella")):
            ref.update(inicio=datos["inicio"], fin=datos["fin"], huella=datos["huella"])
        return self._guardar_copia(texto, f"{nombre} «{documento}» ({datos.get('que') or 'todo'})", ref, desde=desde,
                                   total=total, nota=espera)

    async def pegar(self, objetivo=None, valor=None, a_ventana=None, modo=None, buscar=None) -> Tuple[bool, str]:
        """Pega el portapapeles de la misión en la ventana actual (o en `a_ventana`).
        El del usuario no se toca, salvo el pegado con teclado de último recurso, que lo repone.
        """
        pp = self.portapapeles
        if not pp:
            return False, "No tienes nada copiado: COPY primero, en la ventana de donde sale."
        modo, malo = _modo_de(modo)
        if malo:
            return False, malo
        if modo == "cambiar" and not str(buscar or ""):
            return False, "Con `modo: cambiar` di en `buscar` el trozo exacto que hay ahora y que se cambia por lo pegado."
        if a_ventana not in (None, "") and str(a_ventana).strip() != (self.ventana or {}).get("id"):
            ok, dicho = await self.elegir(str(a_ventana).strip())
            if not ok:
                return False, dicho
        v = self.ventana
        if not v:
            return False, "No hay ninguna ventana donde pegar: di cuál en `to_window` (su id, de WINDOWS)."
        donde = " ".join(str(valor if valor is not None else "").split())
        programa = oficina.programa_de(v.get("app")) if v["modo"] != "web" else ""
        texto, dato = str(pp.get("texto") or ""), None
        # Lo pegado en un chat se vigila como TYPE: se cuenta cuántas veces sale ya en la ventana
        # y dónde va, porque Intro o «Enviar» también lo envían.
        vigilar = not programa and bool(texto.strip())
        veces_antes = self._veces_en_la_ventana(texto) if vigilar else None
        donde_va = self._donde_queda(objetivo) if vigilar else ""
        buscador = vigilar and objetivo not in (None, "") and _es_buscador(self._elemento(objetivo)[1])
        if programa:
            ok, frase = await self._pegar_en_office(programa, pp, donde, modo, str(buscar or ""))
        elif v["modo"] == "web":
            numero, dato = None, None
            if objetivo not in (None, ""):
                numero, dato, fallo = self._elemento(objetivo)
                if dato is None:
                    return False, fallo
                if dato.get("rol") == "password":
                    return False, "Ese campo es de contraseña: ahí no se pega nada."
            sitio = self._que_es(dato) if dato else "donde está su cursor"
            permitido, motivo = await self._pedir(f"pegar lo copiado en {sitio}")
            if not permitido:
                return False, motivo
            # Sin `modo`, lo decide la página (`canal_web._js_cursor`, «auto»).
            # Todo cuadro cuenta como `textbox`. Con `ojos: al_final` se comprueba lo pegado.
            self._paso_que_escribe = "comprueba"
            try:
                ok, frase = await self._accion_web(canal_web.pasos_pegar(numero, texto, modo or "", str(buscar or ""),
                                                                         self._rotulo()),
                                                   f"Hecho: pegado en {sitio}.", self.vista)
            finally:
                self._paso_que_escribe = ""
            if ok and numero is not None:
                frase += self._nota_del_cursor(modo)
            clave = _llano(texto)[:48]
            if ok and len(clave) >= 3:
                frase += (" ✓ Comprobado: lo pegado está en la ventana." if any(clave in t for t in
                                                                                 self._textos_campos + self._textos_fuera)
                          else " (No lo veo en la lista de la ventana: míralo antes de darlo por hecho.)")
        else:
            if objetivo in (None, ""):
                return False, ("En un programa así, di en `target` el campo donde se pega (su número en la lista): sin él "
                               "se pegaría con su teclado donde tenga el cursor.")
            dato = self._elemento(objetivo)[1]  # Antes de pegar: la ventana cambia después.
            # Pegar no envía lo escrito antes: con `ojos: al_final` no hace falta leer entre pasos.
            self._paso_que_escribe = "escribe"
            try:
                ok, frase = await self._escribir(objetivo, texto, modo=modo, buscar=buscar)
            finally:
                self._paso_que_escribe = ""
        if ok and not programa:
            self._apuntar_escrito(texto)  # Lo pegó la misión, no el teclado: ver `_tecla`.
        if vigilar:
            self._escrito_sin_enviar = None
            # Con `ojos: al_final` se apunta lo escrito en ventanas con lista:
            # el Intro o «Enviar» lo comprueban, y la guarda de lo ya enviado puede pararlo.
            if ok and not buscador and veces_antes is not None and not self._sin_ver_lo_visual() and self.ventana:
                self._escrito_sin_enviar = (texto, veces_antes)
                self._donde_sin_enviar = donde_va
        if ok and not programa and str((dato or {}).get("rol") or "") in _DE_VARIAS_LINEAS:
            self._mirar_al_acabar = True  # Pegar en un documento cambia lo visible: se mira.
        return ok, frase + (f" (Lo pegado: {pp.get('medida')}, de {pp.get('origen')}.)" if ok else "")

    def _puede_ir_lo_copiado(self) -> bool:
        """Tras un `copiar_de` fallido, indica si se puede pegar lo copiado: sí si Office dijo que
        no. No si estaba ocupado o arrancando, ni si no llegó a preguntar.
        """
        fallo = str(getattr(self, "ultimo_fallo_de_office", "") or "")
        return bool(fallo) and fallo not in ("ocupado", "arrancando")

    async def _pegar_en_office(self, programa: str, pp: dict, donde: str, modo: Optional[str] = None,
                               buscar: str = "") -> Tuple[bool, str]:
        """Pega en Word, Excel o PowerPoint con el ayudante de Office y comprueba que llegó.
        Si `copiar_de` falla, pega sin formato. En PowerPoint, solo `modo: reemplazar` sustituye.
        """
        ref, clave = pp.get("referencia") or {}, _llano(donde)
        textos, texto = pp.get("textos") or [], str(pp.get("texto") or "")
        if programa == "excel":
            if modo not in (None, "reemplazar"):
                return False, ("En Excel, PASTE pone lo copiado en las celdas que empiezan en la de `value` (lo que "
                               "tuvieran queda sustituido, y se dice): sin `modo`, o `reemplazar`.")
            celda = donde.strip() or ""
            if not re.fullmatch(r"(?:[^!]+!)?\$?[A-Za-z]{1,3}\$?\d{1,7}", celda):
                return False, "En Excel, di en `value` la celda donde empieza lo pegado (A2, Resumen!B4)."
            nota = ""
            if ref.get("programa") == "excel" and ref.get("rango"):
                ok, frase = await self.oficina([{"op": "copiar_de", "origen": ref.get("documento") or "",
                                                 "rango": ref["rango"], "destino": celda}], "excel")
                if ok or not self._puede_ir_lo_copiado():
                    return ok, frase
                nota = (" (Los dos libros están en Excel distintos: pasaron los valores, sin su formato.)"
                        if "no está abierto en este Excel" in frase else
                        f" (No se pudo traer con su formato —{_linea(frase, 160)}—: pasaron los valores copiados.)")
            filas = pp.get("filas") or textos or [linea.split("\t") for linea in texto.split("\n")]
            # Por bloques de como mucho 20.000 celdas (el tope de `celdas`), cada uno debajo del anterior.
            hallada = re.fullmatch(r"(.*!)?\$?([A-Za-z]{1,3})\$?(\d{1,7})", celda)
            por_bloque = max(1, 20000 // max(1, max(len(f) for f in filas)))
            frases = []
            for k in range(0, len(filas), por_bloque):
                desde = f"{hallada.group(1) or ''}{hallada.group(2)}{int(hallada.group(3)) + k}"
                ok, frase = await self.oficina([{"op": "celdas", "rango": desde, "filas": filas[k:k + por_bloque]}], "excel")
                frases.append(frase)
                if not ok:
                    break
            return ok, " ".join(frases) + (nota if ok else "")
        if programa == "word":
            if modo == "reemplazar":
                return False, ("En Word, PASTE no sustituye el documento entero: para cambiar un trozo por lo copiado, "
                               "`modo: cambiar` con `buscar`; si no, va al final, al `cursor`, al `inicio` o `tras: …`.")
            if modo == "cambiar":
                if textos:
                    return False, ("Lo copiado es una tabla: no cambia un trozo del texto. Pégala en un sitio (`final`, "
                                   "`cursor`, `inicio` o `tras: …`).")
                return await self.oficina([{"op": "reemplazar", "buscar": buscar, "texto": texto, "todo": False}], "word")
            sitio: Dict[str, Any] = {}
            if clave.startswith("tras"):
                sitio["tras"] = (donde.split(":", 1)[1] if ":" in donde else donde[4:]).strip()
            elif clave.startswith(("inicio", "principio", "alinicio", "alprincipio")):
                sitio["donde"] = "inicio"
            elif clave.startswith(("cursor", "enelcursor", "dondeelcursor")) or (modo == "insertar" and not clave):
                sitio["donde"] = "cursor"
            elif clave and not clave.startswith(("fin", "alfinal")):
                # Un `value` no reconocido en Word se rechaza en lugar de pegar al final.
                return False, ("En Word, di en `value` dónde se pega: `final` (por defecto), `cursor`, `inicio` o "
                               "`tras: <un trozo del párrafo>`.")
            nota = ""
            if ref.get("programa") == "word" and ref.get("documento") and not ref.get("parcial"):
                o = dict(sitio, op="copiar_de", origen=ref["documento"], exacto=True)
                if all(k in ref for k in ("inicio", "fin", "huella")):
                    o.update(inicio=ref["inicio"], fin=ref["fin"], huella=ref["huella"])
                else:
                    o.update({k: ref[k] for k in ("buscar", "hasta", "seleccion") if ref.get(k)})
                ok, frase = await self.oficina([o], "word")
                if ok or not self._puede_ir_lo_copiado():
                    return ok, frase
                nota = f" (No se pudo traer con su formato —{_linea(frase, 160)}—: se pegó lo copiado, sin su formato.)"
            elif ref.get("programa") == "word" and ref.get("parcial"):
                nota = " (Se copió solo una parte de ese documento: se pegó esa parte, sin su formato.)"
            o = dict(sitio, op="tabla", filas=textos) if textos else dict(sitio, op="escribir", texto=texto)
            ok, frase = await self.oficina([o], "word")
            return ok, frase + (nota if ok else "")
        if modo in ("insertar", "cambiar"):
            return False, ("En PowerPoint, PASTE añade lo copiado al texto de una diapositiva (`value`: su número) o lo "
                           "pone en una nueva (sin `value`); con `modo: reemplazar`, sustituye el texto de esa diapositiva.")
        hallado = re.fullmatch(r"(?:(?:la\s+)?diapositiva\s+|slide\s+)?(\d{1,4})", donde.strip(), re.I)
        if donde.strip() and not hallado:
            return False, ("En PowerPoint, `value` es el número de la diapositiva donde se añade lo copiado (`3`), o nada "
                           "para ponerlo en una nueva al final; detrás de una diapositiva concreta no se puede.")
        cuerpo = "\n".join(" | ".join(f) for f in textos) if textos else texto
        o = ({"op": "texto", "diapositiva": int(hallado.group(1)), "texto": cuerpo} if hallado
             else {"op": "diapositiva", "texto": cuerpo})
        if hallado and modo != "reemplazar":
            o["anadir"] = True
        return await self.oficina([o], "powerpoint")

    async def _fotos_del_pdf(self, pdf_en_la_pc: str, programa: str, paginas: Optional[list] = None,
                             en_total: int = 0) -> Tuple[str, bool]:
        """Envía al modelo, en el turno siguiente, las fotos del PDF que dejó `fotos` (hasta
        FOTOS_AL_MODELO). Devuelve `(texto a añadir, si llegaron las fotos)`; quedan en
        `fotos_del_documento`.
        """
        pedidas =[int(p) for p in (paginas or []) if isinstance(p, int) and not isinstance(p, bool) and p >= 1]
        sobran, pedidas = pedidas[FOTOS_AL_MODELO:], pedidas[:FOTOS_AL_MODELO]
        try:
            local, fallo = await self.t.traer(pdf_en_la_pc)
            if not local:
                return f" (No pude traer las fotos: {fallo or 'sin fichero'}.)", False
            if not local.lower().endswith(".pdf"):
                # Sin `.pdf` en el nombre, se renombra: las fotos se sacan por la extensión.
                nuevo = os.path.splitext(local)[0] + ".pdf"
                os.replace(local, nuevo)
                local = nuevo
            from core import documentos
            extra = {"como": "diapositivas"} if programa == "powerpoint" else {}
            fotos = await asyncio.to_thread(documentos.fotos_de_documento, local, pedidas or None, **extra)
        except Exception as e:
            return f" (No pude sacar las fotos: {e}.)", False
        imagenes = [str(r) for r in (fotos.get("imagenes") or []) if r]
        if not fotos.get("ok") or not imagenes:
            return f" (No salieron las fotos: {fotos.get('problema') or 'sin imágenes'}.)", False
        self.fotos_del_documento = [(r, "Diapositivas" if programa == "powerpoint" else "Páginas") for r in imagenes]
        imagenes = imagenes[:FOTOS_AL_MODELO]
        total = max(int(fotos.get("total") or len(imagenes)), int(en_total or 0))
        diapositivas = programa == "powerpoint"
        una, varias = ("diapositiva", "diapositivas") if diapositivas else ("página", "páginas")
        de_que = ("sus " + varias) if programa != "excel" else "la hoja"
        rotulos, vistos = que_se_ve_en_las_fotos(imagenes, total, diapositivas)
        rotulos = [r or f"{de_que} ({total} en total)" for r in rotulos]
        self._pendiente(imagenes[0], "paginas", rotulos[0],
                        otras=[{"ruta": r, "tipo": "paginas", "rotulo": x} for r, x in zip(imagenes[1:], rotulos[1:])])
        cuantas = "la foto" if len(imagenes) == 1 else f"las {len(imagenes)} fotos"
        if not self._ve:
            # Sin ojos, el modelo no recibe imágenes: el texto no debe describir lo que no vio.
            # Las fotos salen igualmente en el chat.
            return (f" 📸 Salieron las fotos de {de_que} ({total} en total) y van al chat, para él; tu modelo no mira "
                    f"imágenes: comprueba cómo quedó en el estado del documento (y con `revisar`)."), True
        def cuales(numeros):
            return (f"la {una} {numeros[0]}" if len(numeros) == 1 else f"las {varias} {_numeros_en_llano(numeros)}")
        if vistos:
            faltan = [n for n in range(1, total + 1) if n not in set(vistos)]
            grandes = all("tamaño grande" in r for r in rotulos)
            texto = (f" 📸 Tienes delante {cuantas} de {de_que}: ves {cuales(vistos)} de {total}"
                     + (", a tamaño grande" if grandes else ", en miniatura" if all("miniatura" in r for r in rotulos) else ""))
            if faltan and not pedidas:
                # Las miniaturas pueden no cubrir todas las páginas: lo que falta se indica en el
                # texto. En Excel, lo que falta sigue la misma hoja.
                resto = ", que siguen la misma hoja" if programa == "excel" else ""
                texto += f"; NO ves {cuales(faltan)}{resto}: si hace falta mirar alguna, pídela con `paginas`"
            elif not grandes and total > 2:
                texto += f"; para mirar una de cerca, `fotos` con `paginas` ([{min(total, 2)}])"
        else:
            texto = f" 📸 Tienes delante {cuantas} de {de_que} ({total} en total)"
        fuera = [n for n in pedidas if n > total]
        if fuera:
            texto += f"; {cuales(fuera)} no {'existe' if len(fuera) == 1 else 'existen'}: tiene {total}"
        if sobran:
            texto += f"; no van {cuales(sobran)}: pídelas en otra `fotos`"
        return (texto + ". Míralas como las verá él: texto que se sale o se corta, títulos sin su color o su letra, "
                "espacios raros, páginas o diapositivas vacías. Lo que se mide (letras, colores, desbordes) te lo da "
                "`revisar`."), True

    async def _senalar_el_documento(self, programa: str, ops: list) -> None:
        """Señala con la flecha lo más grande de la ventana, con la operación en curso.
        Después el ayudante la lleva a lo que cambia; si otra ventana lo tapa, no sale encima.
        """
        if oficina.solo_mira(ops):
            return
        mayor = max((d for d in self.elementos.values() if self._centro(d)),
                    key=lambda d: float(d["w"]) * float(d["h"]), default=None)
        centro = self._centro(mayor) if mayor else None
        if centro:
            rotulos = oficina.rotulos_en_curso(programa, ops)
            puntero = {"x": centro[0], "y": centro[1], "pulsa": False,
                       "texto": "Atlas · " + frase_en_curso(rotulos[0] if rotulos else "Trabajando en el documento")}
            try:
                puntero["ventana"] = int((self.ventana or {})["hwnd"])
            except (KeyError, TypeError, ValueError):
                pass
            await self._dice("puntero", puntero, 15.0)

    async def _seguir_al_documento(self, programa: str, nombre: str) -> None:
        """Tras `nuevo` o `abrir`, el documento puede estar en otra ventana: se pasa a ella."""
        self._por_fuera = None  # En otro documento, su ventana se lee desde fuera.
        base = _llano(ntpath.splitext(nombre)[0])
        if not base or base in _llano((self.ventana or {}).get("titulo")):
            return
        proceso = {"excel": "excel", "word": "winword", "powerpoint": "powerpnt"}[programa]
        await asyncio.sleep(0.6)
        for ventana in await self.listar():
            if proceso in _llano(ventana.get("app_name")) and base in _llano(ventana.get("title")):
                await self.elegir(ventana["id"])
                return

    async def mantener_despierta(self) -> None:
        """Mantiene la PC despierta durante la misión (solo en Windows).
        Un latido `despierta` como mucho cada DESPIERTA_CADA_S; uno perdido no afecta.
        """
        try:
            if not getattr(self.t, "es_windows", False) or time.time() - self._despierta_en < DESPIERTA_CADA_S:
                return
            self._despierta_en = time.time()
            self._latiendo += 1
            try:
                dicho = await self._dice("despierta", {"segundos": DESPIERTA_SEGUNDOS,
                                                       "pantalla": bool(DESPIERTA_CON_PANTALLA),
                                                       "tope_min": DESPIERTA_TOPE_MIN}, 15.0)
            finally:
                self._latiendo -= 1
            if dicho.get("ok"):
                self._despierta = True
        except Exception:
            pass

    async def _dejar_dormir(self) -> None:
        """Deja de pedir que la PC no se suspenda, al acabar la misión (`fin`).
        Se espera al latido en camino: llegaría después de `fin` y lo pediría otra vez.
        """
        self._despierta_en = float("inf")
        hasta = time.time() + self.ESPERA_DEL_LATIDO_S          # con techo: ver ESPERA_DEL_LATIDO_S
        while getattr(self, "_latiendo", 0) and time.time() < hasta:
            await asyncio.sleep(0.05)
        if getattr(self, "_despierta", False):
            self._despierta = False
            try:
                await asyncio.wait_for(self._dice("despierta", {
                    "fin": True, "segundos": DESPIERTA_SEGUNDOS, "pantalla": bool(DESPIERTA_CON_PANTALLA),
                    "tope_min": DESPIERTA_TOPE_MIN}, 10.0), timeout=self.ESPERA_DEL_FIN_S)
            except asyncio.TimeoutError:
                pass  # Sin latidos, el ayudante para tras DESPIERTA_SEGUNDOS.

    async def _devolver_lo_retenido(self) -> None:
        if self._prestado_de:
            # Devuelve la ventana solo si sigue delante la que dejó Atlas o una de una orden suya.
            # Una ventana ya cambiada no se quita para devolver otra anterior.
            carga = self._carga_de_devolver({"ventana": self._prestado_de})
            try:
                dicho = await self._dice("devolver", carga, 15.0)
            except Exception:
                dicho = {}
            if self._al_pulsar and not dicho:
                # Sin respuesta, la ventana no se da por devuelta: se reintenta al acabar la cadena
                # o al soltar.
                self._al_pulsar_mision = False
                return
            self._prestado_de = 0
        self._al_pulsar, self._al_pulsar_mision = "", False
        self._dejadas_delante.clear()

    async def soltar(self) -> None:
        """Al terminar la misión devuelve el foco y borra las capturas tomadas solas. Se borran en
        un `finally`: el corte de 12 s de `agente._soltar_aunque_la_paren` llegaría antes.
        """
        try:
            await asyncio.gather(self._devolver_lo_retenido(), self._dejar_dormir(), return_exceptions=True)
            self._retenida = ""
            try:
                self._dejar_constancia()
            except Exception:
                pass
            v = self.ventana
            if v and v.get("modo") == "web":
                try:
                    await self._web(canal_web.pasos_soltar(), 6000)
                except Exception:
                    pass
        finally:
            for ruta in self._automaticas:
                try:
                    os.remove(ruta)
                except OSError:
                    pass
            self._automaticas = []


_PISTAS = {
    "STALE_REF": "La ventana cambió: usa los números de la lista de este turno.",
    "SNAPSHOT_NOT_FOUND": "Esa lectura caducó: usa los números de la lista de este turno.",
    "AMBIGUOUS_TARGET": ("Hay varios elementos iguales y no se distinguen: pulsa otro que sea único (su fila, su "
                         "botón) o llega por el buscador o el menú del programa."),
    "ACTION_NOT_SUPPORTED": "Ese elemento no admite esa acción: prueba con el que lo contiene o con otro camino.",
    "ELEMENT_NOT_FOUND": "Ese elemento ya no está: usa los números de la lista de este turno.",
    "APP_UNRESPONSIVE": "El programa no contesta: WAIT unos segundos antes de seguir.",
    "PERM_DENIED": ("Windows no deja tocar esa ventana (corre como administrador): se puede leer, no manejar. "
                    "Díselo al usuario."),
    "WINDOW_NOT_FOUND": ("Esa ventana ya no está a la vista (se cerró, se fue a la bandeja o su programa se está "
                         "reiniciando): OPEN_APP con el nombre del programa la trae de vuelta, y WINDOWS te enseña las "
                         "que hay."),
    "POLICY_DENIED": "Eso solo se puede hacer usando su teclado o su ratón de verdad.",
    "TIMEOUT": "El programa tardó demasiado en contestar: WAIT y repetir.",
}
