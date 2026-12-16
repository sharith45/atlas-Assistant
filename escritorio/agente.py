# -*- coding: utf-8 -*-
"""Misión del Agente de escritorio, de la tarea al parte para Atlas.
Cada turno va en dos bloques, [sistema, estado], para que la caché sirva (`_decidir`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import time
import unicodedata
from typing import Any, Optional, Tuple

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from core.cache_del_prompt import CLAVE_DE_CORTES
from escritorio import canal_web, oficina, tool_schemas, transporte
from escritorio.ventanas import (_CON_LOS_NUMEROS, _LO_SELECCIONADO, _MOVER_LA_VISTA, _NO_ANCLADA, Escritorio, _llano,
                                 _nombre_de_programa, cambio_en_la_foto, carpeta_personal_de, clic_en_llano,
                                 es_toda_la_pantalla, frase_en_curso, que_pantalla, resumen_del_cambio)

console = Console()

# Con 24 turnos sobra para manejar un programa: poner una canción son 3 o 4 acciones.
# Si una misión los agota, está dando vueltas.
MAX_TURNOS = 24
# Prórroga única en MAX_TURNOS: TURNOS_DE_PRORROGA más, si hay AVANCES_PARA_LA_PRORROGA ✔ en los
# últimos TURNOS_QUE_MIRA_LA_PRORROGA sin fallos.
TURNOS_DE_PRORROGA = 12
TURNOS_QUE_MIRA_LA_PRORROGA, AVANCES_PARA_LA_PRORROGA = 4, 3
# Motivo de un paso no hecho porque el usuario usó la PC (`Escritorio.motivo_suyo`).
_POR_SU_TECLADO = ("sigue_usandola", "volvio_a_usarla")
MAX_TIMEOUTS_SEGUIDOS = 3
# Veces que el agente puede pedir al usuario que haga algo a mano en una misión.
MAX_IGUALES = 2  # acciones iguales sobre un elemento con la ventana igual
# Turnos seguidos sin efecto (la acción falla o el sistema la niega). Al llegar a
# MAX_SIN_EFECTO la misión se detiene.
MAX_SIN_EFECTO = 5
_NO_CUENTAN = ("WAIT", "SCREENSHOT", "WINDOWS")  # Mirar o esperar no suma a la racha ni la corta.
# Tras FALLOS_IGUALES fallos seguidos con el mismo motivo, la acción se niega (`_ya_fallo_igual`)
# hasta que cambie la lista de elementos.
FALLOS_IGUALES = 2
_NO_SE_VIGILAN_SUS_FALLOS = _NO_CUENTAN + ("TODO", "SKILL", "CONSULTAR", "HUMAN_INTERVENTION", "DONE")
# Campos que acompañan a la acción sin cambiarla (lo que dice el modelo, los del DONE).
# No entran en la firma del intento (`_firma_del_intento`).
_NO_SON_DE_LA_ACCION = frozenset({"comando", "command", "target", "target_id", "mirada", "voy_a", "todos", "y_termina",
                                  "falta", "sin_comprobar", "entregar_captura", "cuantas_capturas", "entregar_archivos",
                                  "archivos", "pregunta", "ojos"})  # `ojos` indica cuánto mira, no qué hace.
# Mirar, esperar o apuntar no cuenta como acción sobre la ventana (`_que_cambio`).
_NO_CAMBIAN_NADA = ("WAIT", "SCREENSHOT", "WINDOWS", "TODO", "SKILL")
_SE_VIGILAN = ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "SELECT", "TYPE")
# Las acciones de entrada necesitan la sesión desbloqueada: con la pantalla de bloqueo no llegan a
# ningún programa (`Escritorio.bloqueada`).
_NECESITAN_LA_PC_ABIERTA = ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "TYPE", "KEY", "DRAG", "SELECT", "SCROLL",
                            "DROP_FILE", "PASTE")
# Desde MINIMO_DE_BOTONES_EN_UN_VIAJE clics seguidos en botones de la misma ventana van en una
# orden; las cadenas más cortas siguen paso a paso.
MINIMO_DE_BOTONES_EN_UN_VIAJE = 4
# Lo copiado que el agente ve en cada turno tiene tope (TOPE_DE_LO_COPIADO) y
# FILAS_DE_LO_COPIADO filas: cuesta tokens. Lo pegado va entero igual.
TOPE_DE_LO_COPIADO = 2500
FILAS_DE_LO_COPIADO = 15

# Si el modelo nombra el elemento, jev lo busca en la lista actual con confianza mínima
# UMBRAL_DE_LAS_MANOS (buscar por posición es menos fiable).
# Sin jev activo no hay camino de texto: un modelo de chat no da una confianza medida y pulsaría a
# ciegas; el modelo del escritorio ya ve la lista y elige por número.
ROL_DE_LAS_MANOS = "desktop_hands"
UMBRAL_DE_LAS_MANOS = 0.9
PLAZO_DE_LAS_MANOS = 4.0
TOPE_DE_OPCIONES_DE_LAS_MANOS = 250                 # jev no admite más de 255 opciones en una elección
INSTRUCCION_DE_LAS_MANOS = (
    "Un agente maneja una ventana de la PC de una persona y tiene que actuar sobre UN elemento de ella. `lo_que_busca` "
    "es cómo lo nombró (su papel y su nombre, o una descripción). `ventana` es la lista de lo que hay en la ventana, en "
    "orden, con el número de cada elemento entre corchetes. ¿Qué elemento es?")
MAX_INTERVENCIONES = 2

# Con `minutos` la misión dura hasta agotarlos (tope MAX_MINUTOS) y queda un turno para contar lo
# hecho; sin `minutos` rige MAX_TURNOS.
MAX_MINUTOS = 60
TOPE_DE_TURNOS_CON_TIEMPO = 900  # Red por si el tiempo no corta: una hora de turnos.


def _minutos_validos(minutos) -> Optional[float]:
    """Los `minutos` de la delegación, o None si no vienen o no valen: un número mayor que 0, como mucho MAX_MINUTOS."""
    if minutos in (None, "", False):
        return None
    try:
        valor = float(str(minutos).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if valor != valor or valor <= 0:  # también rechaza NaN
        return None
    return min(valor, float(MAX_MINUTOS))


_RESPALDO_DEL_PROMPT = (
    "Eres el agente de escritorio de Atlas. Manejas los programas de la PC del usuario con la herramienta "
    "`desktop_action`: OPEN_APP abre un programa por su nombre; CLICK, TYPE, KEY y SCROLL actúan sobre los "
    "elementos numerados de la ventana; DONE termina con el resultado. Tras cada acción recibes la ventana ya "
    "releída. No escribes contraseñas y no das nada por hecho sin verlo en la ventana."
)

_ETIQUETAS = {
    "OPEN_APP": ("Abrió", "No pudo abrir"), "WINDOWS": ("Miró las ventanas abiertas", "No pudo mirar las ventanas"),
    "SWITCH_WINDOW": ("Pasó a la ventana", "No pudo pasar a la ventana"),
    "OPEN_LINK": ("Abrió", "No pudo abrir"), "REOPEN": ("Reabrió", "No pudo reabrir"),
    "CLOSE_WINDOW": ("Cerró la ventana", "No pudo cerrar la ventana"),
    "CLICK": ("Pulsó", "No pudo pulsar"), "DOUBLE_CLICK": ("Hizo doble clic en", "No pudo hacer doble clic en"),
    "RIGHT_CLICK": ("Abrió el menú de", "No pudo abrir el menú de"), "TYPE": ("Escribió", "No pudo escribir"),
    "KEY": ("Pulsó la tecla", "No pudo pulsar la tecla"), "SELECT": ("Eligió", "No pudo elegir"),
    "SCROLL": ("Desplazó la ventana", "No pudo desplazar la ventana"), "WAIT": ("Esperó", "Esperó"),
    "SCREENSHOT": ("Tomó una captura de", "No pudo tomar la captura de"),
    "DRAG": ("Arrastró", "No pudo arrastrar"), "DROP_FILE": ("Soltó", "No pudo soltar"),
    "OFFICE": ("Trabajó en el documento", "No pudo cambiar el documento"),
    "COPY": ("Copió", "No pudo copiar"), "PASTE": ("Pegó lo copiado", "No pudo pegar"),
    "IMAGE": ("Creó la imagen", "No pudo crear la imagen"),
    "MAXIMIZE": ("Agrandó la ventana", "No pudo agrandar la ventana"),
}

# Frase en gerundio de la tarjeta mientras se ejecuta la acción; se usa si el modelo no dio `voy_a`
# (`_EN_CURSO_ESC`).
_EN_CURSO_ESC = {
    "OPEN_APP": "Abriendo", "WINDOWS": "Mirando las ventanas abiertas", "SWITCH_WINDOW": "Pasando a otra ventana",
    "OPEN_LINK": "Abriendo", "REOPEN": "Reabriendo", "CLOSE_WINDOW": "Cerrando la ventana",
    "CLICK": "Pulsando", "DOUBLE_CLICK": "Haciendo doble clic en", "RIGHT_CLICK": "Abriendo el menú de",
    "TYPE": "Escribiendo", "KEY": "Pulsando la tecla", "SELECT": "Eligiendo", "SCROLL": "Desplazando la ventana",
    "WAIT": "Esperando", "SCREENSHOT": "Tomando una captura de", "DRAG": "Arrastrando", "DROP_FILE": "Soltando",
    "OFFICE": "Trabajando en el documento", "COPY": "Copiando", "PASTE": "Pegando lo copiado",
    "IMAGE": "Creando la imagen", "MAXIMIZE": "Agrandando la ventana",
}
# Tipo de cada acción, que da el color de su línea en el chat. Con ratón y teclado del usuario, el
# tipo es «fisico» siempre.
_TIPOS_DE_ACCION = {
    "WINDOWS": "mirar", "SCREENSHOT": "mirar", "WAIT": "mirar",
    "OPEN_APP": "ventana", "OPEN_LINK": "ventana", "REOPEN": "ventana", "SWITCH_WINDOW": "ventana",
    "CLOSE_WINDOW": "ventana",
    "CLICK": "pulsar", "DOUBLE_CLICK": "pulsar", "RIGHT_CLICK": "pulsar", "SELECT": "pulsar", "KEY": "pulsar",
    "SCROLL": "pulsar", "CADENA": "pulsar",
    "TYPE": "escribir", "OFFICE": "office", "DRAG": "arrastrar", "DROP_FILE": "arrastrar",
    "COPY": "mirar", "PASTE": "escribir",
    "IMAGE": "office",
    "MAXIMIZE": "ventana",
}
#: Lo que dice su tarjeta mientras el modelo decide.
_PENSANDO = "pensando…"

# Resultado para Atlas: estado, lo no comprobado y los ficheros guardados. Si algo cambió a la
# vista, se toma captura nueva (`_foto_final`).
PLAZO_DE_LA_FOTO_FINAL = 12.0
# Error del modelo sin recuperar (excepción o `success` falso): reintento sin gastar intento, tras
# pausas. Al tercer fallo la misión queda a medias.
PAUSAS_TRAS_UN_FALLO_DEL_MODELO = (5.0, 15.0)
# Corte del túnel: si una acción falla y su PC no está en línea, se espera a
# que vuelva (s), sin llamar al modelo ni contarlo como intento.
ESPERA_POR_LA_PC = 180.0
MIRAR_LA_PC_CADA = 10.0
# Sin agent-desktop, la PC se prepara antes de cortar: se espera como mucho
# PLAZO_PARA_PREPARAR_LA_PC; si se pasa, sigue por detrás.
PLAZO_PARA_PREPARAR_LA_PC = 240.0
# Con la PC en línea, un corte que se rehace no cuenta en MAX_SIN_EFECTO, hasta
# CORTES_SEGUIDOS_SIN_CONTAR cortes seguidos; después cuentan todos.
CORTES_SEGUIDOS_SIN_CONTAR = 3
# Las preguntas caducan tras SEGUNDOS_PARA_CONTESTAR, o lo que quede de misión sin bajar de un
# minuto. Vencida, un permiso es no.
SEGUNDOS_PARA_CONTESTAR = 600.0
MINIMO_PARA_CONTESTAR = 60.0
# Partes a mitad de misión (`_hito`): solo si se pidió por WhatsApp con `minutos` desde
# MINUTOS_PARA_LOS_HITOS. Cada parte es un turno de Atlas.
MINUTOS_PARA_LOS_HITOS = 10
SEGUNDOS_ENTRE_HITOS = 600.0
TOPE_DE_HITOS = 6
# Entre partes, y desde el inicio de la misión, pasan al menos SEGUNDOS_MINIMOS_ENTRE_HITOS; los
# pasos de ese tiempo van en el siguiente.
SEGUNDOS_MINIMOS_ENTRE_HITOS = 240.0
# No son trabajo para el encargo, así que no deciden si la misión quedó a medias. Incluye DONE, que
# puede ir en la bitácora con `y_termina`.
_NO_SON_TRABAJO = _NO_CUENTAN + ("SWITCH_WINDOW", "TODO", "SKILL", "REVISIÓN", "(sin acción)", "CONSULTAR",
                                 "HUMAN_INTERVENTION", "DONE", "MAXIMIZE")
#: Lo que no es una acción sobre la PC (para «K acciones» de « - Duró»).
_NO_SON_ACCIONES = ("(sin acción)", "TODO", "SKILL", "REVISIÓN", "CONSULTAR", "HUMAN_INTERVENTION", "DONE")
# Tope de capturas por entrega (TOPE_DE_CAPTURAS), mandadas juntas con `cuantas_capturas`. Hasta
# TOPE_DE_SUELTOS (4) van sueltas; más, en zip.
TOPE_DE_CAPTURAS = 4
# Un `falta` o `sin_comprobar` que dice «no queda nada» o «todo listo» se descarta: se mira la
# frase entera, nunca solo cómo empieza.
_NADA_SUELTO = r"(?:nada|ninguno|ninguna|ningun|none|null|no|na|n a)"
_QUE_HACER = (r"(?:pendientes?|mas|que hacer|por hacer|sin hacer|que comprobar|por comprobar|que verificar|"
              r"por verificar|que revisar|por revisar|que falte)")
_COSAS = r"(?:tareas?|pasos?|cosas?|acciones?)"
_HECHO = (r"(?:hecho|hecha|hechos|listo|lista|completo|completa|completado|completada|terminado|terminada|comprobado|"
          r"verificado|revisado|guardado|bien|en orden)")
_PIEZA_DE_NADA = (
    rf"(?:{_NADA_SUELTO}(?: {_COSAS})?(?: {_QUE_HACER})*"
    rf"|no (?:queda|quedo|falta|falto|hay) (?:nada|ninguno|ninguna|ningun)(?: {_COSAS})?(?: {_QUE_HACER})*"
    rf"|sin (?:nada )?pendientes?"
    rf"|(?:ya )?(?:(?:esta|quedo|ha quedado) )?todo(?: (?:esta|quedo|ha quedado|fue))? {_HECHO}(?: y {_HECHO})*"
    rf"|(?:ya )?(?:esta|quedo) todo"
    rf"|lo (?:comprobe|verifique|revise|hice) todo|(?:ya )?(?:comprobe|verifique) todo"
    rf"|{_HECHO})")
_NO_QUEDA_NADA = re.compile(rf"^{_PIEZA_DE_NADA}(?: {_PIEZA_DE_NADA})?$")
# Texto que `oficina.redactar` pone cuando una orden de Office falla a mitad,
# y lo anterior sí se hizo.
_LO_ANTERIOR_HECHO = "Lo anterior SÍ quedó hecho"
# Entradas que guarda una tarjeta al recortar el historial del panel
# (`compactar_tarjeta_del_chat`). El historial total guarda 500 entradas.
ENTRADAS_QUE_GUARDA_LA_TARJETA = 40
TURNOS_ENTRE_RECORTES = 50

# Cada cifra del resumen se busca en lo leído; si no está, se devuelve una vez y luego pasa con
# nota. Los códigos (`_es_codigo`) siempre se comparan.
_UNIDADES = frozenset({"%", "gb", "mb", "kb", "tb", "gib", "mib", "kib", "bytes", "ghz", "mhz", "hz", "€", "$", "usd",
                       "eur", "cop", "mxn", "kg", "km", "cm", "mm", "ms", "min", "px", "pt", "fps", "mbps", "gbps"})
#: Palabras que no hacen de etiqueta de una cifra.
_NO_ETIQUETAN = frozenset({
    "del", "las", "los", "una", "uno", "unos", "unas", "que", "con", "por", "para", "como", "mas", "muy", "sus", "son",
    "esta", "este", "esto", "eso", "esa", "ese", "hay", "fue", "era", "sin", "sobre", "entre", "desde", "hasta", "and",
    "the", "tiene", "tienes", "tengo", "queda", "quedan", "dice", "pone", "sale", "unico", "solo", "ahora"})
# Cada texto leído se mira hasta TOPE_DE_UN_TEXTO_LEIDO; de cada forma de cifra
# se recuerdan las últimas TOPE_POR_FORMA.
TOPE_DE_UN_TEXTO_LEIDO = 200000
TOPE_POR_FORMA = 30
# De cada unidad se recuerdan las últimas cantidades distintas leídas
# (TOPE_POR_UNIDAD), para `_sale_de_una_cuenta`.
TOPE_POR_UNIDAD = 60
_TOKEN_DE_DATO = re.compile(r"[^\s«»\"'“”‘’()\[\]{};|<>]+")
_PALABRA_DE_ETIQUETA = re.compile(r"[a-z]{3,}")
# Palabras que indican que una cifra es una cuenta, como «402 GB usados»,
# «el descuento», «quedan 75 GB» o «en total».
_DE_CUENTA = re.compile(r"\b(usad[oa]s?|ocupad[oa]s?|queda[n]?|quedar\w*|total(?:es)?|descuentos?|descontad\w*|diferencias?"
                        r"|suma[ns]?|sumad[oa]s?|resta[n]?|restantes?|sobra[n]?|calculad[oa]s?|aprox\w*|redonde\w*"
                        r"|alrededor|casi)\b")
#: Dónde acaba una frase: un punto que no va entre dos cifras («1.169» no la corta), o «!», «?», «;» y el salto de línea.
_FIN_DE_FRASE = re.compile(r"[!?;\n]|(?<!\d)\.|\.(?!\d)")

# Obra (`_es_obra`) en un lienzo: arrastre izquierdo, o escribir sin `target` ni Intro en ventana
# con lista. Al DONE la revisa `_criticar_el_lienzo`.
_BOTON_DERECHO = ("right", "derecho", "derecha", "der")
# Fallo de paso no rehecho (`_fallos_sin_contar`), por clase: un pulsar lo arregla otro pulsar
# sobre lo mismo; un arrastre no arregla un pulsar.
_CLASE_DEL_PASO = {"CLICK": "pulsar", "DOUBLE_CLICK": "pulsar", "RIGHT_CLICK": "pulsar", "SELECT": "pulsar",
                   "TYPE": "escribir", "PASTE": "escribir", "KEY": "tecla", "DRAG": "arrastrar", "DROP_FILE": "soltar",
                   "OFFICE": "office", "COPY": "copiar", "IMAGE": "imagen", "CADENA": "cadena"}
# Lo que el DONE admite que no salió cuenta si va con `falta` o con el elemento del paso. «No falta
# nada» y «nada pendiente» no cuentan.
_LO_ADMITE = re.compile(r"\b(no pude|no se pudo|no lo pude|no logre|no consegui|no salio|no se hizo|no lo hice|no hice|"
                        r"fallo|fallaron|fallaba|sin poder|quedo sin|no funciono|no se dejo|no se aplico|no le di|no quedo|"
                        r"(?<!\bno )(?<!\bnada )faltan?|a medias|(?<!\bnada )pendientes?|no termine|sin terminar|"
                        r"no llegue a|quedo por hacer|quedaron por hacer)\b")
# Lo que da por bueno el DONE si el revisor lo ve mal (`_lo_da_por_bueno`,
# `_done_contra_el_revisor`).
_LO_DA_POR_BUENO = re.compile(r"\b(claramente|perfect[oa]s?|perfectamente|impecables?|identic[oa]s?|fielmente|"
                              r"exactamente igual|excelentes?|de maravilla|quedo genial|muy bien hech[oa]s?|se ve bien|"
                              r"quedo bien|queda bien|todo bien|"
                              r"tod[oa]s?(?: \w+){0,2} (?:limpi[oa]s?|limpiamente|sin fallos|sin errores|sin problemas))\b")
# «Limpio», «sin fallos», «sin errores» o «sin problemas» dan por bueno solo si hablan del conjunto
# y la frase no lo niega; «todo bien», siempre.
_LO_NIEGA = re.compile(r"\b(no|nunca|ni|tampoco|lejos de)\b")
_CLARAMENTE_MAL = ("no", "peor", "menos")
# No se devuelve el DONE que recoge lo que ve el revisor ni el que dice que se equivoca: quien lee
# tiene las dos notas. Lo falso se dice en el DONE.
_ADMITE_LO_QUE_VE = re.compile(r"\b(no se parecen?|se parecen? poco|poco que ver|bocetos?|bosquejos?|no quedo (?:como|igual|"
                               r"bien|parecid)|no salio como|no es lo que|no logre|no consegui|no pude|"
                               r"no porque|siguen?\b|sin arreglar|no supe|no (?:lo|la|los|las) arregle|no se arreglo)")
# Detecta un punto del revisor contestado como «2) no, porque…» o «2. No»,
# sobre el texto tal cual.
_UN_PUNTO_QUE_NO = re.compile(r"(?<![\d.,])\d+\s*[).:\-–]\s*no\b", re.IGNORECASE)
_EL_REVISOR_SE_EQUIVOCA = re.compile(r"\b(revisor(?: \w+){0,3} (?:vio mal|ve mal|se equivoc\w*|se confund\w*|no tiene razon|"
                                     r"no acierta|esta equivocad\w*)|no es cierto|no es verdad)\b")
# Revisa un trabajo hecho a mano fuera de Office. El espacio se juzga solo en lo que creó la
# misión, no en el lienzo o la página ya existentes.
_LO_HECHO_A_MANO = (
    "LO QUE MIRAS ES UN TRABAJO HECHO EN UNA VENTANA (un dibujo, un diseño, algo creado o movido con el ratón). Júzgalo como "
    "lo vería quien lo pidió, con franqueza: ¿se parece a lo que pidió?, ¿está bien hecho?, ¿usa bien el espacio que tenía "
    "(si es algo nuevo que hizo el agente en esta misión: no apretado en un rincón de un sitio de trabajo mucho mayor; si es "
    "algo de la persona que ya existía, su imagen o su documento, no pidas agrandar su lienzo ni su página)?, ¿qué cambiar? "
    "En lo nuevo, pregúntate en concreto: ¿aprovecha el espacio de trabajo disponible, o quedó pequeño frente a la ventana, "
    "apretado o pegado a un borde (algo cortado por el borde también cuenta)? Si es así, es un problema y va con su arreglo. "
    "Que no se parezca a lo pedido es gravedad alta, y el `resumen` lo dice con esas palabras. Si se ve hecho a base de "
    "muchos pasos sueltos (trazos rectos, clics uno a uno) y el programa tiene a la vista herramientas que lo harían mejor "
    "(formas, texto, relleno, plantillas, deshacer), dilo en el arreglo.")
_SOLO_A_MANO = "No es un documento: las letras y la paleta de Atlas no cuentan aquí."
# Dura `TURNOS_CON_LA_PREGUNTA_DEL_SITIO` turnos seguidos, hasta la primera creación a la vista. En
# un juego sin creaciones no se arrastra.
TURNOS_CON_LA_PREGUNTA_DEL_SITIO = 3
# Con `_nada_donde_iba`: un píxel cuenta si alguno de sus tres colores cambia más de 24; «nada» es
# menos de 6 píxeles en la caja del arrastre.
UMBRAL_DONDE_IBA = 24
PIXELES_DONDE_IBA = 6
# Devoluciones del DONE por pasos fallidos que no cuentan (`_fallos_sin_contar`): cada fallo, una
# vez; como mucho 2 en toda la misión.
TOPE_DE_DEVOLUCIONES_POR_FALLOS = 2


def _sin_tildes(texto) -> str:
    """En minúsculas, sin tildes ni las marcas invisibles de dirección (Configuración escribe «‎1/‎06/‎2026»)."""
    texto = re.sub(r"[‎‏‪-‮⁦-⁩﻿]", "", str(texto or ""))
    texto = unicodedata.normalize("NFD", texto.replace(" ", " ").replace(" ", " ").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def _datos_de(texto, con_frase: bool = False) -> list:
    """Devuelve las cifras de un texto como [{crudo, valor, forma, unidad, etiquetas}]. `valor`
    sirve para comparar, sin separadores ni ceros a la izquierda; `forma` cambia cada cifra por 9
    y la coma por el punto.
    """
    # Sin marcas invisibles, con las mayúsculas: el dato tal como se escribió.
    # La comparación es en llano.
    texto = re.sub(r"[‎‏‪-‮⁦-⁩﻿]", "", str(texto or ""))[:TOPE_DE_UN_TEXTO_LEIDO]
    salen = []
    fines = [f.start() for f in _FIN_DE_FRASE.finditer(texto)] if con_frase else []
    for m in _TOKEN_DE_DATO.finditer(texto):
        dicho = m.group(0).strip(".,:;!?¡¿-–—/*_")
        crudo = _sin_tildes(dicho)
        if not any(c.isdigit() for c in crudo):
            continue
        unidad, fin = "", m.end()
        pegada = re.match(r"^(.*\d)([a-z%€$]+)$", crudo)
        if pegada and pegada.group(2) in _UNIDADES:
            crudo, unidad = pegada.group(1), pegada.group(2)
        elif crudo[:1] in "$€" and crudo[1:2].isdigit():
            crudo, unidad = crudo[1:], crudo[:1]
        else:
            detras = re.match(r"[ \t]*([a-z%€$]+)", _sin_tildes(texto[m.end():m.end() + 12]))
            if detras and detras.group(1) in _UNIDADES:
                unidad, fin = detras.group(1), m.end() + detras.end()
        grupos = [g for g in re.split(r"[^0-9a-z]+", crudo) if g]
        valor = "".join((g.lstrip("0") or "0") if g.isdigit() else g for g in grupos)
        if not valor:
            continue
        antes = [p for p in _PALABRA_DE_ETIQUETA.findall(_sin_tildes(texto[max(0, m.start() - 60):m.start()]))
                 if p not in _NO_ETIQUETAN]
        despues = [p for p in _PALABRA_DE_ETIQUETA.findall(_sin_tildes(texto[fin:fin + 40].split("\n", 1)[0]))
                   if p not in _NO_ETIQUETAN and p not in _UNIDADES]
        dato = {"crudo": dicho, "valor": valor, "unidad": unidad, "forma": re.sub(r"\d", "9", crudo).replace(",", "."),
                "etiquetas": frozenset(([antes[-1][:5]] if antes else []) + ([despues[0][:5]] if despues else [])),
                "antes": antes[-1][:5] if antes else "", "despues": despues[0][:5] if despues else "",
                "cantidades": _cantidades(crudo)}
        if con_frase:
            desde = max((f + 1 for f in fines if f < m.start()), default=0)
            hasta = min((f for f in fines if f >= fin), default=len(texto))
            propias = ([antes[-1]] if antes else []) + ([despues[0]] if despues else [])
            dato["cuenta"] = (any(_DE_CUENTA.fullmatch(p) for p in propias)
                              or (not despues and bool(_DE_CUENTA.search(_sin_tildes(texto[desde:hasta])))))
        salen.append(dato)
    return salen


def _cantidades(crudo) -> list:
    """Cifras escritas, sin unidad, para las cuentas: [(valor, decimales)]. «62,7» da [(62.7, 1)];
    «1.299» da las dos lecturas, de miles y decimal. [] si no es cantidad.
    """
    s = str(crudo or "")
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", s):
        return []
    separadores = re.findall(r"[.,]", s)
    if not separadores:
        return [(float(s), 0)]
    if len(set(separadores)) == 2:
        decimal = separadores[-1]
        if s.count(decimal) != 1:
            return []
        entero, _sep, fraccion = s.rpartition(decimal)
        return [(float(re.sub(r"[.,]", "", entero) + "." + fraccion), len(fraccion))]
    partes = s.split(separadores[0])
    if len(partes) > 2:
        return [(float("".join(partes)), 0)] if all(len(p) == 3 for p in partes[1:]) else []
    entero, fraccion = partes
    salen = [(float(entero + "." + fraccion), len(fraccion))]
    if len(fraccion) == 3:
        salen.append((float(entero + fraccion), 0))
    return salen


def _es_codigo(dato: dict) -> bool:
    """Identificador o código, que no sale de una cuenta: letras junto a cifras («24H2»), dos
    separadores o más («1.2.3», «13:29:54») o, sin unidad, un separador con cuatro cifras o más
    detrás.
    """
    forma = dato["forma"]
    return (_de_identificador(forma) or bool(re.search(r"[a-z]", forma)) or len(re.findall(r"[./:-]", forma)) >= 2
            or (not dato["unidad"] and bool(re.search(r"[./:-]9{4,}", forma))))


def _misma_etiqueta(dato: dict, leido: dict) -> bool:
    """Si el resumen lleva palabra detrás, la leída tiene que llevar la misma («62,8 GB libres» y
    «62,7 GB libre»); si no, la de delante.
    """
    if dato.get("despues"):
        return dato["despues"] == leido.get("despues")
    return bool(dato.get("antes")) and dato["antes"] == leido.get("antes")


def _de_identificador(forma: str) -> bool:
    """Identificador (letras entre cifras, «24H2»): no sale de una cuenta."""
    return bool(re.search(r"9[a-z]+9", forma))


def _dato_comprobable(dato: dict) -> bool:
    """Se compara si es un identificador, una cifra con separadores o un número de tres cifras o
    más. Uno o dos dígitos sueltos no.
    """
    forma = dato["forma"]
    return _de_identificador(forma) or bool(re.search(r"9[./:-]9", forma)) or forma.count("9") >= 3


def _tipo_de_accion(comando: str, fisico: bool = False) -> str:
    """Tipo de acción para el color de su línea: «fisico» si se hizo con el ratón y el teclado
    reales.
    """
    return "fisico" if fisico else _TIPOS_DE_ACCION.get(str(comando or "").upper(), "")


# Lo que solo mira, para la línea de la tarjeta del panel. Va aparte de `oficina._VERBOS`, que no
# tiene `leer` porque alimenta la pregunta de permiso.
_VERBOS_DE_LA_LINEA = {"leer": "leer el documento"}


def _office_en_llano(programa: str, operaciones: list) -> str:
    """Describe en llano lo que haría una orden OFFICE, como «escribir texto y dar formato en Word».
    Usa los verbos de `oficina._VERBOS` y los de `_VERBOS_DE_LA_LINEA`.
    """
    verbos = []
    for o in operaciones or []:
        op = o.get("op") if isinstance(o, dict) else ""
        verbo = (_VERBOS_DE_LA_LINEA.get(op) or getattr(oficina, "_VERBOS", {}).get(op)) if op else ""
        if verbo and verbo not in verbos:
            verbos.append(verbo)
    if not verbos:
        return ""
    nombre = getattr(oficina, "NOMBRES", {}).get(programa)
    return (", ".join(verbos[:-1]) + (" y " if len(verbos) > 1 else "") + verbos[-1]
            + (f" en {nombre}" if nombre else ""))


def _b64(ruta: str) -> str:
    try:
        with open(ruta, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except Exception:
        return ""


def _tipo_de_imagen(b64: str) -> str:
    """El tipo de una imagen en base64. Las capturas de la PC llegan en JPEG."""
    return "image/jpeg" if str(b64 or "").startswith("/9j/") else "image/png"


def _corto(texto, tope: int = 60) -> str:
    """Un texto en una línea y como mucho `tope` caracteres, para contarlo."""
    texto = " ".join(str(texto or "").split())
    return texto if len(texto) <= tope else texto[:tope - 1] + "…"


def _llano_envio(texto) -> str:
    """Un texto enviado, para saber si otro es el mismo: sin mayúsculas ni espacios de más."""
    return " ".join(str(texto or "").split()).casefold()


def _cuanto_tiempo(segundos) -> str:
    """Un tiempo dicho en llano: «3 min», «1 min», «45 s»."""
    try:
        s = max(0.0, float(segundos or 0))
    except (TypeError, ValueError):
        s = 0.0
    return f"{max(1, round(s / 60))} min" if s >= 60 else f"{s:.0f} s"


def _en_llano_con_espacios(texto) -> str:
    """Minúsculas, sin tildes y cada signo cambiado por un espacio; a diferencia de `_llano`, no
    pega las palabras. «¡Nada, quedó todo hecho!» da «nada quedo todo hecho».
    """
    texto = unicodedata.normalize("NFD", str(texto or "").lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^0-9a-z]+", " ", texto).split())


def _lo_da_por_bueno(texto) -> str:
    """Palabra con que un resumen da por bueno lo hecho (`_LO_DA_POR_BUENO`), o vacía. Una parte de
    frase que la niegue (`_LO_NIEGA`) no cuenta; `_CLARAMENTE_MAL` tampoco.
    """
    for frase in _FIN_DE_FRASE.split(str(texto or "")):
        for parte in re.split(r"[,:]", frase):
            llano = _en_llano_con_espacios(parte)
            for hallado in _LO_DA_POR_BUENO.finditer(llano):
                if _LO_NIEGA.search(" ".join(llano[:hallado.start()].split()[-4:])):
                    continue
                if hallado.group(1) == "claramente" and llano[hallado.end():].split()[:1] in [[x] for x in _CLARAMENTE_MAL]:
                    continue
                return hallado.group(1)
    return ""


def _dice_el_punto(texto, n) -> bool:
    """¿Nombra el resumen el punto `n` del revisor por su número? «1) arreglado», «1. …», «(1)»,
    «punto 1», «los puntos 1 y 2». Un decimal («1.5») no cuenta.
    """
    try:
        n = int(n)
    except (TypeError, ValueError):
        return False
    patron = (rf"\bpuntos?\s+(?:\d+\s*(?:,|y|e)\s*)*{n}(?!\d)|(?<![\d.,]){n}\s*[).:\-–](?!\d)|\(\s*{n}\s*\)")
    return bool(re.search(patron, str(texto or ""), re.IGNORECASE))


def _nada_donde_iba(ruta_antes, ruta_despues, datos) -> Optional[bool]:
    """True si la caja de un arrastre (`x`, `y` a `to_x`, `to_y`, de 0 a 1000) tiene menos de
    PIXELES_DONDE_IBA píxeles distintos; None si no se sabe. Compara en color y a tamaño real.
    Usar con `asyncio.to_thread`.
    """
    try:
        from PIL import Image, ImageChops
    except Exception:
        return None
    try:
        xs = sorted(float(datos[k]) / 1000.0 for k in ("x", "to_x"))
        ys = sorted(float(datos[k]) / 1000.0 for k in ("y", "to_y"))
    except (KeyError, TypeError, ValueError):
        return None
    try:
        with Image.open(ruta_antes) as antes, Image.open(ruta_despues) as despues:
            if antes.size != despues.size or min(antes.size) <= 0:
                return None
            ancho, alto = antes.size
            caja = (max(0, int((xs[0] - 0.02) * ancho)), max(0, int((ys[0] - 0.02) * alto)),
                    min(ancho, int((xs[1] + 0.02) * ancho) + 1), min(alto, int((ys[1] + 0.02) * alto) + 1))
            if caja[2] <= caja[0] or caja[3] <= caja[1]:
                return None
            diferencia = ImageChops.difference(antes.convert("RGB").crop(caja), despues.convert("RGB").crop(caja))
        rojo, verde, azul = diferencia.split()
        mayor = ImageChops.lighter(ImageChops.lighter(rojo, verde), azul)
        cambiados = mayor.point(lambda v: 255 if v > UMBRAL_DONDE_IBA else 0).histogram()[255]
        return cambiados < PIXELES_DONDE_IBA
    except Exception:
        return None


def _de_verdad(texto, tope: int = 300) -> str:
    """Deja un campo del DONE (`falta`, `sin_comprobar`) en una línea de hasta `tope` caracteres;
    vacío si dice que no queda nada (`_NO_QUEDA_NADA`).
    """
    limpio = " ".join(str(texto or "").split())
    llano = _en_llano_con_espacios(limpio)
    if not llano or _NO_QUEDA_NADA.match(llano):
        return ""
    return _corto(limpio, tope)


def _lo_copiado(pp) -> str:
    """Resume lo copiado para el estado: de dónde, cuánto y el principio, en como mucho
    FILAS_DE_LO_COPIADO filas y TOPE_DE_LO_COPIADO caracteres. Vacío si no hay nada.
    """
    if not isinstance(pp, dict) or not pp.get("texto"):
        return ""
    cabeza = (f"LO QUE TIENES COPIADO (de {pp.get('origen')}: {pp.get('medida')}; está en el portapapeles de la misión, "
              f"no en el suyo; PASTE lo pega entero):")
    textos = pp.get("textos") or []
    if textos:
        lineas = [" | ".join(str(c) for c in f) for f in textos[:FILAS_DE_LO_COPIADO]]
        resto = len(textos) - len(lineas)
        cuerpo = "\n".join(lineas)[:TOPE_DE_LO_COPIADO] + (f"\n… (y {resto} filas más)" if resto > 0 else "")
    else:
        texto = str(pp["texto"])
        cuerpo = texto[:TOPE_DE_LO_COPIADO] + (f"\n… (y {len(texto) - TOPE_DE_LO_COPIADO} caracteres más)"
                                              if len(texto) > TOPE_DE_LO_COPIADO else "")
    return cabeza + "\n" + cuerpo


def _ops_de_office(datos: dict) -> list:
    """Los nombres de las operaciones de una orden de OFFICE, como las entiende el ayudante (con sus alias)."""
    ops = datos.get("operaciones") or datos.get("operations") or datos.get("ops") if isinstance(datos, dict) else None
    ops = [ops] if isinstance(ops, dict) else ops if isinstance(ops, list) else []
    alias = getattr(oficina, "_ALIAS_DE_OP", {}) or {}
    nombres = []
    for o in ops:
        if not isinstance(o, dict):
            continue
        op = str(o.get("op") or o.get("operacion") or o.get("operación") or "").strip().lower()
        if op:
            nombres.append(alias.get(op, op))
    return nombres


def _office_cambia_el_documento(datos: dict) -> bool:
    """Indica si la orden de OFFICE cambia el documento: todo menos leer, fotografiarlo o guardarlo.
    `celdas` también lo cambia: no pide mirada, pero sí la foto final.
    """
    return any(op not in oficina.SOLO_MIRAN and op != "guardar" for op in _ops_de_office(datos))


def _office_solo_mira(datos: dict) -> bool:
    """Indica si la orden de OFFICE solo lee o mira (`leer`, `revisar`, `fotos`). Sin ninguna
    operación reconocida cuenta como solo mirar.
    """
    return all(op in oficina.SOLO_MIRAN for op in _ops_de_office(datos))


# Si la respuesta trae un aviso de `_AVISOS_DEL_AYUDANTE`, `y_termina` no cierra la misión: el
# modelo lo lee en su turno.
_AVISOS_DEL_AYUDANTE = ("OJO, revisa", "no entiende esa fórmula", "⚠", "IGUAL que antes")


# Memoria de la última misión de escritorio. Caduca tras HORAS_QUE_VALE_LO_DE_ANTES horas; si un
# reinicio la corta, el arranque lo cuenta al modelo.
HORAS_QUE_VALE_LO_DE_ANTES = 12
# Momento en que arrancó este proceso: lo que se apuntó antes es de un Atlas anterior.
ARRANQUE = time.time()
# Fotos del chat del panel que mira el modelo: como mucho una cada SEGUNDOS_ENTRE_FOTOS_DEL_CHAT.
# Se guardan las últimas FOTOS_DEL_CHAT_QUE_SE_GUARDAN.
SEGUNDOS_ENTRE_FOTOS_DEL_CHAT = 45
FOTOS_DEL_CHAT_QUE_SE_GUARDAN = 300
# Fichas de habilidad del escritorio: como mucho TOPE_DE_HABILIDADES por misión.
TOPE_DE_HABILIDADES = 3

# Foto para el modelo tras cada cambio visible en Word, Excel o PowerPoint, como mucho
# LADO_DE_LA_MIRADA px. La original va al chat.
LADO_DE_LA_MIRADA = 1280
TOPE_DE_LA_MIRADA = 240  # caracteres de una mirada
TOPE_DE_VOY_A = 90  # caracteres de lo que va a hacer
MIRADAS_EN_EL_ESTADO = 3  # Últimas miradas: se releen cada turno y van al parte.
# Con una ficha de aspecto cargada se mira lo que se hace (`_modo_diseno`). `diseno` es el criterio
# fijo, no de un programa.
_FICHAS_DE_DISENO = frozenset({"word", "excel", "powerpoint", "diseno"})
# Acompaña a cada imagen (`Escritorio._pendiente`). Las coordenadas `x` e `y` no valen en la
# pantalla entera ni en fotos de un documento.
_NOTAS_DE_LA_IMAGEN = {
    "ventana": ("la ventana", "Va adjunta la captura de {que} tal como está AHORA. Mírala para lo que la lista no dice y "
                              "cuenta en `mirada` lo que ves. Para actuar: los números, si lo que buscas está en la "
                              "lista; si no, `x` e `y` (de 0 a 1000) sobre esta imagen."),
    "mirada": ("la ventana", "Va adjunta la foto de cómo quedó {que} tras tu acción: míralo como lo verá él y cuéntalo en "
                             "`mirada` (qué se ve, qué falla y qué vas a hacer). Si algo se ve mal, arréglalo; en Office "
                             "se arregla con OFFICE, no por coordenadas."),
    "pantalla": ("la pantalla entera", "Va adjunta la captura de {que}: cuenta en `mirada` lo que ves. Para pulsar algo, "
                                       "elige antes su ventana: las coordenadas van sobre la captura de una ventana, no "
                                       "sobre esta."),
    "paginas": ("sus páginas", "Van adjuntas las fotos de {que} tal como las verá él: cuéntalas en `mirada` (texto que se "
                               "sale o se corta, títulos sin su color o su letra, espacios raros, páginas vacías). Lo que "
                               "haya que arreglar, con OFFICE."),
    # Números solo en la copia del modelo. En ventanas clásicas, doble clic, clic derecho o lo que
    # no admite pulsarse va al ratón real (`_clic_fisico`).
    "ventana_numerada": ("la ventana", "Va adjunta la captura de {que}, tal como está AHORA. Mírala para lo que la lista "
                                       "no dice y cuenta en `mirada` lo que ves. Los números amarillos son los de la "
                                       "lista: pulsa con `target` (va por la lista, más seguro que adivinar el punto); `x` "
                                       "e `y` (de 0 a 1000) sobre esta imagen, solo para lo que no lleva número."),
    "zoom": ("una zona de la ventana", "Va adjunta {que}: la zona que pediste, de cerca. Cuenta en `mirada` lo que lees. "
                                       "Si das `x` e `y` en el turno siguiente, van sobre ESTA imagen ampliada: el "
                                       "sistema las lleva a su sitio en la ventana."),
    # Imagen creada por el modelo: es un fichero, no una ventana, y no lleva coordenadas.
    "imagen": ("la imagen que creaste", "Va adjunta {que}. Júzgala como un diseñador ANTES de colocarla y cuéntalo en "
                                        "`mirada`: ¿es lo que pide el encargo?, ¿se ve bien (sin letras deformes, manos o "
                                        "caras raras, cortes)?, ¿le van los colores y el estilo del documento? Si no sirve, "
                                        "IMAGE otra vez con la descripción corregida (o con `base` para retocar esta); si "
                                        "sirve, colócala con OFFICE `imagen`. Es un fichero, no una ventana: sobre ella no "
                                        "se pulsa nada."),
}
# En la bitácora, sustituye «la tienes delante» por «la viste en el turno N» cuando la
# imagen ya no está (`_ya_vista`).
_LA_TIENES_DELANTE = (
    (re.compile(r"la tienes delante en el turno siguiente(?:; cuéntala en `mirada`)?"), "la viste en el turno {n}"),
    (re.compile(r"Tienes la captura de cómo (?:está ahora|quedó)\."), "(La viste en el turno {n}.)"),
    (re.compile(r"Tienes su captura delante\."), "(La viste en el turno {n}.)"),
    # De un documento pueden llegar varias fotos, así que la frase puede decir «las N fotos».
    (re.compile(r"Tienes delante (la foto|las \d+ fotos) de"), r"Viste en el turno {n} \1 de"),
)
# Las fotos de un documento se limitan con `ventanas.FOTOS_AL_MODELO`.
TOPE_DE_IMAGENES_POR_TURNO = 3
# Como mucho TOPE_DE_FICHEROS por misión, solo de `_CARPETAS_QUE_SE_PASAN`. Cuenta también lo que
# suelta DROP_FILE.
TOPE_DE_FICHEROS = 20
_CARPETAS_QUE_SE_PASAN = ("archivos", "workspace")
_EXTENSIONES_DE_IMAGEN = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")

# Revisor de diseño: lo grave (gravedad alta o media) vuelve al modelo como «CRÍTICA DEL DISEÑO»,
# como mucho TOPE_DE_VUELTAS_DE_DISENO veces.
ROL_DEL_CRITICO = "desktop_critic"
TOPE_DE_VUELTAS_DE_DISENO = 2
PLAZO_DEL_CRITICO = 60.0
# En misión por tiempo, la revisión se adelanta si quedan menos de
# SEGUNDOS_PARA_ADELANTAR_LA_REVISION segundos: en el último turno ya no cabe.
SEGUNDOS_PARA_ADELANTAR_LA_REVISION = 120.0
# «off» en `ATLAS_CRITICO_DEL_ESCRITORIO` apaga el revisor de diseño.
# Sin ficha `diseno` se usa `_CRITERIO_DE_RESPALDO`.
_CRITERIO_DE_RESPALDO = (
    "EL CRITERIO (fijo): jerarquía clara y cada nivel de título siempre igual; rejilla y alineación; aire; como mucho dos "
    "letras y tres colores; contraste de 4,5:1 o más entre la letra y su fondo; nada cortado ni desbordado («###», texto "
    "que se sale de su caja, un gráfico encima de los datos); cuerpo de 11 pt o más en Word y de 14 pt o más en "
    "diapositivas; imágenes proporcionadas. La paleta de Atlas: en Excel, principal #1B365D y filas alternas #F2F5F8; en "
    "Word, la del diseño de Atlas que lleve. Nada inventado: mejorar el aspecto nunca es añadir contenido.")
_INSTRUCCION_DEL_CRITICO = (
    "Eres el revisor de diseño de Atlas. Un agente acaba de trabajar en un documento (o en una ventana) de la PC de una "
    "persona y va a darlo por terminado. Tú no tocas nada: miras las imágenes adjuntas, que son lo que verá ella, y los "
    "HECHOS DE DISEÑO medidos por dentro (si los hay), y lo juzgas con el criterio de arriba, siempre el mismo. Contesta "
    "con `revision_de_diseno`:\n"
    "- `veredicto`: «listo» si se puede entregar así; «arreglar» si hay algo de gravedad alta o media.\n"
    "- `problemas`: como mucho 6, los más importantes primero. Cada uno con dónde está (en llano), qué falla, el arreglo "
    "concreto (qué letra, tamaño, color o alineación; qué columna ensanchar), su gravedad y, si se ve en una imagen, su "
    "número en `imagen` y su `zona` [x, y, ancho, alto] de 0 a 1000 sobre esa imagen.\n"
    "- Gravedad alta: lo que lo estropea (texto cortado o que no se lee, «###», un gráfico encima de los datos, una página "
    "en blanco). Media: lo que se nota (títulos de un mismo nivel distintos, colores fuera de la paleta, desalineado, sin "
    "aire). Baja: un detalle de gusto.\n"
    "- Lo que no se ve en las imágenes ni dicen los hechos, no lo cuentes. Nunca pidas añadir contenido que el encargo no "
    "dio (cifras, nombres, logos, textos, imágenes): solo cómo se ve lo que hay.\n"
    # Un documento que ya existía conserva su letra, colores y estilo: no se juzgan con la paleta
    # de Atlas, salvo que el encargo pida cambiarlos.
    "- Juzga lo que hizo el agente (te lo dice LO QUE HIZO EL AGENTE). Si el documento ya existía (es de la persona) y el "
    "encargo no pide cambiar su aspecto, la letra, los colores y el estilo que ya traía son los suyos: no son un problema "
    "aunque estén fuera de la paleta. Ahí solo cuentan lo cortado o desbordado, «###», lo que no se lee y lo que el agente "
    "estropeó o dejó distinto de lo que ya había.\n"
    "- En la segunda vuelta, mira si se arregló lo que señalaste; no busques detalles nuevos de gravedad baja.\n"
    "Todo en español llano.")
# Cuenta las copias de `_a_las_vistas` desde 1 en cada proceso.
_VISTAS_COPIADAS = itertools.count(1)
_EXTENSIONES_DE_OFFICE = {
    "word": (".docx", ".docm", ".doc", ".rtf", ".odt", ".txt", ".pdf"),
    "excel": (".xlsx", ".xlsm", ".xls", ".csv", ".ods", ".pdf"),
    "powerpoint": (".pptx", ".pptm", ".ppt", ".ppsx", ".odp", ".pdf"),
}


def _critico_encendido() -> bool:
    """Revisor de diseño encendido salvo que `ATLAS_CRITICO_DEL_ESCRITORIO` diga «off».
    Lo lee `core.config.critico_del_escritorio_encendido`.
    """
    from core.config import critico_del_escritorio_encendido
    return critico_del_escritorio_encendido()


def _nota_de_la_imagen(vista: dict) -> str:
    """Nota para el modelo sobre una imagen, según su tipo."""
    de_que, nota = _NOTAS_DE_LA_IMAGEN.get(str(vista.get("tipo") or ""), _NOTAS_DE_LA_IMAGEN["ventana"])
    dicho = nota.format(que=str(vista.get("rotulo") or "").strip() or de_que)
    return dicho + (" " + str(vista["superficie"]) if vista.get("superficie") else "")


def _hubo_cambio(texto, contar_la_foto: bool = True) -> bool:
    """Si «qué cambió» (`AgenteDeEscritorio._que_cambio`) dice que la ventana cambió. No lo dicen
    «Nada en la lista.», «La foto quedó igual…» ni «No pude releer…»; «En la foto cambió…», solo
    con `contar_la_foto`.
    """
    ignorar = ("Nada en la lista", "La foto quedó igual", "No pude releer") + (() if contar_la_foto else ("En la foto",))
    return any(linea.strip() and not linea.strip().startswith(ignorar) for linea in str(texto or "").split("\n"))


_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")


def _hoy_en_palabras() -> str:
    """Devuelve la fecha de hoy en palabras, según el reloj del usuario."""
    try:
        from core.entorno import ahora_del_usuario
        d = ahora_del_usuario()
    except Exception:
        import datetime
        d = datetime.datetime.now()
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]} de {d.year}"


def _desviado(variable: str, por_defecto) -> str:
    """Devuelve la ruta de la variable de entorno `variable`, o `por_defecto`.
    Con «off» no hay ruta.
    """
    valor = str(os.environ.get(variable) or "").strip()
    if valor.lower() == "off":
        return ""
    return valor or por_defecto()


def ruta_de_la_memoria() -> str:
    from core.paths import dato
    return _desviado("ATLAS_MEMORIA_DEL_ESCRITORIO", lambda: dato("escritorio_ultima.json"))


def _equipo_de(t) -> dict:
    """Dónde corrió una misión: `equipo` (node_id del Sentinel; "" si es esta máquina), `maquina`,
    `tipo`, `nombre` y si es la principal. La memoria solo pasa a la siguiente en esa misma PC.
    """
    return _equipo_del_nodo(getattr(t, "nodo", None))


def _equipo_del_nodo(nodo) -> dict:
    if nodo is None:
        return {"equipo": "", "maquina": "", "principal": True, "tipo": "", "nombre": ""}
    return {"equipo": str(getattr(nodo, "node_id", "") or ""),
            "maquina": str(getattr(nodo, "hostname", "") or getattr(nodo, "name", "") or "").strip().lower(),
            "principal": transporte.es_la_principal(nodo),
            "tipo": str(getattr(nodo, "tipo", "") or ""),
            "nombre": " ".join(str(getattr(nodo, "apodo", "") or getattr(nodo, "name", "") or getattr(nodo, "hostname", "")
                                   or "").split())}


def _equipo_pedido(target) -> Optional[dict]:
    """Equipo pedido para una misión que no llegó a abrir su transporte, esté o no conectado. Si ya
    no está en el registro, devuelve su identificador; None si no se pidió ninguno: va a la PC
    principal.
    """
    pedido = str(target or "").strip()
    if not pedido:
        return None
    try:
        from core.node_manager import node_manager
        nodo = node_manager._nodos.get(pedido)
    except Exception:
        nodo = None
    if nodo is not None:
        return _equipo_del_nodo(nodo)
    try:
        from core.entorno import _FORMA_ID_DE_EQUIPO
        if not _FORMA_ID_DE_EQUIPO.match(pedido):
            return None
    except Exception:
        return None
    return {"equipo": pedido, "maquina": "", "principal": False, "tipo": "", "nombre": ""}


def pc_de_la_memoria(m: dict) -> dict:
    """En qué PC fue la misión de la memoria `m`.

    `{"principal": True}` si fue en la principal, aquí o no se sabe.
    Si no, `dispositivo` "" significa que allí no se puede seguir.
    """
    m = m if isinstance(m, dict) else {}
    equipo = str(m.get("equipo") or "")
    if not equipo:
        return {"principal": True}
    try:
        from core.node_manager import node_manager
        nodo = node_manager._nodos.get(equipo)
        if nodo is None and m.get("tipo") == "permanente" and m.get("maquina"):
            # Un Sentinel nuevo en la misma máquina lo sustituye (por nombre de red entre
            # permanentes, como `node_manager`).
            nodo = next((n for n in list(node_manager._nodos.values()) if getattr(n, "tipo", "") == "permanente"
                         and str(getattr(n, "hostname", "") or "").strip().lower() == m["maquina"]), None)
        if nodo is not None and node_manager.es_principal(nodo):
            return {"principal": True}
    except Exception:
        nodo = None
    if nodo is not None:
        nombre = " ".join(str(getattr(nodo, "nombre_visible", "") or getattr(nodo, "name", "") or equipo).split())
        return {"principal": False, "nombre": f"la PC «{nombre}»", "dispositivo": nombre}
    if m.get("principal"):
        return {"principal": True}
    nombre = " ".join(str(m.get("nombre") or m.get("maquina") or equipo).split())
    return {"principal": False, "nombre": f"la PC «{nombre}»", "dispositivo": ""}


def leer_la_memoria() -> dict:
    """La memoria de la última misión de escritorio ({} si no hay)."""
    try:
        with open(ruta_de_la_memoria(), encoding="utf-8") as f:
            datos = json.load(f)
        return datos if isinstance(datos, dict) else {}
    except Exception:
        return {}


def guardar_la_memoria(datos: dict) -> None:
    ruta = ruta_de_la_memoria()
    if not ruta:
        return
    try:
        from core.paths import escribir_entero
        escribir_entero(ruta, json.dumps(datos, ensure_ascii=False))
    except Exception:
        pass


def _carpeta_de_las_vistas() -> str:
    from core.paths import app_root
    return _desviado("ATLAS_VISTAS_DEL_ESCRITORIO",
                     lambda: os.path.join(app_root(), "workspace", "escritorio", "vistas"))


def habilidades_del_escritorio() -> list:
    """Fichas de `prompts/escritorio/skills/`: [{id, nombre, descripcion, programas, palabras,
    texto, fichero}]. `ATLAS_HABILIDADES_DEL_ESCRITORIO` cambia la carpeta, o «off».
    """
    from core.paths import app_root
    carpeta = _desviado("ATLAS_HABILIDADES_DEL_ESCRITORIO",
                        lambda: os.path.join(app_root(), "prompts", "escritorio", "skills"))
    fichas = []
    try:
        from os_agent.validator import leer_frontmatter
        nombres = sorted(os.listdir(carpeta)) if carpeta else []
    except Exception:
        return fichas
    for fichero in nombres:
        if not fichero.endswith(".md"):
            continue
        try:
            meta, cuerpo = leer_frontmatter(os.path.join(carpeta, fichero))
        except Exception:
            continue
        if meta.get("enabled") is False or not str(cuerpo or "").strip():
            continue
        fichas.append({
            "id": fichero[:-3], "nombre": str(meta.get("name") or fichero[:-3]),
            "descripcion": str(meta.get("description") or ""), "texto": str(cuerpo).strip(), "fichero": fichero,
            "programas": [p for p in (_llano(x) for x in str(meta.get("programas") or "").split(",")) if p],
            "palabras": [p for p in (_llano(x) for x in str(meta.get("palabras") or "").split(",")) if p]})
    return fichas


# Corta el nombre en puntuación o en una palabra de enlace u orden. Las comillas no cortan:
# «Word «Informe final»» nombra programa y título.
_FIN_DEL_NOMBRE = re.compile(r"[,.;:!?()\n]|\s(?:que|donde|y|e|o|u|para|en|con|al?|sin|porque|como|hasta|tras|"
                             r"escribe|pon|apunta|suma|pulsa|abre|crea|busca|manda|responde|copia|pega|cierra)\s",
                             re.IGNORECASE)
_ARTICULO = re.compile(r"^(?:el|la|los|las|su|sus|tu|tus|mi|mis|ese|esa|este|esta)\s+", re.IGNORECASE)
# «la/esa/su ventana de X» nombra una ya abierta.
# «Otra ventana de X» o «una ventana de X nueva» piden una que no existe.
_LA_VENTANA_DE = re.compile(r"\b(?:la|esa|esta|su|tu|mi)\s+ventana\s+del?\s+(.{1,160})", re.IGNORECASE | re.DOTALL)
_NUEVA = re.compile(r"\bnuev[oa]s?\b", re.IGNORECASE)
_ENTRE_COMILLAS = re.compile(r"[«\"“][^»\"”]*[»\"”]")
# Separa los tramos de un título: «Recibidos - Gmail - Brave», «Sin título: Bloc de notas».
_TRAMOS_DEL_TITULO = re.compile(r"\s+[-–—|·]\s+|:\s+")


def _en_palabras(texto) -> str:
    """Texto en palabras llanas (sin tildes, mayúsculas ni signos), con un espacio delante y detrás.
    Así «word» casa como palabra entera en « en word », no en « wordpad ».
    """
    llano = unicodedata.normalize("NFD", str(texto or "").lower())
    llano = "".join(c for c in llano if not unicodedata.combining(c))
    return " " + " ".join(re.findall(r"[a-z0-9]+", llano)) + " "


def _nombra_el_titulo(palabras: str, titulo) -> bool:
    """Indica si `palabras` (de `_en_palabras`) es el título entero o tramos seguidos de él. «Gmail»
    nombra «Recibidos - Gmail - Brave»; «error» no nombra «Error 404 - Brave», ni «chat» a
    «ChatGPT».
    """
    if not palabras.strip():
        return False
    tramos = [x.strip() for x in _TRAMOS_DEL_TITULO.split(str(titulo or "")) if x.strip()]
    sin_extension = [re.sub(r"\.[a-z0-9]{1,5}$", "", x, flags=re.IGNORECASE) for x in tramos]
    return any(palabras in (_en_palabras(" ".join(tramos[i:j])), _en_palabras(" ".join(sin_extension[i:j])))
               for i in range(len(tramos)) for j in range(i + 1, len(tramos) + 1))


def _ventana_del_encargo(esc, pedida, tarea) -> Optional[dict]:
    """Ventana abierta en la que empezar, si el encargo la nombra y solo hay una; si no, None.
    Elegir mal es peor que no elegir: el modelo cree que es la del encargo y en automático
    escribe en ella.
    """
    ventanas = [v for v in (getattr(esc, "_ventanas", None) or {}).values() if isinstance(v, dict) and v.get("id")]
    texto = " ".join(str(pedida or "").split())[:120]
    if not texto:
        hallado = _LA_VENTANA_DE.search(str(tarea or ""))
        if not hallado:
            return None
        resto = hallado.group(1).strip()
        citado = re.match(r"[«\"“]([^»\"”]{2,80})[»\"”]", resto)
        texto = citado.group(1) if citado else _FIN_DEL_NOMBRE.split(resto + " ", maxsplit=1)[0][:80]
        if not citado and _NUEVA.search(_ENTRE_COMILLAS.sub(" ", texto)):
            return None
    # Quita el artículo inicial: «la ventana de mi tesis» nombra «Mi tesis - Word».
    entero = _en_palabras(texto)
    texto = _ARTICULO.sub("", texto.strip())
    palabras = _en_palabras(texto)
    if not ventanas or not palabras.strip():
        return None

    def nombres(v) -> set:
        app = str(v.get("app_name") or "")
        return {n for n in (_en_palabras(re.sub(r"\.exe$", "", app, flags=re.IGNORECASE)),
                            _en_palabras(_nombre_de_programa(app))) if n.strip()}

    def detras_del_programa(v) -> Optional[str]:
        """Lo nombrado detrás de su programa («Word de mi tesis» → « mi tesis »), o None si no empieza por él."""
        suyo = max((n for n in nombres(v) if palabras.startswith(n)), key=len, default=None)
        if suyo is None:
            return None
        return re.sub(r"^ (?:de|del|con) ", " ", " " + palabras[len(suyo):])
    detras = {v["id"]: detras_del_programa(v) for v in ventanas}
    por_programa = [v for v in ventanas if detras[v["id"]] is not None]
    if len(por_programa) == 1 and not detras[por_programa[0]["id"]].strip():
        return por_programa[0]
    if por_programa:
        # Lo demás que se nombró («Word «Informe final»») tiene que ser el título de una de ellas.
        por_titulo = [v for v in por_programa if _nombra_el_titulo(detras[v["id"]], v.get("title"))]
        if len(por_titulo) == 1:
            return por_titulo[0]
        if len(por_programa) > 1:
            return None
        # Si lo nombrado no es el título de la única ventana de ese programa, busca por título
        # entre todas, con todo lo nombrado.
    por_titulo = [v for v in ventanas
                  if _nombra_el_titulo(palabras, v.get("title")) or _nombra_el_titulo(entero, v.get("title"))]
    return por_titulo[0] if len(por_titulo) == 1 else None


class AgenteDeEscritorio:
    """Una misión de escritorio. Se crea una instancia por misión."""

    def __init__(self, api, gui=None):
        self.api = api
        self.gui = gui if gui is not None else getattr(api, "gui", None)
        from core.prompt_manager import PromptManager
        self.system_prompt = PromptManager.get_agent_prompt("escritorio", "escritorio.md", _RESPALDO_DEL_PROMPT)
        self.bitacora: list = []            # [(turno, comando, objetivo, resultado)]
        self.tokens = 0
        self._pasos: list = []              # la lista de pasos tal como se fijó la primera vez
        self.intervenciones = 0
        self._iguales: dict = {}  # (acción, elemento, estado de la ventana) → veces hecha.
        self._fallos_iguales: dict = {}  # firma → (fallos seguidos, motivo comparable, motivo)
        self._fijo = ""  # lo fijo del estado: va en su propio turno (`_decidir`)
        self._tramo_de_fichas = ""  # las fichas cargadas, detrás de lo fijo y en su propio turno
        self._enviados: list = []  # [(texto, dónde, turno)] de lo enviado que se vio salir
        self._en_vuelo = ""  # acción que sale hacia la PC; si la paran, pudo hacerse
        self.manos = 0                      # elementos que encontraron las manos (jev) en esta misión
        self._minutos: Optional[float] = None  # minutos dados si la misión va por tiempo (ver MAX_MINUTOS)
        self._hasta: Optional[float] = None     # cuándo se acaban
        self._ultima = False                    # este turno es el último: se acabó el tiempo
        self._tope = MAX_TURNOS                 # turnos como mucho en esta misión
        self._marcha: dict = {}  # turno → (avanzó, dio con un detector): ver `_dar_prorroga`
        self._prorroga_desde = 0                # el primer turno de su prórroga (0: no se dio)
        self._bloqueos = 0                      # acciones que no se hicieron porque su PC estaba bloqueada
        self._antes = ""                        # la memoria de la misión anterior (`_lo_de_antes`)
        self._inicio = time.time()
        self._origen: dict = {}                 # el canal por el que se pidió: lo usa el aviso de un reinicio
        self._habilidades: dict = {}            # las fichas cargadas en esta misión (`_cargar_habilidades`)
        self._fichas: Optional[list] = None     # todas las que hay, leídas una vez
        self._vista_del_chat = ""  # última foto que salió al chat, y cuándo (`_foto_al_chat`)
        self._vista_del_chat_en = 0.0
        self._vistas_podadas = False
        # Lo que dijo de cada imagen y lo que va a hacer (`_lo_que_vio`).
        self.miradas: list = []                 # [(turno, lo que vio, ruta de la imagen)]
        self._voy_a = ""                        # lo que dijo que va a hacer en este turno (`voy_a`)
        self._sin_mirada = 0                    # turnos seguidos con imagen y sin `mirada`
        self._recordatorio = ""  # recordatorio para el turno siguiente, sin gastar turno
        self._mirar_pedido = False  # Atlas pidió mirar lo que hace (`mirar` en la delegación)
        self._esc: Optional[Escritorio] = None  # el escritorio de esta misión, para quien la mire desde fuera
        # Tarjeta del chat: ver `_cabecera_viva`, `_al_monitor` y `_cerrar_la_tarjeta`.
        self._tarea = ""                        # el encargo, para la tarjeta cerrada
        self._monitor_de = ""                   # el último fotograma que se copió al monitor
        self._foto_del_monitor = ""             # la dirección con que el panel lo pide
        self._fotogramas = 0  # fotogramas; van en la dirección para no reusar el viejo
        self._recortada_en = 0  # turno del último recorte (`_recortar_la_tarjeta`)
        self._tarjeta_cerrada = False
        self._tareas_en = 0  # Turno en que se pintó por última vez la tarjeta de Tareas.
        self._ultima_captura = ("", 0)          # la última captura que pidió con SCREENSHOT, y en qué turno
        # Lo que vuelve a Atlas: ver `_parte`, `_foto_final`, `en_vivo` y `_hito`.
        self.desenlace: Tuple[str, str] = ("", "")  # cómo acabó: (completa | a medias | no se pudo, por qué)
        self._done: dict = {}  # DONE: `falta`, `sin_comprobar`, `entregar_archivos`
        self._final: Optional[dict] = None      # la foto final: {ruta, de_ahora, turno, origen}
        self._ultima_vista = ("", 0)            # la última imagen que vio el modelo, y en qué turno
        self._cambio_a_la_vista = False         # algo de la misión cambió lo que se ve: pide la foto final
        self._turno = 0  # Turno en curso, para la vista externa (`en_vivo`).
        self._ahora = ""  # Frase de estado actual de la tarjeta (`_cabecera_viva`).
        self._ultimo_hecho = ""  # Acción en texto plano, p. ej. «Pulsó «Guardar» en Paint».
        self._esperando = ""  # Espera al usuario o a que vuelva el PC.
        self._hitos = 0                         # partes a mitad que lleva (`_hito`)
        self._hito_en = time.time()             # cuándo salió el último (o cuándo empezó)
        self._pasos_en_partes: set = set()  # Pasos ya contados en un parte intermedio.
        self._office_a_medias = False  # OFFICE a medias: lo anterior ya hecho (`_algo_salio`)
        # Revisor de diseño: ver `_criticar` y `_mirar_antes_de_terminar`.
        self._critico: Any = False  # Cliente del revisor; None si no hay, False si no se buscó.
        self._sin_critico = ""  # Por qué no hay revisor si el modelo no ve (va al parte).
        self._fallo_del_critico = ""            # por qué no contestó la última vez
        self._vueltas_de_diseno: dict = {}      # programa (o «lienzo») → vueltas que lleva
        self._criticado_en: dict = {}  # Programa → cambios del documento cuando lo revisó.
        self._criticas: list = []  # [{programa, que, vuelta, obliga, resumen, problemas|fallo}]
        self._antes_del_critico: dict = {}  # programa → imagen «antes» de la segunda vuelta
        self._revision_adelantada = False  # Misión por tiempo: la revisión ya se adelantó.
        self._sin_querer_avisado = False
        # El estado del revisor va por documento (`_clave_de_revision`).
        # Tras una crítica que obliga, cuenta cualquier cambio (`_tocado_en`).
        self._tocado_en: dict = {}  # Documento → sus cambios en el momento de la revisión.
        self._revision_del_agente: dict = {}  # documento → (qué es, quién lo revisó); solo si tuvo turno
        self._sin_mirar: dict = {}  # Documento → (qué es, por qué no se revisó).
        self._lienzo_cambiado: Any = None  # (id, título) de la última ventana cambiada fuera de Office
        # Cierre: ver `_cerrar`, `_lo_comprobo_el_sistema` y `_captura_directa`.
        self._resultado_del_cierre = ""  # resumen de cierre: `value` del DONE o `y_termina`
        self._entregar = False                  # si al cerrar se le manda la captura (o las capturas)
        self._cierre_del_sistema = ""  # prueba de cierre del sistema; "" si fue un DONE
        self._captura_directa = ""  # captura tomada sin misión (`captura` en la delegación)
        self._final_tomada = ""  # captura final: la directa o la de un `y_termina`
        self._cambio = ""  # cambio del último turno, hasta leerlo (`_que_cambio`)
        # Lo que dice debe ser lo que leyó: ver `_anotar_lo_leido` y `_contrastar_los_datos`.
        self._indice_leido: dict = {}           # (forma, unidad) → las cifras leídas con esa forma
        self._valores_leidos: set = set()       # el valor de cada cifra leída
        self._textos_leidos: set = set()        # los textos ya mirados (su huella)
        self._leidos_n = 0
        self._datos_devueltos: set = set()      # las cifras del resumen por las que ya se devolvió el DONE
        self._aviso_de_los_datos = ""           # lo que se le dijo al devolverlo (no es algo leído)
        self._nota_de_los_datos = ""            # la nota que lleva el resumen si insiste sin haberlo visto
        self._por_unidad: dict = {}  # Unidad → cantidades leídas, para las cuentas.
        self._imagenes_vistas = 0  # Imágenes que llegaron al modelo en la misión.
        self._imagenes_al_devolver = None  # Imágenes vistas cuando se devolvió el DONE por un dato.
        # Qué hace la misión: ver `_es_obra`, `_fallos_sin_contar` y `_done_contra_el_revisor`.
        self._pedido = ""  # pedido original, sin tocar; lo lee el revisor
        self._obra_a_la_vista = False  # creó o cambió algo fuera de Office (`_es_obra`)
        self._fallos_del_trabajo: list = []  # Formato: {turno, clase, nombre, ventana, que, motivo}.
        self._fallos_devueltos = 0  # Veces que el DONE se devolvió por un paso fallido.
        self._revisor_devuelto = False  # DONE ya devuelto por aceptar lo que el revisor ve mal.
        self._nota_del_revisor = ""             # la nota que lleva el resumen si insiste (o no queda turno)
        self._fallo_en_el_turno = False  # El último turno que actuó falló: `ojos: al_final` no vale.
        # Ver `_puntos_sin_contestar` y `_pregunta_del_sitio`.
        self._puntos_del_revisor: Optional[dict] = None  # Puntos de la última crítica devuelta con turno.
        self._sitio_hecho = False  # Hubo creación a la vista: no vuelve la pregunta del sitio.

    def _linea_del_turno(self, turno: int) -> str:
        """Línea del turno: «Turno N de 24», o el tiempo que queda si la misión va por tiempo.

        En el último turno pide terminar ya.
        """
        if not self._minutos or not self._hasta:
            return self._linea_de_los_turnos(turno)
        if self._ultima:
            return (f"Turno {turno}. ⏱️ SE ACABÓ EL TIEMPO QUE TE DIERON ({self._minutos:g} min): este turno es el "
                    f"último. Termina YA con DONE contando lo que hiciste en esta sesión y cómo quedó.")
        quedan = max(0.0, (self._hasta - time.time()) / 60.0)
        resto = "menos de un minuto" if quedan < 1 else f"unos {quedan:.0f} min"
        return (f"Turno {turno}. Esto va por TIEMPO: te dieron {self._minutos:g} min y quedan {resto}. Si el encargo "
                f"tiene final (un trabajo, la partida que te pidieron), termina cuando esté hecho del todo; si no lo tiene "
                f"(jugar un rato), sigue hasta que el sistema te diga que se acabó.")

    def _linea_de_su_carpeta(self, esc) -> str:
        """Línea de la carpeta personal, o "" si no se sabe. Sale de `ventanas.carpeta_personal_de`,
        no de un nombre escrito en el código.

        Se calcula una vez por misión, para no romper la caché.
        """
        hecha = getattr(self, "_su_carpeta_en_lo_fijo", None)
        if hecha is not None:
            return hecha
        t = getattr(esc, "t", None)
        suya, linea = carpeta_personal_de(getattr(t, "tmp", "")), ""
        if suya:
            nodo = getattr(getattr(t, "nodo", None), "node_id", None)
            imagenes = str(((transporte._EN_LA_PC.get(nodo) if nodo else None) or {}).get("imagenes") or "").strip()
            if "\ufffd" in imagenes or not re.match(r"^[A-Za-z]:\\[^\\]", imagenes):
                imagenes = ""  # Ruta estropeada o no válida: no se inventa nada.
            linea = (f"SU CARPETA PERSONAL EN ESTA PC: {suya}. Sus Documentos, Escritorio, Descargas o Imágenes pueden "
                     f"estar dentro de ella o en OneDrive: no supongas dónde; la ruta exacta es la que leas en el "
                     f"Explorador de archivos" + (f" (su carpeta Imágenes, según esta PC: {imagenes})" if imagenes else "")
                     + ". No supongas otro nombre de usuario.")
        self._su_carpeta_en_lo_fijo = linea
        return linea

    def _linea_de_los_turnos(self, turno: int) -> str:
        """Línea de turnos: «Turno N de 24.»; desde una cuarta parte del tope, cuántos quedan. En el
        primero de la prórroga, avisa de que no habrá otra (`TURNOS_DE_PRORROGA`).

        Va detrás de lo fijo: no toca la caché.
        """
        tope = int(getattr(self, "_tope", 0) or MAX_TURNOS)
        linea = f"Turno {turno} de {tope}."
        if turno == getattr(self, "_prorroga_desde", 0):
            linea += f" Prórroga: {TURNOS_DE_PRORROGA} turnos más porque el trabajo avanza; no habrá otra."
        quedan = tope - turno
        if quedan <= 0:
            linea += " Es el último turno que tienes: termina lo que se pidió antes de pulir."
        elif quedan <= MAX_TURNOS // 4:
            linea += f" Te quedan {quedan} turnos: termina lo que se pidió antes de pulir." if quedan > 1 else (
                " Te queda 1 turno: termina lo que se pidió antes de pulir.")
        return linea

    def _dar_prorroga(self, turno: int) -> bool:
        """Decide si se da prórroga al pasar del tope: una vez por misión, si al menos
        AVANCES_PARA_LA_PRORROGA de los últimos TURNOS_QUE_MIRA_LA_PRORROGA cambiaron la ventana
        (`_marcha`) sin dar con un detector.
        """
        if self._minutos or getattr(self, "_prorroga_desde", 0) or TURNOS_DE_PRORROGA <= 0:
            return False
        marcha = getattr(self, "_marcha", None) or {}
        ultimos = [marcha.get(t) for t in range(turno - TURNOS_QUE_MIRA_LA_PRORROGA, turno)]
        if any(m and m[1] for m in ultimos) or sum(1 for m in ultimos if m and m[0]) < AVANCES_PARA_LA_PRORROGA:
            return False
        self._tope += TURNOS_DE_PRORROGA
        self._prorroga_desde = turno
        console.print(f"[bold cyan]⏳ Prórroga: {TURNOS_DE_PRORROGA} turnos más (hasta {self._tope}): el trabajo avanza.[/]")
        return True

    @staticmethod
    def _solo_la_foto(esc) -> bool:
        """Indica si lo que cambió en la ventana es solo su foto: ventana clásica manejada por lo
        que se ve, sin lista propia (`_sin_lista`, de `_que_cambio`). Esa foto no cuenta como
        avance para la prórroga.
        """
        try:
            sin_lista = getattr(esc, "_sin_lista", None)
            return (bool(getattr(esc, "visual", False)) and (getattr(esc, "ventana", None) or {}).get("modo") != "web"
                    and callable(sin_lista) and bool(sin_lista()))
        except Exception:
            return False

    def _rotulo_del_turno(self, turno: int) -> str:
        """Rótulo del turno para la consola: «7/24», o «7 · ⏱️ 10 min» si la misión va por tiempo.
        Con prórroga, el tope es el ampliado.
        """
        return (f"{turno}/{getattr(self, '_tope', 0) or MAX_TURNOS}" if not self._minutos
                else f"{turno} · ⏱️ {self._minutos:g} min")

    def _estado(self, tarea: str, esc: Escritorio, ultimo: str, ventanas: str, recados: list, pasos: str,
                turno: int, datos_del_usuario: str, donde: str) -> str:
        # Lo fijo (dónde se trabaja, datos de la persona) va delante. Un número de turno delante
        # invalidaría la caché; objetivo y turno van detrás.
        self._fijo = f"DÓNDE: {donde}."
        # Su carpeta en esa PC va con lo fijo (la caché): no se supone el nombre de usuario; ver
        # `_linea_de_su_carpeta`.
        suya = self._linea_de_su_carpeta(esc)
        if suya:
            self._fijo += "\n" + suya
        if datos_del_usuario:
            self._fijo += "\n\nDATOS DEL USUARIO (por si un formulario los pide):\n" + datos_del_usuario
        if getattr(self, "_antes", ""):
            # La misión anterior no cambia dentro de esta: va con lo fijo.
            self._fijo += "\n\n" + self._antes
        if getattr(self, "_llevados", ""):
            # Los ficheros que Atlas le pasó, ya en su PC. Son los mismos toda la misión.
            self._fijo += "\n\n" + self._llevados
        # Las fichas van en su tramo, detrás de lo fijo: cargar una a mitad no cambia lo anterior y
        # la caché se conserva (`_decidir` corta tras cada tramo).
        self._tramo_de_fichas = self._texto_de_las_cargadas()
        partes = [self._fijo] + ([self._tramo_de_fichas] if self._tramo_de_fichas else []) + [
            f"OBJETIVO:\n{tarea}", self._linea_del_turno(turno),
            f"HOY: {_hoy_en_palabras()} (la fecha de las cartas, los documentos y los plazos)."]
        if getattr(esc, "_bloqueo", False):
            partes.append("⚠️ SU PC ESTÁ BLOQUEADA (la pantalla de bloqueo de Windows): puedes mirar sus ventanas y hacer "
                          "capturas, pero nada de lo que pulses o escribas le llega a ningún programa. Si el encargo pide "
                          "pulsar o escribir, termina con DONE diciéndolo.")
        if pasos:
            partes.append("TU LISTA DE PASOS:\n" + pasos)
        if recados:
            # Los recados del usuario solo cuentan si son del encargo; su charla con Atlas no se
            # hace ni se comenta.
            partes.append("EL USUARIO ACABA DE DECIR (a Atlas, mientras trabajabas; solo cuenta si es de tu encargo):\n"
                          + "\n".join("· " + r for r in recados))
        if self.bitacora:
            partes.append("LO QUE YA HICISTE EN ESTA MISIÓN:\n" + "\n".join(
                f"{t}. {c}{(' ' + o) if o else ''} → {self._ya_vista(r, t, turno)}" for t, c, o, r in self.bitacora[-14:]))
        miradas = getattr(self, "miradas", None) or []
        if miradas:
            # Las últimas miradas del modelo se repiten en cada turno, aunque la imagen ya no esté.
            partes.append("LO QUE HAS VISTO (tus últimas miradas):\n" + "\n".join(
                f"- Turno {n}: {texto}" for n, texto, _ruta in miradas[-MIRADAS_EN_EL_ESTADO:]))
        partes.append("RESULTADO DE TU ÚLTIMA ACCIÓN:\n" + (ultimo or "(ninguna todavía)"))
        # Lo que cambió con el último turno va con lo variable: fuera de lo fijo, de las fichas (la
        # caché) y de la bitácora.
        cambio = getattr(self, "_cambio", "")
        if cambio:
            partes.append("QUÉ CAMBIÓ CON TU ÚLTIMO TURNO:\n" + cambio)
        copiado = _lo_copiado(getattr(esc, "portapapeles", None))
        if copiado:
            partes.append(copiado)
        if ventanas:
            partes.append("VENTANAS ABIERTAS AHORA:\n" + ventanas)
        partes.append(esc.cabecera())
        sitio = self._pregunta_del_sitio(esc, turno)
        if sitio:
            partes.append(sitio)  # Junto a lo que mide la ventana.
        pista = self._pista_de_habilidad(esc)
        if pista:
            partes.append(pista)
        if esc.ventana:
            partes.append("LO QUE HAY EN ESA VENTANA (los números son los que usas en `target`):\n"
                          + (esc.vista or "(vacía)"))
        # Fuentes para las cifras del DONE. No entran lo dicho al devolverlo, las miradas propias
        # ni la misión anterior: repetirían un dato equivocado.
        aviso = getattr(self, "_aviso_de_los_datos", "")
        for leido, de_la_ventana in ((tarea, False), (datos_del_usuario, False), (_hoy_en_palabras(), False),
                                     ("\n".join(str(r) for r in recados or []), False),
                                     (str(ultimo or "").replace(aviso, "") if aviso else ultimo, True), (ventanas, True),
                                     (copiado, True), (esc.vista if esc.ventana else "", True)):
            self._anotar_lo_leido(leido, de_la_ventana)
        return "\n\n".join(partes)

    async def _decidir(self, estado: str, imagen, al_pensar, tipo: str = "ventana") -> dict:
        """Un turno del modelo. `imagen` es el base64 de una captura de `tipo`, o la lista de vistas
        de `Escritorio.tomar_las_vistas` (cada una con `b64`), rotulada por lo que es.
        """
        if isinstance(imagen, str):
            vistas = [{"b64": imagen, "tipo": tipo, "rotulo": ""}] if imagen else []
        else:
            vistas = [v for v in (imagen or []) if isinstance(v, dict) and v.get("b64")]
        contenido: Any = estado
        if vistas:
            def adjunta(v):
                return {"type": "image_url", "image_url": {"url": f"data:{_tipo_de_imagen(v['b64'])};base64,{v['b64']}"}}
            if len(vistas) == 1:
                # Con una sola imagen, su nota va al final del texto y la imagen detrás: el corte
                # de la caché es del texto.
                contenido = [{"type": "text", "text": estado + "\n\n🖼️ " + _nota_de_la_imagen(vistas[0])},
                             adjunta(vistas[0])]
            elif all(v.get("tipo") == "paginas" for v in vistas):
                # Las fotos de un documento van juntas: la nota una vez, y cada imagen con lo que
                # enseña, no repetida delante de cada una.
                de_que = "sus diapositivas" if any("diapositiva" in str(v.get("rotulo")) for v in vistas) else "sus páginas"
                contenido = [{"type": "text", "text": estado + f"\n\n🖼️ Van adjuntas {len(vistas)} imágenes. "
                                                              + _nota_de_la_imagen({"tipo": "paginas", "rotulo": de_que})}]
                for n, v in enumerate(vistas, 1):
                    contenido += [{"type": "text", "text": f"🖼️ Imagen {n}: {str(v.get('rotulo') or de_que)}."},
                                  adjunta(v)]
            else:
                contenido = [{"type": "text", "text": estado + f"\n\n🖼️ Van adjuntas {len(vistas)} imágenes, cada una "
                                                              f"con lo que es."}]
                for n, v in enumerate(vistas, 1):
                    contenido += [{"type": "text", "text": f"🖼️ Imagen {n}. {_nota_de_la_imagen(v)}"}, adjunta(v)]
        usuario = {"role": "user", "content": contenido}
        # Lo fijo y lo cambiante van en mensajes aparte; la caché reaprovecha mensajes enteros.
        # Máximo dos cortes: más son turnos falsos (`ACUSE_DE_TRAMO`).
        if self._fijo and estado.startswith(self._fijo + "\n\n"):
            cortes = [len(self._fijo) + 2]
            fichas = getattr(self, "_tramo_de_fichas", "")
            if fichas and estado.startswith(fichas + "\n\n", cortes[0]):
                cortes.append(cortes[0] + len(fichas) + 2)
            usuario[CLAVE_DE_CORTES] = cortes
        return await self.api.chat_completion(
            [{"role": "system", "content": self.system_prompt + self._texto_de_habilidades()}, usuario],
            parse_json=False,
            tools=tool_schemas.construir(),
            tool_choice={"type": "function", "function": {"name": tool_schemas.NOMBRE}},
            temperature=0.1,
            disable_thinking=False,
            # El modelo se elige en Ajustes («Escritorio de la PC») y lo pone su cliente
            # (`api_desktop`, atlas.py); el pensamiento lo fija este rol.
            agent_source="desktop",
            streaming_callback=al_pensar,
        )

    # La mirada
    @staticmethod
    def _reducida(ruta: str, lado: int = LADO_DE_LA_MIRADA) -> str:
        """Devuelve la foto en base64 (JPEG) con el lado mayor en `lado` px como mucho; si ya cabe,
        o no se puede (sin Pillow, o no es imagen), va la original.

        Se encoge aquí y no en la PC.
        """
        try:
            from PIL import Image
        except Exception:
            return _b64(ruta)
        try:
            with Image.open(ruta) as im:
                if max(im.size) <= lado:
                    return _b64(ruta)
                plana = im.convert("RGB")
            plana.thumbnail((lado, lado), Image.LANCZOS)
            buf = io.BytesIO()
            plana.save(buf, format="JPEG", quality=80, optimize=True)
            return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return _b64(ruta)

    async def _imagenes_del_turno(self, esc) -> list:
        """Imágenes del turno en base64: `[{ruta, tipo, rotulo, b64}]`. Sin visión no se manda
        ninguna (lista negra de conversational_loop.py). `_reducida` corre en otro hilo: no puede
        parar el bucle.
        """
        vistas = esc.tomar_las_vistas()[:TOPE_DE_IMAGENES_POR_TURNO]
        if vistas and self._nombre_de_tarjeta():
            await asyncio.to_thread(self._al_monitor, str(vistas[0].get("limpia") or vistas[0].get("ruta") or ""))
        if not getattr(esc, "_ve", True):
            return []
        imagenes = []
        for v in vistas:
            b64 = (await asyncio.to_thread(self._reducida, v["ruta"]) if v.get("tipo") == "mirada"
                   else _b64(v["ruta"]))
            if b64:
                imagenes.append(dict(v, b64=b64))
        return imagenes

    def _lo_que_vio(self, d: Optional[dict], imagenes: list, turno: int) -> str:
        """Apunta lo que dijo que va a hacer (`voy_a`) y lo que vio en la imagen del turno
        (`mirada`). Una mirada sin imagen no se apunta: sería inventada.

        Devuelve la mirada del turno, o "" si no la hay.
        """
        d = d if isinstance(d, dict) else {}
        self._voy_a = _corto(d.get("voy_a"), TOPE_DE_VOY_A)
        if not imagenes:
            return ""
        mirada = _corto(d.get("mirada"), TOPE_DE_LA_MIRADA)
        if not mirada:
            self._sin_mirada += 1
            if self._sin_mirada >= 2:
                self._sin_mirada = 0
                self._recordatorio = ("(Te llegaron dos imágenes seguidas y no contaste ninguna: cuando te llegue una, "
                                      "di en `mirada` qué ves, qué falla y qué vas a hacer.)")
            return ""
        self._sin_mirada = 0
        ruta = imagenes[0].get("limpia") or imagenes[0]["ruta"]
        if not self.miradas or self.miradas[-1][1:] != (mirada, ruta):
            self.miradas.append((turno, mirada, ruta))
        return mirada

    @staticmethod
    def _ya_vista(resultado: str, t: int, turno: int) -> str:
        """Texto de la bitácora para una imagen que ya no está: «la viste en el turno N». La imagen
        de una acción del turno t se ve en el t+1; después no está.
        """
        if t >= turno - 1:
            return resultado
        for patron, cambio in _LA_TIENES_DELANTE:
            resultado = patron.sub(cambio.format(n=t + 1), str(resultado))
        return resultado

    def _modo_diseno(self, esc) -> bool:
        """Si el modelo mira lo que hace (`Escritorio.mirar`), solo en trabajos de aspecto: Office
        si Atlas lo pidió (`mirar`) o con su ficha cargada. Cada foto son miles de tokens: no en
        «pon una canción».
        """
        if esc is None:
            return False
        v = getattr(esc, "ventana", None) or {}
        de_office = bool(v) and v.get("modo") != "web" and bool(oficina.programa_de(v.get("app")))
        fichas = bool(set(getattr(self, "_habilidades", None) or {}) & _FICHAS_DE_DISENO)
        esc.mirar = bool(getattr(self, "_mirar_pedido", False) or de_office or fichas)
        return esc.mirar

    @staticmethod
    def _leer_accion(respuesta: dict) -> Optional[dict]:
        """La acción que pidió el modelo; si la escribió como texto en vez de llamar a la herramienta, se rescata."""
        datos = respuesta.get("data")
        if respuesta.get("is_tool") and isinstance(datos, dict) and (datos.get("comando") or datos.get("command")):
            datos.setdefault("comando", datos.get("command"))
            return datos
        for fuente in (respuesta.get("raw"), respuesta.get("content"), datos if isinstance(datos, str) else None,
                       respuesta.get("reasoning")):
            if not isinstance(fuente, str):
                continue
            for trozo in re.findall(r"\{.*\}", fuente, re.DOTALL):
                try:
                    hallado = json.loads(trozo)
                except Exception:
                    continue
                if isinstance(hallado, dict) and (hallado.get("comando") or hallado.get("command")):
                    hallado.setdefault("comando", hallado.get("command"))
                    return hallado
        return None

    def _repetida(self, esc: Escritorio, comando: str, d: dict) -> str:
        """Devuelve el aviso que niega una tercera vez la misma acción sobre el mismo elemento; si
        no, "" y la cuenta.

        En ventanas manejadas por lo que se ve (un juego), repetir es normal.
        """
        if comando not in _SE_VIGILAN or not str(d.get("target") or "").strip() or not esc.ventana or esc.visual:
            return ""
        numero, dato, _fallo = esc._elemento(d.get("target"))
        if not dato:
            return ""
        # Las teclas mantenidas forman parte de la firma: un Ctrl+clic tras dos clics iguales
        # no es la misma acción (seleccionar varias filas).
        firma = (comando, esc.ventana.get("id"), dato.get("rol"), dato.get("n"), str(d.get("value") or ""),
                 str(d.get("modificadores") or ""), str(d.get("seconds") or ""),
                 hashlib.md5(str(esc.vista).encode("utf-8", "replace")).hexdigest())
        veces = self._iguales.get(firma, 0)
        if veces >= MAX_IGUALES:
            que = f"«{str(dato.get('n'))[:60]}»" if dato.get("n") else f"el elemento [{numero}]"
            return (f"⚠️ Eso mismo sobre {que} ya lo hiciste {veces} veces con la ventana tal como está y no cambió "
                    f"nada: no se repite. Si es un desplegable o un menú, puede que SÍ se abra aunque la lista no lo "
                    f"enseñe: mira con SCREENSHOT y pulsa la opción por coordenadas (`x`, `y`), usa SELECT con el texto "
                    f"de la opción, o KEY (down y enter). Si no queda otro camino, DONE contando qué intentaste.")
        self._iguales[firma] = veces + 1
        return ""

    @staticmethod
    def _lo_dejo(veces: int, ultimo: str) -> str:
        """El resultado de una misión que el sistema cierra porque ya no avanza."""
        return (f"⚠️ La dejé sin terminar: {veces} intentos seguidos no hicieron nada (la acción falló, o era la misma "
                f"de antes y el sistema la negó). Lo último que pasó: " + " ".join(str(ultimo).split())[:420])

    # Lo que ya falló igual no se repite (ver FALLOS_IGUALES).
    @staticmethod
    def _firma_del_intento(esc, comando: str, d: dict) -> Optional[str]:
        """Clave de una acción: comando, ventana, sobre qué y con qué; None si no se vigila. Sobre
        qué es el elemento como lo vio el modelo, sin número ni foco; la caja distingue los
        repetidos o sin nombre.
        """
        if comando in _NO_SE_VIGILAN_SUS_FALLOS:
            return None
        objetivo = str(d.get("target") or d.get("target_id") or "").strip().lstrip("[#").rstrip("]")
        sobre = objetivo
        if objetivo and getattr(esc, "ventana", None):
            try:
                _n, dato, _f = esc._elemento(objetivo)
            except Exception:
                dato = None
            if dato:
                estados = sorted(str(e) for e in (dato.get("estados") or []) if str(e) not in ("focused", "focusable"))
                cual = [dato.get("rol"), dato.get("n"), estados, str(dato.get("v") or "")[:80]]
                try:
                    cual.append([int(round(float(dato[k]) / 8.0)) for k in ("x", "y", "w", "h")])
                except (KeyError, TypeError, ValueError):
                    pass  # sin caja (un doble, o un elemento que no la trae)
                sobre = json.dumps(cual, ensure_ascii=False)
        resto = {k: v for k, v in (d or {}).items() if k not in _NO_SON_DE_LA_ACCION and v not in (None, "", [], {})}
        try:
            con = json.dumps(resto, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            con = repr(sorted(resto.items(), key=lambda kv: str(kv[0])))
        ventana = str((getattr(esc, "ventana", None) or {}).get("id") or "")
        return json.dumps([comando, ventana, sobre, con], ensure_ascii=False)

    @staticmethod
    def _clave_del_fallo(texto) -> str:
        """Normaliza el motivo de un fallo para compararlo: sin cifras, sin mayúsculas ni espacios
        de más, y solo los 240 primeros caracteres.
        """
        return " ".join(re.sub(r"\d+", "#", str(texto or "")).lower().split())[:240]

    @staticmethod
    def _huella_de_la_vista(esc) -> str:
        """Huella de la lista de la ventana, la que mira `_repetida`."""
        return hashlib.md5(str(getattr(esc, "vista", "") or "").encode("utf-8", "replace")).hexdigest()

    def _ya_fallo_igual(self, firma: Optional[str], huella: Optional[str] = None) -> str:
        """Devuelve el aviso de negación si la acción falló FALLOS_IGUALES veces seguidas con el
        mismo motivo y la misma `huella` de la ventana; si no, "". Sin viaje a la PC.
        """
        if firma is None:
            return ""
        apuntado = getattr(self, "_fallos_iguales", {}).get(firma) or (0, "", "", None)
        veces, _clave, motivo, entonces = (tuple(apuntado) + (None,))[:4]
        if veces < FALLOS_IGUALES or entonces != huella:
            return ""
        return (f"⚠️ No lo hice: esa misma acción ya falló {veces} veces seguidas con el mismo motivo («{_corto(motivo, 220)}») "
                f"con la ventana tal como está ahora. Si ese motivo pide hacer algo antes (abrir el campo, atender un "
                f"diálogo), hazlo primero y entonces se puede volver a probar; si no, prueba otro camino (otro elemento, otra "
                f"tecla, el menú del programa, OFFICE, o SCREENSHOT y coordenadas) o, si no queda ninguno, termina con DONE "
                f"contando ese motivo tal cual.")

    def _apuntar_el_intento(self, firma: Optional[str], ok: bool, dichos: list, huella: Optional[str] = None) -> str:
        """Registra el resultado: si salió, se olvida; si falló, sube el contador si el motivo es
        igual al anterior. Devuelve el aviso al llegar a FALLOS_IGUALES. No cuenta si la ventana
        se movía (`_NO_ANCLADA`).
        """
        if firma is None:
            return ""
        iguales = self.__dict__.setdefault("_fallos_iguales", {})
        fallo = next((str(x)[2:] for x in dichos if str(x).startswith("✖")), "")
        if ok or not fallo:
            iguales.pop(firma, None)
            return ""
        if any(texto in fallo for texto in _NO_ANCLADA.values()):
            return ""
        clave = self._clave_del_fallo(fallo)
        veces, antes = (tuple(iguales.get(firma) or ()) + (0, ""))[:2]
        veces = veces + 1 if antes == clave else 1
        iguales[firma] = (veces, clave, " ".join(fallo.split()), huella)
        if veces < FALLOS_IGUALES:
            return ""
        return (f"⚠️ Esto ya lo probaste {veces} veces y falló igual: «{_corto(fallo, 220)}». No lo repitas con la ventana tal "
                f"como está: si ese motivo pide hacer algo antes (abrir el campo, atender un diálogo), hazlo primero; si "
                f"no, prueba otro camino (otro elemento, otra tecla, el menú del programa, OFFICE, o SCREENSHOT y "
                f"coordenadas). Si no queda ninguno, termina con DONE contando ese motivo tal cual.")

    @staticmethod
    def _es_obra(esc, orden: str, datos: dict, se_ve: Optional[bool] = None) -> bool:
        """Indica si la acción crea algo a la vista fuera de Office, que juzga el revisor. Se mira
        antes de ejecutarla, porque después la ventana puede ser otra; con lista propia
        (seleccionar, mapa) no cuenta.
        """
        # `se_ve`: si la ventana se maneja por lo que se ve al llegar la acción. Si no se pasa, se
        # usa el estado actual de la ventana.
        if orden not in ("DRAG", "TYPE") or not isinstance(datos, dict):
            return False
        try:
            v = getattr(esc, "ventana", None) or {}
            if (not v or v.get("modo") == "web" or esc._es_de_office()
                    or not (esc._por_lo_que_se_ve() if se_ve is None else se_ve)):
                return False
        except Exception:
            return False
        puntos = ("x", "y", "to_x", "to_y") if orden == "DRAG" else ("x", "y")
        if any(datos.get(k) in (None, "") for k in puntos):
            return False
        if orden == "DRAG":
            return (not str(datos.get("to_window") or "").strip()
                    and _llano(datos.get("value")) not in _MOVER_LA_VISTA + _BOTON_DERECHO)
        if (str(datos.get("target") or datos.get("target_id") or "").strip()
                or _llano(datos.get("key")) in ("enter", "intro", "return")):
            return False  # Escribir o enviar en un campo no es una obra.
        sin_lista = getattr(esc, "_sin_lista", None)
        try:
            return not (callable(sin_lista) and sin_lista())
        except Exception:
            return False

    def _creaciones_de_la_cadena(self, esc, acciones: list) -> list:
        """Índices de las acciones que crean algo a la vista (`_es_obra`). Con dos o más y sin
        `ojos`, la cadena pasa a `cada_paso`. En una ventana sin lista propia, la cadena va en un
        solo viaje (`_de_un_viaje`).
        """
        try:
            v = getattr(esc, "ventana", None) or {}
            fuera = bool(v) and v.get("modo") != "web" and not esc._es_de_office()
            se_ve = bool(esc._por_lo_que_se_ve())
            sin_lista = getattr(esc, "_sin_lista", None)
            if callable(sin_lista) and sin_lista():
                return []
        except Exception:
            return []
        creaciones = []
        for i, (orden, datos) in enumerate(acciones):
            if i and orden not in tool_schemas.ENCADENABLES:
                break
            if self._es_obra(esc, orden, datos, se_ve=se_ve):
                creaciones.append(i)
            if (fuera and orden in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "DRAG", "TYPE") and isinstance(datos, dict)
                    and all(datos.get(k) not in (None, "") for k in ("x", "y"))):
                se_ve = True
        return creaciones

    @staticmethod
    def _foto_de_ahora_de(esc) -> str:
        """Ruta de la última foto de la ventana, si desde entonces no se ha ejecutado ninguna
        acción; si no, "".
        """
        v = (getattr(esc, "ventana", None) or {}).get("id")
        suya = (getattr(esc, "_ultima_foto", None) or {}).get(v) or {}
        return str(suya.get("ruta") or "") if v and suya.get("acciones") == getattr(esc, "acciones", None) else ""

    async def _mirado_tras_crear(self, esc, antes: str, dicho: str, orden: str = "",
                                 datos: Optional[dict] = None) -> Tuple[str, bool]:
        """Añade a `resultado` el cambio de la foto (`cambio_en_la_foto`). Devuelve `(resultado,
        nada)`: `nada` es True si la foto no cambió y no hay nada donde iba el arrastre
        (`_nada_donde_iba`). Sin Pillow, es False.
        """
        despues = self._foto_de_ahora_de(esc)
        if not antes or not despues or antes == despues or not (os.path.isfile(antes) and os.path.isfile(despues)):
            return dicho, False
        try:
            cambio = await asyncio.to_thread(cambio_en_la_foto, antes, despues) or ""
        except Exception:
            cambio = ""
        if not cambio:
            return dicho, False
        if not cambio.startswith("La foto quedó igual"):
            return f"{dicho} · Mirado tras hacerlo: {cambio}", False
        try:
            nada = await asyncio.to_thread(_nada_donde_iba, antes, despues, datos) if orden == "DRAG" else None
        except Exception:
            nada = None
        if nada:
            return f"{dicho} · Mirado tras hacerlo: la foto quedó igual, también donde iba: no se creó nada.", True
        if nada is False:
            return (f"{dicho} · Mirado tras hacerlo: la foto apenas cambió en conjunto (menos del 0,5 %), pero sí donde "
                    f"iba: algo fino o pequeño."), False
        return f"{dicho} · Mirado tras hacerlo: {cambio} Puede que no se creara nada.", False

    def _pregunta_del_sitio(self, esc, turno: int = 0) -> str:
        """Pregunta sobre el sitio de trabajo, o "" si no toca: en turnos que pueden crear algo,
        hasta la primera creación de la misión. Como mucho TURNOS_CON_LA_PREGUNTA_DEL_SITIO
        seguidos por ventana.
        """
        if getattr(self, "_sitio_hecho", False) or getattr(self, "_obra_a_la_vista", False):
            return ""
        v = getattr(esc, "ventana", None) or {}
        if not v or v.get("modo") == "web" or not getattr(esc, "_ve", True):
            return ""
        try:
            if esc._es_de_office() or not (esc._por_lo_que_se_ve() or esc._con_captura()):
                return ""
        except Exception:
            return ""
        desde = self.__dict__.get("_sitio_desde")
        if not isinstance(desde, dict):
            desde = self._sitio_desde = {}
        if int(turno or 0) - desde.setdefault(str(v.get("id") or ""), int(turno or 0)) >= TURNOS_CON_LA_PREGUNTA_DEL_SITIO:
            return ""
        return ("ANTES DE CREAR NADA AQUÍ (un dibujo, un diseño, algo hecho con el ratón): ¿el área de trabajo tiene el tamaño "
                "que pide el encargo? Si es pequeña frente a la ventana, agrándala antes con lo que ofrece el programa (en lo "
                "que ya era suyo, ajusta solo la vista); si ya está bien, o no vas a crear nada, sigue.")

    def _ojos_del_turno(self, d: Optional[dict]) -> str:
        """Devuelve el `ojos` pedido para esta acción: «al_final», «cada_paso» o "" (también si no
        se entiende). Tras un turno con fallo, «al_final» no vale: se mira tras cada paso.
        """
        pedido = str((d or {}).get("ojos") or "").strip().lower().replace(" ", "_").replace("-", "_")
        if pedido not in ("al_final", "cada_paso"):
            return ""
        if pedido == "al_final" and getattr(self, "_fallo_en_el_turno", False):
            return ""
        return pedido

    def _apuntar_el_paso(self, esc, turno: int, orden: str, datos: dict, dato: Optional[dict], elemento: str, ok: bool,
                         dicho: str, firma: Optional[str], nuevos: list, en_el_viaje: Optional[list] = None) -> None:
        """Registra un paso del trabajo: si falló, va a `nuevos`; si salió bien, da por rehechos
        sus fallos previos de la misma clase.

        No cuenta lo que impidió el usuario (`Escritorio.motivo_suyo`).
        """
        clase = _CLASE_DEL_PASO.get(orden)
        if not clase:
            return
        if not ok and any(x in _en_llano_con_espacios(dicho) for x in ("no se lanzo", "se corto la conexion")):
            return  # un corte del túnel no es un fallo del trabajo
        if not ok and str(getattr(esc, "motivo_suyo", "") or ""):
            return  # no es fallo si lo impidió el usuario o el estado de la PC
        nombre = str((dato or {}).get("n") or "").strip()
        if not nombre and orden == "KEY":
            nombre = " ".join(str((datos or {}).get("value") or "").split())[:30]      # la tecla: «ctrl+s»
        llano = _llano(nombre)
        ventana = str((getattr(esc, "ventana", None) or {}).get("id") or "")
        if ok:
            for f in list(getattr(self, "_fallos_del_trabajo", None) or []) + nuevos:
                if f.get("rehecho"):
                    continue
                if f["clase"] == "cadena":
                    # Viaje fallido: lo rehace otro, o un paso suyo, en su ventana.
                    if f["ventana"] == ventana and (clase == "cadena" or clase in (f.get("clases") or ())):
                        f["rehecho"] = True
                    continue
                if f["clase"] != clase:
                    continue
                if ((f["llano"] and f["llano"] == llano) or (not f["llano"] and f["ventana"] == ventana)
                        or (not llano and f["ventana"] == ventana and 0 <= turno - int(f.get("turno") or 0) <= 1)):
                    f["rehecho"] = True
            return
        if orden == "CADENA":
            que = "hacer la cadena de acciones de un viaje"
        else:
            que = self._al_hacer(orden, datos or {}, elemento) or self._describir(esc, orden, datos or {}, elemento)
        fallo = {"turno": turno, "clase": clase, "nombre": nombre, "llano": llano, "ventana": ventana,
                 "que": que or orden, "motivo": " ".join(str(dicho or "").split()), "firma": firma}
        if orden == "CADENA":
            fallo["clases"] = sorted({_CLASE_DEL_PASO[o] for o in (en_el_viaje or ()) if o in _CLASE_DEL_PASO})
        nuevos.append(fallo)

    @staticmethod
    def _mal_formada(acciones: list) -> Optional[tuple]:
        """Devuelve la acción mal formada como (índice, comando, datos, motivo), o None.

        Solo mira lo que no necesita la ventana; eso se comprueba en cada paso.
        """
        def punto(datos, kx, ky):
            """None si no lleva ese punto; True si vale; si no, por qué."""
            crudos = (datos.get(kx), datos.get(ky))
            if all(c in (None, "") for c in crudos):
                return None
            if any(c in (None, "") for c in crudos):
                dado, falta = (kx, ky) if crudos[0] not in (None, "") else (ky, kx)
                return f"lleva `{dado}` sin `{falta}`."
            for c in crudos:
                try:
                    numero = float(str(c).replace(",", "."))
                except ValueError:
                    numero = -1.0
                if not 0 <= numero <= 1000:
                    return f"`{kx}` y `{ky}` van de 0 a 1000 sobre la captura."
            return True

        for i, (orden, datos) in enumerate(acciones):
            objetivo = str(datos.get("target") or datos.get("target_id") or "").strip()
            if orden in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "TYPE"):
                dado = punto(datos, "x", "y")
                if isinstance(dado, str) and not objetivo:
                    return i, orden, datos, dado
                if orden != "TYPE" and not objetivo and dado is None:
                    return i, orden, datos, ("Hace falta el número del elemento en `target` (el que va entre corchetes en "
                                             "la lista), o `x` e `y` (de 0 a 1000) sobre la captura.")
            elif orden == "DRAG" and not str(datos.get("to_window") or "").strip():
                desde, hasta = punto(datos, "x", "y"), punto(datos, "to_x", "to_y")
                for dado in (desde, hasta):
                    if isinstance(dado, str):
                        return i, orden, datos, dado
                destino = str(datos.get("to_target") or "").strip()
                valor = _llano(datos.get("value"))
                if (valor in _MOVER_LA_VISTA and not (desde is True and hasta is True)) or not (
                        (objetivo or desde is True or (valor in _LO_SELECCIONADO and destino)) and (destino or hasta is True)):
                    return i, orden, datos, ("DRAG necesita los dos extremos: `target` y `to_target` (dos elementos de la "
                                             "lista), `x`,`y` y `to_x`,`to_y` (de 0 a 1000 sobre la captura), o uno de cada "
                                             "(un elemento y un punto).")
            elif orden == "KEY" and not str(datos.get("value") or datos.get("key") or "").strip():
                return i, orden, datos, "KEY necesita la tecla en `value` («enter», «ctrl+s»)."
            elif orden == "SELECT" and not (objetivo and str(datos.get("value") or "").strip()):
                return i, orden, datos, "SELECT necesita el elemento en `target` y la opción en `value`."
        return None

    def _lo_que_quedo(self, acciones: list, vistos: dict) -> str:
        """Describe en llano lo que quedó sin hacer de una cadena, p. ej.: «pulsar «Relleno»,
        arrastrar en (300, 400)». Los números son los de la lista vista (`vistos`).
        """
        partes = []
        for orden, datos in acciones:
            objetivo = str(datos.get("target") or datos.get("target_id") or "").strip()
            nombre = (str(((vistos or {}).get(int(objetivo)) or {}).get("n") or "") if objetivo.isdigit() else objetivo)
            elemento = f"«{nombre[:44]}»" if nombre else ""
            dicho = self._al_hacer(orden, datos, elemento) or orden.lower()
            if not elemento and datos.get("x") not in (None, "") and orden in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK",
                                                                              "DRAG", "TYPE"):
                dicho += f" en ({datos.get('x')}, {datos.get('y')})"
            partes.append(dicho)
        return ", ".join(partes)

    @staticmethod
    def _de_un_viaje(esc: Escritorio, acciones: list) -> bool:
        """Indica si la cadena entera va en una orden al ayudante (`Escritorio.enviar_lo_juntado`):
        solo en un juego sin páginas, con más de una acción, todas teclas, esperas o coordenadas.
        """
        if len(acciones) < 2 or not esc._por_lo_que_se_ve() or (esc.ventana or {}).get("paginas"):
            return False
        for orden, datos in acciones:
            # Un DRAG con `to_target` tampoco: su destino es un elemento de la lista.
            if str(datos.get("target") or datos.get("target_id") or datos.get("to_target") or "").strip():
                return False
            if orden in ("KEY", "WAIT"):
                continue
            if orden in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "DRAG", "TYPE") and all(
                    datos.get(k) not in (None, "") for k in ("x", "y")):
                continue
            return False
        return True

    @staticmethod
    def _sigue_por_nombre(resto: list) -> bool:
        """Indica si la cadena sigue en la ventana nueva que abrió el paso anterior (menú, diálogo).

        Solo si lo que queda va por nombre o sin elemento: un número o un punto anterior
        caerían en otra cosa.
        """
        if not resto:
            return False
        for orden, datos in resto:
            if orden not in tool_schemas.ENCADENABLES:
                return False
            objetivo = str(datos.get("target") or datos.get("target_id") or "").strip().lstrip("[#").rstrip("]")
            # El destino de un DRAG por número tampoco vale en otra ventana.
            destino = str(datos.get("to_target") or "").strip().lstrip("[#").rstrip("]")
            if (objetivo.isdigit() or destino.isdigit()
                    or any(datos.get(k) not in (None, "") for k in ("x", "y", "to_x", "to_y"))):
                return False
        return True

    async def _tanda_de_botones(self, esc: Escritorio, acciones: list, vistos: dict, viejos: list) -> Optional[list]:
        """Devuelve `[(número, su dato)]` para una tanda de botones (`Escritorio.pulsar_botones`),
        o None (paso a paso).

        Piden al menos MINIMO_DE_BOTONES_EN_UN_VIAJE clics por elemento, sin coordenadas ni
        `seconds`.
        """
        if len(acciones) < MINIMO_DE_BOTONES_EN_UN_VIAJE:
            return None
        posible = getattr(esc, "tanda_de_botones_posible", None)
        if not callable(posible) or not posible():
            return None
        for orden, datos in acciones:
            if orden != "CLICK" or any(datos.get(k) not in (None, "", [])
                                       for k in ("x", "y", "modificadores", "seconds", "to_target", "to_window")):
                return None
            if not str(datos.get("target") or datos.get("target_id") or "").strip():
                return None
        tanda = []
        for _orden, datos in acciones:
            numero = str(datos.get("target") or datos.get("target_id") or "").strip().lstrip("[#").rstrip("]")
            numero, dato, perdido = await self._resolver(esc, numero, vistos, viejos)
            if perdido or not esc.boton_de_una_tanda(dato):
                return None
            tanda.append((numero, dato))
        return tanda

    async def _pulsar_la_tanda(self, esc: Escritorio, turno: int, tanda: list,
                               dichos: list) -> Tuple[bool, Optional[int], str]:
        """Ejecuta en un viaje la tanda de botones. Devuelve `(ok, cuántos, línea)`; cuántos es None
        si se perdió la respuesta.

        Un avance parcial cuenta como efecto: pone a cero el contador de MAX_SIN_EFECTO.
        """
        datos = [d for _n, d in tanda]
        programa = esc._programa()
        self._en_vuelo = f"pulsar {len(datos)} botones seguidos en {programa}"
        self._cabecera_viva(turno, self._voy_a or f"Pulsando {len(datos)} botones en {programa}", en_curso=True)
        fisico_antes = getattr(esc, "_ultimo_fisico", 0.0)
        try:
            esc.narracion = frase_en_curso(f"Pulsando {len(datos)} botones")
            ok, dicho, hechos = await esc.pulsar_botones(datos)
        except Exception as e:
            ok, dicho, hechos = False, f"La tanda falló por dentro ({type(e).__name__}: {e}). Prueba otro camino.", 0
        finally:
            esc.narracion = ""
        self._en_vuelo = ""
        abierto = getattr(esc, "lo_abierto_sin_querer", None)
        sin_querer = abierto("CLICK", f"pulsar {len(datos)} botones") if callable(abierto) else ""
        if sin_querer:
            dicho = f"{dicho} {sin_querer}"
        console.print(f"   {'[green]✔' if ok else '[red]✖'} {escape(str(dicho)[:400])}[/]")
        if ok:
            linea = f"Pulsó {len(datos)} botones seguidos en {programa}"
        elif hechos is None:
            linea = f"No se sabe cuántos de {len(datos)} botones se pulsaron en {programa}"
        else:
            linea = f"Pulsó {hechos} de {len(datos)} botones en {programa}"
        self._tarjeta(linea, str(dicho), not ok,
                      tipo=_tipo_de_accion("CLICK", getattr(esc, "_ultimo_fisico", 0.0) != fisico_antes), frase=self._voy_a)
        self.bitacora.append((turno, "CLICK", f"{'?' if hechos is None else hechos} de {len(datos)} botones",
                              ("✔ " if ok else "✖ ") + " ".join(str(dicho).split())[:260]))
        if not ok and hechos:
            # Lo que salió, en el mismo formato paso a paso. Sin esto, MAX_SIN_EFECTO lo contaría
            # como nada.
            dichos.append(f"✔ Pulsados {hechos} de {len(datos)} botones: "
                          + ", ".join(f"«{_corto(d.get('n') or d.get('rol') or 'botón', 30)}»" for d in datos[:hechos]) + ".")
        dichos.append(("✔ " if ok else "✖ ") + str(dicho))
        return ok, hechos, linea

    async def _manos(self, esc: Escritorio, objetivo: str) -> Tuple[Optional[int], float, float]:
        """Busca con jev el elemento nombrado por el modelo. Devuelve `(número, confianza, ms)`;
        el número es None si las manos están apagadas, si jev no responde o si la confianza
        queda bajo `UMBRAL_DE_LAS_MANOS`.
        """
        try:
            from core.api_client import decidir_tipado
        except Exception:
            return None, 0.0, 0.0
        criterios = {}
        for n, d in (esc.elementos or {}).items():
            if len(criterios) >= TOPE_DE_OPCIONES_DE_LAS_MANOS:
                break
            criterios[f"[{n}]"] = _corto(f"{d.get('rol') or 'elemento'} «{d.get('n') or ''}»", 140)
        if not criterios:
            return None, 0.0, 0.0
        try:
            res = await decidir_tipado(
                ROL_DE_LAS_MANOS, {"lo_que_busca": str(objetivo), "ventana": str(esc.vista or "")[:20000]},
                {"elemento": {"type": "choice", "instructions": INSTRUCCION_DE_LAS_MANOS, "criteria": criterios}},
                timeout=PLAZO_DE_LAS_MANOS)
        except Exception:
            return None, 0.0, 0.0
        if not res:
            return None, 0.0, 0.0
        r = (res.get("answers") or {}).get("elemento") or {}
        try:
            confianza = float(r.get("confidence") or 0.0)
        except (TypeError, ValueError):
            confianza = 0.0
        ms = float(res.get("ms") or 0.0)
        m = re.match(r"\[(\d+)\]$", str(r.get("choice") or ""))
        if not m or confianza < UMBRAL_DE_LAS_MANOS or int(m.group(1)) not in (esc.elementos or {}):
            return None, confianza, ms
        return int(m.group(1)), confianza, ms

    async def _resolver(self, esc: Escritorio, objetivo: str, vistos: dict, viejos: list) -> Tuple[str, Optional[dict], str]:
        """Devuelve `(objetivo, dato, motivo)` del elemento de una acción.

        Con número y ventana releída, busca el mismo elemento (`Escritorio._mismo`): la barra
        puede reordenarse. Con nombre, lo busca jev.
        """
        if objetivo.isdigit():
            n = int(objetivo)
            viejo, actual = vistos.get(n), (esc.elementos or {}).get(n)
            if viejo is None or actual is viejo:
                return objetivo, actual, ""
            suyo = esc._mismo(viejo, viejos)
            nuevo = (next((k for k, d in (esc.elementos or {}).items() if d is suyo), None)
                     if suyo is not None else None)
            if nuevo is None:
                que = _corto(viejo.get("n") or viejo.get("rol") or f"[{n}]", 50)
                return objetivo, None, (f"Tras el paso anterior la ventana cambió y «{que}» ya no se encuentra con "
                                        "seguridad: la cadena se cortó aquí, sin pulsar a ciegas lo que ahora lleva "
                                        "ese número. Mira la lista de este turno.")
            return str(nuevo), suyo, ""
        n, confianza, ms = await self._manos(esc, objetivo)
        if n is not None:
            self.manos += 1
            dato = (esc.elementos or {}).get(n) or {}
            console.print(f"   [cyan]✋ manos (jev): «{escape(_corto(objetivo, 50))}» → [{n}] "
                          f"{escape(_corto(dato.get('rol') or '', 20))} «{escape(_corto(dato.get('n'), 40))}» · "
                          f"{confianza:.2f} · {ms:.0f} ms[/]")
            return str(n), dato, ""
        hallado, dato, _fallo = esc._elemento(objetivo)
        return (str(hallado) if dato is not None else objetivo), dato, ""

    def _ya_enviado(self, esc: Escritorio, orden: str, datos: dict) -> str:
        """Si la acción repite un texto que la misión ya envió, devuelve su aviso de cierre; si no,
        cadena vacía.

        Solo cuenta lo que el sistema vio salir. Enviar lo mismo a dos destinos se queda en el
        primero.
        """
        if orden not in ("TYPE", "PASTE") or not self._enviados:
            return ""
        valor = datos.get("value")
        if orden == "PASTE":
            # En un chat, PASTE con su Intro envía igual que TYPE. No cuenta si va a otra ventana
            # (`to_window`) ni a Word, Excel o PowerPoint.
            actual = esc.ventana or {}
            otra = str(datos.get("to_window") or "").strip()
            if (otra and otra != actual.get("id")) or oficina.programa_de(actual.get("app")):
                return ""
            valor = (getattr(esc, "portapapeles", None) or {}).get("texto")
        clave = _llano_envio(valor)
        if not clave:
            return ""
        for texto, donde, n in self._enviados:
            if _llano_envio(texto) != clave:
                continue
            try:
                aqui = esc._donde_queda(datos.get("target"))
            except Exception:
                aqui = ""
            otra = f" en {aqui}" if aqui and aqui != donde else ""
            return (f"⚠️ Paré aquí para no repetirlo: «{_corto(texto)}» ya se había enviado en {donde or 'la ventana'} "
                    f"(turno {n}) y el sistema lo vio salir; la misión iba a escribirlo otra vez{otra}. Si también "
                    f"había que mandarlo ahí, hay que pedirlo aparte.")
        return ""

    @staticmethod
    def _al_hacer(orden: str, datos: dict, elemento: str) -> str:
        """Describe en infinitivo y en llano lo que hizo una acción.
        Vacío si no hay una forma corta de decirlo.
        """
        if orden in ("CLICK", "RIGHT_CLICK"):
            return f"pulsar {elemento}" if elemento else "pulsar ahí"
        if orden == "KEY":
            tecla = " ".join(str(datos.get("value") or datos.get("key") or "").split())[:30]
            return f"pulsar {tecla}" if tecla else "pulsar esa tecla"
        if orden in ("TYPE", "PASTE"):
            return "escribir" + (f" en {elemento}" if elemento else "")
        if orden == "DRAG":
            return "arrastrar" + (f" {elemento}" if elemento else "")
        return ""

    @staticmethod
    def _describir(esc: Escritorio, orden: str, datos: dict, elemento: str) -> str:
        """La acción que sale hacia la PC, dicha para el aviso de que la detuvieron (`lo_hecho_hasta_ahora`)."""
        if orden == "TYPE":
            enter = str(datos.get("key") or "").strip().lower() in ("enter", "return", "intro")
            try:
                donde = esc._donde_queda(datos.get("target"))
            except Exception:
                donde = ""
            return (f"escribir «{_corto(datos.get('value'))}»" + (" y enviarlo" if enter else "")
                    + (f" en {donde}" if donde else ""))
        if orden == "DRAG" and str(datos.get("to_window") or "").strip():
            return f"llevar {elemento or 'lo seleccionado en el Explorador'} a otra ventana"
        if orden in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "DRAG"):
            # Al mover la vista (`value: "look"`) no se envían las teclas ni los segundos
            # de pulsación.
            como = clic_en_llano(orden, datos.get("modificadores"), datos.get("seconds"), datos.get("value"))
            if como:
                prep = "" if como.startswith(("mantener pulsado", "arrastrar")) else " en"
                return f"{como}{prep} {elemento}" if elemento else f"{como} en un punto de la ventana"
        if orden in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK"):
            return f"pulsar {elemento}" if elemento else "pulsar un punto de la ventana"
        if orden == "MAXIMIZE":
            return "agrandar la ventana a toda su pantalla"
        return " ".join(x for x in (orden, elemento) if x)

    def lo_hecho_hasta_ahora(self) -> str:
        """Resume lo que lleva hecho la misión, para el aviso de que la detuvieron
        (`ConversationalLoop._hecho_y_pendiente`).
        """
        partes = []
        if self._enviados:
            partes.append("envió, y el sistema lo vio salir: " + "; ".join(
                f"«{_corto(texto)}» en {donde or 'la ventana'} (turno {n})" for texto, donde, n in self._enviados))
        hechas = [" ".join(x for x in (c, o) if x) for _t, c, o, r in self.bitacora
                  if str(r).startswith("✔") and c not in _NO_CUENTAN + ("TODO", "SKILL", "DONE")]
        if hechas:
            partes.append(f"{len(hechas)} acciones que salieron bien en total (las últimas: {'; '.join(hechas[-4:])})")
        if self._en_vuelo:
            partes.append(f"la última orden ({self._en_vuelo}) ya iba hacia la PC cuando se paró: pudo llegar a hacerse")
        return "; ".join(partes)

    async def _ejecutar(self, esc: Escritorio, comando: str, d: dict) -> Tuple[bool, str]:
        objetivo, valor = d.get("target"), d.get("value")
        if comando == "OPEN_APP":
            return await esc.abrir(valor or objetivo or "")
        if comando == "WINDOWS":
            return True, "Estas son las ventanas abiertas:\n" + await esc.ventanas_en_texto()
        if comando == "SWITCH_WINDOW":
            return await esc.elegir(objetivo or valor or "")
        if comando == "OPEN_LINK":
            return await esc.abrir_enlace(valor or "")
        if comando == "REOPEN":
            return await esc.reabrir()
        if comando == "CLOSE_WINDOW":
            return await esc.cerrar(objetivo or valor or "")
        if comando == "MAXIMIZE":
            # Maximiza la ventana sin quitarle el teclado: ver `Escritorio.agrandar`.
            return await esc.agrandar()
        # `modificadores` (Ctrl, Mayús o Alt mantenidas) y `seconds` (botón mantenido o
        # duración del arrastre): ver `Escritorio._clic` y `_arrastrar`.
        if comando in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK"):
            return await esc.clic(objetivo, {"CLICK": "clic", "DOUBLE_CLICK": "doble", "RIGHT_CLICK": "derecho"}[comando],
                                  x=d.get("x"), y=d.get("y"), mods=d.get("modificadores"), segundos=d.get("seconds"))
        if comando == "DRAG":
            # Con `to_window`, un fichero del Explorador a otra ventana se hace por dentro:
            # ver `Escritorio._del_explorador_a`.
            return await esc.arrastrar(objetivo, d.get("to_target"), d.get("x"), d.get("y"), d.get("to_x"), d.get("to_y"),
                                       boton=str(valor or ""), mods=d.get("modificadores"), segundos=d.get("seconds"),
                                       a_ventana=d.get("to_window"))
        if comando == "DROP_FILE":
            return await esc.soltar_fichero(valor or "", objetivo)
        if comando == "OFFICE":
            return await esc.oficina(d.get("operaciones") or d.get("operations") or d.get("ops"), valor or "")
        if comando == "IMAGE":
            return await self._imagen(esc, d)
        if comando == "TYPE":
            return await esc.escribir(objetivo, valor if valor is not None else "",
                                      enter=str(d.get("key") or "").strip().lower() in ("enter", "return", "intro"),
                                      x=d.get("x"), y=d.get("y"), modo=d.get("modo"), buscar=d.get("buscar"))
        # Copiar y pegar usan el portapapeles de la misión: ver `Escritorio.copiar` y
        # `pegar`.
        if comando == "COPY":
            return await esc.copiar(objetivo, valor, d.get("desde"))
        if comando == "PASTE":
            return await esc.pegar(objetivo, valor, d.get("to_window"), d.get("modo"), d.get("buscar"))
        if comando == "KEY":
            # `modo` solo acepta `enviar_lo_suyo`: un Intro sobre un texto que ya estaba
            # escrito.
            return await esc.tecla(valor or d.get("key") or "", objetivo, segundos=d.get("seconds"), modo=d.get("modo"))
        if comando == "SELECT":
            return await esc.elegir_opcion(objetivo, valor or "")
        if comando == "SCROLL":
            return await esc.desplazar(objetivo, "arriba" if str(d.get("direction") or "").lower() == "up" else "abajo")
        if comando == "WAIT":
            # WAIT «quieta» espera a que la ventana deje de cambiar, con `seconds` como tope y sin
            # pasar de `hasta`.
            quieta = str(valor or "").strip().lower() == "quieta"
            esc.hasta = getattr(self, "_hasta", None)
            return await esc.esperar(d.get("seconds") if quieta else (d.get("seconds") or valor or 2), quieta=quieta)
        if comando == "SCREENSHOT":
            if d.get("zona") not in (None, "", []):
                return await esc.ampliar(d.get("zona"))
            return await esc.captura(pantalla=que_pantalla(valor or objetivo), numeros=d.get("numeros"))
        return False, (f"No existe el comando «{comando}». Los que hay: " + ", ".join(tool_schemas.COMANDOS) + ".")

    async def _imagen(self, esc: Escritorio, d: dict) -> Tuple[bool, str]:
        """Genera una imagen (`Escritorio.imagen`), operación lenta.

        El bloque en vivo (`emit_tool_call_start`) se abre justo antes de llamar al generador; si
        una comprobación se para antes, sale la línea de siempre.
        """
        from core.tool_call_view import emit_tool_call_finish, emit_tool_call_start
        args = {"target": str(d.get("target") or "").strip(), "prompt": str(d.get("value") or "")}
        bloque = []
        self._bloque_de_imagen = False

        def al_generar():
            if self.gui is not None and not bloque:
                bloque.append(emit_tool_call_start(self.gui, "generate_image", args))
                self._bloque_de_imagen = bool(bloque[0])
        ok, dicho = False, ""
        try:
            ok, dicho = await esc.imagen(d.get("value") or "", d.get("target") or "", d.get("formato") or "",
                                         d.get("base") or "", al_generar=al_generar)
        finally:
            if bloque and bloque[0]:
                emit_tool_call_finish(self.gui, bloque[0], "generate_image", args, dicho or "No terminó.", failed=not ok)
        return ok, dicho

    async def _llevar_ficheros(self, t, ficheros, esc: Optional[Escritorio] = None) -> str:
        """Lleva a la PC los ficheros que Atlas nombra en la delegación (`ficheros`).

        Solo de `archivos/` o `workspace/`. En solo lectura no se lleva nada; si no, pasa por
        `esc._autorizar`.
        """
        from core.paths import app_root
        lista = ficheros if isinstance(ficheros, (list, tuple)) else [ficheros]
        raiz = os.path.realpath(app_root())
        permitidas = [os.path.realpath(os.path.join(raiz, c)) for c in _CARPETAS_QUE_SE_PASAN]
        llevar = getattr(t, "llevar", None)
        revisados = []          # (lo pedido, su ruta aquí, por qué no se lleva o "")
        pedidos = [str(f or "").strip() for f in lista if str(f or "").strip()]
        for pedido in pedidos[:TOPE_DE_FICHEROS]:
            ruta = os.path.realpath(pedido if os.path.isabs(pedido) else os.path.join(raiz, pedido))
            # Ruta o nombre con extensión: misma regla que `_lo_ultimo_del_dueno`.
            concreto = bool(re.search(r"[\\/]|\.[A-Za-z0-9]{1,5}$", pedido))
            solo_nombre, hallados = concreto and not re.search(r"[\\/]", pedido), []
            if solo_nombre:
                # Un nombre suelto se busca limpio, como al guardarlo, sin mayúsculas.
                # Gana la copia «(n)» más reciente desde «(2)»; «(1)» es otro fichero.
                tallo, ext = os.path.splitext(re.sub(r"[^\w\-_\. ()]", "_", pedido))
                suyo = re.compile(re.escape(tallo) + r"(?: \((?:[2-9]|[1-9]\d)\))?" + re.escape(ext), re.I)
                for carpeta in (("archivos", "documentos"), ("archivos", "medios"), ("workspace",)):
                    base = os.path.join(raiz, *carpeta)
                    hallados += [os.path.realpath(os.path.join(base, n))
                                 for n in (os.listdir(base) if os.path.isdir(base) else [])
                                 if suyo.fullmatch(n) and os.path.isfile(os.path.join(base, n))]
                ruta = max(hallados, key=lambda r: os.path.getmtime(r) if os.path.exists(r) else 0.0) if hallados else ruta
            dentro = False
            for carpeta in permitidas:
                try:
                    dentro = dentro or os.path.commonpath([ruta, carpeta]) == carpeta
                except ValueError:          # otra unidad de disco
                    pass
            # Solo busca documentos de la última media hora o desde el arranque de Atlas.
            # Sin ninguno, el motivo no asume que el fichero viene de fuera.
            motivo = ("no es una ruta, y no hay nada suyo así de la última media hora ni desde que Atlas arrancó, o no "
                      "está claro cuál es: hace falta su ruta, o que lo mande otra vez" if not concreto else
                      "no hay ningún fichero suyo con ese nombre: hace falta su ruta"
                      if solo_nombre and not hallados and not os.path.isfile(ruta) else
                      "solo se pasan ficheros de archivos/ o workspace/ de Atlas" if not dentro else
                      "no está en el servidor" if not os.path.isfile(ruta) else
                      "esa máquina no sabe recibir ficheros" if llevar is None else "")
            revisados.append((pedido, ruta, motivo))
        validos = [os.path.basename(r) for _p, r, m in revisados if not m]
        if validos and esc is not None:
            if str(getattr(esc, "_modo", "") or "") in ("plan", "solo_lectura", "readonly", "read_only"):
                negado = "está en modo solo lectura: no se escribe nada en su PC"
            else:
                permitido, por_que = await esc._autorizar(
                    "Imágenes", "dejar en tu PC lo que le mandaste a Atlas",
                    pregunta=(f"¿Puedo dejar en tu PC lo que le mandaste a Atlas para esto ({', '.join(validos)})? Va a tu "
                              f"carpeta Imágenes (en «Imágenes\\Atlas»), o a tus temporales si no es una imagen. No toca "
                              f"nada más de tu PC.\n1 · sí    2 · siempre    3 · no"))
                negado = ("" if permitido else "él no dio permiso para dejarlo en su PC" if "no dio permiso" in str(por_que)
                          else _corto(por_que, 200))
            if negado:
                revisados = [(p, r, m or negado) for p, r, m in revisados]
        lineas = []
        for pedido, ruta, motivo in revisados:
            if motivo:
                lineas.append(f"- {pedido}: no se llevó ({motivo}).")
                continue
            carpeta = "imagenes" if os.path.splitext(ruta)[1].lower() in _EXTENSIONES_DE_IMAGEN else "temporal"
            try:
                ruta_pc, fallo = await llevar(ruta, os.path.basename(ruta), carpeta)
            except Exception as e:
                ruta_pc, fallo = "", f"{type(e).__name__}: {e}"
            if ruta_pc:
                lineas.append(f"- {os.path.basename(ruta)} → en su PC: {ruta_pc}")
                self._tarjeta(f"Dejó {os.path.basename(ruta)} en su PC", f"En su PC: {ruta_pc}", False, tipo="ventana")
            else:
                lineas.append(f"- {pedido}: no se pudo llevar ({_corto(fallo, 160)}).")
        if len(pedidos) > TOPE_DE_FICHEROS:
            lineas.append(f"- Y {len(pedidos) - TOPE_DE_FICHEROS} más que NO se llevaron (como mucho {TOPE_DE_FICHEROS} "
                          "por misión): " + ", ".join(os.path.basename(p) for p in pedidos[TOPE_DE_FICHEROS:])
                          + ". Dilo en el DONE.")
        if not lineas:
            return ""
        return ("FICHEROS QUE TE PASÓ ATLAS (ya están en su PC: úsalos por su ruta de allí, en OFFICE `imagen`, DROP_FILE "
                "u OPEN_LINK):\n" + "\n".join(lineas))

    def _lo_llevado(self) -> str:
        """Resume en una línea lo que hizo `_llevar_ficheros`: dónde quedó cada fichero
        o por qué no se llevó.

        Va al parte y a la memoria fija de la misión, por si esta acaba sin contarlo.
        """
        cuerpo = str(getattr(self, "_llevados", "") or "")
        if "\n" in cuerpo:
            cuerpo = cuerpo.split("\n", 1)[1]
        return "; ".join(x.strip().lstrip("-").strip() for x in cuerpo.splitlines() if x.strip())

    def _etiqueta(self, esc: Escritorio, comando: str, d: dict, ok: bool, elemento: str, en_curso: bool = False) -> str:
        """Devuelve la línea de la tarjeta: qué pasó, dicho para el usuario (en rojo si no salió).

        Con `en_curso`, la misma línea en gerundio. Se usa si el modelo no dijo `voy_a`.
        """
        bien, mal = _ETIQUETAS.get(comando, (comando, comando))
        verbo, programa = (bien if ok else mal), esc._programa() if esc.ventana else ""
        if en_curso:
            verbo = _EN_CURSO_ESC.get(comando, verbo)
        en = f" en {programa}" if programa else ""
        valor = " ".join(str(d.get("value") or "").split())
        corto = valor if len(valor) <= 44 else valor[:41] + "…"
        if comando in ("OPEN_APP", "OPEN_LINK"):
            return f"{verbo} {corto}"
        if comando == "COPY":
            copiado = getattr(esc, "portapapeles", None) or {}
            if ok and not en_curso and copiado.get("etiqueta"):
                return f"{verbo} {copiado['etiqueta']}"
            return f"{verbo} de {programa}" if programa else verbo
        if comando == "PASTE":
            return verbo + en
        if comando == "IMAGE":
            hecha = ((getattr(esc, "imagenes", None) or [None])[-1] or {}) if ok and not en_curso else {}
            nombre = str(hecha.get("nombre") or d.get("target") or "").strip()
            return f"{verbo} «{_corto(nombre, 44)}»" if nombre else verbo
        if comando == "OFFICE":
            programa = oficina.programa_de((esc.ventana or {}).get("app")) or oficina.programa_de(d.get("value"))
            ops, _fallo = oficina.normalizar(programa, d.get("operaciones") or d.get("operations") or d.get("ops"))
            if en_curso:
                nombre = oficina.NOMBRES.get(programa)
                rotulos = oficina.rotulos_en_curso(programa, ops) if ops else []
                if rotulos:
                    mas = len(rotulos) - 1
                    return (rotulos[0] + ("" if not mas else " y una cosa más" if mas == 1 else f" y {mas} cosas más")
                            + (f" en {nombre}" if nombre else ""))
                return verbo + (f" de {nombre}" if nombre else "")
            if not ok:
                que = _office_en_llano(programa, ops)
                if que:
                    return f"No pudo {que}"
                # Sin verbo para lo pedido, describe las operaciones o el programa.
                # Nunca dice «cambiar el documento»: puede no ser cierto.
                return (oficina.etiqueta(programa, ops) if ops
                        else f"No pudo trabajar en {oficina.NOMBRES.get(programa, 'Office')}")
            return oficina.etiqueta(programa, ops) if ops else verbo
        # En el Explorador, un CLICK solo selecciona el fichero, sin abrirlo; por eso la etiqueta
        # dice «Seleccionó».
        if comando == "CLICK" and ok and not en_curso and getattr(esc, "_selecciono", False):
            return f"Seleccionó {elemento}{en}" if elemento else f"Seleccionó{en}"
        if comando == "DRAG" and ok and not en_curso and getattr(esc, "_movio", ""):
            return str(esc._movio)
        if comando == "DRAG" and str(d.get("to_window") or "").strip():
            que = elemento or "lo seleccionado"
            if en_curso:
                return f"Llevando {que} a otra ventana"
            return f"Llevó {que} a {programa}" if ok and programa else f"No pudo llevar {que} a otra ventana"
        # Ctrl, Mayús, Alt y las pulsaciones mantenidas solo se nombran cuando se usan.
        # Al mover la vista (`value: "look"`) no se incluyen.
        como = (clic_en_llano(comando, d.get("modificadores"), d.get("seconds"), d.get("value"))
                if comando in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "DRAG") else "")
        if como:
            if como.startswith("mantener ") and ok and not en_curso and getattr(esc, "boton_cortado", False):
                # Si el botón se soltó antes de tiempo (`boton_cortado`, lo marca
                # `Escritorio._fisico`), no da la duración.
                verbo = "Se soltó antes de tiempo al " + como.rsplit(" ", 2)[0]
            elif como.startswith("mantener "):
                resto = como[len("mantener "):]
                verbo = ("Manteniendo " if en_curso else "Mantuvo " if ok else "No pudo mantener ") + resto
            elif como.startswith("arrastrar"):
                verbo = ("Arrastrando" if en_curso else "Arrastró" if ok else "No pudo arrastrar") + como[len("arrastrar"):]
            else:
                verbo = ("Haciendo " if en_curso else "Hizo " if ok else "No pudo hacer ") + como
            if not str(d.get("target") or "").strip():
                return f"{verbo} en un punto de la ventana{en}"
            prep = "" if como.startswith(("mantener pulsado", "arrastrar")) else " en"
            return f"{verbo}{prep} {elemento or 'el elemento ' + str(d.get('target') or '')}{en}"
        if comando in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "DRAG") and not str(d.get("target") or "").strip():
            return f"{verbo} en un punto de la ventana{en}"
        if comando == "DROP_FILE":
            fichero = str(d.get("value") or "").split("|")[0].strip().replace(chr(92), "/").rstrip("/")
            return f"{verbo} {os.path.basename(fichero) or 'un fichero'}{en}"
        if comando in ("CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "DRAG"):
            return f"{verbo} {elemento or 'el elemento ' + str(d.get('target') or '')}{en}"
        if comando == "TYPE":
            return f"{verbo} «{corto}»{en}"
        if comando in ("KEY", "SELECT"):
            return f"{verbo} {corto}{en}"
        if comando == "SCREENSHOT" and (not programa or es_toda_la_pantalla(d.get("value") or d.get("target"))):
            return f"{verbo} la pantalla"
        if comando in ("SCREENSHOT", "REOPEN"):
            return f"{verbo} {programa or 'la ventana'}"
        if comando == "WAIT":
            return f"{'Esperando' if en_curso else 'Esperó'} a {programa or 'la ventana'}"
        if comando == "SWITCH_WINDOW":
            # Durante el cambio aún es la ventana anterior: no se nombra.
            return verbo if en_curso else f"{verbo} de {programa or str(d.get('target') or '')}"
        return verbo + en

    def _frase_de_la_flecha(self, esc: Escritorio, comando: str, d: dict, elemento: str) -> str:
        """Frase de la flecha durante la acción: el gerundio de `_etiqueta` sin programa.

        No usa `voy_a`, que escribe el modelo. Vacía al cambiar o listar ventanas.
        """
        if comando in ("SWITCH_WINDOW", "WINDOWS"):
            return ""
        try:
            frase = self._etiqueta(esc, comando, d, True, elemento, en_curso=True)
            programa = esc._programa() if esc.ventana else ""
        except Exception:
            return ""
        if programa and frase.endswith(f" en {programa}"):
            frase = frase[:-len(f" en {programa}")]
        return frase_en_curso(frase)

    def _tarjeta(self, etiqueta: str, resultado: str, fallo: bool, tipo: str = "", frase: str = "") -> None:
        """Emite una línea de acción en el chat (`emit_desktop_action`).

        Con `tipo`, usa su color. Con `frase`, muestra en llano lo que se va a hacer; lo dicho al
        modelo va plegado.
        """
        try:
            from core.tool_call_view import emit_desktop_action
            emit_desktop_action(self.gui, etiqueta, resultado, failed=fallo, tipo=tipo, frase=frase)
        except Exception:
            pass

    # Tarjeta en el chat
    def _nombre_de_tarjeta(self) -> str:
        """Nombre de la tarjeta del chat; sin nombre no hay tarjeta y la salida va suelta.

        Lo pone `core.agentes.ChatDelAgente` al envolver la GUI.
        """
        try:
            return str(getattr(self.gui, "nombre_del_agente", "") or "")
        except Exception:
            return ""

    def _gui_real(self):
        """GUI real, sin pasar por la tarjeta: la línea de estado y «Cómo quedó» van fuera de ella.
        """
        try:
            return getattr(self.gui, "gui_real", None) or self.gui
        except Exception:
            return self.gui

    def _programa_de_ahora(self) -> str:
        """El programa de la ventana en que trabaja ahora («Word»), o "" si todavía no hay ninguna."""
        try:
            esc = self._esc
            return esc._programa() if esc is not None and esc.ventana else ""
        except Exception:
            return ""

    def _quedan(self) -> str:
        """Tiempo que queda en una misión por tiempo, con formato «quedan N min»."""
        if not self._minutos or not self._hasta:
            return ""
        falta = (self._hasta - time.time()) / 60.0
        if falta <= 0:
            return "se acabó el tiempo"
        return "queda menos de 1 min" if falta < 1 else f"quedan {falta:.0f} min"

    def _cabecera(self, turno: int, ahora: str = "", estado: str = "") -> dict:
        """Datos de la cabecera de la tarjeta, para `core.agentes.actualizar_tarjeta`."""
        return dict(turno=turno, turnos=0 if self._minutos else (getattr(self, "_tope", 0) or MAX_TURNOS),
                    quedan=self._quedan(),
                    segundos=time.time() - self._inicio, tokens=self.tokens, estado=estado,
                    hechas=sum(1 for p in self._pasos if p.get("status") == "completed"), totales=len(self._pasos),
                    ahora=_corto(ahora, 140), foto=self._foto_del_monitor, rol=self._programa_de_ahora())

    def _cabecera_viva(self, turno: int, ahora: str = "", estado: str = "", en_curso: bool = False) -> None:
        """Actualiza `_progreso` y la cabecera de la tarjeta, si la hay. Nunca tumba la misión.

        La frase de ahora queda en `_ahora`; el estado va delante (`estado_delante`).
        """
        if str(ahora or "").strip():
            self._ahora = str(ahora)  # Para «¿cómo vas?» (`en_vivo`).
        if turno != self._tareas_en and (en_curso or not self._tareas_en):
            self._tareas_en = turno
            self._progreso(turno, ahora)
        nombre = self._nombre_de_tarjeta()
        if not nombre:
            return
        try:
            from core.agentes import actualizar_tarjeta
            actualizar_tarjeta(self.gui, nombre, estado_delante=True, **self._cabecera(turno, ahora, estado))
            if en_curso and ahora:
                senal = getattr(self._gui_real(), "update_status_signal", None)
                if senal is not None:
                    programa = self._programa_de_ahora()
                    senal.emit(f"En {programa}: {ahora}" if programa else ahora)
        except Exception:
            pass

    def _al_monitor(self, ruta: str) -> str:
        """Devuelve la dirección del monitor con su número de fotograma, o cadena vacía si no hay.

        Copia el último fotograma tomado a `vistas/monitor_<nombre>`. No captura ni consulta la
        PC.
        """
        nombre = self._nombre_de_tarjeta()
        if not nombre or not ruta or ruta == self._monitor_de:
            return self._foto_del_monitor
        try:
            carpeta = _carpeta_de_las_vistas()
            if not carpeta or not os.path.isfile(ruta):
                return self._foto_del_monitor
            os.makedirs(carpeta, exist_ok=True)
            destino = os.path.join(carpeta, f"monitor_{nombre}{os.path.splitext(ruta)[1].lower() or '.jpg'}")
            shutil.copyfile(ruta, destino)
            from urllib.parse import quote
            self._monitor_de, self._fotogramas = ruta, self._fotogramas + 1
            self._foto_del_monitor = f"/api/media/preview?path={quote(destino, safe='')}&thumb=1&v={self._fotogramas}"
        except Exception:
            pass
        return self._foto_del_monitor

    def _recortar_la_tarjeta(self, turno: int = 0) -> None:
        """Recorta la tarjeta de la misión a sus últimas ENTRADAS_QUE_GUARDA_LA_TARJETA entradas
        (`core.web_server.compactar_tarjeta_del_chat`).

        Se aplica cada TURNOS_ENTRE_RECORTES turnos y al cerrar.
        """
        nombre = self._nombre_de_tarjeta()
        if not nombre:
            return
        self._recortada_en = turno
        try:
            recortar = getattr(self._gui_real(), "compactar_tarjeta_del_chat", None)
            if recortar is not None:
                recortar(nombre, ENTRADAS_QUE_GUARDA_LA_TARJETA)
        except Exception:
            pass

    def _cerrar_la_tarjeta(self, resultado: str, turno: int, estado: str = "terminado") -> None:
        """Cierra la tarjeta (`core.agentes.cerrar_tarjeta`): deja de latir, con la cabecera final.

        Tras cerrarla, un F5 no la vuelve a latir. Un fallo se cierra como «terminado»;
        la frase explica el fallo.
        """
        nombre = self._nombre_de_tarjeta()
        if not nombre or self._tarjeta_cerrada:
            return
        self._tarjeta_cerrada = True
        try:
            from core.agentes import _meta_de_la_tarjeta, cerrar_tarjeta, tarjeta_de_escritorio
            datos = dict(self._cabecera(turno, " ".join(str(resultado or "").split()), estado), quedan="")
            cerrada = tarjeta_de_escritorio(
                nombre, self._tarea, rol=datos["rol"], ahora=datos["ahora"], foto=datos["foto"], estado=estado,
                hechas=datos["hechas"], totales=datos["totales"],
                meta=_meta_de_la_tarjeta(datos["turno"], datos["turnos"], datos["segundos"], datos["tokens"], estado,
                                         datos["quedan"], estado_delante=True))
            cerrar_tarjeta(self.gui, nombre, cerrada, estado_delante=True, **datos)
        except Exception:
            pass
        self._recortar_la_tarjeta(turno)

    # Lo que mira el modelo
    def _foto_al_chat(self, ruta: str, turno: int, esc, ya: bool = False, rotulo: str = "Lo que vio",
                      pie: str = "", fuera: bool = False, cuando: str = "") -> None:
        """Muestra en el chat la foto que mira el modelo, plegada. Como mucho una cada
        SEGUNDOS_ENTRE_FOTOS_DEL_CHAT segundos, salvo `ya`. Se guarda en
        `workspace/escritorio/vistas/`. Nunca tumba el turno.
        """
        try:
            gui = self._gui_real() if fuera else self.gui
            otra_vez = fuera and bool(self._nombre_de_tarjeta())
            if (not ruta or (ruta == getattr(self, "_vista_del_chat", "") and not otra_vez) or not gui
                    or not hasattr(gui, "append_chat_signal")):
                return
            if not ya and time.time() - getattr(self, "_vista_del_chat_en", 0.0) < SEGUNDOS_ENTRE_FOTOS_DEL_CHAT:
                return
            carpeta = _carpeta_de_las_vistas()
            if not carpeta or not os.path.isfile(ruta):
                return
            os.makedirs(carpeta, exist_ok=True)
            if os.path.dirname(os.path.abspath(ruta)) == os.path.abspath(carpeta):
                destino = ruta  # Ya está en la carpeta que sirve el panel.
            else:
                destino = os.path.join(carpeta, f"vista_{time.strftime('%Y%m%d_%H%M%S')}_t{turno}"
                                                f"{os.path.splitext(ruta)[1].lower() or '.jpg'}")
                shutil.copyfile(ruta, destino)
            self._vista_del_chat, self._vista_del_chat_en = ruta, time.time()
            try:
                programa = esc._programa() if esc is not None and esc.ventana else ""
            except Exception:
                programa = ""
            datos = {"path": destino, "titulo": f"{rotulo} · {cuando or f'turno {turno}'}"
                                                + (f" · {programa}" if programa else "")}
            if str(pie or "").strip():
                datos["pie"] = _corto(pie, TOPE_DE_LA_MIRADA)
            gui.append_chat_signal.emit("image", json.dumps(datos, ensure_ascii=False))
            if not getattr(self, "_vistas_podadas", False):
                self._vistas_podadas = True
                viejas = sorted((os.path.join(carpeta, n) for n in os.listdir(carpeta)), key=os.path.getmtime)
                for vieja in viejas[:-FOTOS_DEL_CHAT_QUE_SE_GUARDAN]:
                    try:
                        os.remove(vieja)
                    except OSError:
                        pass
        except Exception:
            pass

    def _fotos_del_documento_al_chat(self, esc, turno: int) -> None:
        """Lleva al chat las fotos pedidas con `fotos`, plegadas y con su rótulo.
        No cuentan para el tope de `_foto_al_chat`.
        """
        fotos = getattr(esc, "fotos_del_documento", None) or []
        if not fotos:
            return
        esc.fotos_del_documento = []
        try:
            gui = self.gui
            carpeta = _carpeta_de_las_vistas()
            if not gui or not hasattr(gui, "append_chat_signal") or not carpeta:
                return
            os.makedirs(carpeta, exist_ok=True)
            documento = (getattr(esc, "ventana", None) or {}).get("titulo") or ""
            documento = re.sub(r"\s+-\s+(Word|PowerPoint|Excel)$", "", str(documento))
            for n, (ruta, rotulo) in enumerate(fotos, 1):
                destino = os.path.join(carpeta, f"diseno_{time.strftime('%Y%m%d_%H%M%S')}_t{turno}_{n}"
                                                f"{os.path.splitext(ruta)[1].lower() or '.jpg'}")
                shutil.copyfile(ruta, destino)
                hoja = re.search(r"_h(\d+)-(\d+)\.jpg$", os.path.basename(ruta))
                suelta = re.search(r"_p(\d+)\.jpg$", os.path.basename(ruta))
                que = (f"{rotulo} {hoja.group(1)}-{hoja.group(2)}" if hoja else
                       f"{rotulo[:-1] if rotulo.endswith('s') else rotulo} {suelta.group(1)}" if suelta else rotulo)
                gui.append_chat_signal.emit("image", json.dumps(
                    {"path": destino, "titulo": f"{que}" + (f" de «{documento}»" if documento else "")},
                    ensure_ascii=False))
            self._vista_del_chat = fotos[0][0]
        except Exception:
            pass

    def _revision_pendiente(self, esc, saltar=()) -> str:
        """Programa (word, powerpoint o excel) cuyo diseño hay que mirar antes de terminar, o "".
        Una vez por programa y solo si el modelo ve imágenes; cuenta Excel y la cinta.
        `saltar` omite los ya revisados.
        """
        if esc is None or getattr(self, "_ultima", False):
            return ""
        if not getattr(esc, "_ve", True):
            return ""
        revisados = getattr(self, "_revisados", None) or set()
        veces = getattr(esc, "veces_cambiado", None)
        if callable(veces) and self._cliente_del_critico() is not None:
            # Con revisor, hasta TOPE_DE_VUELTAS_DE_DISENO vueltas por documento; sin él, una.
            # Tras una crítica que obliga, cuenta cualquier cambio (`toques`).
            vueltas = getattr(self, "_vueltas_de_diseno", None) or {}
            criticado = getattr(self, "_criticado_en", None) or {}
            tocado = getattr(self, "_tocado_en", None) or {}
            for p in list(getattr(esc, "_cambios_de_office", None) or {}):
                if p not in ("word", "powerpoint", "excel") or p in revisados or p in saltar:
                    continue
                clave = self._clave_de_revision(esc, p)
                if vueltas.get(clave, 0) >= TOPE_DE_VUELTAS_DE_DISENO:
                    continue
                ultima = self._ultima_critica(clave)
                if ultima is not None and ultima.get("obliga"):
                    if self._toques(esc, p) > tocado.get(clave, 0):
                        return p
                elif veces(p) > criticado.get(clave, 0):
                    return p
            return ""
        if callable(getattr(esc, "revisiones_pendientes", None)):
            pendientes = esc.revisiones_pendientes()
        else:
            pendientes = [] if getattr(esc, "_diseno_mirado", False) else [getattr(esc, "_office_cambiado", "") or ""]
        return next((p for p in pendientes if p in ("word", "powerpoint", "excel") and p not in revisados
                     and p not in saltar), "")

    @staticmethod
    def _clave_de_revision(esc, programa: str) -> str:
        """Clave del documento que juzga el revisor, p. ej. «word|w-10» (programa y ventana del
        último cambio). Sin documento conocido, solo el programa. Fuera de Office, «lienzo».
        """
        if programa not in oficina.OPERACIONES:
            return programa
        cual = getattr(esc, "documento_cambiado", None)
        try:
            ident = str(cual(programa) or "") if callable(cual) else ""
        except Exception:
            ident = ""
        return f"{programa}|{ident}" if ident else programa

    @staticmethod
    def _toques(esc, programa: str, ident: Optional[str] = None) -> int:
        """Veces que cambió el documento (`Escritorio.toques_de_office`), o sus cambios de diseño.
        """
        try:
            toques = getattr(esc, "toques_de_office", None)
            if callable(toques):
                return int(toques(programa, ident) or 0)
            veces = getattr(esc, "veces_cambiado", None)
            return int(veces(programa) or 0) if callable(veces) else 0
        except Exception:
            return 0

    def _ultima_critica(self, clave: str) -> Optional[dict]:
        """Última crítica contestada sobre ese documento (las fallidas no cuentan), o None."""
        for c in reversed(getattr(self, "_criticas", None) or []):
            if (c.get("clave") or c.get("programa")) == clave and not c.get("fallo"):
                return c
        return None

    # Revisor de diseño
    def _cliente_del_critico(self):
        """Cliente del revisor de diseño (rol `ROL_DEL_CRITICO`). None si está apagado
        (`ATLAS_CRITICO_DEL_ESCRITORIO`) o si su modelo no mira imágenes.
        Los cambios de Ajustes valen en la siguiente llamada.
        """
        if not _critico_encendido():
            return None
        if self.__dict__.get("_critico", False) is not False:
            return self._critico
        cliente, por_que = None, ""
        try:
            from core.api_client import NvidiaAPI
            from core.config import get_model_for_role
            from core.models import modelo_no_ve_imagenes
            modelo = str(get_model_for_role(ROL_DEL_CRITICO) or "")
            if not modelo:
                por_que = "su rol no tiene modelo"
            elif modelo_no_ve_imagenes(modelo):
                por_que = f"el modelo de su rol, {modelo}, no mira imágenes"
            else:
                cliente = NvidiaAPI.compartido(ROL_DEL_CRITICO, model=modelo)
        except Exception as e:
            cliente, por_que = None, f"no se pudo preparar ({type(e).__name__}: {_corto(e, 120)})"
        self._critico, self._sin_critico = cliente, por_que
        return cliente

    def _criterio_del_critico(self) -> str:
        """Criterio fijo del revisor: la ficha `diseno`, o el de respaldo si no existe."""
        fichas = self._fichas if getattr(self, "_fichas", None) is not None else habilidades_del_escritorio()
        ficha = next((h for h in (fichas or []) if h.get("id") == "diseno"), None)
        return str(ficha["texto"]) if ficha and str(ficha.get("texto") or "").strip() else _CRITERIO_DE_RESPALDO

    @staticmethod
    def _vistas_que_esperan(esc) -> list:
        """Devuelve las fotos sin tomarlas: `[{ruta, tipo, rotulo}]`, como mucho
        TOPE_DE_IMAGENES_POR_TURNO y solo las existentes.
        Lo mira el revisor. Con números de lista, la versión limpia, nunca un zoom.
        """
        pendiente = getattr(esc, "_captura_para_el_modelo", None) or {}
        if pendiente.get("tipo") == "zoom":
            pendiente = {}
        numerada = pendiente.get("tipo") == "ventana_numerada"
        vistas = ([{"ruta": str(pendiente.get("limpia") or pendiente["ruta"]),
                    "tipo": "ventana" if numerada else str(pendiente.get("tipo") or "paginas"),
                    "rotulo": str(pendiente.get("rotulo") or "").replace(_CON_LOS_NUMEROS, "")}]
                  if pendiente.get("ruta") else [])
        vistas += [{"ruta": str(o.get("ruta")), "tipo": str(o.get("tipo") or "paginas"), "rotulo": str(o.get("rotulo") or "")}
                   for o in (getattr(esc, "_otras_vistas", None) or []) if isinstance(o, dict) and o.get("ruta")]
        if not vistas:
            vistas = [{"ruta": str(r), "tipo": "paginas", "rotulo": str(x)}
                      for r, x in (getattr(esc, "fotos_del_documento", None) or [])]
        return [v for v in vistas if os.path.isfile(v["ruta"])][:TOPE_DE_IMAGENES_POR_TURNO]

    @staticmethod
    def _que_se_mira(esc, programa: str) -> str:
        """Lo que mira el revisor, dicho para la tarjeta y el parte: «Word «Informe»» o «la ventana de Paint»."""
        v = getattr(esc, "ventana", None) or {}
        titulo = re.sub(r"\s+-\s+(Word|PowerPoint|Excel)$", "", str(v.get("titulo") or "").strip())
        if programa in oficina.NOMBRES:
            return oficina.NOMBRES[programa] + (f" «{_corto(titulo, 50)}»" if titulo else "")
        try:
            nombre = esc._programa() if v else ""
        except Exception:
            nombre = ""
        return f"la ventana de {nombre}" if nombre else "la ventana"

    @staticmethod
    def _leer_veredicto(respuesta: dict, imagenes: int) -> Optional[dict]:
        """Veredicto del revisor ya limpio: `{veredicto, resumen, problemas, obliga}`, o None.
        Solo obligan los problemas de gravedad alta o media: un «listo» con uno alto no pasa.
        """
        datos = respuesta.get("data")
        if not (respuesta.get("is_tool") and isinstance(datos, dict)):
            datos = None
            for fuente in (respuesta.get("raw"), respuesta.get("content"), respuesta.get("data"), respuesta.get("reasoning")):
                if not isinstance(fuente, str):
                    continue
                for trozo in re.findall(r"\{.*\}", fuente, re.DOTALL):
                    try:
                        hallado = json.loads(trozo)
                    except Exception:
                        continue
                    if isinstance(hallado, dict) and ("veredicto" in hallado or "problemas" in hallado):
                        datos = hallado
                        break
                if datos is not None:
                    break
        if not isinstance(datos, dict):
            return None
        veredicto = _llano(datos.get("veredicto"))
        problemas = []
        crudos = datos.get("problemas")
        for p in (crudos if isinstance(crudos, list) else [])[:tool_schemas.TOPE_DE_PROBLEMAS]:
            if not isinstance(p, dict) or not _corto(p.get("que"), 200):
                continue
            gravedad = _llano(p.get("gravedad"))
            try:
                imagen = int(p.get("imagen") or 1)
            except (TypeError, ValueError):
                imagen = 1
            zona = p.get("zona")
            try:
                zona = [max(0.0, min(1000.0, float(x))) for x in list(zona)[:4]] if isinstance(zona, (list, tuple)) else None
            except (TypeError, ValueError):
                zona = None
            if zona and (len(zona) < 4 or zona[2] <= 0 or zona[3] <= 0):
                zona = None
            problemas.append({"donde": _corto(p.get("donde"), 90), "que": _corto(p.get("que"), 200),
                              "arreglo": _corto(p.get("arreglo"), 200),
                              "gravedad": gravedad if gravedad in ("alta", "media", "baja") else "media",
                              "imagen": min(max(imagen, 1), max(int(imagenes), 1)), "zona": zona})
        if veredicto not in ("listo", "arreglar") and not problemas:
            return None
        obliga = any(p["gravedad"] in ("alta", "media") for p in problemas)
        # Estado de cada punto de la vuelta anterior, «resuelto» o «sigue» (`anteriores`).
        # Lo junta `_con_lo_de_antes`, por el número del punto.
        anteriores = {}
        for a in (datos.get("anteriores") if isinstance(datos.get("anteriores"), list) else []):
            try:
                n = int(a.get("punto")) if isinstance(a, dict) else 0
            except (TypeError, ValueError):
                n = 0
            estado = _llano(a.get("estado")) if isinstance(a, dict) else ""
            if n > 0 and estado in ("resuelto", "sigue"):
                anteriores[n] = estado
        return {"veredicto": "arreglar" if obliga else "listo", "resumen": _corto(datos.get("resumen"), 300),
                "problemas": problemas, "obliga": obliga, "anteriores": anteriores}

    async def _criticar(self, esc, programa: str, vistas: list, vuelta: int, dicho: str = "",
                        clave: str = "") -> Optional[dict]:
        """Veredicto del revisor de diseño con plazo PLAZO_DEL_CRITICO; None si no hay revisor (el
        motivo va en `_fallo_del_critico`). Juzga lo hecho por el agente, no la letra ni los
        colores que ya traía.
        """
        clave = clave or programa
        self._fallo_del_critico = ""
        cliente = self._cliente_del_critico()
        if cliente is None or not vistas:
            return None
        hechos = ""
        if programa in oficina.OPERACIONES:
            try:
                ok_r, dicho_r = await esc.oficina([{"op": "revisar"}], programa)
            except Exception as e:
                ok_r, dicho_r = False, f"{type(e).__name__}: {e}"
            hechos = (str(dicho_r) if ok_r else
                      f"(No se pudieron medir los hechos de diseño: {_corto(dicho_r, 200)}. Juzga por las imágenes.)")
        imagenes = []
        antes = (getattr(self, "_antes_del_critico", None) or {}).get(clave) if vuelta > 1 else None
        if antes and os.path.isfile(str(antes.get("ruta") or "")):
            imagenes.append(dict(antes, rotulo="ANTES de los arreglos: " + (antes.get("rotulo") or "lo que miraste en la "
                                                                                                   "vuelta anterior")))
        imagenes += [dict(v) for v in vistas][:TOPE_DE_IMAGENES_POR_TURNO - len(imagenes)]
        contenido = []
        for v in imagenes:
            b64 = await asyncio.to_thread(self._reducida if v.get("tipo") == "mirada" else _b64, v["ruta"])
            if b64:
                v["b64"] = b64
        imagenes = [v for v in imagenes if v.get("b64")]
        if not imagenes:
            self._fallo_del_critico = "no se pudieron leer las fotos"
            return None
        previas = [c for c in (getattr(self, "_criticas", None) or [])
                   if (c.get("clave") or c.get("programa")) == clave and c.get("problemas")]
        # Lo que pidió la persona, tal cual (`pedido`). Si el encargo que pasó Atlas al agente
        # dice otra cosa, el revisor juzga también por estas palabras.
        pedido = " ".join(str(getattr(self, "_pedido", "") or "").split())
        tal_cual = bool(pedido) and _llano(pedido) != _llano(self._tarea)
        texto = ([f"LO QUE DIJO LA PERSONA, TAL CUAL: «{pedido}»"] if tal_cual else []) + [
            (f"EL ENCARGO (como se lo pasó Atlas al agente):\n{self._tarea or '(sin encargo)'}" if tal_cual else
             f"EL ENCARGO (lo que pidió la persona):\n{self._tarea or '(sin encargo)'}"),
            f"LO QUE MIRAS: {self._que_se_mira(esc, programa)}. Vuelta {vuelta} de {TOPE_DE_VUELTAS_DE_DISENO}."]
        if programa not in oficina.OPERACIONES:
            # Trabajo a mano fuera de Office: primero se mira si se parece a lo pedido.
            # Sin pedido de diseño, se le dice que letras y paleta no cuentan.
            texto.append(_LO_HECHO_A_MANO)
            if not (getattr(self, "_mirar_pedido", False) or "diseno" in (getattr(self, "_habilidades", None) or {})):
                texto.append(_SOLO_A_MANO)
        lo_hecho = getattr(esc, "lo_hecho_en_office", None)
        if programa in oficina.OPERACIONES and callable(lo_hecho):
            try:
                hechas, creado = lo_hecho(programa)
            except Exception:
                hechas, creado = [], False
            texto.append("EL DOCUMENTO: " + ("lo creó el agente en esta misión." if creado else
                                             "ya existía: es de la persona (lo abrió el agente o ya estaba abierto)."))
            if hechas:
                texto.append("LO QUE HIZO EL AGENTE EN ÉL: " + ", ".join(
                    "cambios con la cinta de opciones" if op == "cinta" else oficina._VERBOS.get(op, op) for op in hechas)
                    + ".")
        if str(dicho or "").strip():
            texto.append(f"LO QUE DICE EL AGENTE AL TERMINAR: «{_corto(dicho, 600)}»")
        if vuelta > 1 and previas:
            texto.append("LO QUE SEÑALASTE EN LA VUELTA ANTERIOR:\n" + "\n".join(
                f"{n}) [{p['gravedad']}] " + (f"{p['donde']}: " if p["donde"] else "") + p["que"]
                for n, p in enumerate(previas[-1]["problemas"], 1))
                + "\nDe CADA uno contesta en `anteriores`, con su número, si quedó «resuelto» o «sigue» (míralo en cómo está "
                "AHORA); lo nuevo, en `problemas`.")
            if antes and imagenes[0].get("rotulo", "").startswith("ANTES"):
                texto.append("La imagen 1 es de ANTES de los arreglos; las demás, de cómo quedó AHORA. Mira si se arregló.")
        if hechos:
            texto.append(hechos)
        texto.append("Juzga con el criterio fijo y contesta con `revision_de_diseno`.")
        contenido.append({"type": "text", "text": "\n\n".join(texto)})
        for n, v in enumerate(imagenes, 1):
            contenido += [{"type": "text", "text": f"🖼️ Imagen {n}: {v.get('rotulo') or 'lo que verá ella'}."},
                          {"type": "image_url", "image_url": {"url": f"data:{_tipo_de_imagen(v['b64'])};base64,{v['b64']}"}}]
        sistema = self._criterio_del_critico() + "\n\n---\n\n" + _INSTRUCCION_DEL_CRITICO
        try:
            respuesta = await asyncio.wait_for(cliente.chat_completion(
                [{"role": "system", "content": sistema}, {"role": "user", "content": contenido}],
                parse_json=False,
                tools=tool_schemas.construir_critico(),
                tool_choice={"type": "function", "function": {"name": tool_schemas.NOMBRE_DEL_CRITICO}},
                temperature=0.1,
                # Usa el pensamiento de `desktop_critic` (medio), no el del que actúa.
                agent_source=ROL_DEL_CRITICO,
            ), timeout=PLAZO_DEL_CRITICO)
        except asyncio.TimeoutError:
            self._fallo_del_critico = f"no contestó en {PLAZO_DEL_CRITICO:.0f} s"
            return None
        except Exception as e:
            self._fallo_del_critico = f"{type(e).__name__}: {_corto(e, 160)}"
            return None
        respuesta = respuesta if isinstance(respuesta, dict) else {}
        uso = respuesta.get("usage") or {}
        try:
            self.tokens += int(uso.get("total_tokens") or 0)
        except (TypeError, ValueError):
            pass
        if not respuesta.get("success"):
            self._fallo_del_critico = _corto(respuesta.get("error") or "su modelo contestó con un error", 160)
            return None
        veredicto = self._leer_veredicto(respuesta, len(imagenes))
        if veredicto is None:
            self._fallo_del_critico = "contestó algo que no era un veredicto"
            return None
        if vuelta > 1 and previas:
            self._con_lo_de_antes(veredicto, previas[-1]["problemas"])
        veredicto["imagenes"] = [v["ruta"] for v in imagenes]
        # Si la imagen 1 es la de antes de los arreglos, la tarjeta muestra como principal la
        # primera de ahora (`_apuntar_la_critica`).
        veredicto["con_antes"] = bool(antes) and str(imagenes[0].get("rotulo") or "").startswith("ANTES")
        if vuelta == 1:
            self._antes_del_critico[clave] = {k: v for k, v in imagenes[0].items() if k != "b64"}
        return veredicto

    @staticmethod
    def _con_lo_de_antes(veredicto: dict, antes: list) -> None:
        """Añade a `problemas` los de gravedad alta o media que el revisor da por «sigue»
        (`anteriores`). Así el DONE no puede darlos por buenos. Los que no contesta van a
        `sin_contestar`.
        """
        estados = veredicto.get("anteriores") or {}
        ya = {_llano(p.get("que")) for p in veredicto.get("problemas") or []}
        siguen, sin_contestar = [], []
        for n, p in enumerate(antes or [], 1):
            if p.get("gravedad") not in ("alta", "media"):
                continue
            if estados.get(n) == "sigue" and _llano(p.get("que")) not in ya:
                siguen.append(dict(p, zona=None, sigue=True))
            elif n not in estados:
                sin_contestar.append((f"{p['donde']}: " if p.get("donde") else "") + str(p.get("que") or ""))
        if siguen:
            veredicto["problemas"] = list(veredicto.get("problemas") or []) + siguen
            veredicto["obliga"], veredicto["veredicto"] = True, "arreglar"
        veredicto["sin_contestar"] = sin_contestar

    def _apuntar_la_critica(self, programa: str, que: str, vuelta: int, critica: Optional[dict], clave: str = "",
                            toques: int = 0) -> str:
        """Apunta la crítica para el parte y saca su tarjeta en el chat; devuelve la coletilla.
        La entrada guarda `clave` y `toques`, para saber si el documento cambió después.
        """
        from urllib.parse import quote
        entrada = {"programa": programa, "clave": clave or programa, "que": que, "vuelta": vuelta, "toques": int(toques)}
        if critica is None:
            entrada["fallo"] = self._fallo_del_critico or "no contestó"
            self._criticas.append(entrada)
            console.print(f"   [yellow]⚠ El revisor de diseño no contestó: {escape(entrada['fallo'])}[/]")
            return f" · el revisor no contestó ({entrada['fallo'][:60]})"
        entrada.update({k: critica[k] for k in ("veredicto", "resumen", "problemas", "obliga")})
        if critica.get("sin_contestar"):
            entrada["sin_contestar"] = list(critica["sin_contestar"])  # Para el parte.
        self._criticas.append(entrada)
        rutas = list(critica.get("imagenes") or [])
        principal = 2 if critica.get("con_antes") and len(rutas) > 1 else 1
        se_pintan = {principal} | {int(p.get("imagen") or 1) for p in critica["problemas"] if p.get("zona")}
        direcciones = []
        for k, ruta in enumerate(rutas, 1):
            copia = self._a_las_vistas(ruta, "revision") if k in se_pintan else ""
            direcciones.append(f"/api/media/preview?path={quote(copia, safe='')}&thumb=1" if copia else "")
        try:
            from core.tool_call_view import emit_revision_de_diseno
            emit_revision_de_diseno(self.gui, que, vuelta, critica["obliga"], critica["resumen"], critica["problemas"],
                                    direcciones, principal=principal)
        except Exception:
            pass
        cuantos = sum(1 for p in critica["problemas"] if p["gravedad"] in ("alta", "media"))
        dicho = (f"{cuantos} {'cosa' if cuantos == 1 else 'cosas'} que arreglar" if critica["obliga"] else "bien")
        console.print(f"   [magenta]🎨 Revisor de diseño ({escape(que)}, vuelta {vuelta}): {escape(dicho)}"
                      + (f" — {escape(critica['resumen'])}" if critica["resumen"] else "") + "[/]")
        return f" · revisor: {dicho}"

    @staticmethod
    def _texto_de_la_critica(cual: str, vuelta: int, critica: dict, en_office: bool = True, suyo: bool = False,
                             guardados: Optional[list] = None, adelantada: bool = False) -> str:
        """Mensaje «CRÍTICA DEL DISEÑO» con los arreglos que pide el revisor. Si el documento era ya
        de la persona, no se cambia su diseño sin consultar. Si `guardados` lo tiene, se vuelve a
        guardar tras arreglarlo.
        """
        lineas = [f"CRÍTICA DEL DISEÑO (vuelta {vuelta} de {TOPE_DE_VUELTAS_DE_DISENO}): un revisor de diseño miró {cual} "
                  f"con el criterio fijo de Atlas y hay que arreglar esto antes de terminar."
                  + (f" {critica['resumen']}" if critica.get("resumen") else "")]
        for n, p in enumerate(critica.get("problemas") or [], 1):
            lineas.append(f"{n}) [{p['gravedad']}] " + (f"{p['donde']}: " if p["donde"] else "") + p["que"]
                          + (f" → {p['arreglo']}" if p["arreglo"] else ""))
        lineas.append(("Arréglalo con OFFICE" if en_office else "Arréglalo en su ventana")
                      + " (lo de gravedad alta y media; lo de baja, si es fácil), sin añadir nada que el encargo no dé. "
                      "Tienes delante lo que miró. "
                      + ("Cuando esté, sigue con el encargo y, al acabar, DONE: se mirará una vez más. " if adelantada else
                         "Cuando esté, DONE otra vez: se mirará una vez más. ")
                      + "Si un punto no es cierto, dilo en el DONE.")
        if not en_office:
            # Fuera de Office, el arreglo va con lo que ofrece el programa, no con pasos sueltos.
            # Si no basta, se cuenta tal cual, sin «claramente» ni «perfecto».
            lineas.append("Hazlo con lo que ofrece el programa (sus herramientas, sus formas, deshacer y rehacer), no con más "
                          "pasos sueltos. Si tras arreglarlo sigue sin parecerse a lo pedido, cuéntalo tal cual en el DONE, "
                          "sin «claramente» ni «perfecto».")
            lineas.append("En tu DONE di de CADA punto, por su número, si lo arreglaste o por qué no («1) arreglado: …»; "
                          "«2) no, porque …»).")
        if suyo:
            lineas.append("Es un documento SUYO (ya existía): si el encargo no pedía cambiar su aspecto, no le cambies la "
                          "letra, los colores ni el estilo que ya traía por tu cuenta; para eso, CONSULTAR antes, o dilo "
                          "en el DONE. Lo que estropeaste tú, sí arréglalo.")
        if guardados:
            lineas.append("Ya lo guardaste en " + "; ".join(f"«{g}»" for g in guardados[:3]) + ": cuando lo arregles, "
                          "vuelve a guardarlo (o a exportarlo) en esa misma ruta antes del DONE. Lo que se entrega es el "
                          "fichero, y ahora tiene lo de antes de los arreglos.")
        return "\n".join(lineas)

    @staticmethod
    def _guardados_de(esc, programa: str) -> list:
        """Las rutas que guardó (o exportó) en la misión un programa, por su extensión (`Escritorio.guardados`)."""
        extensiones = _EXTENSIONES_DE_OFFICE.get(programa) or ()
        return [str(r) for r in (getattr(esc, "guardados", None) or [])
                if extensiones and str(r).strip().lower().endswith(extensiones)]

    @staticmethod
    def _ventana_del_lienzo(esc) -> tuple:
        """`(id, título)` de la ventana actual: con eso se apunta la del último cambio a la vista fuera de Office."""
        v = getattr(esc, "ventana", None) or {}
        return (str(v.get("id") or ""), str(v.get("titulo") or ""))

    def _apuntar_el_lienzo(self, esc) -> None:
        """Tras una acción que cambia lo visto fuera de Office, apunta su ventana: solo esa la juzga
        el revisor al DONE.
        """
        try:
            if getattr(esc, "ventana", None) and not esc._es_de_office():
                self._lienzo_cambiado = self._ventana_del_lienzo(esc)
        except Exception:
            pass

    async def _criticar_el_lienzo(self, esc, turno: int, d: Optional[dict] = None, turno_extra: bool = True,
                                  adelantada: bool = False) -> str:
        """Revisa el trabajo de diseño hecho fuera de Office y devuelve la crítica para un turno
        más, o "". Solo con revisor y si cambió algo a la vista: se pidió mirar, hay ficha
        `diseno` o es obra (`_es_obra`).
        """
        lienzo = getattr(self, "_lienzo_cambiado", None)
        if (getattr(self, "_ultima", False) or esc is None or not getattr(esc, "_ve", True)
                or not getattr(esc, "ventana", None) or getattr(esc, "_bloqueo", False) or not lienzo
                or not (getattr(self, "_mirar_pedido", False) or "diseno" in (getattr(self, "_habilidades", None) or {})
                        or getattr(self, "_obra_a_la_vista", False))):
            return ""
        try:
            if esc._es_de_office():
                return ""
        except Exception:
            return ""
        ahora = self._ventana_del_lienzo(esc)
        if not ((lienzo[0] and lienzo[0] == ahora[0]) or (not lienzo[0] and lienzo[1] == ahora[1])):
            return ""
        if (self._vueltas_de_diseno.get("lienzo", 0) >= TOPE_DE_VUELTAS_DE_DISENO
                or getattr(esc, "acciones", 0) <= self._criticado_en.get("lienzo", -1)
                or self._cliente_del_critico() is None):
            return ""
        vuelta = self._vueltas_de_diseno["lienzo"] = self._vueltas_de_diseno.get("lienzo", 0) + 1
        self._cabecera_viva(turno, "El revisor de diseño mira cómo quedó", en_curso=True)
        try:
            hecha, _dicho = await asyncio.wait_for(esc.captura(avisar=False, mirada=True), timeout=PLAZO_DE_LA_FOTO_FINAL)
        except Exception:
            hecha = False
        pendiente = getattr(esc, "_captura_para_el_modelo", None) or {}
        self._criticado_en["lienzo"] = getattr(esc, "acciones", 0)
        que = self._que_se_mira(esc, "lienzo")
        if not hecha or not pendiente.get("ruta") or not os.path.isfile(str(pendiente["ruta"])):
            self._sin_mirar["lienzo"] = (que, "no salió su foto")
            return ""
        critica = await self._criticar(esc, "lienzo", [{"ruta": str(pendiente["ruta"]), "tipo": "mirada",
                                                         "rotulo": f"{que}, tal como está ahora"}],
                                       vuelta, str((d or {}).get("value") or ""), clave="lienzo")
        coletilla = self._apuntar_la_critica("lienzo", que, vuelta, critica, clave="lienzo",
                                             toques=getattr(esc, "acciones", 0))
        self.bitacora.append((turno, "REVISIÓN", "", "✔ foto de " + que + coletilla))
        if critica is not None:
            self._sin_mirar.pop("lienzo", None)  # El revisor lo volvió a mirar.
        if critica is not None and critica["obliga"] and vuelta < TOPE_DE_VUELTAS_DE_DISENO:
            if turno_extra:
                # Puntos de gravedad alta o media que el agente debe contestar en su DONE.
                self._puntos_del_revisor = {"visto": False, "puntos": [
                    (n, (f"{p['donde']}: " if p["donde"] else "") + p["que"])
                    for n, p in enumerate(critica["problemas"], 1) if p["gravedad"] in ("alta", "media")]}
                return self._texto_de_la_critica(que, vuelta, critica, en_office=False, adelantada=adelantada)
            self._criticas[-1]["sin_turno"] = True
        return ""

    async def _mirar_antes_de_terminar(self, esc, turno: int, d: Optional[dict] = None, turno_extra: bool = True,
                                       adelantada: bool = False) -> str:
        """Antes de terminar, revisa uno a uno los documentos de Office y diseños que cambiaron.
        Devuelve lo que se le dice en un turno más, o "". Con revisor, como mucho dos vueltas por
        documento.
        """
        con_critico = self._cliente_del_critico() is not None
        mirados: set = set()
        while True:
            revisar = await self._documento_que_revisar(esc, turno, con_critico, adelantada, mirados)
            if not revisar:
                return await self._criticar_el_lienzo(esc, turno, d, turno_extra=turno_extra, adelantada=adelantada)
            mirados.add(revisar)
            otra_vuelta = await self._revisar_el_documento(esc, revisar, turno, d, con_critico, turno_extra, adelantada)
            if otra_vuelta:
                return otra_vuelta

    @staticmethod
    def _nombre_del_cambiado(esc, programa: str) -> str:
        """Nombre del documento de `programa` que cambió, por su título, aunque ya no esté delante.
        """
        cambio = (getattr(esc, "_cambios_de_office", None) or {}).get(programa) or {}
        titulo = re.sub(r"\s+-\s+(Word|PowerPoint|Excel)$", "", str(cambio.get("titulo") or "").strip())
        return oficina.NOMBRES.get(programa, "Office") + (f" «{_corto(titulo, 50)}»" if titulo else "")

    async def _documento_que_revisar(self, esc, turno: int, con_critico: bool, adelantada: bool, mirados: set) -> str:
        """Devuelve el siguiente programa con un documento que mirar, ya en su ventana, o "".
        Fotografía el documento que cambió, no otro del mismo programa. Cada programa se mira una
        vez.
        """
        revisar = self._revision_pendiente(esc, saltar=mirados)
        while revisar:
            # Sin revisor y en misión adelantada, el documento no queda revisado: el DONE lo vuelve
            # a mirar si cambia después.
            if not con_critico and not adelantada:
                self.__dict__.setdefault("_revisados", set()).add(revisar)
            volver = getattr(esc, "volver_al_documento_cambiado", None)
            try:
                en_el_suyo, por_que = (await volver(revisar)) if callable(volver) else (True, "")
            except Exception as e:
                en_el_suyo, por_que = False, f"no pude volver al documento ({e})"
            if en_el_suyo:
                return revisar
            self.__dict__.setdefault("_revisados", set()).add(revisar)
            mirados.add(revisar)
            # Si nadie llegó a mirarlo, queda apuntado como sin mirar para el parte.
            self._sin_mirar[self._clave_de_revision(esc, revisar)] = (self._nombre_del_cambiado(esc, revisar),
                                                                     " ".join(str(por_que).split())[:160])
            console.print(f"   [yellow]⚠ Revisión del diseño sin hacer: {escape(str(por_que)[:200])}[/]")
            self.bitacora.append((turno, "REVISIÓN", "", "✖ sin fotos: " + " ".join(str(por_que).split())[:180]))
            revisar = self._revision_pendiente(esc, saltar=mirados)
        return ""

    async def _revisar_el_documento(self, esc, revisar: str, turno: int, d: Optional[dict], con_critico: bool,
                                    turno_extra: bool, adelantada: bool) -> str:
        """Mira el documento que está delante: saca sus fotos y, con revisor, pide su crítica.
        Devuelve lo que se le dice en un turno más, o "" si no hay nada que decir.
        """
        clave = self._clave_de_revision(esc, revisar)
        que = self._que_se_mira(esc, revisar)
        cual = f"este documento de {oficina.NOMBRES.get(revisar, 'Office')}"
        if not con_critico and not turno_extra:
            # Sin turno para mirarlo ni arreglarlo, no se sacan fotos: nadie las miraría.
            self._sin_mirar[clave] = (que, "no quedaban turnos para mirarlo")
            console.print(f"   [yellow]⚠ Revisión del diseño sin hacer: no quedan turnos para mirar {escape(que)}[/]")
            self.bitacora.append((turno, "REVISIÓN", "", "✖ sin mirar: no quedaban turnos para mirarlo y arreglarlo"))
            return ""
        vuelta = 1
        if con_critico:
            veces = getattr(esc, "veces_cambiado", None)
            self._criticado_en[clave] = veces(revisar) if callable(veces) else 0
            self._tocado_en[clave] = self._toques(esc, revisar)
            vuelta = self._vueltas_de_diseno[clave] = self._vueltas_de_diseno.get(clave, 0) + 1
        self._cabecera_viva(turno, "Mirando cómo quedó el diseño", en_curso=True)
        try:
            ok_f, dicho_f = await esc.oficina([{"op": "fotos"}], revisar)
        except Exception as e:
            ok_f, dicho_f = False, f"no se pudieron sacar ({e})"
        # Si las fotos no llegaron, el diseño no queda mirado: el turno es para medirlo con
        # `revisar`, sin contar cómo se ve. Se comprueba por programa.
        mirado_de = getattr(esc, "mirado_de_office", None)
        vistas_f = ok_f and (mirado_de(revisar) if callable(mirado_de)
                             else getattr(esc, "_diseno_mirado", False) is True)
        vistas = self._vistas_que_esperan(esc) if (vistas_f and con_critico) else []
        self._fotos_del_documento_al_chat(esc, turno)
        console.print(f"   {'[green]✔' if vistas_f else '[red]✖'} Revisión del diseño: "
                      f"{escape(str(dicho_f)[:300])}[/]")
        critica, coletilla = None, ""
        if vistas:
            self._cabecera_viva(turno, "El revisor de diseño mira cómo quedó", en_curso=True)
            critica = await self._criticar(esc, revisar, vistas, vuelta, str((d or {}).get("value") or ""), clave=clave)
            coletilla = self._apuntar_la_critica(revisar, que, vuelta, critica, clave=clave,
                                                 toques=self._tocado_en.get(clave, 0))
        self.bitacora.append((turno, "REVISIÓN", "", ("✔ " if vistas_f else "✖ ")
                              + " ".join(str(dicho_f).split())[:200] + coletilla))
        if critica is not None:
            self._sin_mirar.pop(clave, None)  # El revisor lo volvió a mirar.
            if critica["obliga"] and vuelta < TOPE_DE_VUELTAS_DE_DISENO:
                if turno_extra:
                    lo_hecho = getattr(esc, "lo_hecho_en_office", None)
                    try:
                        suyo = (not lo_hecho(revisar)[1]) if callable(lo_hecho) else False
                    except Exception:
                        suyo = False
                    return self._texto_de_la_critica("las fotos de " + cual, vuelta, critica, suyo=suyo,
                                                     guardados=self._guardados_de(esc, revisar), adelantada=adelantada)
                self._criticas[-1]["sin_turno"] = True
            return ""  # Lo que quede pasa al parte.
        # Sin revisor o sin respuesta, el agente tiene un turno para mirar el diseño.
        fallida = self._criticas[-1] if (vistas and self._criticas and self._criticas[-1].get("fallo")) else None
        if not turno_extra:
            if fallida is None:
                self._sin_mirar[clave] = (que, "no quedaban turnos para mirarlo" if vistas_f else "no salieron sus fotos")
            return ""
        siga = ("sigue con el encargo y, al acabar, DONE con lo que hiciste y cómo se ve." if adelantada else
                "DONE con lo que hiciste y cómo se ve.")
        if vistas_f or ok_f:
            self._sin_mirar.pop(clave, None)
        if vistas_f:
            # Solo se marca «lo miró el propio agente» si el agente tuvo su turno con las fotos.
            self._revision_del_agente[clave] = (que, "lo miró el propio agente")
            if fallida is not None:
                fallida["agente"] = "lo miró el propio agente"
            return ((f"MIRA CÓMO VA QUEDANDO: cambiaste {cual} y no lo habías visto. " if adelantada else
                     f"ANTES DE TERMINAR, MIRA CÓMO QUEDÓ: cambiaste {cual} y no lo habías visto. ")
                    + str(dicho_f) + " Si algo se ve mal, arréglalo con OFFICE (y vuelve a mirar con `fotos`); si está "
                    "bien, " + siga)
        if ok_f:
            self._revision_del_agente[clave] = (que, "lo midió el propio agente con `revisar`, sin fotos")
            if fallida is not None:
                fallida["agente"] = "lo midió el propio agente con `revisar`, sin fotos"
            return ((f"MIRA CÓMO VA QUEDANDO: cambiaste {cual} y no lo habías visto" if adelantada else
                     f"ANTES DE TERMINAR, MIRA CÓMO QUEDÓ: cambiaste {cual} y no lo habías visto")
                    + ", y sus fotos no llegaron: " + " ".join(str(dicho_f).split())[:300]
                    + " Mídelo con OFFICE `revisar` (las letras, los colores, lo que se sale o se corta) y arregla lo "
                    "que falle; no cuentes cómo se ve, que no lo has visto. Si todo está bien, "
                    + ("sigue con el encargo y, al acabar, DONE." if adelantada else "DONE con lo que hiciste."))
        # Si las fotos no salieron, nadie lo miró: se apunta como sin mirar y se sigue.
        self._sin_mirar[clave] = (que, "no salieron sus fotos: " + " ".join(str(dicho_f).split())[:120])
        return ""

    def _cambio_tras_la_critica(self, c: dict) -> bool:
        """Si el documento cambió después de la crítica `c` y nadie lo volvió a mirar."""
        esc = getattr(self, "_esc", None)
        if esc is None:
            return False
        try:
            if c.get("programa") == "lienzo":
                return int(getattr(esc, "acciones", 0) or 0) > int(c.get("toques") or 0)
            clave = str(c.get("clave") or "")
            ident = clave.split("|", 1)[1] if "|" in clave else None
            return self._toques(esc, str(c.get("programa") or ""), ident) > int(c.get("toques") or 0)
        except Exception:
            return False

    def _revision_visual_en_texto(self) -> str:
        """Texto del parte «Revisión visual»: críticas de cada vuelta y lo que quedó sin arreglar.
        Dice quién lo miró y si no se pudo, o no se volvió, comprobar. "" si no hay nada.
        """
        criticas = getattr(self, "_criticas", None) or []
        del_agente = getattr(self, "_revision_del_agente", None) or {}
        sin_mirar = getattr(self, "_sin_mirar", None) or {}
        if not criticas:
            sin_critico = getattr(self, "_sin_critico", "")
            if not sin_critico or not (del_agente or sin_mirar):
                return ""
            trozos = [f"{que}: {como}" for que, como in del_agente.values()]
            trozos += [f"{que}: nadie lo miró ({por_que})" for que, por_que in sin_mirar.values()]
            return f"sin revisor de diseño ({sin_critico}). " + "; ".join(trozos) + "."

        def graves(c):
            return [(f"{p['donde']}: " if p["donde"] else "") + p["que"] for p in c.get("problemas") or []
                    if p["gravedad"] in ("alta", "media")]
        trozos = []
        for c in criticas:
            if c.get("fallo"):
                trozos.append(f"{c['que']}, vuelta {c['vuelta']}: el revisor no contestó ({c['fallo']}) y "
                              + (c.get("agente") or "nadie más lo miró"))
                continue
            cuantos = len(graves(c))
            veredicto = (f"{cuantos} {'cosa' if cuantos == 1 else 'cosas'} que arreglar" if c.get("obliga") else "bien")
            trozos.append(f"{c['que']}, vuelta {c['vuelta']}: {veredicto}" + (f" («{c['resumen']}»)" if c.get("resumen") else ""))
        hubo = any(not c.get("fallo") for c in criticas)
        texto = (("un revisor de diseño miró cómo quedó antes de terminar. " if hubo else
                  "el revisor de diseño no pudo mirar cómo quedó. ") + "; ".join(trozos) + ".")
        ultimas = {}
        for c in criticas:
            ultimas[c.get("clave") or c["programa"]] = c
        quedan, sin_turno, cambiado, sin_volver = [], [], [], []
        for clave, c in ultimas.items():
            if c.get("fallo"):
                previa = self._ultima_critica(clave)
                if previa is not None and previa.get("obliga"):
                    sin_volver.append(f"lo que señaló en la vuelta {previa['vuelta']} de {previa['que']} ("
                                      + "; ".join(graves(previa)) + ")")
                continue
            if not c.get("obliga"):
                continue
            if self._cambio_tras_la_critica(c):
                cambiado += graves(c)
            elif c.get("sin_turno"):
                sin_turno += graves(c)
            else:
                quedan += graves(c)
        if quedan:
            texto += " Quedó sin arreglar: " + "; ".join(quedan) + "."
        if sin_turno:
            texto += " Quedó sin arreglar (no quedaban turnos para arreglarlo): " + "; ".join(sin_turno) + "."
        if cambiado:
            texto += " Se cambió después de la última revisión y no se volvió a comprobar: " + "; ".join(cambiado) + "."
        if sin_volver:
            texto += " No se pudo volver a comprobar " + "; ".join(sin_volver) + "."
        sin_decir = [x for c in ultimas.values() if not c.get("fallo") for x in (c.get("sin_contestar") or [])]
        if sin_decir:
            # El revisor no contestó de ese punto en su última vuelta: no se da por arreglado ni
            # por abierto.
            texto += " El revisor no dijo si quedó arreglado lo que señaló antes: " + "; ".join(sin_decir) + "."
        if sin_mirar:
            texto += " Nadie lo miró: " + "; ".join(f"{que} ({por_que})" for que, por_que in sin_mirar.values()) + "."
        return texto

    def _cargar_habilidad(self, pedida: str, metodo: str = "Cargada por el agente de escritorio") -> Tuple[bool, str]:
        """Carga la ficha pedida por la herramienta `SKILL` (id o nombre), como mucho
        TOPE_DE_HABILIDADES por misión. Cada ficha sale una vez en el chat. Devuelve si se cargó
        y lo que se le dice.
        """
        cargadas = self.__dict__.setdefault("_habilidades", {})
        if getattr(self, "_fichas", None) is None:
            self._fichas = habilidades_del_escritorio()
        clave = _llano(re.sub(r"\.md$", "", str(pedida or "").strip(), flags=re.I))
        ficha = next((h for h in self._fichas if clave and clave in (_llano(h["id"]), _llano(h["nombre"]))), None)
        if ficha is None:
            hay = ", ".join(f"`{h['id']}`" for h in self._fichas) or "ninguna"
            return False, (f"No hay ninguna habilidad «{str(pedida)[:60]}». Las que hay: {hay}. Carga una de esas "
                           f"(con su id) o sigue sin ella.")
        if ficha["id"] in cargadas:
            return False, (f"La habilidad `{ficha['id']}` ya está cargada: la tienes en HABILIDADES CARGADAS, delante "
                           f"de tu turno. Síguela y actúa.")
        if len(cargadas) >= TOPE_DE_HABILIDADES:
            return False, (f"Ya cargaste {TOPE_DE_HABILIDADES} habilidades en esta misión, que es el tope. Trabaja con "
                           f"las que tienes.")
        cargadas[ficha["id"]] = ficha
        console.print(f"[green]🧰 Habilidad del escritorio cargada: {escape(ficha['nombre'])}.[/green]")
        try:
            from os_agent.validator import render_skill_card_html
            if self.gui is not None and hasattr(self.gui, "append_chat_signal"):
                # Muestra una línea compacta en la tarjeta de la misión, no el recuadro grande del
                # Agente OS. Sale por la GUI (`ChatDelAgente`).
                self.gui.append_chat_signal.emit("system_skill", render_skill_card_html(
                    ficha["nombre"], ficha["fichero"], ficha["descripcion"], ficha["texto"], metodo=metodo,
                    compacta=True))
        except Exception:
            pass
        return True, (f"Habilidad «{ficha['nombre']}» cargada: está en HABILIDADES CARGADAS, delante de tu turno. "
                      f"Síguela y continúa con el encargo.")

    def _pista_de_habilidad(self, esc) -> str:
        """Recuerda que la ventana actual tiene una ficha sin cargar; decide el modelo."""
        try:
            v = getattr(esc, "ventana", None) or {}
            proceso = _llano(re.sub(r"\.exe$", "", str(v.get("app") or ""), flags=re.I))
            cargadas = getattr(self, "_habilidades", None) or {}
            if not proceso or len(cargadas) >= TOPE_DE_HABILIDADES:
                return ""
            for h in getattr(self, "_fichas", None) or []:
                if h["id"] not in cargadas and any(p in proceso for p in h["programas"]):
                    return (f"💡 Para este programa tienes una habilidad sin cargar: `{h['id']}` ({h['nombre']}). Si "
                            f"vas a trabajar en él, cárgala con SKILL antes de seguir.")
        except Exception:
            pass
        return ""

    def _texto_de_habilidades(self) -> str:
        """Catálogo de las fichas activas (id, nombre y cuándo usarla), al final del system. No
        incluye las cargadas: así el system es igual en toda la misión y la caché no se invalida.
        """
        if getattr(self, "_fichas", None) is None:
            self._fichas = habilidades_del_escritorio()
        if not self._fichas:
            return ""
        return ("\n\n---\n\n## 🧰 HABILIDADES QUE PUEDES CARGAR\n\n"
                "Fichas con lo que funciona en un programa o en un tipo de trabajo. Si el encargo toca alguna, cárgala "
                "ANTES de actuar: `{\"comando\": \"SKILL\", \"value\": \"<id>\"}`. Cargarla no gasta turno (como mucho "
                f"{TOPE_DE_HABILIDADES} por misión); su contenido te llega en HABILIDADES CARGADAS, delante de tu turno, "
                "y, para ese trabajo, manda. Si ninguna encaja, no cargues nada.\n\n"
                + "\n".join(f"- `{h['id']}` — **{h['nombre']}**: {h['descripcion']}" for h in self._fichas))

    def _texto_de_las_cargadas(self) -> str:
        """Tramo «HABILIDADES CARGADAS» del mensaje: cada ficha cargada en la misión, en orden de
        carga. "" si no hay ninguna.
        """
        cargadas = getattr(self, "_habilidades", None) or {}
        if not cargadas:
            return ""
        return "HABILIDADES CARGADAS (mandan para su trabajo):\n\n" + "\n\n---\n\n".join(
            f"## 🧰 HABILIDAD CARGADA: {h['nombre']} (`{h['id']}`)\n\n{h['texto']}" for h in cargadas.values())

    def _de_esta_pc(self, m: dict) -> bool:
        """¿Es la memoria `m` de esta PC? Mismo Sentinel, o entre permanentes mismo nombre de red.
        Sin datos de equipo, solo vale para la PC principal. Si `_equipo` aún no está puesto,
        devuelve True.
        """
        actual = getattr(self, "_equipo", None)
        if not actual:
            return True
        if "equipo" not in m:
            return bool(actual.get("principal"))
        if str(m.get("equipo") or "") == actual.get("equipo"):
            return True
        # Dos máquinas pueden llamarse igual (imágenes clonadas, nombres a mano):
        # el nombre de red solo cuenta entre dos permanentes (ver `node_manager`).
        return (m.get("tipo") == "permanente" and actual.get("tipo") == "permanente" and bool(actual.get("maquina"))
                and str(m.get("maquina") or "") == actual.get("maquina"))

    def _lo_de_antes(self, memoria: Optional[dict] = None) -> str:
        """Resumen de la misión anterior: encargo, resultado, ventana y últimos pasos. Solo si es de
        hace menos de HORAS_QUE_VALE_LO_DE_ANTES y de esta PC. Sin `memoria`, lo lee del disco.
        """
        m = leer_la_memoria() if memoria is None else memoria
        if not m or not str(m.get("tarea") or "").strip():
            return ""
        if not self._de_esta_pc(m):
            return ""
        try:
            hace = (time.time() - float(m.get("al_dia") or m.get("inicio") or 0)) / 60.0
        except (TypeError, ValueError):
            return ""
        if hace > HORAS_QUE_VALE_LO_DE_ANTES * 60:
            return ""
        cuando = ("hace menos de un minuto" if hace < 1 else f"hace {hace:.0f} min" if hace < 120
                  else f"hace {hace / 60:.0f} h")
        # El estado sale del desenlace guardado. Si la misión seguía en curso o se avisó de un
        # corte, dice «se cortó a medias», no «terminó».
        desenlace = " ".join(str(m.get("desenlace") or "").split())
        if m.get("en_curso") or m.get("avisada"):
            estado = "se cortó a medias"
        elif desenlace.startswith("a medias"):
            estado = "quedó a medias"
        elif desenlace.startswith("no se pudo"):
            estado = "no se pudo hacer"
        else:
            estado = "terminó"
        lineas = [f"LO QUE HICISTE ANTES (tu misión de escritorio anterior; {estado} {cuando}):",
                  "Encargo: " + " ".join(str(m.get("tarea")).split())[:500]]
        if desenlace and not desenlace.startswith("completa"):
            lineas.append("Cómo acabó: " + desenlace[:300])
        if str(m.get("resultado") or "").strip():
            lineas.append("Cómo quedó: " + " ".join(str(m["resultado"]).split())[:600])
        if str(m.get("llevados") or "").strip():
            lineas.append("Ficheros que te pasó Atlas entonces: " + str(m["llevados"])[:800])
        if str(m.get("ventana") or "").strip():
            lineas.append("Ventana al terminar: " + str(m["ventana"])[:200])
        pasos = [str(p) for p in (m.get("pasos") or []) if str(p).strip()][-12:]
        if pasos:
            lineas.append("Sus últimos pasos:\n" + "\n".join(pasos))
        lineas.append("Si el encargo de ahora sigue con eso, parte de ahí: no vuelvas a leer ni a hacer lo que ya "
                      "consta. Si es otra cosa, no lo tengas en cuenta.")
        return "\n".join(lineas)

    def _apuntar(self, tarea: str, esc, en_curso: bool, resultado: str = "") -> None:
        """Guarda la memoria de la misión en `ruta_de_la_memoria`: al empezar, en cada turno y al
        acabar, con el desenlace.
        """
        try:
            v = (getattr(esc, "ventana", None) or {}) if esc is not None else {}
            # Guarda la PC donde corre la misión. Sin saberlo todavía, no pone sus campos.
            equipo = getattr(self, "_equipo", None) or {}
            guardar_la_memoria({
                **({k: equipo.get(k, "") for k in ("equipo", "maquina", "principal", "tipo", "nombre")} if equipo else {}),
                "tarea": tarea, "inicio": getattr(self, "_inicio", time.time()), "al_dia": time.time(),
                "en_curso": bool(en_curso), "turno": max([n for n, *_ in self.bitacora] or [0]),
                "resultado": resultado, "llevados": AgenteDeEscritorio._lo_llevado(self)[:800],
                "desenlace": "" if en_curso else self._desenlace_en_texto(),
                "ventana": f"{v.get('app') or ''} «{v.get('titulo') or ''}»" if v else "",
                "pasos": [f"- Turno {n}: {c}{(' ' + o) if o else ''} → {' '.join(str(r).split())[:180]}"
                          for n, c, o, r in self.bitacora[-20:]],
                "origen": dict(getattr(self, "_origen", None) or {})})
        except Exception:
            pass

    # Lo que vuelve a Atlas
    def _algo_salio(self) -> bool:
        """Sí si salió una acción que no era solo mirar, esperar, cambiar de ventana o apuntar la
        lista. Una orden de Office que falló a mitad con pasos hechos cuenta también: su
        documento pudo cambiar.
        """
        if getattr(self, "_enviados", None) or getattr(self, "_office_a_medias", False):
            return True
        return any((str(r).startswith("✔") or (str(r).startswith("✖") and _LO_ANTERIOR_HECHO in str(r)))
                   and c not in _NO_SON_TRABAJO for _t, c, _o, r in self.bitacora)

    def _fijar_desenlace(self, motivo: str, estado: str = "") -> None:
        """Fija el desenlace de la misión (`desenlace`) para el parte y la memoria.
        Sin `estado`: «a medias» si algo salió, «no se pudo» si nada.
        """
        if not estado:
            estado = "a medias" if self._algo_salio() else "no se pudo"
        self.desenlace = (estado, " ".join(str(motivo or "").split()).rstrip("."))

    def _desenlace_en_texto(self) -> str:
        """«completa», «a medias — <por qué>» o «no se pudo — <por qué>»; "" si todavía no se fijó."""
        estado, motivo = getattr(self, "desenlace", None) or ("", "")
        if not estado:
            return ""
        return estado if (estado == "completa" or not motivo) else f"{estado} — {motivo}"

    def _lo_que_falta(self) -> str:
        """Lo que quedó sin hacer: `falta` del DONE o, si no, los pasos de la lista que no terminó.
        Sin lista, dice que no consta qué falta.
        """
        dicho = _de_verdad((getattr(self, "_done", None) or {}).get("falta"))
        if dicho:
            return dicho
        pendientes = [_corto(p.get("content"), 90) for p in self._pasos
                      if p.get("status") != "completed" and str(p.get("content") or "").strip()]
        if pendientes:
            return "; ".join(pendientes[:8]) + " (los pasos de su lista que no terminó)"
        if (getattr(self, "desenlace", None) or ("", ""))[0] == "no se pudo":
            return "el encargo entero: no llegó a hacer nada de él"
        return "lo que quede del encargo: no llevaba lista de pasos, así que no consta qué parte falta"

    @staticmethod
    def _documento_al_terminar(esc) -> str:
        """Cabecera del documento de Office: nombre, guardado, páginas y palabras; en Excel, hojas y
        datos. "" si no hubo Office.
        """
        estado = str(getattr(esc, "documento_leido", "") or "") if esc is not None else ""
        lineas = [x.strip() for x in estado.splitlines() if x.strip()]
        if not lineas:
            return ""
        partes = [lineas[0]] + [x for x in lineas[1:4] if x.startswith(("Hojas:", "Hoja «", "La hoja «"))]
        return _corto(" · ".join(partes), 320)

    def _duro(self, inicio: float, turnos: int) -> str:
        """Duración en formato «N s · N turnos · N acciones»; las acciones son las que tocan la PC.
        """
        total = max(0.0, time.time() - inicio)
        tiempo = f"{total:.0f} s" if total < 120 else f"{int(total // 60)} min {int(total % 60)} s"
        acciones = sum(1 for _t, c, _o, _r in self.bitacora if c not in _NO_SON_ACCIONES)
        return (f"{tiempo} · {turnos} turno{'' if turnos == 1 else 's'} · "
                f"{acciones} {'acción' if acciones == 1 else 'acciones'}")

    @staticmethod
    def _ruta_para_atlas(ruta: str) -> str:
        """Ruta de este servidor tal como la usa `entregar`: relativa a `workspace/` si está dentro,
        si no entera.
        """
        try:
            from core.paths import app_root
            raiz = os.path.abspath(os.path.join(app_root(), "workspace"))
            absoluta = os.path.abspath(ruta)
            if os.path.commonpath([absoluta, raiz]) == raiz:
                return os.path.relpath(absoluta, raiz).replace(os.sep, "/")
        except Exception:
            pass
        return str(ruta)

    @staticmethod
    def _a_las_vistas(ruta: str, prefijo: str) -> str:
        """Copia `ruta` a la carpeta de vistas que sirve el panel. Las capturas automáticas se
        borran al soltar el escritorio. "" si no hay carpeta (modo «off») o no se pudo copiar.
        """
        carpeta = _carpeta_de_las_vistas()
        if not carpeta or not ruta or not os.path.isfile(ruta):
            return ""
        # Nombre único por marca de tiempo. Si el fichero ya existe, prueba el siguiente número,
        # así las copias seguidas no se pisan.
        try:
            os.makedirs(carpeta, exist_ok=True)
            marca = f"{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}"
            extension = os.path.splitext(ruta)[1].lower() or ".jpg"
            for _intento in range(20):
                destino = os.path.join(carpeta, f"{prefijo}_{marca}_{next(_VISTAS_COPIADAS)}{extension}")
                try:
                    with open(ruta, "rb") as origen, open(destino, "xb") as copia:
                        shutil.copyfileobj(origen, copia)
                except FileExistsError:
                    continue
                return destino
            return ""
        except Exception:
            return ""

    async def _foto_final(self, esc, ya: str = "") -> None:
        """Foto final si cambió algo a la vista: captura nueva con PLAZO_DE_LA_FOTO_FINAL, o la
        última del modelo. Se copia a la carpeta de vistas. No fotografía si la ventana está
        tapada y el usuario usa la PC.
        """
        self._final = None
        if ya:
            destino = self._a_las_vistas(ya, "final") if esc is not None else ""
            if destino:
                self._final = {"ruta": destino, "de_ahora": True, "turno": 0, "origen": ya}
                console.print(f"[cyan]📸 Foto final (la captura con que se cerró): {escape(destino)}[/cyan]")
            return
        if esc is None or not getattr(self, "_cambio_a_la_vista", False) or not _carpeta_de_las_vistas():
            return
        origen, de_ahora, de_cuando = "", False, 0
        # Con la PC bloqueada, una captura mostraría la pantalla de bloqueo: se usa la última
        # vista.
        if getattr(esc, "ventana", None) and not getattr(esc, "_bloqueo", False):
            try:
                hecha, _dicho = await asyncio.wait_for(esc.captura(avisar=False, mirada=True),
                                                       timeout=PLAZO_DE_LA_FOTO_FINAL)
            except Exception:
                hecha = False
            pendiente = getattr(esc, "_captura_para_el_modelo", None) or {}
            if hecha and pendiente.get("ruta") and os.path.isfile(str(pendiente["ruta"])):
                origen, de_ahora = str(pendiente["ruta"]), True
                esc._captura_para_el_modelo = None
        if not origen:
            for ruta, turno in sorted((getattr(self, "_ultima_vista", ("", 0)), getattr(self, "_ultima_captura", ("", 0))),
                                      key=lambda x: x[1], reverse=True):
                if ruta and os.path.isfile(str(ruta)):
                    origen, de_cuando = str(ruta), int(turno or 0)
                    break
        destino = self._a_las_vistas(origen, "final") if origen else ""
        if destino:
            self._final = {"ruta": destino, "de_ahora": de_ahora, "turno": de_cuando, "origen": origen}
            console.print(f"[cyan]📸 Foto final: {escape(destino)}"
                          + ("" if de_ahora else f" (la última que vio, del turno {de_cuando})") + "[/cyan]")

    def plazo_para_contestar(self) -> float:
        """Segundos de espera a la respuesta: SEGUNDOS_PARA_CONTESTAR, o lo que quede de la misión
        sin bajar de MINIMO_PARA_CONTESTAR. Lo pide el canal de consulta al preguntar.
        """
        plazo = float(SEGUNDOS_PARA_CONTESTAR)
        if self._minutos and self._hasta:
            plazo = min(plazo, max(float(MINIMO_PARA_CONTESTAR), self._hasta - time.time()))
        return plazo

    def _con_el_reloj_parado(self, funcion):
        """Ejecuta `funcion` con el reloj de la misión parado mientras espera la respuesta.
        «¿cómo vas?» dice qué espera (`en_vivo`). None se queda en None.
        """
        if funcion is None:
            return None

        async def con_el_reloj_parado(*args, **kwargs):
            desde = time.time()
            pregunta = _corto(args[0] if args else kwargs.get("pregunta"), 100)
            self._esperando = f"esperando a que conteste «{pregunta}»" if pregunta else "esperando a que conteste"
            try:
                return await funcion(*args, **kwargs)
            finally:
                self._esperando = ""
                if self._hasta:
                    self._hasta += time.time() - desde
        return con_el_reloj_parado

    async def _esperar_al_modelo(self, fallos: int, fallo: str, turno: int) -> None:
        """Espera antes de repetir un turno en que el modelo falló
        (PAUSAS_TRAS_UN_FALLO_DEL_MODELO). La espera va a la consola y a la tarjeta de la tarea,
        no a la bitácora ni al modelo.
        """
        pausa = float(PAUSAS_TRAS_UN_FALLO_DEL_MODELO[min(fallos, len(PAUSAS_TRAS_UN_FALLO_DEL_MODELO) - 1)])
        console.print(f"[bold yellow]⚠️ El modelo falló ({escape(_corto(fallo, 200))}): repito el turno {turno} "
                      f"sin gastarlo en {pausa:g} s ({fallos + 1}/{len(PAUSAS_TRAS_UN_FALLO_DEL_MODELO)}).[/bold yellow]")
        self._cabecera_viva(turno, "El modelo no contestó: lo intento otra vez")
        self._tarjeta(f"El modelo no contestó: lo intento otra vez en {_cuanto_tiempo(pausa)} "
                      f"({fallos + 1} de {len(PAUSAS_TRAS_UN_FALLO_DEL_MODELO)})",
                      f"Lo que devolvió: {_corto(fallo, 300)}\nRepito el turno {turno} sin gastarlo."
                      if str(fallo or "").strip()
                      else f"Repito el turno {turno} sin gastarlo.", fallo=False)
        await asyncio.sleep(pausa)

    @staticmethod
    async def _foto_de_ahora(esc, releer: bool = True) -> None:
        """Foto para el turno que se repite; si no sale, va sin imagen (`_mirar_si_toca`).
        En ventanas que se manejan por lo que se ve, se relee la ventana antes de fotografiar.
        """
        if not (getattr(esc, "visual", False) and getattr(esc, "ventana", None)):
            return
        try:
            if releer:
                await esc.ver()
            if not esc._captura_para_el_modelo:
                await esc._mirar_si_toca()
        except Exception:
            pass

    @staticmethod
    async def _que_cambio(esc, hechas: list, vista_antes: str, ventana_antes, foto_antes: str,
                          con_elementos: Optional[bool] = None) -> str:
        """Resume el cambio del último turno: «Apareció: …» si hay lista, «En la foto cambió un N %»
        si no. Vacío si el turno solo miró, esperó o apuntó, o si la ventana ya no es la misma.
        """
        if not ventana_antes or (getattr(esc, "ventana", None) or {}).get("id") != ventana_antes:
            return ""
        if not any(orden not in _NO_CAMBIAN_NADA for orden, _datos in hechas):
            return ""
        partes = []
        visual = bool(getattr(esc, "visual", False))
        en_la_foto = ""
        if visual:
            nueva = str(((getattr(esc, "_ultima_foto", None) or {}).get(ventana_antes) or {}).get("ruta") or "")
            if (foto_antes and nueva and nueva != foto_antes and os.path.isfile(foto_antes)
                    and os.path.isfile(nueva)):
                en_la_foto = await asyncio.to_thread(cambio_en_la_foto, foto_antes, nueva) or ""
        web = (getattr(esc, "ventana", None) or {}).get("modo") == "web"
        sin_lista = getattr(esc, "_sin_lista", None)
        en_la_lista = ""
        if web or not visual or not (callable(sin_lista) and sin_lista()):
            vista = getattr(esc, "vista", "") or ""
            elementos = getattr(esc, "elementos", None)
            # Una lectura sin elementos lo dice en su pie («No hay elementos que manejar»). Sin ese
            # texto, se trata como lectura fallida.
            sin_releer = (not vista.strip() or "No pude leer la cinta" in vista or "(la ventana no devolvió nada)" in vista
                          or (con_elementos and isinstance(elementos, dict) and not elementos
                              and "No hay elementos que manejar" not in vista))
            en_la_lista = ("No pude releer la ventana: no sé qué cambió en su lista." if sin_releer else
                           await asyncio.to_thread(resumen_del_cambio, vista_antes or "", vista))
        if en_la_foto and not (en_la_foto.startswith("La foto quedó igual") and en_la_lista
                               and en_la_lista != "Nada en la lista."):
            partes.append(en_la_foto)
        if en_la_lista:
            partes.append(en_la_lista)
        return "\n".join(partes)

    async def _preparar_la_pc(self, t, target):
        """Lleva agent-desktop a una PC que no lo tiene, esperando como mucho
        PLAZO_PARA_PREPARAR_LA_PC con el reloj parado. Devuelve `(transporte, lo que dijo la
        preparación)`.
        """
        desde = time.time()
        console.print(f"[cyan]🧰 En {escape(t.donde)} falta agent-desktop: se lo llevo desde el servidor y le preparo sus "
                      f"ayudantes (hasta {PLAZO_PARA_PREPARAR_LA_PC:g} s).[/cyan]")
        self._tarjeta("Preparo el escritorio de esa PC", "Le llevo el programa que deja ver y manejar sus ventanas, sin abrir "
                      "nada en ella.", fallo=False)
        try:
            try:
                preparado = await transporte.preparar_escritorio(t.nodo, PLAZO_PARA_PREPARAR_LA_PC)
            except Exception as e:
                preparado = {"estado": "no_llego", "detalle": f"falló al prepararla ({type(e).__name__}: {e})"}
            preparado = preparado if isinstance(preparado, dict) else {}
            estado = preparado.get("estado")
            if estado not in ("listo", "ya_estaba", "preparandose"):
                return t, preparado
            try:
                nuevo, _motivo = await transporte.abrir(target)
            except Exception:
                nuevo = None
            suyo = getattr(getattr(t, "nodo", None), "node_id", None)
            if nuevo is None or getattr(getattr(nuevo, "nodo", None), "node_id", None) != suyo:
                return t, dict(preparado, estado="no_llego",
                               detalle="al volver a mirarla, esa PC no aparece (o ya no es la misma PC)")
            if not nuevo.instalado:
                if estado == "preparandose":
                    return t, preparado
                return t, dict(preparado, estado="no_llego",
                               detalle="se le llevó, pero al volver a mirar en esa PC no lo encuentra")
            console.print(f"[green]🧰 {escape(nuevo.donde)} ya tiene su escritorio listo "
                          f"({time.time() - desde:.0f} s): sigo con la misión.[/green]")
            return nuevo, preparado
        finally:
            if self._hasta:
                self._hasta += time.time() - desde

    @staticmethod
    def _sin_agent_desktop(t, preparado) -> Tuple[str, str]:
        """Devuelve `(lo que se le dice, desenlace)` si la máquina no tiene agent-desktop. No se
        manda instalar Node en otra PC: si no queda, se dice el motivo o que la PC está
        encerrada.
        """
        estado = str((preparado or {}).get("estado") or "")
        detalle = " ".join(str((preparado or {}).get("detalle") or "").split()).rstrip(".")
        if getattr(t, "nodo", None) is None or not preparado or estado == "no_es_windows":
            # En una PC que no es Windows no se le lleva nada: agent-desktop se instala por npm,
            # que es la única forma allí.
            return ((f"⚠️ No se hizo nada: en {t.donde} falta agent-desktop, el programa que me deja ver y manejar las "
                     f"ventanas. Se instala una vez con `{transporte.motor.ESCRITORIO_INSTALAR}` (necesita Node.js). "
                     f"Instalarlo es un encargo del agente de sistema, en la PC."),
                    "en su PC falta agent-desktop, el programa que deja ver y manejar las ventanas")
        if estado == "encerrada":
            return ((f"⚠️ No se hizo nada: {t.donde} {transporte.ENCERRADA}. Si quiere el escritorio en esa PC, hay que "
                     f"generarle un ejecutable temporal sin encierro y abrirlo allí."),
                    "esa PC está encerrada en su carpeta y el escritorio necesita un ejecutable sin encierro")
        nombre = transporte.nombre_de_la_pc(t.nodo)
        if estado == "sin_respuesta":
            # Sin respuesta de la PC no se sabe si tiene agent-desktop, así que no se afirma que
            # falte.
            return ((f"⚠️ No se hizo nada: {nombre} no contestó a tiempo cuando busqué en ella agent-desktop, el programa "
                     f"que me deja ver y manejar las ventanas, así que no sé si lo tiene. Lo que llegó: "
                     f"{detalle or 'sin detalle'}. Puede ser un corte de la conexión: se puede volver a pedir en un momento."),
                    "esa PC no contestó al buscar agent-desktop: no se sabe si lo tiene")
        if estado == "preparandose":
            # Si el plazo vence sin que agent-desktop esté, la PC sigue preparándose: no es que no
            # se pueda.
            return ((f"⚠️ No se hizo nada todavía: {nombre} aún se está preparando para que pueda ver y manejar sus ventanas "
                     f"(agent-desktop todavía no está allí). No terminó en {PLAZO_PARA_PREPARAR_LA_PC:g} s y sigue por "
                     f"detrás: se puede volver a pedir en unos minutos."),
                    "esa PC todavía se estaba preparando: agent-desktop aún no estaba allí")
        return ((f"⚠️ No se hizo nada: en {t.donde} faltaba agent-desktop, el programa que me deja ver y manejar las "
                 f"ventanas, y no se pudo dejar allí: {detalle or 'sin detalle'}."),
                f"en esa PC falta agent-desktop y no se pudo llevar ({detalle or 'sin detalle'})")

    def _pc_en_linea(self) -> bool:
        """Indica si la PC de la misión está en línea (sus ventanas son las de esta máquina, o no se
        sabe, o su nodo está conectado; ver `core.entorno._nodo_conectado`).
        """
        nodo = getattr(getattr(getattr(self, "_esc", None), "t", None), "nodo", None)
        if nodo is None:
            return True
        suyo = getattr(nodo, "node_id", None)
        try:
            from core import entorno
            conectado = entorno._nodo_conectado()
        except Exception:
            return True
        if conectado is not None and getattr(conectado, "node_id", None) == suyo:
            return True
        try:
            from core.node_manager import node_manager
            sesion = node_manager._nodos.get(suyo)
        except Exception:
            sesion = None
        return bool(sesion is not None and sesion is not conectado and getattr(sesion, "online", False)
                    and not getattr(sesion, "esta_expirado", False))

    async def _esperar_a_la_pc(self, esc, target, turno: int) -> Tuple[bool, float, str]:
        """Espera hasta ESPERA_POR_LA_PC segundos a que vuelva la PC, mirando cada MIRAR_LA_PC_CADA,
        sin llamar al modelo. Si vuelve otra máquina, no se sigue. Devuelve `(volvió, segundos,
        por qué no)`.
        """
        desde = time.time()
        nodo = getattr(getattr(esc, "t", None), "nodo", None)
        suyo = getattr(nodo, "node_id", None)
        # Una PC que ya no puede volver no se espera: una temporal caducada o un equipo quitado
        # de la lista. Con un corte normal del túnel sí se espera.
        sin_vuelta = transporte.ya_no_puede_volver(nodo)
        if sin_vuelta:
            return False, 0.0, self._no_vuelve(nodo, sin_vuelta)
        self._esperando = "esperando a que vuelva la conexión con su PC"
        console.print("[bold yellow]🔌 Se cortó la conexión con su PC a mitad de la acción: espero a que vuelva "
                      f"(hasta {ESPERA_POR_LA_PC:g} s), sin llamar al modelo.[/bold yellow]")
        self._cabecera_viva(turno, "Se cortó la conexión con su PC: espero a que vuelva", en_curso=True)
        self._tarjeta(f"Se cortó la conexión con tu PC: espero a que vuelva (hasta {_cuanto_tiempo(ESPERA_POR_LA_PC)})",
                      f"Miro cada {_cuanto_tiempo(MIRAR_LA_PC_CADA)} si vuelve, sin llamar al modelo. La acción que "
                      f"estaba haciendo puede que no llegara a hacerse: al volver, miro cómo quedó.", fallo=False)
        try:
            while time.time() - desde < ESPERA_POR_LA_PC:
                await asyncio.sleep(MIRAR_LA_PC_CADA)
                sin_vuelta = transporte.ya_no_puede_volver(nodo)
                if sin_vuelta:
                    return False, time.time() - desde, self._no_vuelve(nodo, sin_vuelta)
                if not self._pc_en_linea():
                    continue
                try:
                    nuevo, _motivo = await transporte.abrir(target)
                except Exception:
                    nuevo = None
                if nuevo is None or getattr(getattr(nuevo, "nodo", None), "node_id", None) != suyo:
                    self._tarjeta("Al volver la conexión ya no era tu misma PC: lo dejo aquí",
                                  "No sigo en otra máquina: serían otras ventanas.", fallo=True)
                    return False, time.time() - desde, "al volver ya no era la misma PC"
                esc.t = nuevo
                try:
                    await esc.ver()
                except Exception:
                    pass
                # Tras volver, se relee la ventana: la foto de antes del corte no vale como la de
                # ahora, porque la acción que falló no sumó `acciones`.
                await self._foto_de_ahora(esc, releer=False)
                console.print(f"[green]🔌 Su PC volvió a los {time.time() - desde:.0f} s: sigo.[/green]")
                self._tarjeta(f"Volvió tu PC a los {_cuanto_tiempo(time.time() - desde)}: sigo",
                              "La ventana está releída.", fallo=False)
                return True, time.time() - desde, ""
            self._tarjeta(f"Tu PC no volvió en {_cuanto_tiempo(ESPERA_POR_LA_PC)}: lo dejo aquí",
                          "Acabo la misión aquí y cuento lo que llegó a hacer.", fallo=True)
            return False, time.time() - desde, f"no volvió en {_cuanto_tiempo(ESPERA_POR_LA_PC)}"
        finally:
            self._esperando = ""
            if self._hasta:
                self._hasta += time.time() - desde

    def _no_vuelve(self, nodo, por_que: str) -> str:
        """Texto de la tarjeta cuando una PC ya no puede volver (`transporte.ya_no_puede_volver`).
        """
        if por_que == "caducada":
            dicho = "esa PC temporal caducó (se le acabó su tiempo), así que no puede volver"
        elif por_que == "sustituida":
            dicho = "en esa PC se abrió un Sentinel nuevo que sustituye al de esta conexión, así que esta no puede volver"
        else:
            dicho = "esa PC se quitó de sus equipos, así que no puede volver"
        cual = self._nombre_de_la_pc(nodo)
        self._tarjeta(f"{cual[0].upper() + cual[1:]}: {dicho}. Lo dejo aquí",
                      "Acabo la misión aquí y cuento lo que llegó a hacer.", fallo=True)
        return dicho

    @staticmethod
    def _nombre_de_la_pc(nodo) -> str:
        """Nombre de la PC en el parte: «su PC» si es la principal; si no, su apodo
        (`transporte.como_se_llama_la_pc`). Una temporal caducada no está en el registro: se usa
        el apodo de su nodo.
        """
        cual = transporte.como_se_llama_la_pc(nodo)
        if not cual and nodo is not None and transporte.ya_no_puede_volver(nodo):
            apodo = " ".join(str(getattr(nodo, "apodo", "") or "").split())
            cual = f"la PC «{apodo}»" if apodo else ""
        return cual or "su PC"

    def en_vivo(self) -> str:
        """Resume en una línea por dónde va la tarea, para «Ahora:» en Tareas en marcha
        (`Tarea.en_vivo`): turno, programa, lo que hace o espera, lo último visto y hecho. No
        lanza excepciones.
        """
        try:
            trozos = []
            if self._minutos and self._hasta:
                trozos.append(f"{self._quedan()} (de {self._minutos:g} min)")
            elif self._turno:
                trozos.append(f"turno {self._turno} de {getattr(self, '_tope', 0) or MAX_TURNOS}")
            programa = self._programa_de_ahora()
            if programa:
                trozos.append(f"en {programa}")
            # Lo que se muestra como «Ahora»: lo que espera, o la frase de la tarjeta (`voy_a`).
            if self._esperando:
                trozos.append(self._esperando)
            elif self._ahora == _PENSANDO:
                trozos.append("pensando su siguiente paso")
            elif self._ahora and self._ahora != self._ultimo_hecho:
                trozos.append(f"ahora: {_corto(self._ahora, 120)}")
            if self.miradas:
                trozos.append(f"lo último que vio: «{_corto(self.miradas[-1][1], 140)}»")
            if self._ultimo_hecho:
                trozos.append(f"lo último que hizo: {_corto(self._ultimo_hecho, 120)}")
            if self._pasos:
                hechos = sum(1 for p in self._pasos if p.get("status") == "completed")
                trozos.append(f"{hechos} de {len(self._pasos)} pasos de su lista hechos")
            return " · ".join(t for t in trozos if t)
        except Exception:
            return ""

    def _hito(self, turno: int) -> bool:
        """Manda un parte a mitad de misión por WhatsApp si lleva `minutos` ≥
        MINUTOS_PARA_LOS_HITOS. Como mucho TOPE_DE_HITOS por misión, separados al menos
        SEGUNDOS_MINIMOS_ENTRE_HITOS. Nunca tumba la misión.
        """
        try:
            from core import tunnel_server
            from core.tareas import tarea_actual
            if str((getattr(self, "_origen", None) or {}).get("channel") or "").strip().lower() != "whatsapp":
                return False
            if not self._minutos or self._minutos < MINUTOS_PARA_LOS_HITOS or self._hitos >= TOPE_DE_HITOS:
                return False
            if self._pasos and all(p.get("status") == "completed" for p in self._pasos):
                return False
            ya = self.__dict__.setdefault("_pasos_en_partes", set())
            nuevos = [str(p.get("content") or "").strip() for p in self._pasos
                      if p.get("status") == "completed" and str(p.get("content") or "").strip() not in ya]
            nuevos = [p for p in nuevos if p]
            ahora = time.time()
            espera = max(0.0 if nuevos else float(SEGUNDOS_ENTRE_HITOS), float(SEGUNDOS_MINIMOS_ENTRE_HITOS))
            if ahora - self._hito_en < espera:
                return False
            ya.update(nuevos)
            self._hito_en, self._hitos = ahora, self._hitos + 1
            lineas = [f"- [{'hito' if nuevos else 'avance'}, turno {turno}] "
                      + (self.lo_hecho_hasta_ahora() or "sigue trabajando; todavía no consta nada terminado")]
            if nuevos:
                lineas.append("- Paso terminado: " + "; ".join(_corto(p, 90) for p in nuevos))
            vivo = self.en_vivo()
            if vivo:
                lineas.append("- Por dónde va: " + vivo)
            ruta, de_cuando = getattr(self, "_ultima_vista", ("", 0))
            foto = self._a_las_vistas(ruta, "hito") if ruta else ""
            if foto:
                lineas.append(f"- Última foto (la del turno {de_cuando}): {self._ruta_para_atlas(foto)}. Tú no la has "
                              f"visto: si le sirve, mándasela con `entregar` y esa ruta, sin describirla.")
            aviso = ("[EVENTO DEL SISTEMA: PARTE DE TU AGENTE DE ESCRITORIO]\n" + "\n".join(lineas) + "\n"
                     "Esto no lo escribió el usuario: es tu agente de escritorio contándote cómo va, sin haber "
                     "terminado. Te lo pidió por WhatsApp y es largo: este parte es para que vea que avanza. Cuéntaselo "
                     "en una o dos frases, en presente y como parte («va por…», «ya tiene…, le falta…»), nunca «ya "
                     "quedó», «listo» ni «te la dejo»: el final llega aparte. No delegues nada nuevo por esto; si hace "
                     "falta corregir el rumbo, lo que él te diga le llega a la misión en su turno siguiente.")
            salio = bool(tunnel_server._encolar_evento_del_sistema(
                "parte_de_agente", aviso, datos={"origen": dict(self._origen), "tarea": tarea_actual.get()}))
            console.print(Panel(escape(aviso), title="📣 Parte del escritorio a Atlas (WhatsApp)",
                                border_style="magenta", expand=False))
            return salio
        except Exception:
            return False

    async def _empezar_en_la_ventana(self, esc: Escritorio, elegida: dict, leer: bool = True) -> Optional[Tuple[str, str]]:
        """Elige la ventana del encargo sin tocar el foco y mira si la PC está bloqueada. Devuelve
        `(lo que se le dice, ventanas)` o None. Con `leer=False` la ventana queda elegida sin
        leerla.
        """
        ident = str(elegida.get("id") or "")
        antes = (esc.ventana, esc.elementos, esc.vista)
        try:
            eligiendo = esc.elegir(ident) if leer else esc.elegir(ident, leer=False)
            hecho, _bloqueo = await asyncio.gather(eligiendo, esc.bloqueada(ya=True), return_exceptions=True)
        except Exception:
            hecho = None
        if not (isinstance(hecho, tuple) and len(hecho) == 2 and hecho[0] and (esc.ventana or {}).get("id") == ident):
            # Suelta la ventana elegida sin leer antes del turno 1: leerla pudo encender el marco
            # azul. `soltar` solo apaga el de la ventana puesta.
            dejada = esc.ventana
            if dejada and dejada is not antes[0] and dejada.get("modo") == "web":
                try:
                    await esc._web(canal_web.pasos_soltar(), 6000)
                except Exception:
                    pass
            esc.ventana, esc.elementos, esc.vista = antes
            return None
        dicho = str(hecho[1] or "")
        programa = esc._programa() or str(elegida.get("app_name") or "")
        self.bitacora.append((0, "SWITCH_WINDOW", "(lo hizo el sistema)", "✔ " + " ".join(dicho.split())[:260]))
        console.print(f"[cyan]🖥️ Empieza en la ventana del encargo: {escape(ident)} ({escape(programa)}).[/cyan]")
        self._tarjeta(self._etiqueta(esc, "SWITCH_WINDOW", {"target": ident}, True, ""), dicho, False,
                      tipo=_tipo_de_accion("SWITCH_WINDOW"))
        ventanas = esc._texto_de_las_ventanas(list(esc._ventanas.values()))
        return f"Ya estás en la ventana {ident} ({programa}): la nombra el encargo. {dicho}", ventanas

    async def _tomar_la_captura_directa(self, esc: Escritorio, ya_dentro: Tuple[str, str]) -> Optional[Tuple[str, str]]:
        """Toma la captura de un encargo que pide solo eso, sin activar la ventana; si sale, la
        misión acaba sin turnos. Si no sale o la PC está bloqueada, devuelve `(lo que se le dice,
        ventanas)`.
        """
        programa = esc._programa()
        hecha, dicho = False, ""
        if getattr(esc, "_bloqueo", False):
            dicho = "su PC está bloqueada (la pantalla de bloqueo de Windows)"
        else:
            antes = len(esc.capturas)
            try:
                # La captura no lleva números: el modelo no la ve.
                hecha, dicho = await esc.captura(avisar=True, numeros=False)
            except Exception as e:
                hecha, dicho = False, f"{type(e).__name__}: {e}"
            hecha = bool(hecha) and len(esc.capturas) > antes and os.path.isfile(str(esc.capturas[-1]))
        if hecha:
            ruta = str(esc.capturas[-1])
            resumen = f"Captura de {programa} tomada en un viaje."
            self._captura_directa, self._final_tomada, self._ultima_captura = ruta, ruta, (ruta, 1)
            self._resultado_del_cierre, self._entregar = resumen, True
            self._done = {"value": resumen, "entregar_captura": True}
            self.desenlace = ("completa", "")
            self.bitacora.append((0, "SCREENSHOT", "(lo hizo el sistema)",
                                  "✔ Captura tomada al empezar, sin turnos del modelo: era lo único que se pedía."))
            console.print(f"[cyan]📸 Captura directa de {escape(programa)}: {escape(ruta)}[/cyan]")
            self._tarjeta(self._etiqueta(esc, "SCREENSHOT", {}, True, ""), resumen, False,
                          tipo=_tipo_de_accion("SCREENSHOT"))
            return None
        # Si no sale, la misión sigue en esa ventana: se lee, pues al elegirla no se leyó.
        try:
            leida, leido = await esc._leer_ya_pintada(False)
            if leida:
                await esc._mirar_si_toca()
        except Exception as e:
            leido = f"No pude leer la ventana ({type(e).__name__}: {e})."
        ventanas = esc._texto_de_las_ventanas(list(esc._ventanas.values()))
        return (f"Ya estás en la ventana {(esc.ventana or {}).get('id') or ''} ({programa}): la nombra el encargo. {leido} "
                f"La captura que pidió no se pudo tomar al empezar ({' '.join(str(dicho or 'no salió').split())[:200]}): "
                f"tómala tú con SCREENSHOT si se puede."), ventanas

    def _anotar_lo_leido(self, texto, de_la_ventana: bool = True) -> None:
        """Guarda las cifras de un texto leído, para contrastarlas al DONE
        (`_contrastar_los_datos`). Cada texto se mira una vez; de cada forma se recuerdan las
        últimas.
        """
        texto = str(texto or "")
        if not texto.strip():
            return
        vistos = self.__dict__.setdefault("_textos_leidos", set())
        huella = hashlib.sha1(texto[:TOPE_DE_UN_TEXTO_LEIDO].encode("utf-8", "replace")).hexdigest()
        if huella in vistos:
            return
        vistos.add(huella)
        indice = self.__dict__.setdefault("_indice_leido", {})
        valores = self.__dict__.setdefault("_valores_leidos", set())
        por_unidad = self.__dict__.setdefault("_por_unidad", {})
        for dato in _datos_de(texto):
            self._leidos_n = getattr(self, "_leidos_n", 0) + 1
            valores.add(dato["valor"])
            lista = indice.setdefault((dato["forma"], dato["unidad"]), [])
            lista.append(dict(dato, orden=self._leidos_n, de_la_ventana=bool(de_la_ventana)))
            del lista[:-TOPE_POR_FORMA]
            if dato["cantidades"] and not _es_codigo(dato):
                cantidades = por_unidad.setdefault(dato["unidad"], [])
                for cantidad in dato["cantidades"]:
                    if cantidad in cantidades:
                        cantidades.remove(cantidad)
                    cantidades.append(cantidad)
                del cantidades[:-TOPE_POR_UNIDAD]

    def _sale_de_una_cuenta(self, dato: dict) -> bool:
        """Indica si una cifra puede salir de sumar o restar dos cantidades de su misma unidad, con
        el margen de redondeo. Por ejemplo, «402 GB usados» ≈ 465 − 62,7 = 402,3.
        """
        leidas = list((getattr(self, "_por_unidad", None) or {}).get(dato["unidad"]) or ())
        for valor, decimales in dato.get("cantidades") or ():
            for i, (a, de_a) in enumerate(leidas):
                for b, de_b in leidas[i + 1:]:
                    margen = 0.5 * (10.0 ** -decimales + 10.0 ** -de_a + 10.0 ** -de_b)
                    if abs(valor - (a + b)) <= margen or abs(valor - abs(a - b)) <= margen:
                        return True
        return False

    def _contrastar_los_datos(self, esc, d: dict, turno: int, turno_extra: bool) -> str:
        """Compara las cifras del DONE con lo leído; las que pueden ser cuentas no se devuelven. Si
        una falta y otra de su forma sí está (24H2 frente a 22H2), devuelve el DONE. Devuelve ""
        si puede terminar.
        """
        self._nota_de_los_datos = ""
        resumen = str(d.get("value") or "")
        self._anotar_lo_leido(getattr(esc, "vista", ""))  # lectura de ahora; `y_termina` no pasa por `_estado`
        indice, valores = getattr(self, "_indice_leido", {}), getattr(self, "_valores_leidos", set())
        if not resumen.strip() or not indice:
            return ""
        choques, dichos = [], set()
        for dato in _datos_de(resumen, con_frase=True):
            if dato["valor"] in valores or dato["valor"] in dichos or not _dato_comprobable(dato):
                continue
            de_su_forma = indice.get((dato["forma"], dato["unidad"]), [])
            if _es_codigo(dato):
                # Las cifras se cotejan con cualquier etiqueta en común; un identificador, sin
                # ella.
                leidos = [c for c in de_su_forma if c["valor"] != dato["valor"]
                          and (_de_identificador(dato["forma"]) or dato["etiquetas"] & c["etiquetas"])]
            elif dato.get("cuenta") or self._sale_de_una_cuenta(dato):
                continue
            else:
                leidos = [c for c in de_su_forma if c["valor"] != dato["valor"] and _misma_etiqueta(dato, c)]
            if leidos:
                dichos.add(dato["valor"])
                choques.append((dato, max(leidos, key=lambda c: c["orden"])))
        if not choques:
            return ""
        devueltos = self.__dict__.setdefault("_datos_devueltos", set())
        nuevos = [(a, b) for a, b in choques if a["valor"] not in devueltos]
        if nuevos and turno_extra:
            devueltos.update(a["valor"] for a, _b in nuevos)
            # Guarda cuántas imágenes llevaba vistas al devolver el DONE; si al volver ha visto
            # más, la nota lo dice.
            self._imagenes_al_devolver = getattr(self, "_imagenes_vistas", 0)
            cuales = " ".join(f"Dices «{a['crudo']}», pero en lo que leíste pone «{b['crudo']}»." for a, b in nuevos[:3])
            console.print(f"   [yellow]⚠️ Antes de terminar, un dato no casa con lo leído: {escape(cuales[:300])}[/]")
            self.bitacora.append((turno, "DONE", "", "✖ no se cerró aún: un dato no casa con lo que leyó: " + cuales[:200]))
            self._aviso_de_los_datos = (f"ANTES DE TERMINAR: {cuales} Corrige el dato o vuelve a mirarlo antes de terminar "
                                        f"(si lo viste en una imagen, míralo otra vez). Luego DONE otra vez. (Esto se te dice "
                                        f"una vez por dato.)")
            return self._aviso_de_los_datos
        al_devolver = getattr(self, "_imagenes_al_devolver", None)
        miro = al_devolver is not None and getattr(self, "_imagenes_vistas", 0) > al_devolver
        notas = []
        for a, b in choques[:3]:
            donde = ("no está en el texto que leí de la ventana (ahí pone" if b.get("de_la_ventana", True)
                     else "no está en lo que leí (en el encargo pone")
            mantenido = "; lo mantuve después de mirarlo en una imagen" if miro and a["valor"] in devueltos else ""
            notas.append(f"Nota: «{a['crudo']}» {donde} «{b['crudo']}»){mantenido}.")
        self._nota_de_los_datos = " ".join(notas)
        return ""

    async def _cerrar(self, esc, turno: int, d: dict, turno_extra: bool) -> Optional[str]:
        """Cierre de la misión, también con `y_termina`. Devuelve lo que se le dice en un turno más
        si queda algo por mirar o arreglar; si no, None, con el resumen, la captura, el DONE y el
        desenlace fijados.
        """
        # No cuesta ningún viaje (ver `_contrastar_los_datos`).
        contraste = self._contrastar_los_datos(esc, d, turno, turno_extra)
        if contraste:
            return contraste
        # Lo que quedó abierto sin querer (ver `_lo_abierto_al_cerrar`).
        # Va antes del diseño: no cuesta fotos ni revisor y gasta un solo turno.
        abierta = await self._lo_abierto_al_cerrar(esc, turno, d, turno_extra)
        if abierta:
            return abierta
        # Fallos sin contar en el resumen. Sin viajes ni fotos.
        sin_contar = self._fallos_sin_contar(d, turno, turno_extra)
        if sin_contar:
            return sin_contar
        # Puntos del revisor, uno por uno (ver `_puntos_sin_contestar`).
        # Se comprueban antes de su segunda vuelta: lo olvidado se arregla o se cuenta.
        puntos = self._puntos_sin_contestar(d, turno, turno_extra)
        if puntos:
            return puntos
        # Diseño antes de terminar (ver `_mirar_antes_de_terminar`). Si hay algo que mirar o
        # arreglar, un turno más.
        otra_vuelta = await self._mirar_antes_de_terminar(esc, turno, d, turno_extra=turno_extra)
        if otra_vuelta:
            return otra_vuelta
        # Lo que el revisor ve mal no se da por bueno: ver `_done_contra_el_revisor`.
        contra = self._done_contra_el_revisor(d, turno, turno_extra)
        if contra:
            return contra
        self._resultado_del_cierre = str(d.get("value") or "").strip() or "Tarea terminada."
        if getattr(self, "_nota_de_los_datos", ""):
            # Si insiste en un dato que no está en lo leído, pasa; la nota del resultado lo dice.
            self._resultado_del_cierre += " " + self._nota_de_los_datos
        if getattr(self, "_nota_del_revisor", ""):
            # Si insiste con el revisor en contra, pasa; la nota del resultado lo dice.
            self._resultado_del_cierre += " " + self._nota_del_revisor
        self._entregar = bool(d.get("entregar_captura")) and bool(esc.capturas)
        # Completa salvo que `falta` diga otra cosa o la PC estuviera bloqueada: entonces lo que
        # pedía pulsar o escribir no se hizo, aunque cierre con DONE.
        self._done = dict(d)
        falta = _de_verdad(d.get("falta"))
        if self._bloqueos:
            self._fijar_desenlace("su PC estaba bloqueada: lo que pedía pulsar o escribir no se hizo")
        elif falta:
            self._fijar_desenlace(falta)
        else:
            self.desenlace = ("completa", "")
        return None

    def _fallos_sin_contar(self, d: dict, turno: int, turno_extra: bool) -> str:
        """Devuelve al DONE los fallos no rehechos que el resumen omite, una vez cada uno y hasta
        TOPE_DE_DEVOLUCIONES_POR_FALLOS por misión. Los avisados por FALLOS_IGUALES o por cortes
        del túnel no cuentan.
        """
        if (not turno_extra or getattr(self, "_ultima", False)
                or int(getattr(self, "_fallos_devueltos", 0) or 0) >= TOPE_DE_DEVOLUCIONES_POR_FALLOS):
            return ""
        iguales = getattr(self, "_fallos_iguales", None) or {}
        pendientes = [f for f in getattr(self, "_fallos_del_trabajo", None) or []
                      if not f.get("rehecho") and not f.get("devuelto")
                      and not (f.get("firma") and (tuple(iguales.get(f["firma"]) or ()) + (0,))[0] >= FALLOS_IGUALES)]
        if not pendientes or _de_verdad(d.get("falta")):
            return ""
        llano = " " + _en_llano_con_espacios(" ".join(str(d.get(k) or "") for k in ("value", "sin_comprobar"))) + " "
        if _LO_ADMITE.search(llano):
            return ""
        sin_contar = [f for f in pendientes
                      if not (f["nombre"] and f" {_en_llano_con_espacios(f['nombre'])} " in llano)]
        if not sin_contar:
            return ""
        self._fallos_devueltos = int(getattr(self, "_fallos_devueltos", 0) or 0) + 1
        for f in sin_contar:
            f["devuelto"] = True
        cuales = "; ".join(f"{f['que']}, en el turno {f['turno']} («{_corto(f['motivo'], 160)}»)" for f in sin_contar[-3:])
        if len(sin_contar) > 3:
            cuales += f" (y {len(sin_contar) - 3} más antes)"
        console.print(f"   [yellow]⚠️ Antes de terminar, un paso que falló no se rehízo ni se cuenta: {escape(cuales[:300])}[/]")
        self.bitacora.append((turno, "DONE", "", "✖ no se cerró aún: un paso que falló no se rehízo ni se cuenta: "
                              + cuales[:200]))
        return (f"ANTES DE TERMINAR: te falló {cuales}, y no lo volviste a hacer bien después; tu resumen no lo cuenta. "
                f"Arréglalo (con lo que ofrece el programa) o dilo en el DONE (en `falta`, si quedó sin hacer). Luego DONE "
                f"otra vez. (Esto se te dice una vez.)")

    def _puntos_sin_contestar(self, d: dict, turno: int, turno_extra: bool) -> str:
        """Devuelve el DONE una vez si no contesta punto por punto a las críticas del revisor de
        gravedad alta o media. Comparte tope con `_fallos_sin_contar`. Devuelve "" si puede
        seguir.
        """
        pendientes = getattr(self, "_puntos_del_revisor", None)
        if not pendientes or pendientes.get("visto"):
            return ""
        pendientes["visto"] = True
        if (not turno_extra or getattr(self, "_ultima", False)
                or int(getattr(self, "_fallos_devueltos", 0) or 0) >= TOPE_DE_DEVOLUCIONES_POR_FALLOS):
            return ""
        dicho = " ".join(str(d.get(k) or "") for k in ("value", "falta", "sin_comprobar"))
        faltan = [(n, t) for n, t in pendientes.get("puntos") or [] if not _dice_el_punto(dicho, n)]
        if not faltan:
            return ""
        self._fallos_devueltos = int(getattr(self, "_fallos_devueltos", 0) or 0) + 1
        cuales = "; ".join(f"{n}) {_corto(t, 140)}" for n, t in faltan)
        console.print(f"   [yellow]⚠️ Antes de terminar, el DONE no dice qué pasó con lo que señaló el revisor: "
                      f"{escape(cuales[:300])}[/]")
        self.bitacora.append((turno, "DONE", "", "✖ no se cerró aún: no dice qué pasó con lo que señaló el revisor: "
                              + cuales[:200]))
        return (f"ANTES DE TERMINAR: el revisor que miró cómo quedó te señaló puntos que arreglar, y tu resumen no dice qué "
                f"pasó con {'este' if len(faltan) == 1 else 'estos'}: {cuales}. Si aún se puede, arréglalo con lo que ofrece "
                f"el programa; luego DONE otra vez diciendo de CADA punto, por su número, si lo arreglaste o por qué no "
                f"(«1) arreglado: …»; «2) no, porque …»). (Esto se te dice una vez.)")

    def _done_contra_el_revisor(self, d: dict, turno: int, turno_extra: bool) -> str:
        """Devuelve el DONE una vez si el revisor ve mal el trabajo y el resumen lo da por bueno con
        una palabra como «perfecto» (`_LO_DA_POR_BUENO`). Si se cambió tras la crítica, pasa.
        """
        self._nota_del_revisor = ""
        ultimas = {}
        for c in getattr(self, "_criticas", None) or []:
            ultimas[c.get("clave") or c.get("programa")] = c
        malas = [c for c in ultimas.values()
                 if not c.get("fallo") and c.get("obliga") and not self._cambio_tras_la_critica(c)]
        if not malas:
            return ""
        palabra = _lo_da_por_bueno(d.get("value"))
        if not palabra:
            return ""
        llano = _en_llano_con_espacios(d.get("value"))
        if _ADMITE_LO_QUE_VE.search(llano) or _UN_PUNTO_QUE_NO.search(str(d.get("value") or "")):
            # Acepta un DONE que ya cuenta lo que ve el revisor, y un punto
            # no arreglado dicho en su formato («2) no, porque…».
            return ""
        dice = "; ".join(f"de {c.get('que') or 'lo que miró'}, «{_corto(self._lo_que_ve(c), 240)}»" for c in malas[:2])
        if (turno_extra and not getattr(self, "_ultima", False) and not getattr(self, "_revisor_devuelto", False)
                and not _EL_REVISOR_SE_EQUIVOCA.search(llano)):
            self._revisor_devuelto = True
            console.print(f"   [yellow]⚠️ Antes de terminar, el resumen da por bueno lo que el revisor ve mal: "
                          f"{escape(dice[:240])}[/]")
            self.bitacora.append((turno, "DONE", "", f"✖ no se cerró aún: el resumen dice «{palabra}» y el revisor "
                                  f"lo ve mal"))
            return (f"ANTES DE TERMINAR: el revisor que miró cómo quedó no lo ve bien ({dice}), y tu resumen dice "
                    f"«{palabra}». Cuenta cómo quedó de verdad (por ejemplo: «quedó un boceto que no se parece mucho a lo "
                    f"pedido»), sin «claramente», «perfecto» ni nada que lo contradiga; si lo que dice el revisor no es "
                    f"cierto, dilo así en el DONE. Luego DONE otra vez. (Esto se te dice una vez.)")
        self._nota_del_revisor = f"Nota: el revisor que miró cómo quedó no lo ve bien ({dice})."
        return ""

    @staticmethod
    def _lo_que_ve(c: dict) -> str:
        """Lo que ve mal el revisor: su resumen y, si de la vuelta anterior sigue algo abierto,
        «Sigue sin arreglar: …». Ese resumen no siempre recoge los puntos abiertos de vueltas
        previas.
        """
        siguen = [(f"{p['donde']}: " if p.get("donde") else "") + str(p.get("que") or "")
                  for p in c.get("problemas") or [] if p.get("sigue")]
        resumen = str(c.get("resumen") or "").strip() or ("" if siguen else "hay que arreglarlo")
        return (resumen + (" " if resumen else "") + "Sigue sin arreglar: " + "; ".join(siguen) + ".") if siguen else resumen

    async def _lo_abierto_al_cerrar(self, esc, turno: int, d: dict, turno_extra: bool) -> str:
        """Devuelve el DONE una vez si una ventana abierta sin querer sigue abierta y el resumen no
        la cuenta (ni en `value` ni en `falta`). Devuelve "" si puede terminar.
        """
        siguen = getattr(esc, "siguen_abiertas_sin_querer", None)
        if not turno_extra or getattr(self, "_sin_querer_avisado", False) or not callable(siguen):
            return ""
        try:
            abiertas = await siguen(" ".join(str(d.get(k) or "") for k in ("value", "falta")))
        except Exception:
            return ""
        if not abiertas:
            return ""
        self._sin_querer_avisado = True
        cuales = "; ".join(f"«{_corto(w.get('titulo'), 60)}» (`target` \"{w.get('id')}\")"
                           + (f", que se abrió al {w['al']}" if w.get("al") else "") for w in abiertas)
        console.print(f"   [yellow]⚠️ Antes de terminar, sigue abierta lo que se abrió sin querer: {escape(cuales[:200])}.[/]")
        self.bitacora.append((turno, "DONE", "", "✖ no se cerró aún: sigue abierta lo que se abrió sin querer: "
                              + cuales[:200]))
        return (f"ANTES DE TERMINAR: sigue abierta una ventana de otro programa que parece que abrió sin querer una acción "
                f"tuya: {cuales}, y tu resumen no lo cuenta. Si no la querías, ciérrala con CLOSE_WINDOW (se le preguntará "
                f"antes al usuario, por si fuera suya); si se queda abierta, dilo en el resumen. Luego DONE otra vez. (Esto se "
                f"te dice una vez.)")

    def _lo_comprobo_el_sistema(self, esc, orden: str, enviados_antes: int, capturas_antes: int, dicho: str = "",
                                datos: Optional[dict] = None) -> str:
        """Devuelve lo que dice el modelo si el sistema comprobó la última acción, o "". TYPE/PASTE:
        que salga un mensaje. SCREENSHOT: captura nueva. OFFICE: salida entera y cambio real. El
        resto nunca da prueba.
        """
        if orden in ("TYPE", "PASTE") and len(self._enviados) > enviados_antes:
            texto, donde, _n = self._enviados[-1]
            return f"vio salir «{_corto(texto)}» en {donde or 'la ventana'}"
        if orden == "SCREENSHOT" and len(getattr(esc, "capturas", None) or []) > capturas_antes:
            return "tomó la captura pedida"
        if (orden == "OFFICE" and not getattr(self, "_office_a_medias", False) and isinstance(datos, dict)
                and not _office_solo_mira(datos) and not any(a in str(dicho or "") for a in _AVISOS_DEL_AYUDANTE)):
            return "recibió de Office la orden hecha entera"
        return ""

    # La misión
    async def run(self, tarea: str, target: Optional[str] = None, resolver_consulta=None, preguntar_al_usuario=None,
                  obtener_susurros=None, modo_de_permisos: Any = None, datos_del_usuario: str = "",
                  minutos=None, origen: Optional[dict] = None, habilidades=None, mirar=None,
                  ficheros=None, ventana=None, captura=None, pedido=None) -> Tuple[str, str]:
        from core.models import modelo_no_ve_imagenes
        inicio = time.time()
        # Atlas pide `mirar` cuando el encargo es de aspecto (ver `_modo_diseno`).
        self._mirar_pedido = mirar is True or str(mirar or "").strip().lower() in ("1", "true", "si", "sí", "yes")
        # Encargo tal cual lo dijo el usuario, para el revisor. Lo apuntado en la misión va en
        # `_es_obra`, `_apuntar_el_paso` y `_done_contra_el_revisor`.
        self._pedido = _corto(pedido, 600) if isinstance(pedido, str) and pedido.strip() else ""
        self._obra_a_la_vista, self._fallos_del_trabajo, self._fallos_devueltos = False, [], 0
        self._revisor_devuelto, self._nota_del_revisor, self._fallo_en_el_turno = False, "", False
        self._puntos_del_revisor, self._sitio_hecho = None, False
        self.__dict__.pop("_sitio_desde", None)
        self.__dict__.pop("_su_carpeta_en_lo_fijo", None)  # Solo la carpeta de esta misión.
        # Atlas pide `captura` cuando solo hay que ver una ventana ya abierta.
        # Ver `_tomar_la_captura_directa`.
        pide_captura = captura is True or str(captura or "").strip().lower() in ("1", "true", "si", "sí", "yes")
        self._resultado_del_cierre, self._entregar, self._cierre_del_sistema = "", False, ""
        self._captura_directa = self._final_tomada = ""
        self._inicio, self._origen, self._tarea = inicio, dict(origen or {}), tarea
        self._tareas_en, self._ultima_captura = 0, ("", 0)
        # Lo que vuelve a Atlas: cómo acaba la misión, su foto final y sus partes a mitad.
        self.desenlace, self._done, self._final = ("", ""), {}, None
        self._ultima_vista, self._cambio_a_la_vista, self._ultimo_hecho = ("", 0), False, ""
        self._cambio = ""
        self._hitos, self._hito_en, self._pasos_en_partes = 0, inicio, set()
        self._office_a_medias = False
        # Revisor de diseño: ver `_criticar`.
        self._critico, self._sin_critico, self._fallo_del_critico = False, "", ""
        self._vueltas_de_diseno, self._criticado_en, self._criticas, self._antes_del_critico = {}, {}, [], {}
        self._revision_adelantada = False
        self._sin_querer_avisado = False
        self._tocado_en, self._revision_del_agente, self._sin_mirar, self._lienzo_cambiado = {}, {}, {}, None
        self._llevados, self._bloque_de_imagen = "", False
        # Mientras espera una respuesta del usuario, el reloj de la misión
        # se para (`_con_el_reloj_parado`).
        resolver_consulta = self._con_el_reloj_parado(resolver_consulta)
        preguntar_al_usuario = self._con_el_reloj_parado(preguntar_al_usuario)
        # Memoria de la misión anterior, leída antes de que esta la sustituya en disco.
        # Si es de esta misma PC, se sabe al abrir su transporte (`_de_esta_pc`).
        previa = leer_la_memoria()
        self._equipo, self._antes = None, ""
        self._apuntar(tarea, None, True)
        # Skills que elige Atlas en la delegación (`skills`): se cargan al empezar.
        # Las demás las decide Atlas con SKILL. Una que no exista no se carga.
        for pedida in (habilidades if isinstance(habilidades, (list, tuple)) else [habilidades] if habilidades else []):
            self._cargar_habilidad(str(pedida), metodo="Elegida por Atlas")
        # Lo que no tiene final propio (jugar un rato) va por tiempo: ver MAX_MINUTOS.
        self._minutos = _minutos_validos(minutos)
        self._hasta = (inicio + self._minutos * 60.0) if self._minutos else None
        self._ultima = False
        self._tope = TOPE_DE_TURNOS_CON_TIEMPO if self._minutos else MAX_TURNOS
        self._marcha, self._prorroga_desde = {}, 0  # La prórroga es solo de esta misión.
        try:
            try:
                t, motivo = await transporte.abrir(target)
            except Exception as e:
                t, motivo = None, f"no pude llegar a tu PC ({e})"
            if t is None:
                # La memoria se guarda con la PC en que se pidió (`_equipo_pedido`).
                self._equipo = _equipo_pedido(target)
                self._fijar_desenlace(motivo, "no se pudo")
                return self._parte(tarea, f"⚠️ No se hizo nada: {motivo}.", "", inicio, 0, None)
            self._equipo = _equipo_de(t)
            self._antes = self._lo_de_antes(previa)
            # La memoria «en curso» va con su PC.
            # Preparar la PC tiene plazo PLAZO_PARA_PREPARAR_LA_PC;
            # si un reinicio la corta, el aviso dice en qué PC fue.
            self._apuntar(tarea, None, True)
            preparado = None
            if not t.instalado and t.nodo is not None:
                # Antes de cortar se prepara la PC, salvo que `transporte.lo_que_impide_prepararla`
                # lo impida: entonces se dice el motivo.
                preparado = transporte.lo_que_impide_prepararla(t)
                if preparado is None:
                    t, preparado = await self._preparar_la_pc(t, target)
        except asyncio.CancelledError:
            # Si la paran mientras se abre o prepara la PC, la misión se cierra como parada normal,
            # con la PC pedida si aún no se conocía.
            if self._equipo is None:
                self._equipo = _equipo_pedido(target)
            self._fijar_desenlace("la pararon antes de terminar")
            self._apuntar(tarea, None, False, "⏹️ La pararon antes de terminar.")
            self._cerrar_la_tarjeta("⏹️ La pararon antes de terminar.", 0, estado="parado")
            raise
        if not t.instalado:
            dicho, desenlace = self._sin_agent_desktop(t, preparado)
            self._fijar_desenlace(desenlace, "no se pudo")
            return self._parte(tarea, dicho, motivo, inicio, 0, None)
        # Los modelos sin visión están en `modelo_no_ve_imagenes`. Un modelo desconocido, o un
        # doble sin `model`, sigue recibiendo la foto.
        esc = Escritorio(t, preguntar=preguntar_al_usuario, modo_de_permisos=modo_de_permisos,
                         ve_imagenes=not modelo_no_ve_imagenes(str(getattr(self.api, "model", "") or "")))
        # Si la pide WhatsApp, puede que el usuario no esté delante de la PC: solo entonces,
        # y sin tocarla, `Escritorio.captura` pone encima la ventana tapada.
        esc.por_whatsapp = str(self._origen.get("channel") or "").strip().lower() == "whatsapp"
        self._esc = esc
        console.print(f"[cyan]🖥️ Escritorio: {escape(motivo)} ({escape(t.donde)}).[/cyan]")
        if ficheros:
            # Los ficheros que pasa Atlas se llevan a la PC antes del primer turno
            # (`_llevar_ficheros`).
            try:
                self._llevados = await self._llevar_ficheros(t, ficheros, esc)
            except Exception as e:
                self._llevados = f"FICHEROS QUE TE PASÓ ATLAS: no se pudieron llevar a su PC ({type(e).__name__}: {e})."

        from core.todo_store import TodoStore
        lista = TodoStore(os.getcwd(), gui=self.gui,
                          mission_key="esc-" + hashlib.sha1(tarea.encode("utf-8", "replace")).hexdigest()[:10])
        from core.config import get_web_turn_timeout
        techo = get_web_turn_timeout()

        try:
            ventanas = await esc.ventanas_en_texto()
        except Exception as e:
            ventanas = f"(no pude listar las ventanas: {e})"
        turno, ultimo, resultado, timeouts, ultima_accion = 1, "Misión recién empezada: todavía no has hecho nada.", "", 0, ""
        sin_efecto = 0
        cortes_seguidos = 0  # Cortes seguidos sin ✔ (CORTES_SEGUIDOS_SIN_CONTAR).
        probada = transporte.motor.ESCRITORIO_VERSION
        aviso_de_version = ""
        if t.version and probada not in t.version:
            # Otra versión puede responder con otro JSON. El aviso se dice una sola vez, donde se
            # lee (detrás de lo de la ventana del encargo, si se eligió sola).
            aviso_de_version = (f" (Aviso: en esa máquina hay {t.version} y Atlas se probó con la {probada}; si una "
                                f"ventana se lee rara, dilo en el DONE.)")
        entregar = False
        directa = False  # Captura directa ya tomada: sin turnos del modelo.
        cancelada = False
        fallos_del_modelo = 0  # errores seguidos del modelo; un turno repetido no los gasta
        recados_sin_leer: list = []  # recados de un turno que se repite; no se pierden
        try:
            # Empieza en la ventana del encargo si se puede elegir; si no, como antes. Va dentro
            # del try: si se para aquí, debe pasar por `soltar`.
            elegida = _ventana_del_encargo(esc, ventana, tarea)
            if elegida is not None:
                # Con `captura` la ventana se elige sin leer y se fotografía. Si sale, la misión
                # acaba sin turnos (`directa`), por el mismo `finally`.
                ya_dentro = await self._empezar_en_la_ventana(esc, elegida, leer=not pide_captura)
                if ya_dentro and pide_captura:
                    ya_dentro = await self._tomar_la_captura_directa(esc, ya_dentro)
                if ya_dentro:
                    ultimo, ventanas = ya_dentro
            ultimo += aviso_de_version
            directa = bool(self._captura_directa)
            if directa:
                resultado, entregar = self._resultado_del_cierre, True
            while not directa and (turno <= self._tope or self._dar_prorroga(turno)):
                self._turno = turno
                self._ultima = bool(self._hasta) and time.time() >= self._hasta
                if turno > 1 and not self._ultima:
                    # Parte a mitad de misión, si la pidió por WhatsApp y es larga: ver `_hito`.
                    self._hito(turno)
                if (self._hasta and not self._ultima and not self._revision_adelantada
                        and self._hasta - time.time() < SEGUNDOS_PARA_ADELANTAR_LA_REVISION):
                    # Revisión adelantada (misiones por tiempo, menos de 2 min) sin gastar turno;
                    # no cuenta como revisado para el DONE.
                    revisiones = sum(1 for _t, c, _o, _r in self.bitacora if c == "REVISIÓN")
                    try:
                        adelantada = await self._mirar_antes_de_terminar(esc, turno, turno_extra=turno < self._tope,
                                                                         adelantada=True)
                    except Exception:
                        adelantada = ""
                    if adelantada or sum(1 for _t, c, _o, _r in self.bitacora if c == "REVISIÓN") > revisiones:
                        self._revision_adelantada = True
                    if adelantada:
                        ultimo = f"{ultimo}\n\n⏱️ Quedan menos de 2 minutos. {adelantada}"
                recados, recados_sin_leer = list(recados_sin_leer), []
                if obtener_susurros is not None:
                    try:
                        recados += [r for r in obtener_susurros() if isinstance(r, str) and r.strip()
                                    and not r.strip().startswith("[EVENTO DEL SISTEMA")
                                    and "\x00ATLAS_EVENTO\x00" not in r]
                    except Exception:
                        pass
                for r in recados:
                    console.print(Panel(escape(r), title="💬 [bold cyan]Usuario[/bold cyan]", border_style="cyan"))
                console.print(f"\n[bold blue]── Turno de escritorio {self._rotulo_del_turno(turno)} ──[/bold blue]")

                self._modo_diseno(esc)
                if self._recordatorio:
                    ultimo, self._recordatorio = f"{ultimo}\n\n{self._recordatorio}", ""
                estado = self._estado(tarea, esc, ultimo, ventanas, recados, lista.pending_summary(), turno,
                                      datos_del_usuario, t.donde)
                ventanas = ""  # solo al empezar y si las pide con WINDOWS
                # Imágenes del turno, rotuladas: la que esperaba o la vigente, para que un turno
                # sin acciones no deje ciego al siguiente.
                imagenes = await self._imagenes_del_turno(esc)
                # La nota de un dato que se mantiene indica si se miró en una imagen.
                self._imagenes_vistas = getattr(self, "_imagenes_vistas", 0) + sum(
                    1 for v in (imagenes or []) if isinstance(v, dict) and v.get("b64"))
                if imagenes:
                    # Última imagen vista y su turno, para la foto final y los partes. La versión
                    # limpia no lleva números ni recortes.
                    self._ultima_vista = (str(imagenes[0].get("limpia") or imagenes[0].get("ruta") or ""), turno)
                self._cabecera_viva(turno, _PENSANDO)
                if turno % TURNOS_ENTRE_RECORTES == 0 and self._recortada_en != turno:
                    self._recortar_la_tarjeta(turno)

                from core.thinking_view import BloqueDePensamiento
                pensar = BloqueDePensamiento(self.gui, agent_source="desktop",
                                             detail=f"escritorio · turno {self._rotulo_del_turno(turno)}")

                async def al_pensar(trozo):
                    pensar.chunk(trozo)

                # Mantiene despierta la PC mientras piensa el modelo, como mucho cada 2 min
                # (`Escritorio.mantener_despierta`). La tarea se guarda hasta acabar.
                latir = getattr(esc, "mantener_despierta", None)
                if latir is not None:
                    latidos = self.__dict__.setdefault("_latidos", set())
                    latido = asyncio.ensure_future(latir())
                    latidos.add(latido)
                    latido.add_done_callback(latidos.discard)
                try:
                    respuesta = await asyncio.wait_for(self._decidir(estado, imagenes, al_pensar), timeout=techo)
                    timeouts = 0
                except asyncio.TimeoutError:
                    pensar.finish()
                    timeouts += 1
                    if timeouts >= MAX_TIMEOUTS_SEGUIDOS:
                        resultado = (f"❌ El modelo dejó de responder tras {timeouts} intentos. La misión se "
                                     f"interrumpió en el turno {turno}.")
                        self._fijar_desenlace("el modelo dejó de responder")
                        break
                    console.print(f"[bold yellow]⚠️ El modelo tardó más de {techo:.0f} s; repito el turno "
                                  f"({timeouts}/{MAX_TIMEOUTS_SEGUIDOS}) sin gastarlo.[/bold yellow]")
                    recados_sin_leer = recados  # al repetirse el turno, los recados no se pierden
                    # Pasado `techo` (240 s por defecto) sin respuesta, el juego sigue y su marco
                    # no cambia. Al repetirse se toma la foto de ahora, o va sin imagen.
                    await self._foto_de_ahora(esc)
                    continue
                except Exception as e:
                    pensar.finish()
                    # Un error del modelo repite el turno sin gastarlo, tras una pausa; a la
                    # tercera la misión queda a medias. La repetición usa la foto de ahora.
                    if fallos_del_modelo < len(PAUSAS_TRAS_UN_FALLO_DEL_MODELO):
                        await self._esperar_al_modelo(fallos_del_modelo, f"{type(e).__name__}: {e}", turno)
                        fallos_del_modelo += 1
                        recados_sin_leer = recados
                        await self._foto_de_ahora(esc)
                        continue
                    resultado = f"❌ Error al consultar al modelo en el turno {turno}: {e}"
                    self._fijar_desenlace("el modelo dejó de responder")
                    break
                uso = respuesta.get("usage") or {}
                self.tokens += int(uso.get("total_tokens") or 0)
                pensar.finish(seconds=respuesta.get("time", 0.0),
                              tokens=uso.get("completion_tokens") or uso.get("total_tokens"),
                              fallback_reasoning=respuesta.get("reasoning") or "")
                if not respuesta.get("success"):
                    if fallos_del_modelo < len(PAUSAS_TRAS_UN_FALLO_DEL_MODELO):
                        # Lo mismo cuando `success` es falso (cuota, 400 o salida vacía).
                        await self._esperar_al_modelo(fallos_del_modelo, str(respuesta.get("error") or ""), turno)
                        fallos_del_modelo += 1
                        recados_sin_leer = recados
                        await self._foto_de_ahora(esc)
                        continue
                    resultado = f"❌ Error del modelo: {respuesta.get('error')}"
                    self._fijar_desenlace("el modelo dejó de responder")
                    break
                fallos_del_modelo = 0
                d = self._leer_accion(respuesta)
                self._cambio = ""  # lo calcula `_que_cambio` al ejecutar la acción
                mirada = self._lo_que_vio(d, imagenes, turno)
                if mirada:
                    console.print(f"   [magenta]👁️ {escape(mirada)}[/magenta]")
                if imagenes:
                    pedida = ultima_accion == "SCREENSHOT" or (bool(mirada) and imagenes[0].get("tipo") == "mirada")
                    pedida = pedida or imagenes[0].get("tipo") == "imagen"
                    # Al chat se envía la versión limpia: los números y el zoom son solo para el
                    # modelo.
                    self._foto_al_chat(imagenes[0].get("limpia") or imagenes[0]["ruta"], turno, esc, ya=pedida, pie=mirada)
                if self._ultima and (d is None or str(d.get("comando") or "").strip().upper() != "DONE"):
                    # Si era el último turno y el modelo no terminó, el sistema cierra la misión
                    # sin ejecutar esa acción.
                    resultado = (f"⏱️ Se cumplió el tiempo que me dieron ({self._minutos:g} min) y lo dejé ahí. Lo "
                                 f"último que pasó: " + " ".join(str(ultimo).split())[:420])
                    self._fijar_desenlace(f"se cumplió el tiempo que le dieron ({self._minutos:g} min) sin que cerrara "
                                          f"con su resumen")
                    break
                if d is None:
                    ultimo = ("⚠️ No llamaste a la herramienta. Responde SIEMPRE con `desktop_action` y un `comando`.")
                    self.bitacora.append((turno, "(sin acción)", "", "no llamó a la herramienta"))
                    turno += 1
                    continue
                comando = str(d.get("comando") or "").strip().upper()
                if isinstance(d.get("todos"), list) and d["todos"]:
                    try:
                        apuntado = lista.write(self._lista_estable(d["todos"]))
                    except Exception as e:
                        apuntado = f"No se pudo apuntar la lista: {e}"
                    if comando == "TODO":
                        ultimo = apuntado
                        # Apuntar la lista no gasta turno, salvo si se repite dos veces seguidas.
                        if ultima_accion == "TODO":
                            turno += 1
                        ultima_accion = "TODO"
                        continue
                if comando == "SKILL":
                    # Cargar una ficha no gasta turno; pedir una que no existe, ya está cargada o
                    # pasa del tope, sí.
                    pedida = str(d.get("value") or d.get("target") or "").strip()
                    cargada, ultimo = self._cargar_habilidad(pedida)
                    console.print(f"[bold cyan]🖥️ [Turno {self._rotulo_del_turno(turno)}] SKILL[/bold cyan] "
                                  f"[white]{escape(pedida[:80])}[/white]\n   {'[green]✔' if cargada else '[red]✖'} "
                                  f"{escape(ultimo[:300])}[/]")
                    self.bitacora.append((turno, "SKILL", pedida[:40], ("✔ " if cargada else "✖ ") + ultimo[:160]))
                    if not cargada:
                        turno += 1
                    ultima_accion = "SKILL"
                    continue
                ultima_accion = comando
                console.print(f"[bold cyan]🖥️ [Turno {self._rotulo_del_turno(turno)}] {escape(comando)}[/bold cyan] "
                              f"[white]{escape(str(d.get('target') or ''))} {escape(str(d.get('value') or '')[:120])}[/white]"
                              + (f"\n   [dim]{escape(self._voy_a)}[/dim]" if self._voy_a else ""))

                if comando in ("CONSULTAR", "HUMAN_INTERVENTION"):
                    pregunta = str(d.get("pregunta") or d.get("value") or "").strip() or "Necesito ayuda para continuar."
                    if comando == "HUMAN_INTERVENTION":
                        self.intervenciones += 1
                    if comando == "HUMAN_INTERVENTION" and self.intervenciones > MAX_INTERVENCIONES:
                        # No se le pasa el encargo al usuario: lo que no se ha podido hacer se
                        # cuenta.
                        ultimo = (f"⚠️ Ya le pediste {MAX_INTERVENCIONES} veces al usuario que hiciera algo él en esta "
                                  f"misión, y no se le pide más. El encargo es TUYO: prueba el camino que te queda "
                                  f"(OFFICE para un documento de Word o Excel; SCREENSHOT y las coordenadas `x`,`y` para "
                                  f"lo que no está en la lista; KEY para las teclas) o termina con DONE contando qué "
                                  f"quedó hecho y qué falta.")
                        self.bitacora.append((turno, comando, "", f"no se le pidió: ya iban {MAX_INTERVENCIONES}"))
                        turno += 1
                        continue
                    if resolver_consulta is not None:
                        from core.consulta import ACCION, DATO
                        # Mientras espera, la frase de ahora lo indica. La pregunta va al chat
                        # (`core.consulta`), no a la tarjeta. La frase sirve a «¿cómo vas?» y a
                        # Tareas.
                        self._cabecera_viva(turno, f"Pregunta: «{_corto(pregunta, 80)}»", en_curso=True)
                        ultimo = await resolver_consulta(pregunta, tarea=tarea,
                                                         tipo=ACCION if comando == "HUMAN_INTERVENTION" else DATO)
                    else:
                        ultimo = (f"⚠️ Preguntaste «{pregunta}» pero en esta sesión no hay a quién preguntar. Sigue con "
                                  f"lo que puedas hacer y, si el dato es imprescindible, termina con DONE diciendo qué faltó.")
                    self.bitacora.append((turno, comando, "", "«" + pregunta[:80] + "» → " + str(ultimo)[:140]))
                    if esc.ventana:
                        await esc.ver()  # la ventana pudo cambiar mientras se contestaba
                        if not esc._captura_para_el_modelo:
                            # Tras preguntar, en una ventana que se maneja por lo que se ve, se
                            # toma la foto de ahora. Si no sale, el turno va sin imagen.
                            try:
                                await esc._mirar_si_toca()
                            except Exception:
                                pass
                    turno += 1
                    continue

                if comando == "DONE":
                    # Si quedan turnos, arreglar y volver a dar DONE son dos turnos.
                    # Sin turnos, el cierre se mira igual y la misión termina en el parte.
                    otra_vuelta = await self._cerrar(esc, turno, d, turno_extra=turno < self._tope - 1)
                    if otra_vuelta:
                        ultimo = otra_vuelta
                        turno += 1
                        continue
                    resultado, entregar = self._resultado_del_cierre, self._entregar
                    break

                # La firma usa la lista que vio el modelo al decidir; un fallo igual no se repite
                # si la ventana es la misma (`_ya_fallo_igual`).
                firma = self._firma_del_intento(esc, comando, d)
                huella = self._huella_de_la_vista(esc) if firma is not None else None
                bucle = self._ya_fallo_igual(firma, huella)
                if bucle:
                    console.print(f"   [red]✖ {escape(bucle[:400])}[/]")
                    ultimo = bucle
                    self.bitacora.append((turno, comando, "", "no se repitió: ya había fallado dos veces igual"))
                    self._marcha[turno] = (False, True)  # Si salta un detector, el turno no avanza.
                    self._fallo_en_el_turno = True          # tras un fallo se mira tras cada paso (`_ojos_del_turno`)
                    sin_efecto += 1
                    if sin_efecto >= MAX_SIN_EFECTO:
                        resultado = self._lo_dejo(sin_efecto, ultimo)
                        self._fijar_desenlace(f"{sin_efecto} intentos seguidos no hicieron nada")
                        break
                    turno += 1
                    continue
                repetida = self._repetida(esc, comando, d)
                if repetida:
                    ultimo = repetida
                    self.bitacora.append((turno, comando, "", "no se repitió: ya iban dos iguales sin que cambiara nada"))
                    self._marcha[turno] = (False, True)  # Si salta un detector, el turno no avanza.
                    self._fallo_en_el_turno = True
                    sin_efecto += 1
                    if sin_efecto >= MAX_SIN_EFECTO:
                        resultado = self._lo_dejo(sin_efecto, ultimo)
                        self._fijar_desenlace(f"{sin_efecto} intentos seguidos no hicieron nada")
                        break
                    turno += 1
                    continue

                # La cadena se corta en el primer fallo o cambio de ventana.
                acciones = [(comando, d)] + [
                    (str(c.get("comando") or c.get("command") or "").upper(), c)
                    for c in (d.get("chain") or []) if isinstance(c, dict)]
                dichos, ok, repetido = [], True, ""
                # Una cadena con una acción mal formada no se empieza (`_mal_formada`).
                mal = self._mal_formada(acciones) if len(acciones) > 1 else None
                # Un corte del túnel cuenta para esta acción desde su inicio
                # (`transporte.ultimo_corte`).
                inicio_accion = time.time()
                hecho_ahora = ""  # Frase de la tarjeta de la última acción del turno.
                # Lo que el sistema llevaba visto justo antes de la última acción ejecutada (ver
                # `_lo_comprobo_el_sistema`).
                enviados_antes, capturas_antes, orden_ultima = len(self._enviados), len(esc.capturas), ""
                dicho_ultimo, datos_ultimos, ejecutadas = "", {}, 0
                # Elementos que vio el modelo al decidir. Tras cada paso la ventana se relee y sus
                # números cambian; `_resolver` los busca por lo que son.
                vistos = dict(esc.elementos or {})
                viejos = list(vistos.values())
                # Se guardan la lista, la ventana y la foto antes de actuar (`_que_cambio`).
                vista_del_turno, ventana_del_turno = esc.vista, (esc.ventana or {}).get("id")
                # La foto solo vale si es del estado actual; tras una captura y varias acciones
                # compararla atribuiría cambios ajenos. Sin ella, va solo la lista.
                suya = (getattr(esc, "_ultima_foto", None) or {}).get(ventana_del_turno) or {}
                foto_del_turno = str(suya.get("ruta") or "") if suya.get("acciones") == esc.acciones else ""
                con_elementos = bool(esc.elementos)
                # Con «cada_paso» cada paso se hace, se lee y comprueba; no va en un viaje ni en
                # tanda. Ver `_ojos_del_turno` y `Escritorio._sin_leer_entre_pasos`.
                ojos = self._ojos_del_turno(d)
                esc.ojos = ojos
                # Con dos creaciones o más, la cadena no va en un viaje: entre ellas se relee y
                # fotografía (`entre`), salvo con `ojos` explícito.
                creaciones = [] if ojos else self._creaciones_de_la_cadena(esc, acciones)
                entre = creaciones[:-1] if len(creaciones) >= 2 else []
                # Fallos del turno se apuntan al acabar, salvo un corte (`_apuntar_el_paso`).
                fallos_del_turno: list = []
                # Del viaje de un juego solo van los pasos «En cola:». Lo que falló antes o quedó
                # tras el corte no se da por hecho, aunque el viaje salga.
                en_cola: list = []
                # Se lee tras cada acción (`Escritorio.motivo_suyo`).
                esc.motivo_suyo = ""
                # En un juego, la cadena entera va en una sola orden a la PC
                # (`Escritorio.enviar_lo_juntado`), enviada al acabar.
                juntar = not mal and ojos != "cada_paso" and not entre and self._de_un_viaje(esc, acciones)
                esc._juntando = [] if juntar else None
                # Una tanda de botones va en un solo viaje (`_tanda_de_botones`).
                # Con la PC bloqueada se hace paso a paso.
                tanda = (None if (juntar or mal or ojos == "cada_paso" or entre)
                         else await self._tanda_de_botones(esc, acciones, vistos, viejos))
                if tanda and await esc.bloqueada():
                    tanda = None
                if tanda:
                    ok, hechos_de_la_tanda, hecho_ahora = await self._pulsar_la_tanda(esc, turno, tanda, dichos)
                    self._apuntar_el_paso(esc, turno, "CLICK", {}, None, f"{len(tanda)} botones seguidos", ok,
                                          str(dichos[-1])[2:] if dichos else "", firma, fallos_del_turno)
                    # Sin respuesta (None) no se sabe cuántos botones se pulsaron: no se dan por
                    # pulsados ni por no pulsados. `ejecutadas` decide si se mira `_que_cambio`.
                    ejecutadas = (len(acciones) if ok or hechos_de_la_tanda is None
                                  else min(len(acciones), hechos_de_la_tanda + 1))
                    orden_ultima, dicho_ultimo, datos_ultimos = "CLICK", dichos[-1], acciones[-1][1]
                if mal:
                    i_mal, orden_mal, datos_mal, motivo_mal = mal
                    rechazo = (f"No hice nada de esta cadena: su acción {i_mal + 1} de {len(acciones)} ({orden_mal}) está mal "
                               f"formada: {motivo_mal} Para no dejarla a medias no se ejecutó ninguna: corrígela y mándala "
                               f"entera otra vez.")
                    console.print(f"   [red]✖ {escape(rechazo[:400])}[/]")
                    self._tarjeta("No hizo la cadena: una acción venía mal formada", rechazo, True, tipo="aviso",
                                  frase=self._voy_a)
                    self.bitacora.append((turno, orden_mal, "", "✖ " + " ".join(rechazo.split())[:260]))
                    dichos.append("✖ " + rechazo)
                    self._apuntar_el_paso(esc, turno, orden_mal, datos_mal, None, "", False, motivo_mal, firma,
                                          fallos_del_turno)
                    ok = False
                for i, (orden, datos) in enumerate([] if (tanda or mal) else acciones):
                    if i and orden not in tool_schemas.ENCADENABLES:
                        dichos.append(f"({orden} no se puede encadenar: va en su propio turno)")
                        break
                    numero = str(datos.get("target") or datos.get("target_id") or "").strip().lstrip("[#").rstrip("]")
                    datos = dict(datos, target=numero or datos.get("target"))
                    dato, perdido = None, ""
                    if numero and orden in _SE_VIGILAN + ("KEY", "SCROLL", "DRAG", "DROP_FILE"):
                        # Se resuelve por número (el mismo elemento aunque la ventana se relea) o
                        # por nombre, con las manos encendidas o si el nombre exacto es único.
                        numero, dato, perdido = await self._resolver(esc, numero, vistos, viejos)
                        datos = dict(datos, target=numero)
                    # El destino de un drag (`to_target`) se vuelve a buscar antes de soltar; si se
                    # pierde, se corta. Con `to_window` se busca en esa ventana.
                    destino = str(datos.get("to_target") or "").strip().lstrip("[#").rstrip("]")
                    if not perdido and destino and orden == "DRAG" and not str(datos.get("to_window") or "").strip():
                        destino, _dato_d, perdido = await self._resolver(esc, destino, vistos, viejos)
                        datos = dict(datos, to_target=destino)
                    if perdido:
                        console.print(f"   [red]✖ {escape(perdido[:300])}[/]")
                        self.bitacora.append((turno, orden, "", "✖ " + " ".join(perdido.split())[:260]))
                        dichos.append("✖ " + perdido)
                        ok = False
                        break
                    elemento = (f"«{dato['n'][:44]}»" if dato and dato.get("n") else (dato or {}).get("rol") or "")
                    if orden in _NECESITAN_LA_PC_ABIERTA and await esc.bloqueada():
                        # Con la PC bloqueada no llega ni un clic ni una tecla: no se hace, y se
                        # avisa.
                        aviso = ("Su PC está BLOQUEADA (en la pantalla de bloqueo de Windows): puedo mirar sus ventanas y "
                                 "hacer capturas, pero lo que pulse o escriba no le llega a ningún programa, así que no se "
                                 "hizo. No lo intentes por otro camino: termina con DONE diciéndolo, para que la "
                                 "desbloquee y te lo vuelva a pedir.")
                        console.print(f"   [red]✖ {escape(aviso[:300])}[/]")
                        self._tarjeta("Su PC está bloqueada: no se pudo pulsar ni escribir", aviso, True, tipo="aviso",
                                      frase=self._voy_a)
                        self.bitacora.append((turno, orden, elemento, "✖ no se hizo: su PC está bloqueada"))
                        dichos.append("✖ " + aviso)
                        self._bloqueos += 1
                        ok = False
                        break
                    repetido = self._ya_enviado(esc, orden, datos)
                    if repetido:
                        console.print(f"   [red]✖ {escape(repetido[:400])}[/]")
                        self._tarjeta("No se repitió un mensaje ya enviado", repetido, True, tipo="aviso",
                                      frase=self._voy_a)
                        self.bitacora.append((turno, orden, elemento, "✖ no se escribió: ya se había enviado"))
                        break
                    ventana_antes = (esc.ventana or {}).get("id")
                    # Antes de actuar se mira si la acción crea o cambia algo a la vista fuera de
                    # Office, porque después la ventana puede ser otra.
                    obra = self._es_obra(esc, orden, datos)
                    # La primera creación cierra la pregunta del sitio de trabajo, también por
                    # coordenadas en una ventana que se maneja por lo que se ve.
                    crea = obra or self._es_obra(esc, orden, datos, se_ve=True)
                    foto_antes = self._foto_de_ahora_de(esc) if i in creaciones and len(creaciones) >= 2 else ""
                    # Entre acciones seguidas no se relee ni fotografía una ventana manejada por lo
                    # que se ve, que sigue cambiando; se mira al acabar.
                    esc.sin_mirar = i + 1 < len(acciones) and acciones[i + 1][0] in tool_schemas.ENCADENABLES
                    esc.mirar_tras_el_paso = i in entre
                    # Si la paran mientras esto viaja hacia la PC, el aviso dice que pudo llegar a hacerse.
                    self._en_vuelo = self._describir(esc, orden, datos, elemento)
                    # Mientras se hace, la frase es lo que dijo que iba a hacer (`voy_a`) o la
                    # acción en gerundio. Una cadena en un viaje se anuncia una vez.
                    if not juntar or i == 0:
                        try:
                            en_curso = self._voy_a or self._etiqueta(esc, orden, datos, True, elemento, en_curso=True)
                        except Exception:
                            en_curso = self._voy_a
                        self._cabecera_viva(turno, en_curso, en_curso=True)
                    # Indica si el usuario usó ratón y teclado de verdad: lo dice el reloj del
                    # último uso (`_ultimo_fisico`).
                    fisico_antes = getattr(esc, "_ultimo_fisico", 0.0)
                    # Cuenta los envíos desde esta acción, no desde antes de la cadena: con dos
                    # TYPE seguidos, el primero no cierra la misión como «completa».
                    enviados_antes, capturas_antes = len(self._enviados), len(esc.capturas or [])
                    esc.motivo_suyo = ""  # motivo de esta acción, no el de la anterior
                    try:
                        esc.narracion = self._frase_de_la_flecha(esc, orden, datos, elemento)
                        ok, dicho = await self._ejecutar(esc, orden, datos)
                    except Exception as e:
                        ok, dicho = False, f"La acción falló por dentro ({type(e).__name__}: {e}). Prueba otro camino."
                    finally:
                        esc.sin_mirar = esc.mirar_tras_el_paso = False
                        esc.narracion = ""
                    if ok and crea:
                        self._sitio_hecho = True
                    # Si la acción no creó nada, se indica (`_mirado_tras_crear`). Con otra
                    # creación detrás (`entre`), la cadena se corta aquí.
                    nada_creado = False
                    if ok and foto_antes and not str(dicho).startswith("En cola:"):
                        dicho, nada_creado = await self._mirado_tras_crear(esc, foto_antes, dicho, orden, datos)
                        nada_creado = nada_creado and i in entre
                    # Una ventana de otro programa que la acción abrió sin pretenderlo (ver
                    # `Escritorio.lo_abierto_sin_querer`) va en el resultado y corta la cadena.
                    sin_querer = ""
                    abierto = getattr(esc, "lo_abierto_sin_querer", None)
                    if callable(abierto):
                        try:
                            sin_querer = abierto(orden, self._al_hacer(orden, datos, elemento))
                        except Exception:
                            sin_querer = ""
                    if sin_querer:
                        dicho = f"{dicho} {sin_querer}"
                    self._en_vuelo, orden_ultima, dicho_ultimo, datos_ultimos = "", orden, dicho, datos
                    ejecutadas += 1
                    if ok and orden == "OFFICE" and _office_cambia_el_documento(datos):
                        # Un documento que cambió (también al cargar datos con `celdas`) pide la
                        # captura final.
                        self._cambio_a_la_vista = True
                    elif ok and orden == "PASTE":
                        # Pegar cambia lo que se ve, también unas celdas: pide la captura final.
                        self._cambio_a_la_vista = True
                    elif not ok and orden == "OFFICE" and _LO_ANTERIOR_HECHO in str(dicho):
                        # Si una OFFICE falla a mitad, lo que salió antes cuenta como hecho
                        # (`_algo_salio`). Si el documento cambió (`office_cambio`), pide captura
                        # final.
                        self._office_a_medias = True
                        if getattr(esc, "office_cambio", False) is True:
                            self._cambio_a_la_vista = True
                    if orden == "SCREENSHOT" and ok and len(esc.capturas or []) > capturas_antes:
                        # Guarda el turno de la última captura: si al final ya no es el que quedó,
                        # se dice (`_parte`). Solo cuenta si la acción tomó captura; un zoom no.
                        self._ultima_captura = (esc.capturas[-1], turno)
                    fisico = getattr(esc, "_ultimo_fisico", 0.0) != fisico_antes
                    self._fotos_del_documento_al_chat(esc, turno)
                    envio = getattr(esc, "ultimo_envio", None)
                    if envio:
                        # Los envíos se cuentan por lo que el sistema vio salir, no por lo que dice
                        # el modelo (`_ya_enviado`).
                        esc.ultimo_envio = None
                        self._enviados.append((envio[0], envio[1], turno))
                    console.print(f"   {'[green]✔' if ok else '[red]✖'} {escape(str(dicho)[:400])}[/]")
                    if not str(dicho).startswith("En cola:"):
                        linea = self._etiqueta(esc, orden, datos, ok, elemento)
                        if not (orden == "IMAGE" and getattr(self, "_bloque_de_imagen", False)):
                            # Una IMAGE ya tiene su bloque en la tarjeta, cerrado con lo que salió (`_imagen`).
                            self._tarjeta(linea, str(dicho), not ok, tipo=_tipo_de_accion(orden, fisico), frase=self._voy_a)
                        hecho_ahora = linea
                    self.bitacora.append((turno, orden, (elemento or str(datos.get("value") or "")[:50]),
                                          ("✔ " if ok else "✖ ") + " ".join(str(dicho).split())[:260]))
                    dichos.append(("✔ " if ok else "✖ ") + str(dicho))
                    # Al DONE, el revisor juzga lo que crea a la vista (`_criticar_el_lienzo`) y
                    # pide captura final. Cada paso anota si falló o se rehízo bien.
                    if str(dicho).startswith("En cola:"):
                        # En cola (un solo viaje): cuenta como hecha al acabar el viaje, solo si
                        # sale.
                        en_cola.append((orden, datos, ok and obra))
                    else:
                        if ok and obra:
                            self._obra_a_la_vista = self._cambio_a_la_vista = True
                            self._apuntar_el_lienzo(esc)
                        self._apuntar_el_paso(esc, turno, orden, datos, dato, elemento, ok, dicho, firma, fallos_del_turno)
                    cambio = (esc.ventana or {}).get("id") != ventana_antes
                    if not ok or sin_querer or nada_creado or (cambio and not self._sigue_por_nombre(acciones[i + 1:])):
                        if not ok and str(getattr(esc, "motivo_suyo", "") or "") in _POR_SU_TECLADO:
                            # Si la persona usa la PC, lo que queda sin hacer se deja dicho para
                            # seguir cuando pare (`ventanas.ESPERAR_SU_PAUSA`).
                            dichos.append(f"(Él está usando la PC: la cadena se cortó aquí. Quedó sin hacer: "
                                          f"{self._lo_que_quedo(acciones[i:], vistos)}. Hazlo cuando pare, sin repetir lo que "
                                          f"ya salió.)")
                        elif i + 1 < len(acciones):
                            dichos.append("(la cadena se cortó aquí: el resto no se ejecutó)" if not ok else
                                          "(la cadena se cortó aquí: se abrió una ventana de otro programa; mira antes de "
                                          "seguir, el resto no se ejecutó)" if sin_querer else
                                          "(la cadena se cortó aquí: la foto no cambió tras crear; mira antes de seguir, "
                                          "el resto no se ejecutó)" if nada_creado else
                                          "(la cadena se cortó aquí: se abrió otra ventana y lo que seguía iba por un "
                                          "número o un punto de la lista de antes, que allí no valen)")
                        break
                    if cambio:
                        # Si el paso abre otra ventana (menú, diálogo), lo que queda se busca por
                        # nombre: los números de la lista anterior ya no valen.
                        vistos, viejos = {}, []
                if juntar and esc._juntando:
                    fisico_antes = getattr(esc, "_ultimo_fisico", 0.0)
                    esc.motivo_suyo = ""
                    try:
                        # Sin `voy_a` (lo escribe el modelo), la flecha muestra lo que hace el
                        # sistema.
                        esc.narracion = frase_en_curso(f"Haciendo {len(esc._juntando)} acciones seguidas")
                        ok_v, dicho_v = await esc.enviar_lo_juntado()
                    except Exception as e:
                        ok_v, dicho_v = False, f"La cadena falló por dentro ({type(e).__name__}: {e}). Prueba otro camino."
                    finally:
                        esc.narracion = ""
                    abierto = getattr(esc, "lo_abierto_sin_querer", None)
                    sin_querer = abierto("CADENA") if callable(abierto) else ""
                    if sin_querer:
                        dicho_v = f"{dicho_v} {sin_querer}"
                    console.print(f"   {'[green]✔' if ok_v else '[red]✖'} {escape(str(dicho_v)[:400])}[/]")
                    hecho_ahora = f"{'Hizo' if ok_v else 'No pudo hacer'} la cadena en {esc._programa()}"
                    self._tarjeta(hecho_ahora, str(dicho_v), not ok_v,
                                  tipo=_tipo_de_accion("CADENA", getattr(esc, "_ultimo_fisico", 0.0) != fisico_antes),
                                  frase=self._voy_a)
                    self.bitacora.append((turno, "CADENA", "", ("✔ " if ok_v else "✖ ") + " ".join(str(dicho_v).split())[:260]))
                    dichos.append(("✔ " if ok_v else "✖ ") + str(dicho_v))
                    ok = ok and ok_v
                    # Si el viaje sale, `en_cola` rehace lo fallido antes en la ventana; si no,
                    # cuenta como paso fallido. Solo cuentan los pasos ejecutados.
                    if ok_v:
                        for orden_v, datos_v, obra_v in en_cola:
                            if obra_v:
                                self._obra_a_la_vista = self._cambio_a_la_vista = True
                                self._apuntar_el_lienzo(esc)
                            self._apuntar_el_paso(esc, turno, orden_v, datos_v, None, "", True, dicho_v, firma, [])
                        self._apuntar_el_paso(esc, turno, "CADENA", {}, None, "", True, dicho_v, firma, [])
                    else:
                        self._apuntar_el_paso(esc, turno, "CADENA", {}, None, "", False, dicho_v, firma, fallos_del_turno,
                                              en_el_viaje=[o for o, _d, _obra in en_cola])
                esc._juntando = None
                esc.ojos = ""  # lo pedido para una cadena no vale para la siguiente
                # Una ventana en uso se presta a las acciones del turno y se devuelve al acabar la
                # cadena, también si esta se cortó.
                acabar = getattr(esc, "acabar_la_cadena", None)
                if acabar is not None:
                    try:
                        await acabar()
                    except Exception:
                        pass
                if repetido:
                    resultado = repetido
                    self._fijar_desenlace("se paró para no enviar otra vez un mensaje que ya había salido")
                    break
                if hecho_ahora:
                    # Guarda lo último hecho, en pasado, hasta que vuelva a pensar.
                    self._ultimo_hecho = hecho_ahora
                    self._cabecera_viva(turno, hecho_ahora)
                # Un corte del túnel no es acción fallida: se espera a que la PC vuelva, sin llamar
                # al modelo ni contar en `MAX_SIN_EFECTO`.
                por_la_pc = False
                # También cuenta como corte si la PC ya está en línea al fallar, o si el transporte
                # vio perderse el viaje (`transporte.ultimo_corte`).
                suyo = getattr(getattr(getattr(esc, "t", None), "nodo", None), "node_id", None)
                cortada = (not ok and suyo is not None
                           and transporte.ultimo_corte(suyo) >= inicio_accion)
                en_linea = ok or self._pc_en_linea()
                if any(str(x).startswith("✔") for x in dichos):
                    cortes_seguidos = 0
                if not ok and en_linea and cortada:
                    cortes_seguidos += 1
                    # Tope: pasados CORTES_SEGUIDOS_SIN_CONTAR cortes seguidos, el turno vuelve a
                    # contar y entonces cuentan también los que se perdonaron.
                    por_la_pc = cortes_seguidos <= CORTES_SEGUIDOS_SIN_CONTAR
                    if cortes_seguidos == CORTES_SEGUIDOS_SIN_CONTAR + 1 and comando not in _NO_CUENTAN:
                        sin_efecto += CORTES_SEGUIDOS_SIN_CONTAR
                    lo_dicho = "\n".join(str(x) for x in dichos)
                    if "NO se lanzó" in lo_dicho:
                        # Si la orden no llegó a lanzarse, nada cambió: el mensaje pide repetirla.
                        segundos = re.search(r"dentro de (\d+) s", lo_dicho)
                        dichos.append("⚠️ Se cortó la conexión con su PC antes de lanzar esta acción: NO se hizo (nada "
                                      "cambió por ella). Repítela tras "
                                      + (f"un WAIT de {segundos.group(1)} segundos." if segundos else
                                         "un WAIT de unos segundos."))
                    else:
                        releida = False
                        try:
                            if getattr(esc, "ventana", None):
                                releida, _leido = await esc.ver()
                                if releida and getattr(esc, "visual", False) and not esc._captura_para_el_modelo:
                                    await esc._mirar_si_toca()
                        except Exception:
                            releida = False
                        dichos.append("⚠️ Se cortó la conexión con su PC a mitad de esta acción y se rehízo al momento: "
                                      "puede que no llegara a hacerse (o que sí). "
                                      + ("La ventana está releída abajo: mira cómo está antes de repetir nada." if releida
                                         else "Todavía no se pudo releer la ventana: WAIT unos segundos y mírala antes de "
                                              "repetir nada."))
                if not ok and not en_linea:
                    volvio, tardo, porque = await self._esperar_a_la_pc(esc, target, turno)
                    if not volvio:
                        # Usa el nombre de esa PC si no es la principal; si lo es, el texto de
                        # siempre.
                        con_cual = self._nombre_de_la_pc(getattr(getattr(esc, "t", None), "nodo", None))
                        resultado = (f"⚠️ Se perdió la conexión con {con_cual} a mitad de la misión y {porque}: lo dejé ahí. "
                                     f"Lo último que pasó: " + " ".join("\n".join(dichos).split())[:420])
                        self._fijar_desenlace(f"se perdió la conexión con {con_cual} y {porque}")
                        break
                    por_la_pc = True
                    dichos.append(f"⚠️ Se cortó la conexión con su PC a mitad de esta acción y volvió a los {tardo:.0f} "
                                  f"s: puede que no llegara a hacerse. La ventana está releída abajo: mira cómo está "
                                  f"antes de repetir nada.")
                # Apunta los fallos, salvo los cortes del túnel (`_fallos_sin_contar`).
                # Con fallo en el turno, el siguiente mira tras cada paso (`ojos`).
                if not por_la_pc:
                    self._fallos_del_trabajo = (list(getattr(self, "_fallos_del_trabajo", None) or [])
                                                + fallos_del_turno)[-30:]
                self._fallo_en_el_turno = any(str(x).startswith("✖") for x in dichos)
                try:
                    await esc.ponerse_al_dia()
                except Exception:
                    pass
                try:
                    self._cambio = await self._que_cambio(esc, acciones[:ejecutadas], vista_del_turno, ventana_del_turno,
                                                          foto_del_turno, con_elementos)
                except Exception:
                    self._cambio = ""
                # Modo diseño: la foto tras un cambio visible no gasta turno
                # (`Escritorio.mirar_si_hace_falta`).
                self._modo_diseno(esc)
                if getattr(esc, "_mirar_al_acabar", False):
                    self._cambio_a_la_vista = True
                    # Si el cambio fue fuera de Office, apunta a la ventana del lienzo que juzga el
                    # revisor.
                    self._apuntar_el_lienzo(esc)
                try:
                    nota_de_la_mirada = await esc.mirar_si_hace_falta()
                except Exception:
                    nota_de_la_mirada = ""
                if nota_de_la_mirada:
                    dichos.append(nota_de_la_mirada)
                if not por_la_pc:
                    otra_vez = self._apuntar_el_intento(firma, ok, dichos, huella)
                    if otra_vez:
                        dichos.append(otra_vez)
                    # Avanza si cambia la ventana y no hay fallos repetidos; un corte no cuenta.
                    # Sin lista propia, la foto incluye lo que se mueve solo: no es avance.
                    self._marcha[turno] = (any(str(x).startswith("✔") for x in dichos)
                                           and _hubo_cambio(self._cambio, contar_la_foto=not self._solo_la_foto(esc)),
                                           bool(otra_vez))
                ultimo = "\n".join(dichos)
                self._anotar_lo_leido(ultimo)  # Anota la respuesta: `y_termina` cierra sin otro `_estado`.
                if comando == "WINDOWS":
                    ultimo = "Tienes las ventanas abiertas abajo."
                    ventanas = dichos[0].split("\n", 1)[-1] if dichos else ""
                # Cierra sin otro turno con `y_termina` y una prueba del sistema
                # (`_lo_comprobo_el_sistema`), si la cadena se ejecutó entera.
                y_termina = " ".join(str(d.get("y_termina") or "").split())
                prueba = (self._lo_comprobo_el_sistema(esc, orden_ultima, enviados_antes, capturas_antes,
                                                       dicho=dicho_ultimo, datos=datos_ultimos)
                          if (y_termina and ok and not repetido and not por_la_pc and ejecutadas == len(acciones))
                          else "")
                if prueba:
                    otra = await self._cerrar(esc, turno, dict(d, comando="DONE", value=y_termina),
                                              turno_extra=turno < self._tope - 1)
                    if otra is None:
                        self._cierre_del_sistema = prueba
                        if orden_ultima == "SCREENSHOT" and esc.capturas:
                            # Es la foto final, la que mira Atlas en su síntesis; el modelo no la
                            # ve.
                            self._final_tomada = str(esc.capturas[-1])
                        self.bitacora.append((turno, "DONE", "(en el mismo turno)",
                                              f"✔ lo cerró el sistema: {prueba}. {y_termina}"[:200]))
                        console.print(f"   [green]✔ Cerrada en el mismo turno: el sistema {escape(prueba)}.[/]")
                        resultado, entregar = self._resultado_del_cierre, self._entregar
                        break
                    ultimo += "\n\n" + otra
                if comando not in _NO_CUENTAN and not por_la_pc:
                    sin_efecto = 0 if any(str(x).startswith("✔") for x in dichos) else sin_efecto + 1
                    if sin_efecto >= MAX_SIN_EFECTO:
                        resultado = self._lo_dejo(sin_efecto, ultimo)
                        self._fijar_desenlace(f"{sin_efecto} intentos seguidos no hicieron nada")
                        break
                # Si un reinicio corta la misión, Atlas recibe por dónde iba.
                self._apuntar(tarea, esc, True)
                turno += 1
            else:
                if not directa:
                    resultado = (f"⚠️ Se acabaron los {self._tope} turnos sin terminar. Lo último que pasó: "
                                 + " ".join(str(ultimo).split())[:500])
                    self._fijar_desenlace(f"se acabaron sus {self._tope} turnos sin que terminara")
        except asyncio.CancelledError:
            cancelada = True
            resultado = resultado or "⏹️ La misión se detuvo antes de terminar."
            # Parada manual o sustituida por otra misión: no es un corte por reinicio.
            self._fijar_desenlace("la pararon antes de terminar")
            self._apuntar(tarea, esc, False, "⏹️ La pararon antes de terminar.")
            # La tarjeta deja de latir y pasa a rojo; aquí no se llega a `_parte`.
            self._cerrar_la_tarjeta("⏹️ La pararon antes de terminar.", min(turno, self._tope), estado="parado")
            raise
        finally:
            parada = None
            if not cancelada:
                # Foto final antes de soltar, que borra las capturas.
                # Una misión parada no se fotografía.
                try:
                    if self._final_tomada:
                        # La captura con que se cerró ya sirve como foto final y no se repite.
                        await self._foto_final(esc, ya=self._final_tomada)
                    else:
                        await self._foto_final(esc)
                except asyncio.CancelledError as e:
                    # Si paran durante la foto, no se sale sin soltar (foco, marco azul y
                    # capturas).
                    parada = e
                except Exception:
                    pass
            # Suelta aunque la paren mientras (`_soltar_aunque_la_paren`); la parada cuenta igual.
            if await self._soltar_aunque_la_paren(esc) and parada is None and not cancelada:
                parada = asyncio.CancelledError()
            self._progreso(None)
            if parada is not None:
                # Si la misión ya había terminado queda completa: lo parado fue el cierre.
                ya_estaba = (getattr(self, "desenlace", None) or ("", ""))[0] == "completa"
                if not ya_estaba:
                    self._fijar_desenlace("la pararon antes de terminar")
                dicho = ("⏹️ La pararon mientras cerraba: el trabajo ya estaba terminado." if ya_estaba
                         else "⏹️ La pararon antes de terminar.")
                self._apuntar(tarea, esc, False, dicho)
                self._cerrar_la_tarjeta(dicho, min(turno, self._tope), estado="parado")
                raise parada
        # La captura directa no gasta turnos del modelo.
        return self._parte(tarea, resultado, motivo, inicio, 0 if directa else min(turno, self._tope), esc, entregar)

    @staticmethod
    async def _soltar_aunque_la_paren(esc) -> bool:
        """Suelta `esc.soltar()` con plazo propio, aunque la misión se esté parando.

        Se protege con `shield` para que una cancelación repetida no lo corte a medias. Devuelve
        si llegó alguna cancelación mientras.
        """
        trabajo = asyncio.ensure_future(asyncio.wait_for(esc.soltar(), timeout=12.0))
        la_pararon = False
        while not trabajo.done():
            try:
                await asyncio.shield(trabajo)
            except asyncio.CancelledError:
                la_pararon = True
            except Exception:
                break
        if trabajo.done() and not trabajo.cancelled():
            trabajo.exception()  # Lee la excepción: asyncio avisa si queda sin leer.
        return la_pararon

    def _lista_estable(self, todos: list) -> list:
        """Fija los pasos con la primera versión; después solo cambia su estado.

        Un paso terminado no vuelve atrás; los pasos nuevos se añaden al final.
        """
        import difflib
        import unicodedata

        def llano(texto):
            texto = unicodedata.normalize("NFD", str(texto or "").lower())
            return "".join(c for c in texto if c.isalnum())

        nuevos = [dict(p) for p in todos if isinstance(p, dict) and str(p.get("content") or "").strip()]
        if not self._pasos:
            self._pasos = nuevos[:12]
            return [dict(p) for p in self._pasos]
        def poner(cual, paso):
            if self._pasos[cual].get("status") != "completed":
                self._pasos[cual]["status"] = paso.get("status") or self._pasos[cual].get("status")

        libres, sueltos = list(range(len(self._pasos))), []
        for paso in nuevos:
            clave = llano(paso.get("content"))
            cual = next((k for k in libres if llano(self._pasos[k].get("content")) == clave), None)
            if cual is None:
                parecido = [(difflib.SequenceMatcher(None, clave, llano(self._pasos[k].get("content"))).ratio(), k)
                            for k in libres]
                mejor = max(parecido, default=(0.0, None))
                cual = mejor[1] if mejor[0] >= 0.6 else None
            if cual is None:
                sueltos.append(paso)
                continue
            libres.remove(cual)
            poner(cual, paso)
        for paso in sueltos:
            if libres:
                poner(libres.pop(0), paso)  # Mismo paso con otras palabras: va al siguiente sin casar.
            elif len(self._pasos) < 12:
                self._pasos.append(paso)
        return [dict(p) for p in self._pasos]

    def _progreso(self, turno: Optional[int], ahora: str = "") -> None:
        """La tarjeta de la tarea en el panel: por dónde va y, debajo, qué hace ahora."""
        try:
            from core.tareas import tarea_actual
            gui = self.gui
            tarjeta = tarea_actual.get() or (getattr(gui, "current_task_id", None) if gui else None)
            if gui and tarjeta and turno is not None:
                # Avance sobre los pasos apuntados; sin ellos vale −1 («no se sabe»). No usa el
                # número de turno: daría un porcentaje sin base.
                hechos = sum(1 for p in self._pasos if p.get("status") == "completed")
                avance = int(95 * hechos / len(self._pasos)) if self._pasos else -1
                gui.update_task_signal.emit(tarjeta, avance, "running", "ESCRITORIO DE LA PC",
                                            self._lo_que_hace(turno, ahora))
        except Exception:
            pass

    def _lo_que_hace(self, turno: int, ahora: str = "") -> str:
        """Subtítulo de la tarjeta de la tarea, p. ej. «Word · Escribo el título · turno 3/24»."""
        cuando = self._quedan() if self._minutos else f"turno {turno}/{getattr(self, '_tope', 0) or MAX_TURNOS}"
        return " · ".join(x for x in (self._programa_de_ahora(), _corto(ahora, 90), cuando) if x)

    @staticmethod
    def _lo_del_aviso(esc) -> str:
        """Resume el aviso de la pantalla antes de usar el ratón. Solo lo que contestó el ayudante
        (`esc.avisos`); cadena vacía si no hay nada.
        """
        avisos = [a for a in (getattr(esc, "avisos", None) or []) if isinstance(a, (tuple, list)) and len(a) == 3]
        vistos = [a for a in avisos if a[1] in ("dado", "aviso_cancelado", "esta_usandola")]
        trozos = []
        if vistos:
            segundos = f"{round(sum(int(a[2] or 0) for a in vistos) / 1000.0, 1):g}".replace(".", ",")
            veces = "una vez" if len(vistos) == 1 else f"{len(vistos)} veces"
            trozos.append(f"le avisé {veces} antes de usar su ratón y su teclado (esperé {segundos} s)")
        por_que = {"aviso_cancelado": "en {} pulsó «Ahora no» y no se hizo",
                   "esta_usandola": "en {} siguió usando su ratón o su teclado durante el aviso y no se hizo",
                   "pantalla_completa": "en {} no se hizo: él tenía algo a pantalla completa"}
        for programa, motivo, _ms in avisos:
            frase = por_que.get(motivo, "").format(programa)
            if frase and frase not in trozos:
                trozos.append(frase)
        return "; ".join(trozos)

    def _parte(self, tarea: str, resultado: str, motivo: str, inicio: float, turnos: int, esc: Optional[Escritorio],
               entregar: bool = False) -> Tuple[str, str]:
        """Arma el parte para Atlas con sus líneas fijas (estado, SIN VERIFICAR, foto final,
        ficheros).

        Con `entregar_archivos` devuelve también esos ficheros como entregable. Lee `esc` con
        getattr.
        """
        total = time.time() - inicio
        console.print(Panel(
            f"⏳ [bold]Tiempo:[/bold] {total:.1f} s\n🔄 [bold]Turnos:[/bold] {(f'{turnos} (por tiempo: {self._minutos:g} min)' if self._minutos else f'{turnos}/{self._tope}')}\n"
            f"🪙 [bold]Tokens:[/bold] {self.tokens:,}" + (f"\n✋ [bold]Manos (jev):[/bold] {self.manos}" if self.manos else ""),
            title="[bold magenta]📊 Misión de escritorio[/bold magenta]",
            border_style="magenta", expand=False))
        done = getattr(self, "_done", None) or {}
        estado = (getattr(self, "desenlace", None) or ("", ""))[0]
        lineas = [f" - {resultado}"]
        if motivo:
            lineas.append(f" - Se hizo en: {motivo}.")
        llevado = AgenteDeEscritorio._lo_llevado(self)
        if llevado:
            lineas.append(f" - Ficheros que le pasaste: {llevado}")
        if estado:
            lineas.append(f" - Estado: {self._desenlace_en_texto()}")
            if estado != "completa":
                lineas.append(f" - Falta: {self._lo_que_falta()}")
        if getattr(self, "_cierre_del_sistema", ""):
            # Cierre por el sistema con `y_termina` en el mismo turno de la última acción.
            # El resumen se escribió antes de ver el resultado, así que va la prueba.
            lineas.append(f" - Cerró en el mismo turno de su última acción, sin otro turno del modelo: el sistema "
                          f"{self._cierre_del_sistema}.")
        if getattr(self, "_captura_directa", ""):
            lineas.append(" - Captura directa: el sistema eligió su ventana y la fotografió al empezar, sin leerla ni "
                          "turnos del modelo (lo pidió Atlas con `captura`).")
        sin_comprobar = _de_verdad(done.get("sin_comprobar"))
        if sin_comprobar:
            lineas.append(f" - SIN VERIFICAR: {sin_comprobar}")
        documento = self._documento_al_terminar(esc)
        if documento:
            lineas.append(f" - Documento al terminar: {documento}")
        lineas.append(f" - Duró: {self._duro(inicio, turnos)}")
        if esc is not None and esc.ventana:
            lineas.append(f" - Ventana al terminar: {esc.ventana.get('app') or ''} «{esc.ventana.get('titulo') or ''}»"
                          + (f" (mostrando «{esc.ventana['pagina']}»)" if esc.ventana.get("pagina") else "") + ".")
        if esc is not None and getattr(esc, "ultima_prueba", ""):
            # Lo visto tras el último texto enviado; Atlas lo contrasta con el agente.
            lineas.append(f" - Último texto enviado: {esc.ultima_prueba}")
        if self._enviados:
            # Lo que el sistema vio salir y dónde. Atlas cuenta esto, no lo que diga el modelo.
            lineas.append(" - Enviado (lo vio salir el sistema): " + "; ".join(
                f"«{_corto(texto)}» en {donde or 'la ventana'} (turno {n})" for texto, donde, n in self._enviados))
        if self._bloqueos:
            lineas.append(f" - Su PC estaba BLOQUEADA (en la pantalla de bloqueo de Windows): {self._bloqueos} "
                          "acción(es) que pedían pulsar o escribir no se hicieron. Que la desbloquee y lo vuelva a "
                          "pedir.")
        if esc is not None and getattr(esc, "con_el_delante", None):
            # En automático no se pregunta por el teclado; Atlas debe saber que se usó con la
            # persona delante y poder contárselo.
            lineas.append(" - Para esto usé su ratón y su teclado de verdad en " + ", ".join(esc.con_el_delante)
                          + " mientras él estaba usando la PC, sin preguntarle (está en automático): su ventana se puso "
                          "delante un instante cada vez.")
        en_su_pantalla = self._lo_del_aviso(esc)
        if en_su_pantalla:
            lineas.append(f" - En su pantalla: {en_su_pantalla}.")
        miradas = getattr(self, "miradas", None) or []
        if miradas:
            lineas.append(" - Lo que vio: " + "; ".join(f"en el turno {n}, «{texto}»"
                                                         for n, texto, _ruta in miradas[-MIRADAS_EN_EL_ESTADO:]))
        revision_visual = self._revision_visual_en_texto() if hasattr(self, "_revision_visual_en_texto") else ""
        if revision_visual:
            lineas.append(" - Revisión visual: " + revision_visual)
        if esc is not None and getattr(esc, "_ve", True) is False:
            lineas.append(" - Su modelo no mira imágenes: trabajó sin capturas, solo con la lista de cada ventana.")
        foto_final = getattr(self, "_final", None)
        if foto_final:
            # Foto final (`_foto_final`), vista por la síntesis; se entrega con `entregar` si Atlas
            # lo pide. Si no se tomó al terminar, se indica.
            lineas.append(f" - Foto final: {self._ruta_para_atlas(foto_final['ruta'])}" + (
                "" if foto_final.get("de_ahora") else
                f" (al terminar no se pudo tomar otra: es la última que vio, del turno {foto_final.get('turno') or '?'}, y "
                f"puede no enseñar lo último que hizo)"))
        imagenes = [i for i in (getattr(esc, "imagenes", None) or []) if isinstance(i, dict) and i.get("ruta_pc")]
        if imagenes:
            # Rutas de las imágenes creadas: en la PC del usuario y su copia local (para
            # `entregar`).
            lineas.append(" - Imágenes que creó: " + "; ".join(
                f"«{i.get('nombre')}» (en su PC: {i.get('ruta_pc')}"
                + (f"; aquí: {self._ruta_para_atlas(str(i.get('ruta_local')))}" if i.get("ruta_local") else "")
                + (f"; a partir de {i.get('base')}" if i.get("base") else "") + ")" for i in imagenes))
        guardados = [str(r).strip() for r in (getattr(esc, "guardados", None) or []) if str(r).strip()]
        if guardados:
            lineas.append(" - Ficheros que guardó en su PC: " + "; ".join(guardados))
        en_la_nube = [str(r).strip() for r in (getattr(esc, "guardados_en_la_nube", None) or []) if str(r).strip()]
        if en_la_nube:
            # Un documento de OneDrive o SharePoint con autoguardado devuelve una dirección, no una
            # ruta local, y no se puede traer como fichero.
            lineas.append(" - Guardado en su nube (OneDrive o SharePoint), no en una carpeta de su PC: "
                          + "; ".join(en_la_nube) + ". Eso no se puede traer como fichero para mandárselo: lo tiene ahí.")
        fijo, mandada = "", False
        # `cuantas_capturas` (1 a 4) entrega las últimas pedidas con SCREENSHOT, sin repetir; sin
        # él, solo la última. `esc.capturas` solo tiene las pedidas.
        capturas = list(getattr(esc, "capturas", None) or []) if esc is not None else []
        cuantas = self._cuantas_capturas(done) if entregar else 1
        if cuantas > 1:
            nombres = [n for n in (self._guardar_captura(r, k) for k, r in
                                   enumerate(self._ultimas_sin_repetir(capturas, cuantas), 1)) if n]
        else:
            nombres = [n for n in (self._guardar_captura(capturas[-1]),) if n] if capturas else []
        nombre = nombres[-1] if nombres else ""
        # Con `archivos` se entregan solo los ficheros nombrados, por nombre o ruta.
        # `entregar_archivos` sin `archivos` entrega todo lo guardado.
        archivos = done.get("archivos")
        archivos = [str(x).strip() for x in (archivos if isinstance(archivos, (list, tuple)) else [archivos])
                    if x is not None and str(x).strip()]
        pidio_ficheros = done.get("entregar_archivos")
        pidio_ficheros = bool(archivos) or (bool(pidio_ficheros)
                                            and str(pidio_ficheros).strip().lower() not in ("false", "no", "0"))
        ficheros = (self._ficheros_que_pidio(guardados, archivos or done.get("entregar_archivos"))
                    if pidio_ficheros else [])
        if pidio_ficheros and not ficheros:
            lineas.append(" - Ficheros pedidos: " + (
                "lo que guardó está en su nube, no en su PC (ver arriba), así que no hay fichero que mandarle."
                if en_la_nube and not guardados else
                "en esta misión no guardó ninguno de los que pidió, así que no hay nada que mandarle."))
        if ficheros:
            fijo, mandada, sin_mandar, sin_preparar = self._entregable_de_lo_guardado(
                esc, ficheros, nombres if entregar else [])
            if sin_mandar:
                lineas.append(" - No van con lo que se le manda (su ruta lleva una coma, que el parte no admite): "
                              + "; ".join(sin_mandar) + ". Si los quiere, que los pida aparte.")
            if sin_preparar:
                lineas.append(" - No se pudieron preparar para mandárselos (no están en esta máquina o no se pudieron "
                              "copiar): " + "; ".join(sin_preparar) + ".")
        if nombres and entregar and not fijo:
            # Campos fijos del entregable, como los que declara el Agente OS.
            # `core/entrega` los lee y manda hasta cuatro sueltos.
            fijo, mandada = (f" - Workspace: escritorio\n - Archivos escritos: {len(nombres)}\n"
                             f" - Entregable: {', '.join(nombres)}\n"), True
        if cuantas > 1 and nombres and mandada:
            lineas.append(f" - Tomó {len(nombres)} captura{'s' if len(nombres) != 1 else ''} y se le manda"
                          f"{'n juntas' if len(nombres) != 1 else ''}" + (
                              "" if len(nombres) >= cuantas else
                              f" (pidió {cuantas}, pero solo había {len(nombres)} distinta{'s' if len(nombres) != 1 else ''})")
                          + ".")
        if len(nombres) > 1 and not mandada and entregar:
            # Con ficheros de la PC traídos por el Sentinel, las capturas locales no van con ellos.
            lineas.append(f" - Tomó {len(nombres)} capturas (quedaron guardadas como "
                          + ", ".join(f"escritorio/{n}" for n in nombres) + "); no van con los ficheros de su PC. Si "
                          "las quiere, se le mandan con `entregar` y esas rutas.")
        elif nombre and not mandada and entregar:
            lineas.append(f" - Tomó una captura (quedó guardada como escritorio/{nombre}); no va con los ficheros "
                          f"de su PC. Si la quiere, se le manda con `entregar` y esa misma ruta.")
        elif nombre and not mandada:
            # `entregar` busca la captura en su carpeta: con solo el nombre, no la encuentra.
            lineas.append(f" - Tomó una captura (quedó guardada como escritorio/{nombre}); no se le mandó al usuario porque "
                          f"no la pidió. Si la pide después, se le manda con `entregar` y esa misma ruta.")
        if done.get("entregar_captura") and not nombre:
            lineas.append(" - Captura pedida: no se tomó ninguna, así que no se le mandó.")
        filas = [f"- Turno {t}: {c}{(' ' + o) if o else ''} → {r}" for t, c, o, r in self.bitacora]
        if len(filas) > 40:
            filas = filas[:5] + [f"- … ({len(filas) - 35} pasos más) …"] + filas[-30:]
        pasos = "\n".join(filas) or "- Sin pasos."
        titulo = tarea[:65] + "..." if len(tarea) > 65 else tarea
        parte = (f"📁 MEMORIA DE ESCRITORIO: {titulo}\n{'─' * 60}\n🎯 **OBJETIVO:** {tarea}\n✅ **RESULTADO FINAL:**\n"
                 + "\n".join(lineas) + "\n" + fijo + "HISTORIAL TÉCNICO (Pasos por Turno):\n" + pasos)
        console.print(Panel(escape(parte), title="Memoria de escritorio", border_style="green"))
        self._apuntar(tarea, esc, False, " ".join(str(resultado or "").split())[:600])
        if foto_final and foto_final.get("de_ahora"):
            # La foto final se muestra fuera de la tarjeta, como «Cómo quedó · al terminar», y la
            # tarjeta se cierra antes.
            self._cerrar_la_tarjeta(resultado, turnos)
            self._foto_al_chat(foto_final["ruta"], turnos, esc, ya=True,
                               rotulo="Cómo quedó", fuera=True, cuando="al terminar")
            return parte, resultado
        if foto_final:
            # Sin foto al terminar, se usa la última vista, con su rótulo real.
            if foto_final.get("origen") != getattr(self, "_vista_del_chat", ""):
                self._foto_al_chat(foto_final["ruta"], int(foto_final.get("turno") or turnos), esc, ya=True,
                                   rotulo="Última vista")
            self._cerrar_la_tarjeta(resultado, turnos)
            return parte, resultado
        # «Cómo quedó» solo si la captura sigue siendo el estado final (`_sigue_como_quedo`); si se
        # actuó después, es «Última vista · turno N».
        final = esc.capturas[-1] if (esc is not None and esc.capturas and not entregar) else ""
        como_quedo = bool(final) and self._sigue_como_quedo(esc, final)
        if final and not como_quedo:
            suya, de_cuando = self._ultima_captura
            self._foto_al_chat(final, de_cuando if suya == final and de_cuando else turnos, esc, ya=True,
                               rotulo="Última vista")
        # La tarjeta se cierra antes: «Cómo quedó» va después, fuera de ella.
        self._cerrar_la_tarjeta(resultado, turnos)
        if como_quedo:
            self._foto_al_chat(final, turnos, esc, ya=True, rotulo="Cómo quedó", fuera=True)
        return parte, resultado

    @staticmethod
    def _sigue_como_quedo(esc, ruta: str) -> bool:
        """Indica si la captura `ruta` sigue mostrando cómo quedó el escritorio: debe ser la vigente
        (`Escritorio.vigente`) y sin acciones, cambios de ventana ni lectura desde entonces. Ante
        la duda, False.
        """
        try:
            v = getattr(esc, "vigente", None)
            # Compara también la versión limpia: la que ve el modelo puede llevar números encima,
            # y la de `capturas` no.
            return bool(isinstance(v, dict) and ruta and (v.get("limpia") or v.get("ruta")) == ruta
                        and v.get("acciones") == getattr(esc, "acciones", None)
                        and v.get("ventana") == (getattr(esc, "ventana", None) or {}).get("id")
                        and v.get("huella") == hash(getattr(esc, "vista", "")))
        except Exception:
            return False

    @staticmethod
    def _ficheros_que_pidio(guardados: list, pedido) -> list:
        """Devuelve los ficheros guardados que el modelo pidió entregar.

        `pedido` es `true` para todos, o una lista de nombres o rutas que filtra. Solo cuentan
        los guardados que registró el sistema.
        """
        if not guardados or not pedido:
            return []
        si_no = str(pedido).strip().lower() if isinstance(pedido, (str, bool, int)) else ""
        if pedido is True or si_no in ("true", "si", "sí", "1"):
            return list(guardados)
        if si_no in ("false", "no", "0"):
            return []
        pedidos = pedido if isinstance(pedido, (list, tuple)) else [pedido]
        rutas = {str(x).strip().replace("/", "\\").lower() for x in pedidos if str(x).strip()}
        nombres = {re.split(r"[\\/]", r)[-1] for r in rutas}
        return [g for g in guardados
                if g.replace("/", "\\").lower() in rutas or re.split(r"[\\/]", g)[-1].lower() in nombres]

    def _entregable_de_lo_guardado(self, esc, ficheros: list, capturas=()) -> Tuple[str, bool, list, list]:
        """Prepara los campos de `core/entrega.entregable_del_parte` y devuelve `(campos, si van las
        capturas, los que no caben, los que no se pudieron preparar)`. Van tras « - Archivos
        escritos:».
        """
        capturas = [c for c in ([capturas] if isinstance(capturas, str) else list(capturas or [])) if c]
        caben = [f for f in ficheros if "," not in f]
        sin_mandar = [f for f in ficheros if "," in f]
        nodo = getattr(getattr(esc, "t", None), "nodo", None) if esc is not None else None
        if not caben:
            return "", False, sin_mandar, []
        if nodo is not None:
            primero = caben[0]
            corte = max(primero.rfind("\\"), primero.rfind("/"))
            carpeta = primero[:corte] if corte > 0 else primero
            campos = (f" - Archivos escritos: {len(caben)}\n - Workspace remoto: {carpeta}\n"
                      f" - Nodo remoto: {getattr(nodo, 'node_id', '')}\n - Entregable: {', '.join(caben)}\n")
            return campos, False, sin_mandar, []
        preparados = [(f, self._guardar_fichero(f)) for f in caben]
        nombres = [n for _f, n in preparados if n]
        sin_preparar = [f for f, n in preparados if not n]
        nombres.extend(capturas)
        if not nombres:
            return "", False, sin_mandar, sin_preparar
        return (f" - Workspace: escritorio\n - Archivos escritos: {len(nombres)}\n - Entregable: {', '.join(nombres)}\n",
                bool(capturas), sin_mandar, sin_preparar)

    @staticmethod
    def _guardar_fichero(ruta: str) -> str:
        """Guarda un fichero local en `workspace/escritorio/`, donde `core/entrega` puede enviarlo.

        Si ya existe otro con ese nombre, añade un número. Devuelve el nombre, o cadena vacía si
        falla.
        """
        try:
            from core.paths import app_root
            if not os.path.isfile(ruta):
                return ""
            carpeta = os.path.join(app_root(), "workspace", "escritorio")
            os.makedirs(carpeta, exist_ok=True)
            base, ext = os.path.splitext(os.path.basename(ruta))
            nombre, n = base + ext, 2
            while os.path.exists(os.path.join(carpeta, nombre)):
                nombre, n = f"{base}_{n}{ext}", n + 1
            shutil.copyfile(ruta, os.path.join(carpeta, nombre))
            return nombre
        except Exception:
            return ""

    @staticmethod
    def _guardar_captura(ruta: str, n: int = 0) -> str:
        """Guarda la captura en `workspace/escritorio/` y devuelve su nombre.

        Con `n` añade ese número al nombre («captura_…_2.png»), para que dos del mismo segundo no
        se pisen. Si ya existe, añade otro.
        """
        try:
            from core.paths import app_root
            carpeta = os.path.join(app_root(), "workspace", "escritorio")
            os.makedirs(carpeta, exist_ok=True)
            base = "captura_" + time.strftime("%Y%m%d_%H%M%S") + (f"_{int(n)}" if n else "")
            extension = os.path.splitext(ruta)[1].lower() or ".png"
            nombre, otro = base + extension, 2
            while os.path.exists(os.path.join(carpeta, nombre)):
                nombre, otro = f"{base}_{otro}{extension}", otro + 1
            shutil.copyfile(ruta, os.path.join(carpeta, nombre))
            return nombre
        except Exception:
            return ""

    @staticmethod
    def _cuantas_capturas(done: dict) -> int:
        """Lee `cuantas_capturas` del DONE, acotado de 1 a `TOPE_DE_CAPTURAS`. Devuelve 1 si falta o
        no es un número.
        """
        valor = (done or {}).get("cuantas_capturas")
        if isinstance(valor, bool):
            return 1
        try:
            n = int(float(str(valor).strip().replace(",", ".")))
        except (TypeError, ValueError, OverflowError):
            return 1
        return max(1, min(TOPE_DE_CAPTURAS, n))

    @staticmethod
    def _ultimas_sin_repetir(rutas: list, cuantas: int) -> list:
        """Devuelve las `cuantas` últimas capturas distintas, en orden de toma.

        Una repetida (misma ruta, o foto idéntica byte a byte de la misma ventana sin cambios)
        cuenta una vez.
        """
        elegidas, huellas = [], set()
        for ruta in reversed([str(r) for r in rutas if r]):
            try:
                with open(ruta, "rb") as f:
                    huella = hashlib.md5(f.read()).hexdigest()
            except OSError:
                huella = ruta
            if ruta in elegidas or huella in huellas:
                continue
            elegidas.append(ruta)
            huellas.add(huella)
            if len(elegidas) >= cuantas:
                break
        return list(reversed(elegidas))
