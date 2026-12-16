"""Bucle conversacional de Atlas: recibe mensajes, eventos y avisos, y responde por el canal correcto."""

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
import asyncio
import os
import re
import sys
import threading

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from core.prompt_manager import PromptManager
from core.obsidian_memory import ObsidianMemoryManager
from core import permissions
from core.location import (
    get_current_location, format_location, hace_falta_refrescar,
    lugar_con_antiguedad, resolver_posicion, ubicacion_para_prompt,
)
from core.tareas import GestorDeTareas, Planificador, nombre_del_carril
from core.agentes import pide_verificar

console = Console(soft_wrap=True)

# Marca el canal admin de WhatsApp en `input_queue`: bytes de control, el texto no se escapa.
# Formato: `SENTINEL + chat_id + SEP + texto`.
WHATSAPP_ADMIN_SENTINEL = "\x00WHATSAPP_ADMIN\x00"
WHATSAPP_ADMIN_SEP = "\x1f"

# Prefijo de evento del sistema en `input_queue`; no lo escribe el usuario.
# Se contesta por el canal del último turno. Sigue JSON con `tipo` y `texto`.
EVENTO_SISTEMA_SENTINEL = "\x00ATLAS_EVENTO\x00"

# Avisos que solo informan al dueño. Sin panel ni WhatsApp se retienen
# (`_retener_si_nadie_lo_oye`). Nada que haga trabajo o cierre una espera.
AVISOS_QUE_ESPERAN_AL_PANEL = frozenset({
    "pc_conectada", "sentinel_viejo", "voz_sin_salir", "mision_a_medias", "escritorio_a_medias",
    "parte_de_agente", "programada_rota", "repeticion_terminada"})
# Tope de la espera: al llenarse sale el más viejo.
TOPE_DE_AVISOS_EN_ESPERA = 20
# Pasado este tiempo un aviso ya no sirve y se descarta sin contarlo.
CADUCAN_LOS_AVISOS_SEG = 12 * 3600

# Quien encola apunta aquí la llegada, con el mismo objeto que mete en `input_queue`.
# El bucle lo recoge al sacarlo, para la línea `[Turno]`.
def _registro_de_llegadas():
    # Un tope de 64: lo que nunca se saque (un turno que se cayó) no crece.
    import collections
    import threading
    return collections.deque(maxlen=64), threading.Lock()


_LLEGADAS, _CANDADO_LLEGADAS = _registro_de_llegadas()

# Guarda `_avisos_en_espera`: los retiene el bucle del agente y los suelta el hilo del panel.
_CANDADO_AVISOS = threading.Lock()


# Última llegada de cada canal («whatsapp» o «panel»): es la `previa` de la siguiente.
# Cada canal va aparte porque apunta desde su propio hilo.
_ULTIMA_LLEGADA = {}


def anotar_llegada(mensaje, citado: str = "", citado_id: str = "") -> None:
    """Apunta la hora monotónica y el orden (`time.perf_counter()`) de la entrada en la cola.
    El orden es del mismo reloj que `recordar_lo_que_mando_el_dueno`.

    Se llama desde varios hilos: usa un candado.
    """
    try:
        import time
        texto = str(mensaje)
        canal = "whatsapp" if texto.startswith(WHATSAPP_ADMIN_SENTINEL) else "panel"
        with _CANDADO_LLEGADAS:
            orden = time.perf_counter()
            _LLEGADAS.append((texto, time.monotonic(), orden, _ULTIMA_LLEGADA.get(canal), str(citado or ""),
                              str(citado_id or "")))
            _ULTIMA_LLEGADA[canal] = orden
    except Exception:
        pass


def _llegada_de(mensaje):
    """Llegada de este mensaje: (hora, orden, orden anterior de su canal, citado, citado_id), o
    None. Con mensajes iguales, el primero que entró: todo lo que sale de la cola lo saca,
    también `_escuchar`.
    """
    texto = str(mensaje)
    with _CANDADO_LLEGADAS:
        for i, apuntado in enumerate(_LLEGADAS):
            if apuntado[0] == texto:
                del _LLEGADAS[i]
                return (tuple(apuntado[1:]) + (None, None, "", ""))[:5]
    return None


def _cuando_llego(mensaje):
    """La hora apuntada para ESE mensaje (y se borra), o None si nadie la apuntó."""
    llegada = _llegada_de(mensaje)
    return None if llegada is None else llegada[0]


def _con_marca_del_primer_trozo(reloj: dict, callback):
    """Devuelve `callback` anotando en `reloj['primera']` cuándo llega el primer trozo.
    Si `callback` es None, devuelve None: decide si la petición va en stream
    (`_chat_completion_raw`).
    """
    if callback is None:
        return None

    async def _marcado(texto, *args, **kwargs):
        if texto and reloj.get("primera") is None:
            import time
            reloj["primera"] = time.monotonic()
        return await callback(texto, *args, **kwargs)
    return _marcado


def _contar_el_reloj_del_turno(reloj: dict) -> None:
    """Escribe la línea `[Turno]` con el tiempo entre el mensaje y el modelo, junto a logs como
    `[Tokens]`. Un evento del sistema no pasa por `anotar_llegada`: no tiene tiempo en cola.
    """
    try:
        from core.registro import logs_tecnicos
        if not logs_tecnicos():
            return
        sacado, pedido = reloj.get("sacado"), reloj.get("pedido")
        if sacado is None or pedido is None:
            return
        llegada = reloj.get("llegada")
        cortex = reloj.get("cortex_s")
        partes = []
        if llegada is not None:
            partes.append(f"en cola {max(0.0, sacado - llegada):.2f}")
        if cortex is not None:
            partes.append(f"córtex {cortex:.2f}")
        partes.append(f"lo demás {max(0.0, pedido - sacado - (cortex or 0.0)):.2f}")
        linea = (f"[Turno] del mensaje al modelo {pedido - (llegada if llegada is not None else sacado):.2f} s "
                 f"({' · '.join(partes)})")
        if reloj.get("primera") is not None:
            linea += f" · primer trozo del modelo {reloj['primera'] - pedido:.2f} s después"
        if reloj.get("fin") is not None:
            linea += f" · respuesta entera {reloj['fin'] - pedido:.2f} s"
        console.print(f"[dim]{linea}[/dim]")
    except Exception:
        pass

# Marca dónde empieza en prompts/conversational/conversational.md lo que cambia de un
# mensaje a otro. Lo anterior es igual en todos los turnos.
MARCA_LO_DE_AHORA = "\n## LO DE AHORA"

# Acciones de `action` que continúan la misión viva; «new» empieza otra.
# No son agentes: `_run_step` usa la misma lista.
ACCIONES_DE_CONTINUAR = ("continue", "resume", "ajustar", "modificar", "arreglar")

# Cómo le llegó la última respuesta: según lo que pasó al enviarla, no la `etiqueta`.
# Fuera del historial: el modelo imita lo que precede a sus textos.
COMO_LE_LLEGO = {
    "grabando": ". Tu última respuesta por WhatsApp todavía se está mandando en notas de voz",
    "voz": ". Tu última respuesta por WhatsApp le llegó en notas de voz",
    "escrita": ". Tu última respuesta por WhatsApp iba en notas de voz, pero la voz falló y le llegó escrita",
    "no salió": ". Tu última respuesta por WhatsApp NO le llegó: WhatsApp no la entregó",
}


def separar_lo_del_turno(prompt: str):
    """Separa el prompt renderizado en (fijo, del turno).
    La caché reaprovecha solo el principio idéntico, así que lo del turno va al final.
    Sin marca en la plantilla, todo va en el system.
    """
    corte = prompt.find(MARCA_LO_DE_AHORA)
    if corte <= 0:
        return prompt, ""
    return prompt[:corte].rstrip().rstrip("-").rstrip(), prompt[corte:].strip()


def tomar_imagen_de_whatsapp(gui, texto: str, sacar: bool = True):
    """Devuelve la imagen del chat «Tú» de este turno, o None.
    Se busca por el texto exacto del turno (`router._al_canal_admin`).
    La de otro turno es peor que ninguna. `sacar=False` no la consume.
    """
    pendientes = getattr(gui, "whatsapp_imagenes_pendientes", None) if gui else None
    if not pendientes:
        return None
    for i, imagen in enumerate(pendientes):
        if imagen.get("texto") == texto and imagen.get("b64"):
            if sacar:
                gui.whatsapp_imagenes_pendientes = pendientes[:i] + pendientes[i + 1:]
            return imagen
    return None


def tomar_imagenes_de_whatsapp(gui, texto: str, sacar: bool = True) -> list:
    """Devuelve las imágenes del chat «Tú» de este turno, en orden; [] si no hay ninguna.
    Un turno puede traer varias, como las páginas de un PDF escaneado.
    """
    pendientes = getattr(gui, "whatsapp_imagenes_pendientes", None) if gui else None
    if not pendientes:
        return []
    suyas = [im for im in pendientes if im.get("texto") == texto and im.get("b64")]
    if suyas and sacar:
        gui.whatsapp_imagenes_pendientes = [im for im in pendientes if not any(im is s for s in suyas)]
    return suyas


def _renovaciones_de_cache() -> str:
    """La línea de la Telemetría con lo que renovó por debajo el vigía de la caché."""
    try:
        from core.cache_del_prompt import contador
    except Exception:
        return ""
    if not contador["renovaciones"] and not contador["fallidas"]:
        return ""
    return (f"  ♻️  Caché renovada por debajo: {contador['renovaciones']} vez(es) en la sesión "
            f"({contador['desde_cache']:,} de {contador['entrada']:,} desde caché"
            + (f", {contador['fallidas']} fallida(s)" if contador["fallidas"] else "") + ")\n")


def _nombre_del_usuario():
    """Nombre del usuario de esta instalación. Se lee solo de `core.config`."""
    from core.config import nombre_del_usuario
    return nombre_del_usuario()


def _wa_debug(mensaje: str) -> None:
    """Traza de ruteo de WhatsApp centralizada en modulos.whatsapp.depuracion."""
    try:
        from modulos.whatsapp import depuracion
        depuracion.log(mensaje)
    except Exception:
        from core.registro import detalle as _detalle
        if _detalle("ATLAS_WHATSAPP_DEBUG"):
            console.print(mensaje)


# Órdenes que equivalen a `llamar`. Las miran el reparto de piezas y el turno.
_ORDENES_DE_LLAMAR = ("llamar", "llamar_a", "call")


def _lleva_algo(envio: dict) -> bool:
    """Indica si un envío trae algo que mandar ya: mensaje, ficheros o una acción.
    Un envío con solo `to` declara para quién es algo que aún no existe (`_relevar_a_whatsapp`).
    """
    return (any(str(envio.get(k) or "").strip() for k in ("message", "instruccion", "nota", "accion"))
            or bool(envio.get("adjuntos")))


def _con_estos_envios(pieza: dict, envios: list) -> dict:
    """Devuelve `pieza` con `envios` añadidos a los suyos."""
    con_ellos = {k: v for k, v in pieza.items() if k not in ("send_whatsapp", "mensaje_a_contacto")}
    todos = envios_a_contactos([pieza])
    todos += [e for e in envios if e not in todos]
    if todos:
        con_ellos["send_whatsapp"] = todos if len(todos) > 1 else todos[0]
    return con_ellos


def partir_delegaciones(data, anotar=None):
    """Separa la respuesta del modelo en `(la que se atiende ahora, las demás)`. Un dict suelto da
    `(ese, [])`. Una declaración (`to` solo) con varias tareas se anota con `anotar`.
    """
    if not isinstance(data, list):
        return data, []
    utiles = [x for x in data
              if isinstance(x, dict) and (x.get("agent") or x.get("action") or x.get("command"))]
    sueltas = [x for x in data if isinstance(x, dict) and x not in utiles]
    if not utiles:
        return (_juntar_piezas(sueltas) if sueltas else data), []
    de_las_sueltas = envios_a_contactos(sueltas)
    if de_las_sueltas:
        def orden(x):
            return str(x.get("command") or x.get("action") or "").strip().lower()

        # Si hay un `llamar` con `tras_enviar` que espera un envío, ese envío sale en este mismo
        # turno: «envíale esto y luego llámala» es un solo turno.
        cual = next((i for i, x in enumerate(utiles)
                     if orden(x) in _ORDENES_DE_LLAMAR and _si_o_no(x.get("tras_enviar")) is True), 0)
        con_algo = [e for e in de_las_sueltas if _lleva_algo(e)]
        solo_para = [e for e in de_las_sueltas if not _lleva_algo(e)]
        tareas = [i for i, x in enumerate(utiles) if orden(x) not in _ORDENES_DE_LLAMAR]
        if solo_para and len(tareas) != 1:
            nombres = ", ".join(f"«{e.get('to') or e.get('nombre')}»" for e in solo_para)
            if callable(anotar):
                anotar(f"NO quedó dicho de cuál de las {len(tareas)} tareas de este turno es el resultado para "
                       f"{nombres}, y no se le colgó a ninguna: al terminar no se le manda nada solo. Si lo quería, "
                       f"pregúntale cuál era, o díselo al contar el resultado.")
            solo_para = []
        if con_algo:
            utiles[cual] = _con_estos_envios(utiles[cual], con_algo)
        if solo_para:
            utiles[tareas[0]] = _con_estos_envios(utiles[tareas[0]], solo_para)
    return utiles[0], utiles[1:]


def envios_a_contactos(data) -> list:
    """Devuelve los envíos a contactos de una respuesta, uno por persona, o [].
    Los envíos con contenido a la misma persona se juntan (`_uno_por_persona`).
    Una declaración (`to` solo) no se junta.
    """
    salida = []
    for pieza in (data if isinstance(data, list) else [data]):
        if not isinstance(pieza, dict):
            continue
        crudo = pieza.get("send_whatsapp") or pieza.get("mensaje_a_contacto")
        for envio in (crudo if isinstance(crudo, list) else [crudo]):
            if not isinstance(envio, dict):
                continue
            quienes = envio.get("to") or envio.get("nombre")
            if isinstance(quienes, (list, tuple)):
                resto = {k: v for k, v in envio.items() if k not in ("to", "nombre", "chat_id")}
                for quien in quienes:
                    quien = " ".join(str(quien or "").split())
                    if quien and dict(resto, to=quien) not in salida:
                        salida.append(dict(resto, to=quien))
            elif envio not in salida:
                salida.append(envio)
    return _uno_por_persona(salida)


def _uno_por_persona(envios: list) -> list:
    """Junta en uno los envíos con contenido a la misma persona (mismo nombre y `chat_id`)."""
    def llano(x) -> str:
        try:
            from modulos.whatsapp import agenda as _agenda
            return " ".join(_agenda.sin_tildes(str(x or "")).casefold().split())
        except Exception:
            return " ".join(str(x or "").casefold().split())

    def que_dice(envio) -> str:
        return str(envio.get("message") or envio.get("instruccion") or envio.get("nota") or "").strip()

    def adjuntos_de(envio) -> list:
        adjuntos = envio.get("adjuntos") or []
        return [adjuntos] if isinstance(adjuntos, str) else list(adjuntos) if isinstance(adjuntos, list) else []

    juntos, donde = [], {}
    for envio in envios:
        clave = (llano(envio.get("to") or envio.get("nombre")), str(envio.get("chat_id") or ""))
        if not _lleva_algo(envio) or clave == ("", ""):
            juntos.append(envio)
            continue
        if clave not in donde:
            donde[clave] = len(juntos)
            juntos.append(envio)
            continue
        previo = dict(juntos[donde[clave]])
        dichos = [d for d in (que_dice(previo), que_dice(envio)) if d]
        if len(dichos) == 2 and dichos[1] not in dichos[0]:
            previo["message"] = dichos[0] + "; " + dichos[1]
        elif dichos:
            previo["message"] = dichos[0]
        if "message" in previo:
            previo.pop("instruccion", None)
            previo.pop("nota", None)
        adjuntos = adjuntos_de(previo) + [a for a in adjuntos_de(envio) if a not in adjuntos_de(previo)]
        if adjuntos:
            previo["adjuntos"] = adjuntos
        if not str(previo.get("accion") or "").strip() and str(envio.get("accion") or "").strip():
            previo["accion"] = envio["accion"]
        juntos[donde[clave]] = previo
    return juntos


def _juntar_piezas(piezas: list) -> dict:
    """Une las piezas de una respuesta: `response` se concatena, los envíos se conservan y
    de cada otro campo queda el primero.

    `etiqueta` se fija si todas las piezas que hablan coinciden; si no, es escrita.
    """
    junta = {}
    for x in piezas:
        for k, v in x.items():
            if k not in junta and v not in (None, "", [], {}):
                junta[k] = v
    respuestas = []
    for x in piezas:
        r = str(x.get("response") or x.get("text") or "").strip()
        if r and r not in respuestas:
            respuestas.append(r)
    if respuestas:
        junta["response"] = " ".join(respuestas)
        junta.pop("text", None)
    junta.pop("etiqueta", None)
    junta.pop("voz", None)
    hablan = [x for x in piezas if str(x.get("response") or x.get("text") or "").strip()]
    if hablan and len({_etiqueta_de(x) for x in hablan}) == 1 and _etiqueta_de(hablan[0]) is not None:
        for k in ("etiqueta", "voz"):
            if hablan[0].get(k) not in (None, "", [], {}):
                junta[k] = hablan[0][k]
    envios = envios_a_contactos(piezas)
    junta.pop("mensaje_a_contacto", None)
    junta.pop("send_whatsapp", None)
    if envios:
        junta["send_whatsapp"] = envios if len(envios) > 1 else envios[0]
    return junta


# Frases que se refieren a lo enviado sin nombrarlo, en singular y plural.
# La espera y la resolución usan la misma lista (`_llano_de_lo_pedido`).
_ESTO = ("esto", "eso", "este", "esta", "ese", "esa", "lo que te mande", "lo que te acabo de mandar")
_TODO_ESTO = ("estos", "estas", "esos", "esas", "todo", "todos", "todas", "todo esto", "todo eso",
              "todo lo que te mande", "todo lo que te acabo de mandar")


def _llano_de_lo_pedido(f: str) -> str:
    return re.sub(r"[^a-z ]", "", str(f or "").lower().replace("é", "e")).strip()


def _etiqueta_de(pieza):
    """La `etiqueta` de una pieza del turno: True (voz), False (escrita) o None."""
    from modulos.whatsapp.notas_de_voz import etiqueta_de
    return etiqueta_de(pieza)


def imagenes_para_el_modelo(modelo: str, imagenes: list, texto: str) -> tuple:
    """Devuelve `(imágenes que se mandan, texto del usuario)`. Un modelo solo de texto no recibe
    imágenes (le haría fallar); sus notas con la ruta van al texto.
    """
    from core.models import modelo_no_ve_imagenes
    if not imagenes or not modelo_no_ve_imagenes(modelo):
        return imagenes, texto
    notas = "\n".join((im.get("nota") or "[IMAGEN ADJUNTA]").replace(
        "Analiza esta imagen para responder a la pregunta del usuario.", "").strip() for im in imagenes)
    con_ruta = "Ruta física" in notas
    texto = (f"{texto}\n\n" if (texto or "").strip() else "") + notas + (
        "\n[Tu modelo no mira imágenes: no la ves y no puedes decir qué muestra. "
        + ("Si hay que leerla o pasarla a un documento, delega con la ruta de arriba.]" if con_ruta
           else "Díselo al usuario y pídele que te la describa o que la vuelva a enviar.]"))
    return [], texto


# Segundos en que la última foto recibida sirve de base a una imagen si Atlas no dice de cuál sale.
# Mismo plazo que su copia en memoria.
FOTO_RECIENTE_SEG = 900


# Frases en que Atlas dice que devuelve la llamada (minúsculas, sin tildes).
# Solo las que hablan de ella, no del encargo.
_DEVOLVER_LA_LLAMADA = ("le devuelvo", "se la devuelvo", "devuelvo la llamada", "devolverle la llamada",
                        "devolviendo la llamada", "le llamo", "lo llamo", "la llamo", "le marco", "lo marco",
                        "la marco", "vuelvo a llamar", "vuelvo a marcar")

# Frases con las que Atlas promete coger una llamada. Con el teléfono ya colgado es falso: el texto
# del router sustituye la respuesta.
_COGER_LA_LLAMADA = ("la cojo", "lo cojo", "la cogo", "lo cogo", "cojo la llamada", "le contesto", "la contesto",
                     "lo contesto", "contesto la llamada", "la atiendo", "lo atiendo", "atiendo la llamada")


def _llano(texto: str) -> str:
    """En minúsculas y sin tildes, para buscar en él `_DEVOLVER_LA_LLAMADA` o `_COGER_LA_LLAMADA`."""
    llano = str(texto or "").lower()
    for con_tilde, sin_tilde in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        llano = llano.replace(con_tilde, sin_tilde)
    return llano


def _dice_que_la_devuelve(texto: str) -> bool:
    """¿Este `response` dice que le devuelve la llamada? Ver `_DEVOLVER_LA_LLAMADA`."""
    return any(forma in _llano(texto) for forma in _DEVOLVER_LA_LLAMADA)


def _dice_que_la_coge(texto: str) -> bool:
    """¿Este `response` promete cogerla? Ver `_COGER_LA_LLAMADA`."""
    return any(forma in _llano(texto) for forma in _COGER_LA_LLAMADA)


# Frases sin tildes (`_llano`) que dan por hecho un recado no entregado.
# Si el `response` de un `llamar` las trae, lo sustituye el texto del router.
_YA_LO_HIZO = ("ya se lo dije", "ya le dije", "ya se lo conte", "ya le conte", "ya se lo comente",
               "ya le comente", "ya se lo avise", "ya le avise", "ya hable con", "ya lo sabe", "ya la sabe",
               "ya la llame", "ya lo llame", "ya le llame", "ya esta avisad", "se lo acabo de decir",
               "le acabo de decir", "ya contesto", "ya me contesto",
               "le dije", "se lo dije", "le conte", "se lo conte", "le comente", "se lo comente", "le avise",
               "se lo avise", "hable con", "esta enterad", "quedo enterad", "esta al tanto", "quedo al tanto",
               "esta avisad", "quedo avisad", "ya sabe")

# Intentos de «hasta que conteste»: el router los recorta a su tope.
_TODAS_LAS_LLAMADAS = 99

# Separa los nombres de `Tarea.para_whatsapp`, que declara destinatarios para algo que aún
# no existe. No es una coma, porque un nombre puede llevarla.
_ENTRE_DECLARADOS = " · "

# Tope de personas para un `send_whatsapp` fuera de un turno suyo (resultado, evento o
# programada). Dentro de su turno lo decide el modelo.
_TOPE_DE_PERSONAS_POR_TURNO = 8


def _los_declarados(para_whatsapp) -> list:
    """Los nombres de `Tarea.para_whatsapp`, uno por persona (ver `_ENTRE_DECLARADOS`)."""
    return [n.strip() for n in str(para_whatsapp or "").split(_ENTRE_DECLARADOS) if n.strip()]


def _promete_lo_que_aun_no_paso(texto: str) -> bool:
    """¿Este `response` de un `llamar` da por hecho lo que aún no pasó? Ver `_YA_LO_HIZO`."""
    return any(forma in _llano(texto) for forma in _YA_LO_HIZO)


def _lo_que_dice_de_la_llamada(dijo: str, parte: str) -> str:
    """Devuelve el `response` de un `llamar` ajustado a lo que pasa (`parte`, texto del router). Si
    da por hecho algo que aún no pasó, lo sustituye `parte`; si no menciona la llamada, `parte`
    va detrás.
    """
    if not dijo or _promete_lo_que_aun_no_paso(dijo):
        return parte
    if not any(raiz in _llano(dijo) for raiz in ("llam", "marc")):
        return (dijo + "\n\n" + parte).strip()
    return dijo


def _es_seguimiento_del_recado(texto: str) -> bool:
    """Dice si el texto es el seguimiento de un recado de llamada y no un mensaje «X te escribió».
    Lo marca la primera línea, que escribe el router (`_seguimiento`).
    """
    return str(texto or "").lstrip().split("\n", 1)[0].startswith("[EVENTO DEL SISTEMA: SEGUIMIENTO DEL RECADO")


def _es_rotulo_sin_mandar(linea: str) -> bool:
    """Dice si la línea es el rótulo de un recado o acción sin hacer
    (`avisos._anotar_en_la_conversacion`).
    Solo cuenta si empieza por el rótulo: el diario puede citar lo que escribió el contacto.
    """
    t = str(linea or "").strip()
    return ((t.startswith("Recado de ") and " que quedó SIN MANDAR hasta que conteste: «" in t)
            or t.startswith("Acción que quedó SIN HACER hasta que conteste: «"))


# En un evento de recado solo valen responder, callar, escribir a esa persona
# (`_guarda_del_recado`) y `llamar`: el evento trae texto de un tercero.
_VALE_EN_EL_RECADO = ("response", "text", "callar", "etiqueta", "send_whatsapp", "mensaje_a_contacto")
_VALE_EN_EL_LLAMAR = ("command", "action", "a_quien", "to", "nombre", "encargo", "message", "recado", "dejar",
                      "cancelar", "dado", "en_minutos", "intentos", "hasta_que_conteste", "tras_enviar")


def _nombrado_en_lo_pedido(a_quien: str, pedido: str) -> bool:
    """Indica si `a_quien` aparece en lo que pidió el usuario: como palabra sin tildes ni
    mayúsculas, un número por sus dígitos, o como lo pidió antes (`agenda.nombrado_en`).
    Es la guarda de las programadas.
    """
    from modulos.whatsapp import agenda as _agenda_wa
    pedido_llano = " ".join(_agenda_wa.sin_tildes(str(pedido or "")).split())
    dicho = " ".join(_agenda_wa.sin_tildes(str(a_quien or "")).split())
    if not dicho or not pedido_llano:
        return False
    digitos = _agenda_wa.solo_digitos(dicho)
    if digitos and sum(1 for c in dicho if c.isalpha()) <= 2:
        return len(digitos) >= 7 and digitos in _agenda_wa.solo_digitos(pedido_llano)
    if re.search(rf"(?<!\w){re.escape(dicho)}(?!\w)", pedido_llano) is not None:
        return True
    return bool(_agenda_wa.nombrado_en(str(a_quien), str(pedido or "")))


def _si_o_no(valor):
    """`True` o `False` de lo que puso el modelo (`true`, `"no"`, `"sí"`, 1); `None` si no se
    entiende.
    """
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return bool(valor)
    texto = str(valor if valor is not None else "").strip().lower()
    if texto in ("true", "si", "sí", "1", "yes"):
        return True
    if texto in ("false", "no", "0"):
        return False
    return None


def foto_de_referencia(data, ultima, ahora: float) -> dict:
    """Elige la foto de referencia; `ruta_imagen` manda. `usar_foto` false: ninguna; true: la última
    o `falta`. Sin valor, la última si tiene < FOTO_RECIENTE_SEG s; si no, `descartada_hace` da
    su edad (o -1).
    """
    data = data if isinstance(data, dict) else {}
    ultima = ultima if isinstance(ultima, dict) else {}
    sale = {"ruta": None, "b64": None, "mime": None, "origen": None, "falta": False, "descartada_hace": None,
            "contradice": False}
    usar = _si_o_no(data.get("usar_foto"))
    ruta_ultima = str(ultima.get("ruta") or "")
    explicita = next((data[k].strip() for k in ("ruta_imagen", "image_path", "path", "ruta")
                      if isinstance(data.get(k), str) and data[k].strip()), "")
    if explicita:
        sale["ruta"], sale["contradice"] = explicita, usar is False

        def _misma(ruta):
            return os.path.normcase(os.path.normpath(ruta))
        if ruta_ultima and _misma(explicita) == _misma(ruta_ultima):
            sale["origen"] = ultima.get("origen")
            if not os.path.isfile(explicita) and ultima.get("b64"):
                # Si el fichero de la última foto ya no existe, se usa su copia en memoria.
                sale["ruta"], sale["b64"], sale["mime"] = None, ultima["b64"], ultima.get("mime") or "image/jpeg"
        return sale
    if usar is False:
        return sale
    if not (ruta_ultima or ultima.get("b64")):
        sale["falta"] = usar is True
        return sale
    try:
        edad = float(ahora) - float(ultima.get("ts"))
    except (TypeError, ValueError):
        edad = None
    if usar is None and (edad is None or edad >= FOTO_RECIENTE_SEG):
        sale["descartada_hace"] = edad if edad is not None else -1.0
        return sale
    if ruta_ultima and (os.path.isfile(ruta_ultima) or not ultima.get("b64")):
        sale["ruta"] = ruta_ultima
    else:
        sale["b64"], sale["mime"] = ultima["b64"], ultima.get("mime") or "image/jpeg"
    sale["origen"] = ultima.get("origen")
    return sale


# Aviso si, al contar un resultado, el modelo responde con otra delegación: la tarea ya
# terminó. Debe contestar solo con `response`.
_NOTA_DE_QUE_YA_TERMINO = (
    "[SISTEMA]: Lo que acabas de contestar es OTRA delegación (traía `agent`), y en este turno no se lanza nada: "
    "la tarea YA TERMINÓ y su resultado está arriba, en el último bloque `[RESULTADO…]` de tu historial. Contesta "
    "solo con {\"response\": \"…\"}: cuéntale al usuario, en pasado o en presente, qué quedó hecho (o qué no "
    "salió). Sin `agent` y sin las frases de arrancar («voy», «te lo pongo», «ya me pongo con ello»)."
)


class ConversationalLoop:
    """Maneja el bucle de conversación principal y la activación de modos especializados."""
    def __init__(self, api, orchestrator, memory, os_orchestrator=None, agent=None):
        self.api = api
        self.orchestrator = orchestrator
        self.memory = memory
        self.os_orchestrator = os_orchestrator
        self.agent = agent
        self._recuperar_modo_fijado()
        self.obsidian_memory = ObsidianMemoryManager()
        self.active_mode = "conversational"

        # Las delegaciones se lanzan en segundo plano y no bloquean la conversación.
        # Ver core/tareas.py.
        self.tareas = GestorDeTareas(obtener_gui=lambda: getattr(self.agent, "gui", None))
        # Recordatorios y vigilancias: a su hora entran como evento en la cola
        # (`core/tareas.py::Planificador`).
        # Las de WhatsApp esperan al canal.
        self.programadas = Planificador(canal_listo=self._canal_listo_para_programadas, repaso_propio=True)
        import core.tareas as _tareas_del_panel
        _tareas_del_panel.PLANIFICADOR_DEL_PANEL = self.programadas
        self.programadas.al_cambiar = lambda: getattr(getattr(self.agent, "gui", None), "sync_tasks_ui", lambda: None)()
        # ID de la programada atendida en este turno; "" si no hay ninguna.
        # Si el turno delegó, «lo visto» lo trae la tarea al acabar, no la respuesta.
        self._programada_del_turno = ""
        self._programada_delego = False
        # Clave del recado de llamada que se atiende en este turno; "" en cualquier otro.
        # Con ella, `llamar` y `send_whatsapp` solo valen para esa persona.
        self._recado_del_turno = ""
        # Aviso final de un recado de llamada: trae lo que escribió esa persona.
        # En ese turno no se ejecuta ninguna orden.
        self._solo_contar_del_turno = False
        # Agentes que Atlas crea: un manifiesto y el motor del Agente OS,
        # uno por carril con nombre. Ver core/agentes.py.
        from core.agentes import GestorDeAgentes
        self.agentes = GestorDeAgentes(tareas=self.tareas, fabricar_orquestador=self._fabricar_orquestador_de_agente)
        # Orquestador del Agente OS por equipo, salvo la PC principal (`node_id -> orquestador`).
        # Se reutiliza: su checkpoint vive en su propio cuaderno.
        self._orquestadores_por_equipo = {}
        # Escucha de la entrada del usuario, que persiste entre vueltas del bucle
        # para no perder lo que ya esté escrito. Ver `_escuchar`.
        self._escucha_del_usuario = None
        # Delegaciones que el modelo pidió en un mismo turno y aún no se han repartido.
        # Ver `process_conversational`.
        self._delegaciones_pendientes = []
        # Indica que se atiende una de esas piezas: es el mismo turno, y lo que ya salió
        # hacia sus contactos sigue contando. Ver `_relevar_a_whatsapp`.
        self._misma_vuelta = False
        # Canal del turno: `{"channel": "whatsapp", ...}` si llegó por el chat "Tú", o `None`.
        # Lo leen `_voz()` y `_finish_response_stream`.
        self.turno_origen = None
        # Campo `voz` de la última respuesta del modelo. Ver `_anotar_voz`.
        self._voz_del_turno = None
        # Cómo llegó la última respuesta por WhatsApp: una clave de `COMO_LE_LLEGO`,
        # o "" si salió escrita sin más.
        self._entrega_anterior = ""
        # Número de envíos por WhatsApp en curso, y la tarea del último.
        # Ver `_enviar_a_whatsapp` y `_que_salga_el_mensaje`.
        self._envio_n = 0
        self._ultimo_envio = None
        # Mensaje del turno, o None en un evento:
        # `{"llego", "orden", "previa", "mensaje", "canal"}`. `llego` es la hora de reloj de
        # entrada.
        self._momento = None
        # Origen (gui o whatsapp) del último turno del usuario; `None` antes del primero.
        # Los eventos (`EVENTO_SISTEMA_SENTINEL`) se contestan por ese canal.
        self._ultimo_origen_usuario = None
        # Envíos de WhatsApp (`send_whatsapp`) y entregas de ficheros (`_entrega_al_fondo`)
        # en curso. Referencia fuerte: así siguen vivos mientras corren.
        self._envios_whatsapp = set()
        # Caché de la última imagen recibida (WhatsApp, captura o adjunto de la GUI).
        # Sirve de base para edición, inpainting y coherencia visual.
        self._ultima_imagen_recibida = None

        # `_consolidado_hasta` marca hasta dónde del historial ya se envió a la bóveda.
        # El compactador lo reescribe: ver `reescrituras` (core/memory.py).
        self._consolidado_hasta = 0
        self._reescrituras_vistas = 0
        # El cerrojo se crea dentro del bucle que lo usa: un `asyncio.Lock` queda atado al bucle
        # en el que se construyó. Se rehace si el bucle cambia.
        self._consolidando = None
        self._bucle_del_cerrojo = None

    def _destino_por_defecto(self, task: str, principal, otros_en_linea):
        """Elige dónde corre una tarea sin destino: `(target, motivo_vps, motivo_no_lanzar)`, con
        target "pc" o None (servidor). Con la principal apagada y otros equipos en línea, se
        pregunta (`motivo_no_lanzar`).
        """
        motivo_vps = ""
        if principal is not None or otros_en_linea:
            try:
                motivo_vps = self._tarea_necesita_vps(task)
            except Exception:
                motivo_vps = ""
        if motivo_vps:
            return None, motivo_vps, ""
        if principal is not None:
            return "pc", "", ""
        if otros_en_linea:
            return None, "", ("no dijo dónde, su PC principal está apagada o no hay "
                              "ninguna elegida, y hay otros equipos en línea")
        return None, "", ""

    def _destino_de_un_agente(self, encargo: str) -> str:
        """Decide si el agente corre en la PC o en el servidor cuando no se indicó
        (`Manifiesto.target`: "pc" o "vps").

        Si la principal está apagada, va al servidor aunque haya otros equipos.
        """
        try:
            from os_agent.remote_dispatch import nodo_online
            target, _motivo_vps, _no_lanzar = self._destino_por_defecto(encargo, nodo_online(), ())
            return target or "vps"
        except Exception:
            return "vps"

    def _fabricar_orquestador_de_agente(self, cuaderno: str):
        """Fabrica un orquestador del Agente OS para un agente, con la misma API y cliente de
        modelo.

        Instancia propia: `run_os_developer_mode` guarda estado en `self`, y dos misiones se
        pisarían.
        """
        from os_agent.orchestrator import OSDeveloperOrchestrator
        base = self.os_orchestrator
        nuevo = OSDeveloperOrchestrator(
            base.api, base.planner, base.executor, base.memory, base.controller, cuaderno=cuaderno,
        )
        nuevo.gui = getattr(base, "gui", None) or (getattr(self.agent, "gui", None) if self.agent else None)
        self._heredar_permisos(nuevo)
        return nuevo

    def _heredar_permisos(self, orq) -> None:
        """Hereda del principal el modo sin ventana y los permisos fijados con /mode
        (`/mode reset` los suelta).

        Se aplica en cada llamada, porque el gemelo se guarda entre misiones.
        """
        base = self.os_orchestrator
        orq.headless = bool(getattr(base, "headless", False))
        fijado = bool(getattr(base, "permission_mode_pinned", False))
        if fijado:
            orq.permissions.set_mode(base.permissions.mode)
        orq.permission_mode_pinned = fijado

    # El principal y el servidor usan el carril `os_agent` con `self.os_orchestrator`;
    # cada otro equipo, `os_agent:<node_id>` con el suyo.

    def _orquestador_del_equipo(self, node_id: str):
        """Agente OS de un equipo, guardado por `node_id` para que su sesión sobreviva.

        Gemelo del principal con objeto propio; cada llamada le pasa los permisos actuales
        (`_heredar_permisos`).
        """
        orq = self._orquestadores_por_equipo.get(node_id)
        if orq is None:
            orq = self._fabricar_orquestador_de_agente(self._cuaderno_de_equipos(node_id))
            self._orquestadores_por_equipo[node_id] = orq
        self._heredar_permisos(orq)
        return orq

    def _cuaderno_de_equipos(self, node_id: str = "") -> str:
        """Carpeta del checkpoint de un equipo; sin `node_id`, la que los contiene a todos."""
        raiz = getattr(self.os_orchestrator, "project_root", None) or os.path.abspath(os.getcwd())
        return os.path.join(raiz, "atlas_cache", "os_sessions", "equipos", node_id)

    def _recuperar_orquestadores_de_equipos(self) -> None:
        """Reconstruye el Agente OS de cada equipo registrado, con su misión a medias si la tiene.
        Los revocados se omiten.

        Una sola vez y perezosamente: en el primer «continúa» o al armar el prompt.
        """
        if getattr(self, "_equipos_recuperados", False):
            return
        self._equipos_recuperados = True
        try:
            from core.node_manager import node_manager as _nm_rec
            carpeta = self._cuaderno_de_equipos()
            if not os.path.isdir(carpeta):
                return
            for nid in sorted(os.listdir(carpeta)):
                if (nid in self._orquestadores_por_equipo or nid not in _nm_rec._nodos
                        or not os.path.isfile(os.path.join(carpeta, nid, "ultima_mision.json"))):
                    continue
                self._orquestador_del_equipo(nid)
        except Exception as e:
            console.print(f"[yellow]⚠️ No pude recuperar las misiones de los otros equipos: {e}[/yellow]")

    def _sesiones_de_los_equipos(self):
        """Misiones del Agente OS en otros equipos, de la más reciente a la más antigua:
        `[(node_id, orquestador, info)]`, con `info` de `get_active_session_info`.

        Sin el principal (`self.os_orchestrator`).
        """
        self._recuperar_orquestadores_de_equipos()
        try:
            from core.node_manager import node_manager as _nm_ses
        except Exception:
            return []
        salida = []
        for nid, orq in list(self._orquestadores_por_equipo.items()):
            if (nid not in _nm_ses._nodos or nid == _nm_ses._nodo_activo_id
                    or not (orq is not None and hasattr(orq, "has_active_session") and orq.has_active_session())):
                continue
            info = (orq.get_active_session_info() if hasattr(orq, "get_active_session_info") else None) or {}
            salida.append((nid, orq, info))
        salida.sort(key=lambda x: float(x[2].get("timestamp") or 0), reverse=True)
        return salida

    @staticmethod
    def _la_que_retoma_un_continue(sesiones_eq, orq_principal):
        """Elige la misión que retoma un `continue` sin destino: la más reciente.
        Devuelve `(node_id, info)` de otro equipo, o `(None, info)` si gana el principal.
        Atlas y la ejecución usan esta misma elección.
        """
        con_principal = bool(orq_principal is not None and hasattr(orq_principal, "has_active_session")
                             and orq_principal.has_active_session())
        info_principal = ((getattr(orq_principal, "get_active_session_info", lambda: {})() or {})
                          if con_principal else {})
        if sesiones_eq and (not con_principal
                            or float(sesiones_eq[0][2].get("timestamp") or 0)
                            > float(info_principal.get("timestamp") or 0)):
            return sesiones_eq[0][0], sesiones_eq[0][2]
        return None, info_principal

    def _orquestador_de_la_tarea(self, tarea):
        """Orquestador que ejecutó la tarea: el de su equipo en un carril `os_agent:<id>`;
        si no, el principal.
        """
        from core.tareas import es_carril_de_equipo, PREFIJO_OS_EN_EQUIPO
        carril = getattr(tarea, "carril", "") or ""
        if es_carril_de_equipo(carril):
            return self._orquestadores_por_equipo.get(carril[len(PREFIJO_OS_EN_EQUIPO):])
        return self.os_orchestrator

    # Detener no relanza nada: la misión a medias se avisa una sola vez al arrancar
    # (`_avisar_mision_a_medias`).

    # Cuánto espera el aviso de arranque a que WhatsApp conecte, si la misión se pidió por ahí.
    # Pasado ese plazo, sale por el panel.
    ESPERA_DEL_AVISO_DE_ARRANQUE = 5 * 60

    async def _detener_tarea(self, data: dict, sustituida_por: str = "") -> bool:
        """Devuelve si quedó parada; si no, el porqué.

        Con `sustituida_por` no sale TAREA DETENIDA, para no ofrecer «continúa» de lo que se
        sustituye.
        """
        from rich.markup import escape as _esc
        from core.tareas import es_carril_de_agente, es_carril_de_equipo, PREFIJO_AGENTE
        pedido = str(data.get("carril") or data.get("tarea") or data.get("dispositivo")
                     or data.get("nombre") or "").strip()
        # Un agente suyo se para como siempre (`parar_agente`).
        if pedido:
            try:
                from core.agentes import nombre_seguro
                n = nombre_seguro(pedido[len(PREFIJO_AGENTE):] if es_carril_de_agente(pedido) else pedido)
                if self.agentes.vivo(n) or self.agentes.equipo_vivo(n):
                    ok, parte = self.agentes.parar(n)
                    console.print(f"[bold magenta]🤖 [Agentes][/bold magenta] {_esc(str(parte))}")
                    if not ok or not (data.get("response") or data.get("text")):
                        data["response"] = parte
                    return bool(ok)
            except Exception:
                pass
        tarea, motivo = self.tareas.tarea_a_detener(pedido)
        if tarea is None:
            # Un «para» cierra el recado de llamada abierto si nombra la llamada o si no hay
            # tareas. Con dos tareas y un «para» a secas, se pregunta cuál parar.
            _router_d = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if self.agent else None
            _dejar_d = getattr(_router_d, "dejar_el_recado", None)
            _vivas_d = [t for t in self.tareas.activas() if not es_carril_de_agente(t.carril)]
            _de_un_evento_d = bool(getattr(self, "_es_evento_del_sistema", False)
                                   or getattr(self, "_recado_del_turno", ""))
            # La vinculación con Google no es tarea: espera en el PC hasta 5 min.
            # Sin nombrar nada: con recado además se pregunta cuál parar; si no, se cancela.
            _nombra_vinc_d = bool(re.search(r"vincul|google", pedido, re.I))
            _vinc_d = (ConversationalLoop._vinculacion_en_curso()
                       if not _de_un_evento_d and not _vivas_d and (not pedido or _nombra_vinc_d) else None)
            if _vinc_d:
                _abiertos_d = getattr(_router_d, "_recados_de_llamada", None)
                _recados_d = [r for r in ((_abiertos_d() if callable(_abiertos_d) else None) or {}).values()
                              if isinstance(r, dict) and r.get("estado") == "abierto"]
                if _recados_d and not _nombra_vinc_d:
                    data["response"] = (f"¿Cuál paro: la vinculación de Google que espera en tu PC "
                                        f"«{_vinc_d.get('equipo') or ''}» o la llamada a "
                                        f"{_recados_d[0].get('nombre') or 'esa persona'}?")
                    return False
                from core import tunnel_server as _ts_d
                _parte_d = await asyncio.to_thread(_ts_d.cancelar_vinculacion_google)
                console.print(f"[yellow]⏹️ [Vincular Google] {_esc(str(_parte_d))}[/yellow]")
                data["response"] = _parte_d
                return True
            if callable(_dejar_d) and (pedido or not _vivas_d) and not _de_un_evento_d:
                _ok_d, _parte_d, _ = _dejar_d(pedido)
                if _ok_d:
                    console.print(f"[yellow]⏹️ [Llamada] {_esc(_parte_d)}[/yellow]")
                    # Si la tarea no se nombra, la respuesta de parada la redacta el router, para
                    # que diga qué paró.
                    if not pedido or not (data.get("response") or data.get("text")):
                        data["response"] = _parte_d
                    return True
            console.print(f"[yellow]⏹️ [Tareas] {_esc(motivo)}[/yellow]")
            data["response"] = motivo
            return False
        elegida = tarea
        en_curso = tarea.estado == "en_curso"
        orq = (self._orquestador_de_la_tarea(tarea)
               if tarea.carril == "os_agent" or es_carril_de_equipo(tarea.carril) else None)
        # Una misión en `_finalize_os_mission` (ya hizo `done`) no se detiene: cancelarla
        # perdería el resultado.
        if en_curso and orq is not None and getattr(orq, "_cerrando_mision", False):
            aviso = f"«{tarea.etiqueta}» ya terminó y está cerrando: su resultado llega enseguida."
            console.print(f"[yellow]⏹️ [Tareas] No se detiene: {_esc(aviso)}[/yellow]")
            data["response"] = aviso
            return False
        # Fuera del bucle, `_current_turn` es el de la misión anterior.
        # Sin `_in_mission` se asume que sí está en el bucle.
        en_su_bucle = bool(getattr(orq, "_in_mission", True)) if orq is not None else False
        turno = int(getattr(orq, "_current_turn", 0) or 0) if (en_su_bucle and en_curso) else 0
        limite = int(getattr(getattr(orq, "turn_budget", None), "limit", 0) or 0) if turno else 0
        preparando = bool(orq is not None and en_curso and not en_su_bucle)
        tarea, motivo = await self.tareas.detener(tarea.id)
        if tarea is None or tarea.estado != "detenida":
            # Si la tarea terminó justo en ese instante, lo que se dice es que su aviso ya va en
            # camino, no una confirmación de parada.
            console.print(f"[yellow]⏹️ [Tareas] No se detuvo: {_esc(motivo or 'ya había terminado')}.[/yellow]")
            if getattr(elegida, "estado", "") in ("terminada", "error"):
                data["response"] = f"«{elegida.etiqueta}» ya había terminado: su resultado llega enseguida."
            elif tarea is None:
                data["response"] = motivo
            return False
        console.print(f"[bold yellow]⏹️ [Tareas][/bold yellow] Detenida «{_esc(str(tarea.etiqueta))}» "
                      f"({tarea.esperas_sueltas} órdenes en vuelo soltadas).")
        gui = getattr(self.agent, "gui", None) if self.agent else None
        if gui is not None and tarea.id_en_gui:
            try:
                # Una tarjeta `indeterminado` (sin lista de pasos ni cifra real) se para en 0: el
                # 10 % inicial que siembra la delegación no es progreso real.
                tarjeta_det = self.tareas._tarjeta(tarea) or {}
                progreso = 0 if tarjeta_det.get("indeterminado") else int(tarjeta_det.get("progress") or 0)
                gui.update_task_signal.emit(tarea.id_en_gui, progreso, "interrupted", "")
            except Exception:
                pass
        guardada = False
        # Mientras se prepara, la sesión y el punto de control que haya son los de la misión
        # anterior: no se cuentan como suyos ni se marcan.
        if orq is not None and en_curso and not preparando:
            guardada = bool(getattr(orq, "has_active_session", lambda: False)())
            # Se marca como avisada, para que el arranque no la vuelva a contar.
            ruta, datos = self._leer_checkpoint(orq)
            if datos is not None:
                self._marcar_avisado(ruta, datos, "detenida")
        # Si otra tarea espera en cola en ese carril, arranca enseguida.
        # En el mismo orquestador, la nueva sustituye la sesión y el punto de control.
        relevo = None
        if orq is not None and en_curso:
            relevo = next((t for t in self.tareas.activas() if t.carril == tarea.carril and t is not tarea), None)
            if relevo is not None:
                guardada = False
        if sustituida_por:
            console.print(f"[bold yellow]⏹️ [Tareas][/bold yellow] La sustituye {_esc(sustituida_por[:160])}")
            return True
        texto = self._texto_de_tarea_detenida(tarea, orq, turno, limite, en_curso, guardada,
                                              preparando=preparando, relevo=relevo)
        origen = getattr(self, "turno_origen", None)
        try:
            from core.tunnel_server import _encolar_evento_del_sistema as _evento_det
            if not _evento_det("tarea_detenida", texto,
                               datos={"origen": dict(origen)} if isinstance(origen, dict) else None):
                console.print("[yellow]⚠️ No pude contarle a Atlas la tarea detenida (sin panel).[/yellow]")
        except Exception as e:
            console.print(f"[yellow]⚠️ No pude contarle a Atlas la tarea detenida: {_esc(str(e))}[/yellow]")
        if not (data.get("response") or data.get("text")):
            data["response"] = f"Detenida: {tarea.etiqueta}."
        return True

    async def _sustituir_tarea(self, pedido: str, etiqueta: str, descripcion: str) -> bool:
        """Para la tarea que nombra `pedido`, sustituida por la nueva. Si no la encuentra o ya
        acabó, la nueva se lanza igual y la nota lo dice.

        Evita que dos delegaciones que se reemplazan corran a la vez.
        """
        previa, _ = self.tareas.tarea_a_detener(pedido)
        nombre = (f"«{previa.etiqueta}» ({' '.join(str(previa.descripcion or '').split())[:120]})"
                  if previa is not None else f"«{pedido}»")
        orden = {"carril": pedido, "response": "-"}
        try:
            parada = await self._detener_tarea(orden, sustituida_por=f"{etiqueta}: {descripcion}")
        except Exception as e:
            parada, orden["response"] = False, f"no se pudo parar ({e})"
        if parada:
            self._anotar_sistema(f"Paré {nombre} porque la sustituye la que acabas de lanzar ({etiqueta}); "
                                 f"no se retoma salvo que él lo pida")
        else:
            motivo = " ".join(str(orden.get("response") or "").split()).rstrip(".")
            self._anotar_sistema(f"Lanzaste esta EN LUGAR DE {nombre}, pero esa no se paró: "
                                 + (motivo if motivo and motivo != "-" else "ya no estaba en marcha"))
        return parada

    def _hecho_y_pendiente(self, tarea, orq) -> tuple:
        """Devuelve `(hecho, pendiente, carpeta)` de una tarea detenida. `hecho` sale del disco, no
        de lo que dijo el modelo; `pendiente`, de los pasos del panel o del `todo_write`.
        """
        hecho, pendiente, carpeta = [], [], ""
        # Lo que la propia misión declara haber hecho, si la tarea lo expone (`Tarea.lo_hecho`).
        contado = getattr(tarea, "lo_hecho", None)
        if callable(contado):
            try:
                dicho = " ".join(str(contado() or "").split())
            except Exception:
                dicho = ""
            if dicho:
                hecho.append(dicho)
        ancla = getattr(orq, "mission_anchor", None) if orq is not None else None
        if ancla is not None:
            for cuales, nombre, tope in ((getattr(ancla, "archivos_creados", None), "archivos creados", 8),
                                         (getattr(ancla, "archivos_modificados", None), "modificados", 5)):
                cuales = sorted(cuales or [])
                if cuales:
                    hecho.append(f"{len(cuales)} {nombre} ({', '.join(cuales[:tope])}"
                                 f"{', …' if len(cuales) > tope else ''})")
            if getattr(ancla, "comandos_ok", None):
                hecho.append(f"{len(ancla.comandos_ok)} comandos que salieron bien")
            carpeta = getattr(ancla, "workspace", "") or ""
        pasos = (self.tareas._tarjeta(tarea) or {}).get("steps") or []
        hechos = [str(p.get("content") or "") for p in pasos if p.get("status") == "completed"]
        faltan = [str(p.get("content") or "") for p in pasos if p.get("status") != "completed"]
        if hechos:
            hecho.append("pasos hechos: " + "; ".join(hechos))
        if faltan:
            pendiente.append("; ".join(faltan))
        elif orq is not None and not pasos:
            try:
                from core.todo_store import TodoStore
                resumen = TodoStore.for_orchestrator(orq).pending_summary()
                if resumen:
                    pendiente.append(" ".join(resumen.split()))
            except Exception:
                pass
        if not carpeta and orq is not None:
            carpeta = getattr(orq, "workspace_dir", "") or ""
        return "; ".join(hecho), "; ".join(pendiente), carpeta

    def _texto_de_tarea_detenida(self, tarea, orq, turno: int, limite: int, en_curso: bool,
                                 guardada: bool, preparando: bool = False, relevo=None) -> str:
        minutos, segundos = divmod(int(tarea.segundos), 60)
        lleva = f"{minutos} min {segundos} s" if minutos else f"{segundos} s"
        encargo = " ".join(str(tarea.descripcion or "").split())
        # Si la parada la decide el propio sistema (un evento, un parte de que algo va mal), no se
        # atribuye al usuario.
        por = "" if getattr(self, "_es_evento_del_sistema", False) else " porque el usuario lo pidió"
        # La cancelación se aplica en cuanto la tarea suelta el bucle. Si aún no lo hizo, su punto
        # de control se escribe entonces.
        cerrando = bool(getattr(tarea, "_asyncio_task", None) is not None and not tarea._asyncio_task.done())
        lineas = ["[EVENTO DEL SISTEMA: TAREA DETENIDA]",
                  f"Detuviste «{tarea.etiqueta}» ({nombre_del_carril(tarea.carril)}){por}. "
                  f"Encargo: «{encargo[:300]}{'…' if len(encargo) > 300 else ''}»."]
        if not en_curso:
            lineas.append("Estaba en cola esperando su carril: no llegó a empezar y no deja nada a medias.")
        else:
            if preparando:
                lineas.append(f"Aún se estaba preparando (estrategia y plan): no había empezado su primer turno "
                              f"(llevaba {lleva}).")
            else:
                lineas.append((f"Iba por el turno {turno}" + (f" de {limite}" if limite else "")
                               + f" (llevaba {lleva}).") if turno else f"Llevaba {lleva} trabajando.")
            hecho, pendiente, carpeta = self._hecho_y_pendiente(tarea, orq)
            lineas.append(f"Hecho: {hecho or 'no consta nada terminado'}.")
            lineas.append(f"Pendiente: {pendiente or 'no consta en su lista'}.")
            if carpeta:
                lineas.append(f"Carpeta: {carpeta}.")
            _cambios_det = orq.cambios_para_el_parte() if orq is not None and hasattr(orq, "cambios_para_el_parte") else ""
            if _cambios_det:
                lineas.append(f"Lo que llegó a cambiar en el equipo: {_cambios_det}. Cuéntaselo: nunca digas que no se "
                              "tocó nada, y lo último pudo quedar sin comprobar.")
            if orq is None and tarea.carril == "escritorio":
                lineas.append("Para seguir, delega otra vez al escritorio con lo que falta (no la repitas entera): le "
                              "llega lo que hizo esta, su encargo y sus últimos pasos.")
            elif orq is None:
                lineas.append("Esta tarea no guarda punto de control: para seguir hay que pedirla otra vez.")
            elif preparando:
                # La sesión en memoria es la de la misión anterior, no la de esta.
                lineas.append("Como no llegó a su primer turno, no deja nada a medias: para hacerla hay que "
                              "pedirla otra vez (si era un «continúa», el punto de control de antes sigue ahí).")
            elif relevo is not None:
                encargo_relevo = " ".join(str(relevo.descripcion or "").split())
                lineas.append(f"La que esperaba en cola en ese mismo carril («{encargo_relevo[:120]}"
                              f"{'…' if len(encargo_relevo) > 120 else ''}») arranca ahora y ocupa su sitio: su "
                              "punto de control se sustituye, así que para seguir esta habría que pedirla otra vez "
                              "cuando acabe aquella.")
            elif cerrando:
                lineas.append("Todavía está soltando lo que tenía entre manos: su punto de control se guarda en "
                              "cuanto lo suelte, y desde ahí se sigue con «continúa» (`\"action\": \"continue\"`). "
                              "Si en vez de soltarlo termina, te llegará su resultado diciendo que acabó después "
                              "de la parada.")
            elif guardada:
                lineas.append("Su punto de control quedó guardado: con «continúa» (`\"action\": \"continue\"`) "
                              "sigue desde ahí.")
            else:
                lineas.append("No llegó a guardar punto de control: para seguir habría que empezarla de nuevo.")
            soltadas = int(getattr(tarea, "esperas_sueltas", 0) or 0)
            sueltas = (" Se soltó 1 orden que esperaba respuesta." if soltadas == 1 else
                       f" Se soltaron {soltadas} órdenes que esperaban respuesta." if soltadas else "")
            # Un comando en primer plano de este equipo se corta con la misión (`_run_command`);
            # lo enviado a otro equipo sigue hasta su plazo.
            nodo = getattr(orq, "remote_node", None) if orq is not None else None
            if nodo is not None:
                equipo = getattr(nodo, "nombre_visible", "") or getattr(nodo, "name", "") or "su equipo"
                lineas.append(f"Lo que ya se estaba ejecutando en «{equipo}» (un comando, un proceso de fondo) "
                              "sigue allí hasta su propio plazo, y su resultado ya no lo recoge nadie: antes de "
                              "repetirlo hay que comprobar si sigue corriendo." + sueltas)
            elif orq is not None:
                lineas.append("Si tenía un comando en primer plano en este equipo, se cortó con ella (se paró su "
                              "árbol de procesos) y pudo dejar algo a medias; lo que dejó en segundo plano sigue "
                              "corriendo."
                              + (" Lo que había mandado a otro equipo sigue allí hasta su propio plazo, y su "
                                 "resultado ya no lo recoge nadie." + sueltas if soltadas else ""))
            else:
                lineas.append("Lo que ya se estaba ejecutando fuera de Atlas (en otro equipo, un proceso de "
                              "fondo) sigue su curso hasta su propio plazo, y su resultado ya no lo recoge nadie."
                              + sueltas)
        lineas.append("Esto no lo escribió el usuario. Cuéntale con tus palabras, en dos o tres frases, dónde se "
                      "quedó y qué falta, y si se puede seguir, ofréceselo. No relances nada por tu cuenta.")
        return "\n".join(lineas)

    @staticmethod
    def _leer_checkpoint(orq) -> tuple:
        """`(ruta, datos)` del punto de control de `orq`, o `(ruta, None)`."""
        import json as _json_ck
        ruta = None
        try:
            ruta = orq._ruta_checkpoint()
            with open(ruta, "r", encoding="utf-8") as f:
                return ruta, _json_ck.load(f)
        except Exception:
            return ruta, None

    @staticmethod
    def _marcar_avisado(ruta, datos: dict, por: str) -> bool:
        """Marca en el punto de control que la interrupción ya se contó a Atlas, para no repetirla
        al arrancar.

        El siguiente turno reescribe el fichero sin la marca; una interrupción nueva sí se
        cuenta.
        """
        import json as _json_ck
        import time as _time_ck
        try:
            from core.paths import escribir_entero
            escribir_entero(ruta, _json_ck.dumps(dict(datos, aviso_al_arrancar={"cuando": _time_ck.time(), "por": por}),
                                                 ensure_ascii=False))
            return True
        except Exception as e:
            from rich.markup import escape as _esc_ck
            console.print(f"[yellow]⚠️ No pude marcar como avisada la misión de {_esc_ck(f'{ruta}: {e}')}[/yellow]")
            return False

    def _misiones_a_medias_sin_avisar(self) -> list:
        """Misiones del Agente OS restauradas del disco (`restaurada_de_disco`) que aún no se han
        avisado. Se marcan antes de esperar nada: un «continúa» reescribe el fichero y la marca
        posterior lo pisaría.
        """
        candidatos = [(None, getattr(self, "os_orchestrator", None))]
        if candidatos[0][1] is not None:
            # Candidatos: primero el principal (node_id `None`), luego las misiones de los otros
            # equipos.
            try:
                candidatos += [(nid, orq) for nid, orq, _info in self._sesiones_de_los_equipos()]
            except Exception:
                pass
        salida = []
        for nid, orq in candidatos:
            sesion = getattr(orq, "_active_session", None) or {}
            if orq is None or not sesion.get("restaurada_de_disco") or not sesion.get("history"):
                continue
            ruta, datos = self._leer_checkpoint(orq)
            if not isinstance(datos, dict) or datos.get("aviso_al_arrancar"):
                continue
            if not self._marcar_avisado(ruta, datos, "arranque"):
                continue
            salida.append({"orq": orq, "nodo": nid, "datos": datos})
        return salida

    def _texto_de_mision_a_medias(self, misiones: list) -> str:
        import time as _time_mm
        lineas = ["[EVENTO DEL SISTEMA: MISIÓN A MEDIAS]",
                  "Atlas acaba de arrancar y hay trabajo del Agente 3 que quedó sin terminar (no se cerró con "
                  "`done`). No se ha relanzado nada."]
        for m in misiones:
            d = m["datos"]
            horas = max(0.0, (_time_mm.time() - float(d.get("timestamp") or 0)) / 3600)
            cuando = f"hace {int(horas * 60)} min" if horas < 1 else f"hace {horas:.0f} h"
            donde = ""
            if m.get("nodo"):
                try:
                    from core.tareas import nombre_del_equipo_del_carril, carril_del_equipo
                    donde = f" En el equipo «{nombre_del_equipo_del_carril(carril_del_equipo(m['nodo']))}»."
                except Exception:
                    donde = ""
            pendiente = ""
            try:
                if d.get("workspace_dir"):
                    from core.todo_store import TodoStore
                    pendiente = " ".join(TodoStore(d["workspace_dir"],
                                                   project_root=getattr(m["orq"], "project_root", None))
                                         .pending_summary().split())
            except Exception:
                pendiente = ""
            encargo = " ".join(str(d.get("task") or "").split())
            lineas.append(f"- Encargo: «{encargo[:300]}{'…' if len(encargo) > 300 else ''}». Iba por el turno "
                          f"{int(d.get('turn') or 0)}; se guardó {cuando}. Carpeta: "
                          f"{d.get('workspace_dir') or 'la de trabajo'}.{donde} "
                          f"Pendiente: {pendiente or 'no consta en su lista'}.")
        lineas.append("Esto no lo escribió el usuario. Decide tú si se lo cuentas ahora; si lo haces, en una o dos "
                      "frases, y ofrécele seguir con «continúa» (`\"action\": \"continue\"`"
                      + (", con `\"dispositivo\"` si es de otro equipo" if any(m.get("nodo") for m in misiones)
                         else "") + "). No la relances sin que te lo pida.")
        return "\n".join(lineas)

    async def _avisar_mision_a_medias(self) -> bool:
        """Al arrancar, avisa a Atlas de una misión a medias una sola vez, como evento del sistema
        por el canal de origen; si vino de WhatsApp, espera a que conecte.

        Devuelve si el evento salió.
        """
        import time as _time_av
        if getattr(self, "_aviso_de_arranque_hecho", False):
            return False
        self._aviso_de_arranque_hecho = True
        misiones = self._misiones_a_medias_sin_avisar()
        # La misión de escritorio no tiene punto de control, pero sí memoria, y de ella se
        # recupera.
        escritorio = self._escritorio_a_medias()
        if not misiones and not escritorio:
            return False
        origen = next((m["datos"].get("origen") for m in misiones
                       if isinstance(m["datos"].get("origen"), dict)), None)
        if origen is None and escritorio and isinstance(escritorio.get("origen"), dict) \
                and escritorio["origen"].get("channel"):
            origen = escritorio["origen"]
        if origen and origen.get("channel") == "whatsapp":
            hasta = _time_av.monotonic() + self.ESPERA_DEL_AVISO_DE_ARRANQUE
            while not self._canal_listo_para_programadas(origen) and _time_av.monotonic() < hasta:
                await asyncio.sleep(2)
            if not self._canal_listo_para_programadas(origen):
                origen = None
        contado = self._contar_el_escritorio_a_medias(escritorio, origen) if escritorio else False
        # Si mientras tanto se retomó con «continúa», no hay nada que contar.
        misiones = [m for m in misiones if not getattr(m["orq"], "_in_mission", False)]
        if not misiones:
            return contado
        try:
            from core.tunnel_server import _encolar_evento_del_sistema as _evento_mm
            salio = bool(_evento_mm("mision_a_medias", self._texto_de_mision_a_medias(misiones),
                                    datos={"origen": dict(origen)} if isinstance(origen, dict) else None))
        except Exception as e:
            from rich.markup import escape as _esc_mm
            console.print(f"[yellow]⚠️ No pude contarle a Atlas la misión a medias: {_esc_mm(str(e))}[/yellow]")
            return False
        if not salio:
            console.print("[yellow]⚠️ Había una misión a medias y no pude contársela a Atlas (sin panel).[/yellow]")
        return salio

    @staticmethod
    def _escritorio_a_medias() -> dict:
        """Devuelve la misión de escritorio cortada por un reinicio y aún no contada: su memoria
        sigue «en curso», es de un arranque anterior y tiene menos de 6 h. `{}` si no hay.
        """
        import time as _t_ea
        try:
            from escritorio.agente import ARRANQUE, leer_la_memoria
            m = leer_la_memoria()
            al_dia = float(m.get("al_dia") or 0)
        except Exception:
            return {}
        if not m.get("en_curso") or m.get("avisada") or not al_dia or al_dia >= ARRANQUE \
                or _t_ea.time() - al_dia > 6 * 3600:
            return {}
        return m

    def _contar_el_escritorio_a_medias(self, m: dict, origen) -> bool:
        """Cuenta a Atlas una vez qué se cortó, por dónde iba y cómo seguir; no se relanza sola.

        Si la PC es otra, la nombra y pide delegar con su `dispositivo`; si ya no está, no
        promete seguir.
        """
        import time as _t_ea
        encargo = " ".join(str(m.get("tarea") or "").split())
        minutos = max(0, int((_t_ea.time() - float(m.get("inicio") or m.get("al_dia") or _t_ea.time())) / 60))
        pasos = "\n".join(str(p) for p in (m.get("pasos") or [])[-6:])
        try:
            from escritorio.agente import pc_de_la_memoria
            donde = pc_de_la_memoria(m)
        except Exception:
            donde = {"principal": True}
        if donde.get("principal", True):
            en_cual, seguir = "", ("Cuéntaselo en una frase y ofrécele seguir. Si dice que sí, delega otra vez al escritorio "
                                   "con lo que falta: le llega lo que hizo esta. No la relances por tu cuenta.")
        elif donde.get("dispositivo"):
            en_cual = f" en {donde['nombre']}"
            seguir = ("Esa PC no es su principal. Cuéntaselo en una frase y ofrécele seguir allí. Si dice que sí, delega "
                      f"otra vez al escritorio con lo que falta y con \"dispositivo\": \"{donde['dispositivo']}\": así le "
                      "llega lo que hizo esta (sin él iría a su PC principal, y allí no le llega). No la relances por tu "
                      "cuenta.")
        else:
            en_cual = f" en {donde['nombre']}"
            seguir = ("Esa PC ya no está entre sus equipos (si era una PC temporal, caducó): allí no se puede seguir. "
                      "Cuéntaselo en una frase, con lo último que hizo, sin ofrecerle seguir allí. No la relances por tu "
                      "cuenta, tampoco en su PC principal.")
        texto = ("[EVENTO DEL SISTEMA: SE CORTÓ UNA TAREA DE ESCRITORIO]\n"
                 f"Al reiniciarte se cortó la tarea de escritorio «{encargo[:300]}{'…' if len(encargo) > 300 else ''}»"
                 f"{en_cual} (empezó hace {minutos} min; iba por el turno {m.get('turno') or 0}).\n"
                 + (f"Lo último que hizo:\n{pasos}\n" if pasos else "")
                 + seguir)
        try:
            from core.tunnel_server import _encolar_evento_del_sistema as _evento_ea
            salio = bool(_evento_ea("escritorio_a_medias", texto,
                                    datos={"origen": dict(origen)} if isinstance(origen, dict) else None))
        except Exception as e:
            from rich.markup import escape as _esc_ea
            console.print(f"[yellow]⚠️ No pude contarle a Atlas la tarea de escritorio cortada: {_esc_ea(str(e))}[/yellow]")
            return False
        if salio:
            try:
                from escritorio.agente import guardar_la_memoria, leer_la_memoria
                ahora = leer_la_memoria()
                if ahora.get("inicio") == m.get("inicio"):      # si ya empezó otra, esa no se toca
                    guardar_la_memoria(dict(ahora, en_curso=False, avisada=True,
                                            resultado=ahora.get("resultado") or "Se cortó: Atlas se reinició en medio."))
            except Exception:
                pass
        return salio

    async def _destino_de_una_habilidad(self, nombre: str, descripcion: str, cuerpo: str) -> tuple:
        """Devuelve `(destino, motivo)` de una habilidad descargada: «escritorio» si maneja un
        programa con ventana, «general» si sirve para programar o trabajar con ficheros. Sin
        respuesta, `("", "")`.
        """
        mensajes = [
            {"role": "system", "content": (
                "Clasificas una habilidad (un manual de instrucciones) que se va a instalar en Atlas. Hay dos destinos:\n"
                "- \"general\": la usa el agente de sistema, que programa, crea y edita ficheros, hace documentos, webs, "
                "auditorías y ejecuta comandos. Casi todas las habilidades de desarrollo, diseño web, datos o "
                "documentos por código van aquí.\n"
                "- \"escritorio\": la usa el agente que maneja con ratón y teclado los programas con ventana de la PC "
                "del usuario (Excel, CapCut, Photoshop, un juego, el Explorador). Van aquí los manuales de CÓMO USAR "
                "un programa por su interfaz: menús, botones, atajos, flujos de trabajo en pantalla.\n"
                "Lee la habilidad y decide. El motivo, en una frase concreta sobre ESTA habilidad (qué enseña y quién "
                "lo usa), sin fórmulas.\n"
                'Responde SOLO con este JSON: {"destino": "general" o "escritorio", "motivo": "…"}')},
            {"role": "user", "content": f"Nombre: {nombre}\nDescripción: {descripcion}\n\nContenido:\n{str(cuerpo)[:6000]}"},
        ]
        try:
            resp = await asyncio.wait_for(self.api.chat_completion(
                mensajes, parse_json=True, agent_source="conversational", max_tokens=300, reasoning_effort="none"),
                timeout=40.0)
            datos = resp.get("data") if isinstance(resp, dict) else None
            if isinstance(datos, dict):
                return str(datos.get("destino") or ""), str(datos.get("motivo") or "")
        except Exception as e:
            from rich.markup import escape as _esc_dh
            console.print(f"[yellow]⚠️ No pude decidir el destino de la habilidad: {_esc_dh(str(e))}[/yellow]")
        return "", ""

    def _devolver_el_donde_a_atlas(self, rotulo: str, motivo: str, task: str) -> bool:
        """No se lanza una misión sin saber dónde: vuelve a Atlas con los equipos en línea.
        Nunca se elige otro equipo por su cuenta: podría ser el de un tercero.
        A la tercera vez seguida en 2 min, ya no se avisa.
        """
        import time as _t_donde
        clave = (rotulo, motivo, task)
        previa = getattr(self, "_ultimo_donde_devuelto", None)
        ahora = _t_donde.time()
        veces = (previa[2] + 1) if (previa and previa[0] == clave and ahora - previa[1] < 120) else 1
        self._ultimo_donde_devuelto = (clave, ahora, veces)
        if veces > 2:
            console.print(f"[yellow]⚠️ Misma delegación sin destino por {veces}ª vez: no se le vuelve a "
                          f"devolver a Atlas ({motivo}).[/yellow]")
            return False
        try:
            from core.node_manager import node_manager as _nm_d
            en_linea = _nm_d.obtener_nodos_online()
            principal = _nm_d.obtener_nodo_activo()
        except Exception:
            en_linea, principal = [], None
        if en_linea:
            equipos = "; ".join(
                f"«{n.nombre_visible}» ({'su PC principal, ' if principal is not None and n.node_id == principal.node_id else ''}"
                f"{'temporal' if n.tipo == 'temporal' else 'permanente'})"
                for n in en_linea)
        else:
            equipos = "ninguno"
        texto = (
            f"[EVENTO DEL SISTEMA: {rotulo}]\n"
            f"NO se ha lanzado nada: {motivo}.\n"
            f"La tarea era: «{task}».\n"
            f"Equipos en línea ahora: {equipos}.\n"
            "Esto no lo escribió el usuario. Si hay algún equipo en línea, pregúntale DÓNDE lo quiere, con "
            "tus palabras y nombrando los que hay; cuando te conteste, confírmaselo en una frase (\"vale, "
            "procedemos en el proyector\") y delega en ese mismo turno: con \"dispositivo\" si es otro "
            "equipo; con \"target\": \"vps\" si es el servidor, o \"pc\" si es su PC principal. Si no hay "
            "ninguno, díselo y dile qué ejecutable tendría que abrir. No digas que ya empezaste."
        )
        try:
            from core.tunnel_server import _encolar_evento_del_sistema as _evento_donde
            return bool(_evento_donde("falta_el_donde", texto))
        except Exception as e:
            console.print(f"[yellow]⚠️ No pude devolverle a Atlas la pregunta de dónde: {e}[/yellow]")
            return False

    def _equipo_de_la_delegacion(self, data):
        """Devuelve `(nodo, motivo)` del equipo pedido (`dispositivo` o `target`).
        Sin equipo pedido, `(None, "")`; si no es usable, `(None, motivo)`: no se lanza.
        «El servidor» o «la nube» dan `target = "vps"`.
        """
        from os_agent.remote_dispatch import normalizar_target
        pedido = str(data.get("dispositivo") or data.get("equipo") or "").strip()
        del_dispositivo = bool(pedido)
        if not pedido:
            crudo = data.get("target") or data.get("destino") or data.get("maquina")
            if crudo and normalizar_target(crudo) is None:
                pedido = str(crudo).strip()
        if not pedido:
            return None, ""
        try:
            from core.node_manager import (node_manager as _nm_eq, _palabras_de_nombre,
                                           _palabras_del_dueno, _PALABRAS_DE_LA_PRINCIPAL)
            # Se descartan las palabras del nombre del usuario, como en `resolver_dispositivo`: «la
            # PC de X» es la PC.
            _dueno = _palabras_del_dueno()
            palabras = [p for p in _palabras_de_nombre(pedido) if p not in _dueno]
            if palabras and all(normalizar_target(p) == "vps" for p in palabras):
                data["target"] = "vps"
                return None, ""
            res = _nm_eq.resolver_dispositivo(pedido)
        except Exception as e:
            return None, f"no se pudo consultar los equipos ({e})"
        nodo = res.get("nodo")
        if nodo is None:
            candidatos = res.get("candidatos") or []
            if candidatos:
                return None, "«%s» puede ser %s" % (
                    pedido, " o ".join(f"«{c.nombre_visible}»" for c in candidatos))
            if palabras and all(p in _PALABRAS_DE_LA_PRINCIPAL or normalizar_target(p) == "pc"
                                for p in palabras):
                data["target"] = "pc"
                return None, ""
            if not del_dispositivo:
                return None, ""
            return None, f"no hay ningún equipo que se llame «{pedido}»"
        if not (nodo.online and nodo.ws is not None and not nodo.esta_expirado):
            return None, f"«{nodo.nombre_visible}» está apagado o desconectado"
        return nodo, ""

    @staticmethod
    def _es_respuesta_del_donde(texto: str) -> bool:
        """Indica si un mensaje responde a «¿dónde lo quieres?» y no es una orden.

        Solo cuenta una frase corta con un sitio, con «hazlo» o «mejor» como mucho. «Cierra
        Windows Update» es una orden.
        """
        limpio = str(texto or "").strip(" ¿?¡!.,;:")
        if not limpio or len(limpio.split()) > 6:
            return False
        try:
            from core.node_manager import node_manager as _nm_r, _palabras_de_nombre
            from os_agent.remote_dispatch import normalizar_target
        except Exception:
            return False
        resto = _palabras_de_nombre(limpio)
        if not resto or len(resto) > 3:
            return False
        de_equipos = set()
        for n in list(_nm_r._nodos.values()):
            for c in (n.apodo, n.name, n.hostname):
                de_equipos.update(_palabras_de_nombre(c))
        sitio = [p for p in resto if normalizar_target(p) or p in de_equipos]
        otras = set(resto) - set(sitio)
        de_respuesta = {"hazlo", "hacerlo", "mejor", "ahi", "alli", "alla", "aqui", "pues", "si",
                        "vale", "dale", "ok", "ponlo", "abrelo", "porfa", "favor", "por", "mismo"}
        return bool(sitio) and otras <= de_respuesta

    def _fabricar_orquestador_de_busqueda(self):
        """Orquestador de navegación aparte para la búsqueda por API (fast_search), con memoria
        propia: no toca la navegación gráfica activa.
        """
        from core.orchestrator import NavigationOrchestrator
        from core.memory import SessionMemory
        base = self.orchestrator
        if not base:
            return None
        return NavigationOrchestrator(
            base.api, base.planner, base.executor, SessionMemory(), base.controller
        )

    def emit_conversational_context(self):
        """No hace nada: el indicador de contexto lo fija `api_client.chat_completion` con los
        `prompt_tokens` reales.

        Se mantiene por compatibilidad; no emite estimaciones por caracteres.
        """
        pass

    def _obtener_directorio_trabajo_activo(self) -> str:
        """Obtiene la ruta absoluta del directorio de trabajo activo sincronizado entre GUI, entorno y orquestador."""
        import os
        candidatos = []
        if self.os_orchestrator and hasattr(self.os_orchestrator, "workspace_dir"):
            candidatos.append(self.os_orchestrator.workspace_dir)
        if self.agent:
            if hasattr(self.agent, "gui") and self.agent.gui and hasattr(self.agent.gui, "workspace_dir"):
                candidatos.append(self.agent.gui.workspace_dir)
            if hasattr(self.agent, "os_orchestrator") and self.agent.os_orchestrator and hasattr(self.agent.os_orchestrator, "workspace_dir"):
                candidatos.append(self.agent.os_orchestrator.workspace_dir)
        env_ws = os.environ.get("ATLAS_WORKSPACE_DIR")
        if env_ws:
            candidatos.append(env_ws)

        project_root = os.path.abspath(os.getcwd())
        default_ws = os.path.abspath(os.path.join(project_root, "workspace"))

        elegido = default_ws
        for c in candidatos:
            if c:
                try:
                    c_abs = os.path.abspath(c)
                    if c_abs != default_ws and c_abs != project_root and os.path.exists(c_abs):
                        elegido = c_abs
                        break
                except Exception:
                    pass

        if self.os_orchestrator and hasattr(self.os_orchestrator, "workspace_dir"):
            self.os_orchestrator.workspace_dir = elegido
        if self.agent and hasattr(self.agent, "os_orchestrator") and self.agent.os_orchestrator:
            self.agent.os_orchestrator.workspace_dir = elegido

        return elegido

    @staticmethod
    def _estado_navegador_segun_sentinel(status_text: str, current_url: str):
        """Si el Chrome de la PC sigue abierto tras reiniciar Atlas, el Sentinel lo indica en
        `navegador` del nodo y se reutiliza.

        Sin ese dato, devuelve los valores recibidos sin cambios.
        """
        try:
            from core.node_manager import node_manager
            for nodo in node_manager.obtener_nodos_online():
                nav = getattr(nodo, "navegador", None) or {}
                if not nav.get("abierto"):
                    continue
                pestanas = [p for p in (nav.get("pestanas") or []) if isinstance(p, dict)]
                titulos = "; ".join(
                    f"«{(p.get('titulo') or p.get('url') or '')[:60]}»" for p in pestanas[:4])
                status_text = (
                    f"ABIERTO en la PC del usuario ({getattr(nodo, 'name', 'PC')}) desde antes de este "
                    f"arranque, {len(pestanas)} pestaña(s){': ' + titulos if titulos else ''}. "
                    "En la próxima navegación Atlas se reengancha a él sin abrir otro."
                )
                if pestanas and pestanas[0].get("url"):
                    current_url = pestanas[0]["url"]
                break
        except Exception:
            pass
        return status_text, current_url

    async def get_chat_messages(self, current_text: str, bypass_cortex: bool = False,
                                es_delegacion: bool = False, notas_del_turno: str = "",
                                imagen_del_resultado: "dict | None" = None):
        from os_agent.mission_setup import _is_system_root
        from core.models import modelo_no_ve_imagenes as _no_ve_imagenes
        # Lo abierto en la PC se pide ya y se recoge más abajo: hasta 1,5 s por el túnel.
        # Su error se recoge aunque algo falle antes.
        try:
            from escritorio import ventanas as _ventanas_de_su_pc
            _tarea_de_lo_abierto = asyncio.ensure_future(_ventanas_de_su_pc.abierto_en_la_pc())
            _tarea_de_lo_abierto.add_done_callback(lambda t: t.cancelled() or t.exception())
        except Exception:
            _tarea_de_lo_abierto = None
        page = self.orchestrator.controller.page
        is_browser_active = page is not None and not page.is_closed()
        status_text = "ACTIVO (abierto)" if is_browser_active else "INACTIVO (cerrado/apagado)"
        current_url = "Ninguna"
        if is_browser_active:
            try:
                current_url = page.url
            except Exception:
                pass
        else:
            status_text, current_url = self._estado_navegador_segun_sentinel(status_text, current_url)

        bg_context = ""
        loaded_note_ids = []
        
        active_cwd = self._obtener_directorio_trabajo_activo()

        # Contactos de WhatsApp nombrados: salen de la libreta local, sin modelo, y van a la línea
        # del córtex. Se inyectan junto a los contactos a mano.
        _agente_whatsapp = getattr(getattr(self.agent, "gui", None), "whatsapp_agente", None) if self.agent else None
        recuerdo_whatsapp, recordados_whatsapp = "", []
        if _agente_whatsapp and not bypass_cortex:
            try:
                recuerdo_whatsapp, recordados_whatsapp = _agente_whatsapp.recuerdo_de_contactos(current_text)
            except Exception as e_wa:
                from rich.markup import escape
                console.print(f"[dim yellow]⚠️ No se pudo mirar la memoria de WhatsApp ({escape(str(e_wa))}).[/dim yellow]")

        if not bypass_cortex:
            # Sin plazo propio: se espera al córtex aunque el modelo sea lento, sin plan B.
            # El cliente de la API ya reintenta los fallos transitorios.
            import time as _t_cortex
            _cortex_desde = _t_cortex.monotonic()
            # El repaso va al córtex como pregunta, no como orden: con el evento entero no ve la
            # rutina. Las notas de hoy entran siempre, delante.
            _consulta_del_repaso, _notas_de_hoy = "", []
            _programada_actual = getattr(self, "_programada_del_turno", "") or ""
            if _programada_actual and str(current_text or "").startswith("[EVENTO DEL SISTEMA: TAREA PROGRAMADA"):
                try:
                    _consulta_del_repaso = self.programadas.consulta_del_repaso(_programada_actual)
                    if _consulta_del_repaso:
                        _notas_de_hoy = self.obsidian_memory.notas_para_el_dia(self.programadas.dia_del_usuario())
                except Exception as e_rep:
                    console.print(f"[dim yellow]⚠️ Repaso: no pude preparar la memoria del día ({e_rep}).[/dim yellow]")
            try:
                bg_context, loaded_note_ids = await self.obsidian_memory.load_background_context(
                    _consulta_del_repaso or current_text,
                    self.memory.compact_history,
                    self.api,
                    active_folder=active_cwd,
                    recordados=recordados_whatsapp,
                )
            except Exception as e_mem:
                # Si el córtex falla tras sus reintentos, se responde sin memoria de largo plazo,
                # nunca volcando todo el wiki.
                console.print(f"[dim yellow]⚠️ El córtex de memoria no pudo evaluar el contexto ({e_mem}). Se responde sin memoria de largo plazo.[/dim yellow]")
            if _notas_de_hoy:
                # Una sola inyección, con su presupuesto: las del día delante.
                _juntas = list(_notas_de_hoy) + [n for n in (loaded_note_ids or []) if n not in _notas_de_hoy]
                try:
                    _ctx_hoy, _ids_hoy = self.obsidian_memory._inject_notes(_juntas, etiqueta="LO QUE SABES DE ÉL PARA HOY")
                    if _ids_hoy:
                        bg_context, loaded_note_ids = _ctx_hoy, _ids_hoy
                        console.print(f"[dim]📄 [Repaso] Notas de hoy: {', '.join(_ids_hoy)}.[/dim]")
                except Exception as e_hoy:
                    console.print(f"[dim yellow]⚠️ Repaso: no pude inyectar las notas de hoy ({e_hoy}).[/dim yellow]")
            elif _consulta_del_repaso:
                console.print("[dim]📄 [Repaso] Ninguna nota habla de hoy.[/dim]")
            # Lo que tardó, para la línea [Turno] (ver `_contar_el_reloj_del_turno`).
            _reloj = getattr(self, "_reloj_del_turno", None)
            if isinstance(_reloj, dict):
                _reloj["cortex_s"] = _t_cortex.monotonic() - _cortex_desde

        if hasattr(self.api, "gui") and self.api.gui:
            try:
                self.api.gui.update_active_memories_signal.emit(loaded_note_ids)
            except Exception as e_sig:
                import logging
                logging.getLogger("atlas").debug(f"Error emitiendo update_active_memories_signal: {e_sig}")

        import os
        # La hora es la del usuario, no la del equipo donde corre el proceso (el servidor puede
        # estar en UTC). La verdad sale de `core/entorno.py`.
        from core.entorno import fecha_y_hora_para_prompt
        local_time_str = fecha_y_hora_para_prompt()

        # La ubicación va en el perfil, solo con permiso del usuario, y se lee de caché.
        # Un sitio antiguo sale con su fecha y en pasado.
        _lugar_usuario = ubicacion_para_prompt() if permissions.has_permission("location") else None

        # Dato de perfil: si WhatsApp está vinculado ahora mismo.
        # El estado real está en core/gui.py::whatsapp_state, alimentado por modulos/whatsapp/.
        _whatsapp_gui = getattr(self.agent, "gui", None) if self.agent else None
        _whatsapp_state = getattr(_whatsapp_gui, "whatsapp_state", None) if _whatsapp_gui else None
        if _whatsapp_state and _whatsapp_state.get("status") == "connected":
            _telefono_wa = _whatsapp_state.get("phone") or "?"
            _estado_whatsapp_str = f"Sí, conectada (número +{_telefono_wa})."
        else:
            _estado_whatsapp_str = "No, no está vinculado en esta sesión."

        # Responde igual hable o no por voz; el chat es el registro de lo hablado.
        # `limpiar_para_voz` de cada canal quita enlaces y marcas.
        _origen_turno = getattr(self, "turno_origen", None) or {}
        _canal_str = ("WhatsApp (tu chat de admin; lo que respondas le llega ahí, y los ficheros como adjunto)"
                      if _origen_turno.get("channel") == "whatsapp"
                      else "el panel de Atlas (el chat de la interfaz; los ficheros aparecen como enlace de descarga debajo de tu mensaje)")
        # Lo que el usuario pide que dure se decide en cada respuesta con su `etiqueta`.
        # Lo que se dice en voz o se escribe ya no se guarda.
        try:
            from modulos.whatsapp import configuracion as _conf_voz
            _avisa_llamadas = _conf_voz.avisar_llamadas()
        except Exception:
            _avisa_llamadas = True
        if not _avisa_llamadas:
            _canal_str += ". No le avisas de las llamadas que suenan: te lo pidió (`avisar_llamadas` false)"
        # Llamadas que suenan: un «contéstale» coge la llamada (`contestar_llamada`).
        # Va en el turno, no en lo fijo del prompt: no rompe la caché.
        try:
            _router_wa = getattr(_whatsapp_gui, "whatsapp", None) if _whatsapp_gui else None
            _f_suenan = getattr(_router_wa, "quien_suena_ahora", None)
            _suenan = [str(x) for x in (_f_suenan() or [])] if callable(_f_suenan) else []
        except Exception:
            _suenan = []
        if _suenan:
            _canal_str += ". Llamada sonando ahora: " + ", ".join(_suenan)
        # Llamada recién colgada, si aún se puede devolver. Con ella, «contéstale» usa
        # `contestar_llamada`. Lo decide el router; va en el turno.
        try:
            _f_colgo = getattr(_router_wa, "quien_acaba_de_colgar", None)
            _colgaron = [str(x) for x in (_f_colgo() or [])] if callable(_f_colgo) else []
        except Exception:
            _colgaron = []
        if _colgaron:
            _canal_str += ". Llamada que acaba de colgar: " + ", ".join(_colgaron)
        # Recados de llamada abiertos. Van en lo del turno, no en el system.
        try:
            _f_recados = getattr(_router_wa, "recados_abiertos", None)
            _recados_ll = [str(x) for x in (_f_recados() or [])] if callable(_f_recados) else []
        except Exception:
            _recados_ll = []
        if _recados_ll:
            _canal_str += ". Recado de llamada abierto: " + "; ".join(_recados_ll)
        if _origen_turno.get("channel") == "whatsapp":
            _canal_str += (". Notas de voz: decides tú en cada respuesta (`etiqueta` voz; sin ella, escrito), con "
                           "lo que él te haya pedido en la conversación")
            _canal_str += COMO_LE_LLEGO.get(getattr(self, "_entrega_anterior", ""), "")
        # Si la voz está caída, el turno lo dice para que no prometa audios.
        # No se importa core.voice: sin uso en este arranque no hay fallo.
        _f_caida = getattr(sys.modules.get("core.voice"), "voz_caida", None)
        _sin_voz = _f_caida() if callable(_f_caida) else None
        if _sin_voz:
            _canal_str += (f". Ahora mismo tu voz NO está saliendo ({_sin_voz['motivo']}): lo que iría en voz le llega "
                           "escrito; si todavía no lo sabe, díselo en una frase")
        system_prompt = PromptManager.get_conversational_prompt(
            inject_skills=True,
            inject_browser=True,
            inject_cwd=True,
            local_time_str=local_time_str,
            user_location_str=_lugar_usuario or "",
            whatsapp_status_str=_estado_whatsapp_str,
            canal_str=_canal_str,
        )
        system_content = system_prompt["content"]
        # Guarda el último prompt de sistema enviado para inspeccionarlo en `datos/depuracion/`
        # y en el log admin de WhatsApp (ver `_enviar_a_whatsapp`).
        self._ultimo_prompt_sistema = system_prompt

        # Inyección incondicional del Estado del Navegador
        system_content += (
            f"\n\n## ESTADO EN TIEMPO REAL DEL NAVEGADOR ATLAS:\n"
            f"- **Navegador Playwright**: {status_text}\n"
            f"- **URL Actual Abierta**: {current_url}\n"
            f"- *Nota*: Si el navegador está INACTIVO y el usuario te pide una tarea web, "
            f"selecciona la acción `navigate` para abrirlo automáticamente e ir a la URL de destino.\n"
        )

        # Estado del permiso de ubicación. Se pide una vez y se recuerda; dice si la ubicación real
        # ya se puede usar.
        _loc_status = permissions.permission_status("location")
        if _loc_status is True:
            _loc_status_text = "CONCEDIDO — ya puedes usar la ubicación real del usuario sin volver a preguntar."
        elif _loc_status is False:
            _loc_status_text = "DENEGADO — no la uses; si la tarea la requiere de verdad, puedes preguntar una sola vez si quiere reconsiderar."
        else:
            _loc_status_text = "NUNCA PREGUNTADO — si la tarea la requiere, debes pedir permiso por chat antes de delegar (no delegues todavía)."
        system_content += (
            f"\n\n## PERMISOS DEL USUARIO:\n"
            f"- **Ubicación (`location`)**: {_loc_status_text}\n"
        )

        _os_orch = getattr(self, "os_orchestrator", None)
        _con_sesion_principal = bool(_os_orch and hasattr(_os_orch, "has_active_session")
                                     and _os_orch.has_active_session())
        # Sesiones activas de los otros equipos.
        # Se lee con getattr: el banco, sin bucle, no la tiene y equivale a ninguna.
        _sesiones_eq = []
        _f_sesiones = getattr(self, "_sesiones_de_los_equipos", None)
        if callable(_f_sesiones):
            try:
                _sesiones_eq = _f_sesiones()
            except Exception:
                _sesiones_eq = []
        _lineas_eq = ""
        if _sesiones_eq:
            try:
                from core.node_manager import node_manager as _nm_est
                _nodos_est = dict(_nm_est._nodos)
            except Exception:
                _nodos_est = {}

            def _equipo_est(nid):
                n = _nodos_est.get(nid)
                if n is None:
                    return f"«{nid}»"
                return f"«{n.nombre_visible}» ({'en línea' if n.online else 'apagado'})"

            _lineas_eq = (
                "- **Misiones que se pueden continuar en otros equipos** (la más reciente primero): "
                + "; ".join(f"{_equipo_est(nid)}: «{info.get('task') or 'sin tarea'}», turno {info.get('turn', 0)}"
                            for nid, _o, info in _sesiones_eq) + ".\n"
            )
            # La elige el mismo que la retoma: ver `_la_que_retoma_un_continue`.
            _nid_reciente = ConversationalLoop._la_que_retoma_un_continue(_sesiones_eq, _os_orch)[0]
            if _nid_reciente is not None:
                _n_reciente = _nodos_est.get(_nid_reciente)
                _cual = f"la de «{_n_reciente.nombre_visible if _n_reciente is not None else _nid_reciente}»"
            else:
                _cual = "la de su PC principal o el servidor (la de arriba)"
            _lineas_eq += (f"- **Un `\"action\": \"continue\"` sin `\"dispositivo\"` retoma la MÁS RECIENTE**: "
                           f"ahora, {_cual}. Para otra, di cuál con `\"dispositivo\"`.\n")
        if _con_sesion_principal:
            _s_info = _os_orch.get_active_session_info()
            system_content += (
                f"\n\n## ESTADO EN TIEMPO REAL DEL AGENTE 3 (OS DEVELOPER):\n"
                f"- **Sesión activa en memoria**: SÍ (con historial y proyecto cargados)\n"
                f"- **Última tarea ejecutada**: {_s_info.get('task', 'Desarrollo previo')}\n"
                f"- **Directorio de trabajo**: {_s_info.get('workspace_dir', 'workspace')}\n"
                f"- **Turnos completados**: {_s_info.get('turn', 0)}\n"
                f"- **REGLA DE CONTINUIDAD CRÍTICA**: Si el usuario te pide modificar, corregir, probar o continuar sobre este proyecto (ej: 'corrige el botón', 'cambia X cosa', 'agrégale tal función'), debes delegar a `os_developer` usando `\"action\": \"continue\"`. De esta forma el agente reanuda su memoria y modifica los archivos directamente sin reanalizar el proyecto desde cero. Si el usuario te pide un proyecto nuevo o un encargo no relacionado, delega con `\"action\": \"new\"` para comenzar limpio.\n"
                f"{_lineas_eq}"
            )
        elif _lineas_eq:
            system_content += (
                f"\n\n## ESTADO EN TIEMPO REAL DEL AGENTE 3 (OS DEVELOPER):\n"
                f"- **Sesión activa en memoria**: NINGUNA en su PC principal ni en el servidor.\n"
                f"{_lineas_eq}"
            )
        else:
            system_content += (
                f"\n\n## ESTADO EN TIEMPO REAL DEL AGENTE 3 (OS DEVELOPER):\n"
                f"- **Sesión activa en memoria**: NINGUNA (la próxima delegación a `os_developer` comenzará desde cero con `\"action\": \"new\"`).\n"
            )

        # Datos de voz del turno anterior, como dato sin sugerir respuesta (hoy: si la cortaron
        # y cuántas veces seguidas). Cómo reaccionar lo decide el agente.
        _nota_voz = self.nota_de_voz()
        if _nota_voz:
            system_content += f"\n{_nota_voz}\n"

        # Con permiso va el sitio (no coordenadas). La precisión va por {UBICACION_ACTUAL}.
        # La caché de core/location.py se refresca en segundo plano si caduca.
        if _loc_status is True and hace_falta_refrescar():
            # Se llama por la clase, no por la instancia, porque el `_BucleFalso` de los bancos
            # también lo usa.
            ConversationalLoop._al_fondo(self, get_current_location(), "Ubicación")

        # Reutiliza active_cwd: _obtener_directorio_trabajo_activo reescribe workspace_dir
        # en cada llamada, y una misión en marcha usaría otra carpeta.
        cwd_files = []
        project_root = os.path.abspath(os.getcwd())
        rel_cwd = os.path.relpath(active_cwd, project_root)

        is_system_root = _is_system_root(active_cwd, project_root)

        if is_system_root:
            rel_cwd_str = "Ninguno (Sin proyecto activo)"
            cwd_files = ["  (No hay un proyecto activo abierto. Activa un proyecto en el espacio de trabajo para comenzar)"]
        else:
            rel_cwd_str = rel_cwd.replace(os.sep, '/')
            if os.path.exists(active_cwd) and os.path.isdir(active_cwd):
                for entry in os.scandir(active_cwd):
                    try:
                        item_type = "[DIR]" if entry.is_dir() else "[FILE]"
                        cwd_files.append(f"  - {item_type} {entry.name}")
                    except Exception:
                        pass

        files_list_str = "\n".join(cwd_files) if cwd_files else "  (Directorio vacío)"

        # Con un proyecto activo en la PC, el servidor no tiene ninguno: activar en la PC
        # desactiva el del servidor, y se muestra ese.
        pc_activa = ""
        try:
            from core.node_manager import node_manager as _nm_cwd
            _n_cwd = _nm_cwd.obtener_nodo_activo()
            pc_activa = (getattr(_n_cwd, "carpeta_activa", "") or "") if _n_cwd is not None else ""
            _nombre_pc = (getattr(_n_cwd, "name", "") or "tu PC") if _n_cwd is not None else "tu PC"
        except Exception:
            pc_activa, _nombre_pc = "", "tu PC"

        if is_system_root and pc_activa:
            system_content += (
                f"\n\n## DIRECTORIO DE TRABAJO ACTIVO (CWD):\n"
                f"- **Proyecto Activo**: {pc_activa.split('/')[-1]} — EN LA PC DEL USUARIO ('{_nombre_pc}'), "
                f"carpeta `{pc_activa}` dentro de su workspace.\n"
                f"- **En este servidor**: ningún proyecto activo.\n"
                f"- *Importante*: \"el proyecto activo\" es ese, el de su PC. Si te pregunta qué está activo, es este. "
                f"Las misiones que continúen ese trabajo van con \"target\": \"pc\" y arrancan en esa carpeta.\n"
            )
        elif is_system_root:
            system_content += (
                f"\n\n## DIRECTORIO DE TRABAJO ACTIVO (CWD):\n"
                f"- **Estado**: Ningún proyecto específico activo.\n"
                f"- **Ruta Base**: {active_cwd}\n"
                f"- **Ruta Relativa**: {rel_cwd_str}\n"
                f"- *Nota*: Si el usuario te pide crear código o un nuevo desarrollo, "
                f"tu agente `os_developer` creará su espacio dentro de workspace/.\n"
            )
        else:
            proj_name = os.path.basename(active_cwd)
            system_content += (
                f"\n\n## DIRECTORIO DE TRABAJO ACTIVO (CWD):\n"
                f"- **Proyecto Activo**: {proj_name}\n"
                f"- **Ruta Absoluta**: {active_cwd}\n"
                f"- **Ruta Relativa**: {rel_cwd_str}\n"
                f"- **Contenido del Directorio Activo (Primer Nivel)**:\n"
                f"{files_list_str}\n"
                f"- *Importante*: Tu directorio de trabajo activo actual es '{proj_name}' ({rel_cwd_str}). "
                f"Si el usuario te pide crear código, modificar archivos, ejecutar comandos o continuar el trabajo, "
                f"tu agente `os_developer` operará en este proyecto. Reconócelo abiertamente ante el usuario.\n"
            )
            
        if bg_context:
            system_content += bg_context

        # Tareas delegadas que siguen en marcha, para responder a «¿cómo vas?» con contexto.
        # El progreso sale de la misma tarjeta que ve el usuario en Tareas.
        tareas_en_marcha = self.tareas.resumen_para_atlas()
        if tareas_en_marcha:
            system_content += "\n\n" + tareas_en_marcha

        # Lo programado, para responder y saber qué id cancelar.
        # Va detrás de lo del turno: cambia a menudo y en el system rompería la caché.
        try:
            _planificador = getattr(self, "programadas", None)
            programado = _planificador.resumen_para_atlas() if _planificador is not None else ""
        except Exception as e:
            programado = ""
            console.print(f"[dim yellow]⚠️ No pude leer lo programado: {e}[/dim yellow]")
        if programado:
            system_content += "\n\n" + programado

        # Agentes propios, con el último parte de cada uno.
        # Permite responder por su estado sin esperar a un nuevo reporte.
        agentes_vivos = self.agentes.resumen_para_atlas()
        if agentes_vivos:
            system_content += "\n\n" + agentes_vivos

        # Lo abierto en la PC del usuario, con lo del turno.
        # Se redacta al recogerlo: la lectura en segundo plano puede quedar desfasada.
        try:
            abierto_en_su_pc = (await _tarea_de_lo_abierto) if _tarea_de_lo_abierto is not None else ""
            if _tarea_de_lo_abierto is not None:
                abierto_en_su_pc = _ventanas_de_su_pc.redactar_lo_abierto()
        except Exception:
            abierto_en_su_pc = ""
        if abierto_en_su_pc:
            system_content += "\n\n" + abierto_en_su_pc

        # Contactos de WhatsApp que esperan una decisión del usuario.
        # Es lo único que pasa de sus chats aquí. El historial no entra, salvo recuerdo_whatsapp.
        if _agente_whatsapp:
            _resumen_contactos = _agente_whatsapp.resumen_pendientes()
            if _resumen_contactos:
                system_content += "\n\n" + _resumen_contactos
            # Lo último que el usuario mandó por WhatsApp, con su ruta. Si envió varios ficheros,
            # se ven los que venían con este mensaje y si hay más entrando.
            _f_mando = getattr(_agente_whatsapp, "lo_que_mando_hace_poco", None)
            _mom = getattr(self, "_momento", None)
            # Lo que aún entra por WhatsApp cuenta como posterior solo si este llegó por ahí
            # (el chat «Tú» va en orden estricto). Desde el panel no se sabe.
            _entrando = (ConversationalLoop._ficheros_entrando(self)
                         if (_mom or {}).get("canal") == "whatsapp" else 0)
            _mando = _f_mando(_mom, _entrando) if callable(_f_mando) else ""
            if _mando and isinstance(_mando, str):
                system_content += "\n\n" + _mando
        if recuerdo_whatsapp:
            system_content += "\n\n" + recuerdo_whatsapp

        if self.agent and getattr(self.agent, "gui", None):
            self.agent.gui.set_firing_nodes_signal.emit(loaded_note_ids)

        # Lo que cambia por mensaje va antes del mensaje del usuario, no en el system.
        # El system fijo deja que la caché reaproveche su principio.
        system_content, lo_del_turno = separar_lo_del_turno(system_content)
        lo_del_turno = "\n\n".join(p for p in (lo_del_turno, str(notas_del_turno or "").strip()) if p)

        messages = [{"role": "system", "content": system_content}]
        
        # Imágenes del turno, de cualquier origen (captura, chat «Tú» de WhatsApp, adjunto).
        # Varias admitidas, un bloque image_url por imagen.
        imagenes = []  # [{"b64","mime","nota"}]

        _cap = getattr(self.orchestrator.controller, "last_screenshot", None)
        if _cap:
            imagenes.append({"b64": _cap, "mime": "image/png",
                             "nota": "[CAPTURA DE PANTALLA ADJUNTA]\nAnaliza esta "
                                     "imagen para responder a la pregunta del usuario."})
            self.orchestrator.controller.last_screenshot = None

        # Imagen del chat «Tú» del turno, emparejada por texto; se toma una vez.
        # Una delegación repite el texto y no es un mensaje nuevo.
        _gui = getattr(self.agent, "gui", None) if self.agent else None
        for _wa in ([] if es_delegacion else tomar_imagenes_de_whatsapp(_gui, current_text)):
            imagenes.append({
                "b64": _wa["b64"],
                "mime": _wa.get("mime") or "image/jpeg",
                "ruta": _wa.get("ruta") or "",
                "nota": _wa.get("nota") or "[IMAGEN ADJUNTA]"
            })

        # Adjuntos de la ventana, que el panel llena al enviar (core/gui.py).
        # Son del mensaje con el que se subieron; una delegación o evento no los recoge.
        _no_es_mensaje_suyo = es_delegacion or getattr(self, "_es_evento_del_sistema", False)
        _adj = (getattr(_gui, "imagenes_pendientes", None)
                if (_gui and not _no_es_mensaje_suyo) else None)
        if _adj:
            for im in _adj:
                if isinstance(im, dict) and im.get("b64"):
                    imagenes.append({
                        "b64": im["b64"],
                        "mime": im.get("mime") or "image/png",
                        "ruta": im.get("ruta") or "",
                        "nota": im.get("nota") or "[IMAGEN ADJUNTA]"
                    })
            _gui.imagenes_pendientes = None

        if imagenes:
            import time as _t
            import base64
            import datetime
            from core.paths import archivos_dir

            for idx, im in enumerate(imagenes):
                if not im.get("ruta"):
                    try:
                        ext = "png" if "png" in (im.get("mime") or "") else "jpg"
                        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                        nom = f"adjunto_{ts}_{idx}_{int(_t.time() % 1000)}.{ext}"
                        ruta_pers = os.path.join(archivos_dir("medios"), nom)
                        with open(ruta_pers, "wb") as f_adj:
                            f_adj.write(base64.b64decode(im["b64"]))
                        im["ruta"] = ruta_pers
                        im["nota"] = (im.get("nota") or "") + f"\n[Ruta física del archivo de imagen en caliente: {ruta_pers}]"
                    except Exception:
                        pass

            _ult = imagenes[-1]
            self._ultima_imagen_recibida = {
                "b64": _ult["b64"],
                "mime": _ult.get("mime") or "image/jpeg",
                "ruta": _ult.get("ruta") or "",
                "ts": _t.time(),
                "origen": getattr(self, "turno_origen", None),
            }

        # El nombre de la cabecera sale de USER_NAME. Un modelo solo de texto no admite image_url:
        # la foto queda en disco y su ruta, en el texto.
        if imagenes:
            try:
                from core.config import get_model_for_role as _modelo_del_rol
                imagenes, current_text = imagenes_para_el_modelo(
                    str(getattr(self.api, "model", "") or _modelo_del_rol("conversational") or ""), imagenes, current_text)
            except Exception:
                pass
        # La foto final de una misión de escritorio se mira solo en su síntesis, sin guardarla.
        # A un modelo sin visión va solo la nota, con la ruta.
        if isinstance(imagen_del_resultado, dict) and imagen_del_resultado.get("b64"):
            try:
                from core.config import get_model_for_role as _modelo_del_rol_final
                _ciego_final = _no_ve_imagenes(str(getattr(self.api, "model", "") or
                                                   _modelo_del_rol_final("conversational") or ""))
            except Exception:
                _ciego_final = False
            if _ciego_final:
                current_text = (f"{current_text}\n\n" if str(current_text or "").strip() else "") + str(
                    imagen_del_resultado.get("sin_ojos") or "")
            else:
                imagenes = list(imagenes) + [{
                    "b64": imagen_del_resultado["b64"], "mime": imagen_del_resultado.get("mime") or "image/jpeg",
                    "ruta": imagen_del_resultado.get("ruta") or "", "nota": imagen_del_resultado.get("nota") or ""}]
        cabecera_historial = f"MEMORIA DE LA SESIÓN DE TRABAJO ACTIVA DE ATLAS Y {_nombre_del_usuario().upper()}:\n"
        history_text = (f"{cabecera_historial}{self.memory.compact_history}\n"
                        "------------------------------------------")
        # Tramos del historial para la caché: el texto no cambia, solo se marcan los cortes.
        # Solo los usa el proveedor que cachea por turnos.
        from core import cache_del_prompt as _cache_del_prompt
        try:
            cortes_del_historial = ([len(cabecera_historial) + c
                                     for c in _cache_del_prompt.cortes_del_historial(self.memory)]
                                    if self.memory.compact_history else [])
        except Exception:
            cortes_del_historial = []

        def _con_cortes(mensaje: dict) -> dict:
            if cortes_del_historial:
                mensaje[_cache_del_prompt.CLAVE_DE_CORTES] = cortes_del_historial
            return mensaje

        if not imagenes:
            # Sin imagen: texto plano, para máxima compatibilidad.
            parts = []
            if self.memory.compact_history:
                parts.append(history_text)
            if lo_del_turno:
                parts.append("\n" + lo_del_turno + "\n")

            parts.append(f"USER: {current_text}")
            messages.append(_con_cortes({"role": "user", "content": "\n".join(parts)}))
        else:
            content_list = []
            if self.memory.compact_history:
                content_list.append({"type": "text", "text": history_text + "\n"})
            if lo_del_turno:
                content_list.append({"type": "text", "text": lo_del_turno + "\n"})

            notas = "\n".join(im["nota"] for im in imagenes)
            if current_text and current_text.strip():
                content_list.append({"type": "text", "text": f"USER: {current_text}\n\n{notas}"})
            else:
                content_list.append({"type": "text", "text": f"USER: {notas}"})

            for im in imagenes:
                content_list.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{im['mime']};base64,{im['b64']}"}
                })
            messages.append(_con_cortes({"role": "user", "content": content_list}))
            
        return messages

    @staticmethod
    def _parsear_evento_del_sistema(user_input):
        """`EVENTO_SISTEMA_SENTINEL + json` → `{"tipo": ..., "texto": ...}`, o `None`.

        Un evento mal formado se descarta: pasarlo como mensaje del usuario sería peor que
        perderlo.
        """
        import json as _json
        crudo = str(user_input)[len(EVENTO_SISTEMA_SENTINEL):]
        try:
            evento = _json.loads(crudo)
        except Exception as e:
            console.print(f"[dim][EVENTO DEL SISTEMA] descartado, JSON ilegible: {e}[/dim]")
            return None
        if not isinstance(evento, dict) or not str(evento.get("texto") or "").strip():
            console.print("[dim][EVENTO DEL SISTEMA] descartado: sin texto[/dim]")
            return None
        salida = {"tipo": str(evento.get("tipo") or "desconocido"), "texto": str(evento["texto"])}
        # La programada sale por su canal, aunque el último mensaje fuera del panel.
        # Solo se aceptan los canales whatsapp y gui; cualquier otro se ignora.
        origen = evento.get("origen")
        if isinstance(origen, dict) and origen.get("channel") in ("whatsapp", "gui"):
            salida["origen"] = {"channel": origen["channel"], "chat_id": origen.get("chat_id") or None}
        if evento.get("programada"):
            salida["programada"] = str(evento["programada"])
        # En un turno de recado de llamada, `llamar` y `send_whatsapp` solo valen
        # para esa persona.
        if str(evento.get("recado") or "").strip():
            salida["recado"] = str(evento["recado"]).strip()
        # El aviso final de un recado trae lo que escribió esa persona. En ese turno
        # solo se le cuenta a él (`solo_contar`); ninguna orden vale.
        if evento.get("solo_contar") is True:
            salida["solo_contar"] = True
        # El parte a mitad de una misión indica cuál es. Si cuando se lee la misión
        # ya terminó, no se cuenta.
        if str(evento.get("tarea") or "").strip():
            salida["tarea"] = str(evento["tarea"]).strip()
        return salida

    def _parte_de_una_mision_que_acabo(self, evento: dict) -> bool:
        """Indica si el parte de una misión ya no está en marcha: se descarta.

        El bucle atiende antes la tarea terminada que la cola:
        un parte justo antes del final puede llegar tras el aviso de fin.
        """
        de_cual = str((evento or {}).get("tarea") or "")
        tareas = getattr(self, "tareas", None)
        if (evento or {}).get("tipo") != "parte_de_agente" or not de_cual or tareas is None:
            return False
        try:
            return not any(de_cual in (t.id, t.id_en_gui) for t in tareas.activas())
        except Exception:
            return False

    def _recado_que_ya_se_cerro(self, evento: dict) -> bool:
        """Indica si el recado de una llamada se cerró en la cola: entonces se descarta.
        El aviso del final no lleva recado y siempre sale.
        """
        clave = str((evento or {}).get("recado") or "")
        router = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if getattr(self, "agent", None) else None
        _peticion = getattr(router, "peticion_del_recado", None)
        if not clave or not callable(_peticion):
            return False
        try:
            return not str(_peticion(clave) or "")
        except Exception:
            return False

    def _origen_del_evento(self, evento: dict) -> dict:
        """Canal por el que se contesta un evento del sistema.
        Si trae canal (una programada), va por él; si no, por donde habló el usuario último.
        WhatsApp sin chat va al chat «Tú»; sin vincular, al panel.
        """
        ultimo = dict(getattr(self, "_ultimo_origen_usuario", None) or {"channel": "gui", "chat_id": None})
        origen = evento.get("origen") if isinstance(evento, dict) else None
        if not isinstance(origen, dict):
            return ultimo
        origen = dict(origen)
        if origen.get("channel") == "whatsapp" and not origen.get("chat_id"):
            chat = ultimo.get("chat_id") if ultimo.get("channel") == "whatsapp" else None
            if not chat:
                router = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if self.agent else None
                chat = (getattr(router, "estado", None) or {}).get("self_chat")
            if not chat:
                return {"channel": "gui", "chat_id": None}
            origen["chat_id"] = chat
        return origen

    def _hay_panel(self) -> bool:
        """Indica si hay un panel conectado (`WebGUIAdapter.panel_conectado`). Sin GUI que lo sepa
        (Atlas en la terminal) o ante la duda, True: se sigue como siempre."""
        gui = getattr(self.agent, "gui", None) if getattr(self, "agent", None) else None
        mirar = getattr(gui, "panel_conectado", None)
        if not callable(mirar):
            return True
        try:
            return bool(mirar())
        except Exception:
            return True

    def _hay_quien_lo_oiga(self) -> bool:
        """Panel conectado o WhatsApp conectado hacia el dueño."""
        return self._hay_panel() or self._canal_listo_para_programadas({"channel": "whatsapp"})

    def _retener_si_nadie_lo_oye(self, evento: dict, crudo: str) -> bool:
        """Guarda un aviso de `AVISOS_QUE_ESPERAN_AL_PANEL` si nadie puede oírlo; True si lo guardó.

        Sale con `soltar_avisos_en_espera`. Un mismo aviso (mismo tipo y dos primeras líneas)
        queda una vez, el último.
        """
        if (evento or {}).get("tipo") not in AVISOS_QUE_ESPERAN_AL_PANEL or self._hay_quien_lo_oiga():
            return False
        import time as _t_av
        lineas = str(evento.get("texto") or "").splitlines()
        clave = (evento.get("tipo"), tuple(lineas[:2]))
        ahora = _t_av.time()
        with _CANDADO_AVISOS:
            espera = [a for a in (getattr(self, "_avisos_en_espera", None) or [])
                      if a["clave"] != clave and ahora - a["llego"] <= CADUCAN_LOS_AVISOS_SEG]
            espera.append({"clave": clave, "llego": ahora, "crudo": crudo})
            self._avisos_en_espera = espera[-TOPE_DE_AVISOS_EN_ESPERA:]
        from rich.markup import escape as _esc_av
        console.print(f"[dim][EVENTO DEL SISTEMA] {_esc_av((lineas or [''])[0])} espera al panel: sin panel ni "
                      f"WhatsApp no hay a quién decírselo.[/dim]")
        return True

    def soltar_avisos_en_espera(self) -> int:
        """Devuelve a la cola de entrada, en orden, los avisos en espera; cuántos.

        Lo llama `web_server` al conectar un panel. Corre en otro hilo: entrega por el bucle,
        como `tunnel_server._encolar_evento_del_sistema`.
        """
        import time as _t_av
        gui = getattr(self.agent, "gui", None) if getattr(self, "agent", None) else None
        cola = getattr(gui, "input_queue", None)
        if cola is None:
            return 0
        with _CANDADO_AVISOS:
            avisos, self._avisos_en_espera = list(getattr(self, "_avisos_en_espera", None) or []), []
        ahora = _t_av.time()
        vivos = [a for a in avisos if ahora - a["llego"] <= CADUCAN_LOS_AVISOS_SEG]
        bucle = getattr(gui, "agent_loop", None)
        try:
            actual = asyncio.get_running_loop()
        except RuntimeError:
            actual = None
        salieron = 0
        for aviso in vivos:
            try:
                if bucle is not None and bucle is not actual and bucle.is_running():
                    bucle.call_soon_threadsafe(cola.put_nowait, aviso["crudo"])
                else:
                    cola.put_nowait(aviso["crudo"])
                salieron += 1
            except Exception as e:
                from rich.markup import escape as _esc_av
                console.print(f"[yellow]⚠️ Un aviso que esperaba al panel no se pudo encolar: {_esc_av(str(e))}"
                              f"[/yellow]")
        if salieron or len(vivos) < len(avisos):
            console.print(f"[dim]📬 Panel conectado: {salieron} aviso(s) que esperaban se atienden ahora"
                          + (f"; {len(avisos) - len(vivos)} caducado(s) se descartan" if len(vivos) < len(avisos)
                             else "") + ".[/dim]")
        return salieron

    def _canal_listo_para_programadas(self, origen) -> bool:
        """Indica si una programada puede salir ya por su canal.
        El panel siempre; WhatsApp, solo con el router `connected`.

        Al arrancar, el motor puede no estar conectado: sin esto, la respuesta no se entrega.
        """
        if not isinstance(origen, dict) or origen.get("channel") != "whatsapp":
            return True
        gui = getattr(self.agent, "gui", None) if getattr(self, "agent", None) else None
        router = getattr(gui, "whatsapp", None)
        if router is None or getattr(gui, "whatsapp_bridge", None) is None:
            return False
        return (getattr(router, "estado", None) or {}).get("status") == "connected"

    def _para_el_historial(self, text):
        """Línea del historial de una programada: su id, si es vigilancia, y su encargo.

        El evento entero solo lo ve el modelo, en su turno.
        """
        if not str(text or "").startswith("[EVENTO DEL SISTEMA: TAREA PROGRAMADA"):
            return text
        try:
            return self.programadas.linea_para_el_historial(text)
        except Exception:
            return str(text).splitlines()[0]

    def _anotar_que_callo(self) -> None:
        """Deja en la tarjeta de la programada que esta vez no hubo nada que decir."""
        programada = getattr(self, "_programada_del_turno", "")
        _anotar = getattr(getattr(self, "programadas", None), "anotar_que_callo", None)
        if programada and _anotar:
            try:
                _anotar(programada)
            except Exception:
                pass

    def _si_callo_en_su_ultima_vuelta(self) -> None:
        """Una vigilancia sin novedades calla, salvo su última vuelta si la repetición caduca:
        ese final es una novedad. Ese turno no puede callar.

        Lo llaman los dos sitios donde un turno calla.
        """
        programada = getattr(self, "_programada_del_turno", "")
        planificador = getattr(self, "programadas", None)
        es_la_ultima = getattr(planificador, "es_la_ultima_vez", None)
        texto_de = getattr(planificador, "texto_de_que_caduco", None)
        try:
            if not (programada and es_la_ultima and texto_de and es_la_ultima(programada)):
                return
            # Avisa una sola vez por tarea, si esa vuelta delegó dos cosas y los dos
            # turnos que las cuentan callan.
            despedidas = getattr(self, "_repeticiones_despedidas", None)
            if despedidas is None:
                despedidas = self._repeticiones_despedidas = set()
            if programada in despedidas:
                return
            origen = getattr(self, "turno_origen", None)
            from core.tunnel_server import _encolar_evento_del_sistema as _evento_fin
            if _evento_fin("repeticion_terminada", texto_de(programada),
                           datos={"origen": dict(origen)} if isinstance(origen, dict) else None):
                despedidas.add(programada)
                console.print(f"[dim]🔔 [Programadas] {programada} dio su última vuelta sin novedades: se le cuenta "
                              "a Atlas para que le diga que terminó.[/dim]")
            else:
                console.print(f"[yellow]⚠️ No pude contarle a Atlas que {programada} terminó (sin panel).[/yellow]")
        except Exception as e:
            from rich.markup import escape as _esc_fin
            console.print(f"[yellow]⚠️ No pude avisar de que {programada} terminó: {_esc_fin(str(e))}[/yellow]")

    @staticmethod
    def _es_otra_delegacion(respuesta) -> bool:
        """Indica si la respuesta del modelo es una delegación (`agent`), no un texto de cierre."""
        datos = (respuesta or {}).get("data") if isinstance(respuesta, dict) else None
        return isinstance(datos, dict) and bool(str(datos.get("agent") or "").strip())

    @staticmethod
    def _con_nota_al_final(mensajes, nota: str) -> list:
        """Devuelve los mensajes con `nota` al final del último, sin tocar los originales.

        Lo anterior no cambia, así que la caché del prompt se aprovecha.
        """
        copia = list(mensajes or [])
        if not copia:
            return copia
        ultimo = dict(copia[-1])
        contenido = ultimo.get("content")
        if isinstance(contenido, str):
            ultimo["content"] = contenido + "\n\n" + nota
        elif isinstance(contenido, list):
            partes = [dict(p) if isinstance(p, dict) else p for p in contenido]
            for parte in reversed(partes):
                if isinstance(parte, dict) and parte.get("type") == "text":
                    parte["text"] = str(parte.get("text") or "") + "\n\n" + nota
                    break
            else:
                partes.append({"type": "text", "text": nota})
            ultimo["content"] = partes
        copia[-1] = ultimo
        return copia

    def _callar_esta_vez(self, respuesta) -> bool:
        """Decide si este turno puede no decir nada.

        Solo una vigilancia sin novedades, con `{"callar": true}` y sin `response`.
        Un fallo nunca calla: `_sin_callar` lo marca.
        """
        programada = getattr(self, "_programada_del_turno", "")
        # Mientras Atlas sigue con un recado de llamada (vuelve a llamar, escribe a esa
        # persona o espera), no se avisa a él: le llega un solo aviso, al final.
        if getattr(self, "_recado_del_turno", "") and not programada:
            # En un recado, sin `response` es callar, tenga o no `callar`: la acción ya salió.
            # Si no, un `{"command": "llamar"}` suelto acabaría como texto crudo.
            datos = respuesta
            if isinstance(datos, dict) and "success" in datos and "data" in datos:
                datos = datos.get("data")
            return isinstance(datos, dict) and not str(datos.get("response") or datos.get("text") or "").strip()
        if not programada or getattr(self, "_sin_callar", False):
            return False
        # El repaso de la mañana también calla si no hay nada que decir, porque no lo
        # pidió él. Un fallo no calla.
        try:
            _es_repaso = getattr(self.programadas, "es_repaso", None)
            if not (self.programadas.es_vigilancia(programada) or (_es_repaso and _es_repaso(programada))):
                return False
        except Exception:
            return False
        datos = respuesta
        if isinstance(datos, dict) and "success" in datos and "data" in datos:
            datos = datos.get("data")
        if not isinstance(datos, dict):
            return False
        callar = datos.get("callar")
        if isinstance(callar, str):
            callar = callar.strip().lower() in ("true", "si", "sí", "1")
        return callar is True and not str(datos.get("response") or datos.get("text") or "").strip()

    def _cerrar_turno_programado(self) -> None:
        """Cierra el turno de una programada.

        Sin delegación, la vuelta queda entregada aquí. Si delegó, la marca el aviso de fin de la
        última tarea (`_anunciar_tarea_terminada`).
        """
        programada, self._programada_del_turno = self._programada_del_turno, ""
        delego, self._programada_delego = self._programada_delego, False
        if delego:
            return
        texto = str(getattr(self, "_texto_atlas_del_turno", "") or "").strip()
        try:
            if texto:
                self.programadas.anotar_visto(programada, texto)
        except Exception as e:
            console.print(f"[yellow]⚠️ No pude guardar lo visto de {programada}: {e}[/yellow]")
        try:
            self.programadas.entregada(programada)
        except Exception as e:
            console.print(f"[yellow]⚠️ No pude dar por entregada {programada}: {e}[/yellow]")

    @staticmethod
    def _separar_chat_admin(user_input):
        """`WHATSAPP_ADMIN_SENTINEL + chat_id + SEP + texto` → `(texto, chat_id)`.

        Sin el centinela del chat «Tú», vuelve tal cual con `chat_id` `None`.
        Lo usan run() y _escuchar: ninguno recibe el centinela.
        """
        crudo = str(user_input)
        if not crudo.startswith(WHATSAPP_ADMIN_SENTINEL):
            return user_input, None
        chat_id, _, texto = crudo[len(WHATSAPP_ADMIN_SENTINEL):].partition(WHATSAPP_ADMIN_SEP)
        return texto, chat_id

    async def _escuchar(self, abrir_escucha):
        """Espera a que el usuario escriba o acabe una tarea.

        Devuelve el texto del usuario, o `None` si fue una tarea terminada.

        La escucha se guarda entre vueltas: soltarla o rehacerla pierde el mensaje.
        """
        if self._escucha_del_usuario is None or self._escucha_del_usuario.cancelled():
            self._escucha_del_usuario = abrir_escucha()
        espera_tarea = asyncio.ensure_future(self.tareas.avisos.get())

        try:
            listas, _ = await asyncio.wait(
                [self._escucha_del_usuario, espera_tarea],
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            espera_tarea.cancel()
            raise

        if espera_tarea in listas:
            # La escucha del usuario se conserva tal cual, esperando o ya con su mensaje,
            # y se atiende en la vuelta siguiente.
            tarea = espera_tarea.result()
            # Anunciar una tarea terminada no es mensaje del usuario: se resetea `_momento`.
            # Así «esto» no se mide contra el mensaje anterior.
            self._momento = None
            await self._anunciar_tarea_terminada(tarea)
            return None

        # `espera_tarea` sigue pendiente: si estuviera lista, habría entrado antes.
        # Cancelarla no pierde nada: lo que llegó se queda en la cola.
        espera_tarea.cancel()
        entrada = self._escucha_del_usuario.result()
        self._escucha_del_usuario = None

        # Respuesta a la pregunta de una tarea de fondo. Solo aquí se lee la cola.
        # Un evento del sistema nunca responde: no lo escribió el usuario.
        es_evento = str(entrada).startswith(EVENTO_SISTEMA_SENTINEL)
        # Quita el centinela de WhatsApp antes de dar la respuesta: con él, «sí» y «no» no
        # valdrían. El resto sigue en `run()`, que separa el canal.
        respuesta, _chat_admin = self._separar_chat_admin(entrada)
        # Lee la pregunta de la tarea antes de entregar la respuesta: al reanudarse,
        # el `finally` de `preguntar_al_usuario` la vacía.
        pregunta = getattr(self.tareas, "_texto_de_la_pregunta", "") or ""
        if not es_evento and self.tareas.entregar_respuesta(respuesta):
            # Registra también la llegada de la respuesta (`_llegada_de`).
            # Si no, un «sí» posterior con el mismo texto tomaría la llegada de uno anterior.
            _llegada_de(entrada)
            console.print(f"\n[bold cyan]Tú:[/bold cyan] {respuesta}"
                          + (" [dim](WhatsApp)[/dim]" if _chat_admin is not None else ""))
            try:
                self._anotar_pregunta_de_una_tarea(pregunta, respuesta, por_whatsapp=_chat_admin is not None)
            except Exception as e:
                # La respuesta ya llegó a la tarea: un fallo al anotarla en la conversación no la
                # afecta.
                console.print(f"[yellow]⚠️ La respuesta llegó a la tarea pero no quedó en la conversación: {e}[/yellow]")
            return None

        return entrada

    async def _delegar_al_fondo(
        self, carril, corutina, peticion, descripcion, etiqueta,
        action_label, category_name, resumir, id_en_gui="", respuesta_directa: str = "",
        gui_chat=None, resp_state=None,
    ):
        """Lanza la delegación y contesta sin esperar.

        Si `respuesta_directa` (`"response"` del JSON) viene vacío, el acuse lo redacta otra
        llamada. `gui_chat` y `resp_state` cierran la burbuja de clasificación en vivo.
        """
        # El modo vuelve ya a «conversational», no al terminar el aviso: con otro modo,
        # `get_chat_messages` salta la consulta de memoria.
        self.active_mode = "conversational"

        # Toma la etiqueta de voz del turno aquí, como el chat de abajo.
        # Si no, se quedaría puesta para la respuesta siguiente.
        pedido_voz = getattr(self, "_voz_del_turno", None)
        self._voz_del_turno = None

        # Para la tarea sustituida (`en_lugar_de`) solo cuando esta ya va a lanzarse. Va antes de
        # mirar el carril: si la sustituida lo ocupa, esta no hace cola.
        sustituye = getattr(self, "_en_lugar_de_del_turno", "") or ""
        if sustituye:
            self._en_lugar_de_del_turno = ""
            await self._sustituir_tarea(sustituye, etiqueta, descripcion)

        ocupado = self.tareas.carril_ocupado(carril)

        tarea = self.tareas.lanzar(
            carril=carril,
            corutina=corutina,
            peticion=peticion,
            descripcion=descripcion,
            etiqueta=etiqueta,
            action_label=action_label,
            category_name=category_name,
            resumir=resumir,
            id_en_gui=id_en_gui or "",
            origen=getattr(self, "turno_origen", None),
        )
        # Guarda para quién es el resultado, si el turno lo declaró (ver `_relevar_a_whatsapp`).
        # Lo lee el aviso de fin.
        tarea.para_whatsapp = getattr(self, "_para_whatsapp_del_turno", "") or ""
        self._para_whatsapp_del_turno = ""
        # En una programada, el resultado de la delegación es lo visto: lo anota el aviso de fin.
        # La programada sigue en curso hasta que se cuente.
        _vigilancia_que_delega = False
        if getattr(self, "_programada_del_turno", ""):
            tarea.programada = self._programada_del_turno
            self._programada_delego = True
            try:
                self.programadas.delegada(tarea.programada)
                _vigilancia_que_delega = self.programadas.es_vigilancia(tarea.programada)
            except Exception as e:
                console.print(f"[yellow]⚠️ No pude apuntar la delegación de {tarea.programada}: {e}[/yellow]")

        gui_para_tarea = gui_chat or (getattr(self.agent, "gui", None) if self.agent else None)
        if gui_para_tarea and hasattr(gui_para_tarea, "start_task"):
            try:
                gui_para_tarea.start_task(tarea.id_en_gui, descripcion, etiqueta)
                # Nace sin cifra de progreso (−1). La pone quien la mide, una lista de pasos o el
                # equipo de agentes, cuando la tenga.
                gui_para_tarea.update_task_signal.emit(tarea.id_en_gui, -1, "running", etiqueta)
            except Exception:
                pass

        if ocupado is not None:
            aviso = (
                f"Queda EN COLA: el carril de {nombre_del_carril(carril)} está "
                f"ocupado con «{ocupado.descripcion}» y solo puede haber una a la vez. "
                f"Arrancará sola en cuanto la otra termine."
            )
        else:
            aviso = "Ya está EN MARCHA."

        otras = [t for t in self.tareas.activas() if t.id != tarea.id]
        if otras:
            aviso += " Además sigues con: " + "; ".join(
                f"{t.etiqueta} ({t.descripcion})" for t in otras
            ) + "."

        resumen_para_el_modelo = (
            f"Has delegado a {etiqueta}: «{descripcion}». {aviso}\n\n"
            f"Dile al usuario que te has puesto con ello y que le avisas al terminar. "
            f"NO inventes ningún resultado ni digas que ya está hecho: todavía no ha "
            f"empezado a dar nada. Puede seguir hablando contigo mientras tanto."
        )
        respaldo = f"Me pongo con ello: {descripcion}. {aviso}"

        # Una vigilancia delega sin `response`, así que no hay acuse: solo habla el resultado,
        # que puede callar. Lo ya mostrado en el panel se cierra tal cual.
        if _vigilancia_que_delega:
            self._anotar_resultado(
                "TAREA QUE ACABAS DE DELEGAR (TODAVÍA NO HAY RESULTADO)", resumen_para_el_modelo,
                respuesta="(no le dijiste nada todavía: es una vigilancia y hablará el resultado si hay algo nuevo)")
            if gui_para_tarea and (resp_state or {}).get("block_id"):
                self._cerrar_burbuja_en_vivo(gui_para_tarea, resp_state, (respuesta_directa or "").strip())
            console.print(f"[dim]🔕 [Programadas] {tarea.programada} delega sin acuse: hablará el resultado.[/dim]")
            return

        # El `chat_id` se captura aquí, no dentro de la tarea de fondo: `self.turno_origen` puede
        # cambiar antes de que esa tarea corra.
        respuesta_directa = (respuesta_directa or "").strip()
        origen_actual = getattr(self, "turno_origen", None)
        es_whatsapp = bool(origen_actual and origen_actual.get("channel") == "whatsapp")

        if es_whatsapp:
            chat_id_capturado = origen_actual.get("chat_id")
            self._al_fondo(self._avisar_delegacion_whatsapp(
                chat_id_capturado, peticion, resumen_para_el_modelo,
                category_name, descripcion, aviso, respaldo, respuesta_directa,
                gui_chat, resp_state, pedido_voz,
            ), "Acuse por WhatsApp")
        elif respuesta_directa:
            # El texto ya viene en el JSON; no se sintetiza.
            # Se espera en el turno: el acuse debe llegar al historial antes del paso siguiente.
            await self._avisar_delegacion_directa(
                peticion, resumen_para_el_modelo, category_name, respuesta_directa,
                gui_chat, resp_state,
            )
        else:
            await self._synthesize_and_respond(
                text=peticion,
                action_label="TAREA QUE ACABAS DE DELEGAR (TODAVÍA NO HAY RESULTADO)",
                resumen_final=resumen_para_el_modelo,
                category_name=category_name,
                default_summary=respaldo,
                # Un acuse no envía nada a terceros: lo que les toca aún no existe.
                # Lo que ya existía salió con el turno en que el usuario lo pidió.
                relevar=False,
            )

    def _ack_ya_enviado(self, texto: str) -> bool:
        """Indica si el mismo acuse se envió hace menos de 10 segundos.

        El corte va aquí: por este punto pasan los acuses del chat y de WhatsApp.
        """
        import time
        ahora = time.time()
        anterior = getattr(self, "_ultimo_ack_delegacion", None)
        self._ultimo_ack_delegacion = (texto, ahora)
        return bool(anterior and anterior[0] == texto and (ahora - anterior[1]) < 10)

    # Formato que lee `core/obsidian_memory.py` con regex: un espacio de menos deja el turno
    # fuera sin aviso.

    def _anotar_turno_derivado(self, text, destino, sistema, reasoning=None):
        """Abre en el historial un turno que Atlas manda a otro destino.

        Sin `reasoning` no escribe PENSAMIENTO: añadirlo cambiaría lo que lee el modelo.
        """
        pensamiento = f"   PENSAMIENTO: {reasoning}\n" if reasoning else ""
        self.memory.compact_history += (
            f"[{self.memory.chat_turn} Turno (Chat -> {destino})]\n"
            f"USER: {ConversationalLoop._para_el_historial(self, text)}\n"
            f"ASSISTANT:\n"
            f"{pensamiento}"
            f"   [SISTEMA]: {sistema}\n\n"
        )
        self.memory.chat_turn += 1

    def _anotar_resultado(self, etiqueta, cuerpo, respuesta=None):
        """Anota tras el turno `   [ETIQUETA]:` el cuerpo (resultado de misión, acuse).
        Con `respuesta` escribe también la RESPUESTA y el separador que cierran el turno.
        Con `etiqueta=None`, solo la RESPUESTA.
        """
        bloque = f"   [{etiqueta}]:\n{cuerpo}\n\n" if etiqueta is not None else ""
        if respuesta is not None:
            bloque += (
                f"RESPUESTA: {respuesta}\n"
                f"------------------------------------------\n\n"
            )
        self.memory.compact_history += bloque

    def _anotar_sistema(self, hecho):
        """Un hecho que el sistema le deja escrito a Atlas: `   [SISTEMA]: <hecho>.`"""
        self.memory.compact_history += f"   [SISTEMA]: {hecho}.\n\n"

    def _anotar_pregunta_de_una_tarea(self, pregunta, respuesta, por_whatsapp=False):
        """Anota la pregunta de una tarea de fondo y la respuesta del usuario (también permisos
        sí/no). Una línea, tres espacios delante y separador detrás
        (`obsidian_memory._ABRE_SUELTO`); no tras `RESPUESTA:`.
        """
        pregunta = " ".join(str(pregunta or "").split())
        respuesta = " ".join(str(respuesta or "").split())
        self.memory.compact_history += (
            f"   [PREGUNTA QUE LE HICISTE A {_nombre_del_usuario().upper()} DESDE UNA TAREA DE FONDO]:\n"
            f"«{pregunta}» -- contestó{' por WhatsApp' if por_whatsapp else ''}: «{respuesta}»\n"
            f"------------------------------------------\n\n"
        )

    def _asentar_acuse_de_delegacion(self, resumen_final, texto_ack, gui_chat=None, resp_state=None) -> bool:
        """Anota el acuse en el historial y cierra su burbuja. Devuelve False si el mismo texto
        se dijo hace un momento: entonces no se muestra ni envía.

        El historial se escribe antes de comprobar la repetición.
        """
        self._anotar_resultado("TAREA QUE ACABAS DE DELEGAR (TODAVÍA NO HAY RESULTADO)", resumen_final,
                               respuesta=texto_ack)
        if self._ack_ya_enviado(texto_ack):
            return False
        gui = gui_chat or (getattr(self.agent, "gui", None) if self.agent else None)
        if gui:
            # No usar `_finish_response_stream`: reenvía a WhatsApp según `self.turno_origen`, y el
            # acuse de WhatsApp ya se envía aparte; usarlo daría dos envíos.
            if not self._cerrar_burbuja_en_vivo(gui, resp_state, texto_ack):
                gui.append_chat_signal.emit("atlas", texto_ack)
        return True

    async def _avisar_delegacion_directa(self, peticion, resumen_final, category_name, texto_ack,
                                          gui_chat=None, resp_state=None):
        """Acuse para el chat de escritorio cuando la delegación trae `"response"`: se muestra y se
        dice en voz.

        No abre turno de voz: el texto queda en `_texto_atlas_del_turno` para `run_step`.
        """
        if not self._asentar_acuse_de_delegacion(resumen_final, texto_ack, gui_chat, resp_state):
            return
        self._texto_atlas_del_turno = texto_ack
        # Si la voz solo dijo el principio (dos delegaciones del mismo agente se fusionan), el
        # resto se dice aquí. La red de `run_step` es todo o nada.
        voz = self._voz()
        dicho = str((resp_state or {}).get("texto") or "").strip()
        resto = texto_ack[len(dicho):] if (dicho and texto_ack.startswith(dicho)) else ""
        if voz and voz.activa and resto.strip():
            try:
                await voz.alimentar(resto)
            except Exception:
                pass
        self._al_fondo(self._save_and_sync_memory(peticion, texto_ack, category_name), "Memoria")

    async def _avisar_delegacion_whatsapp(
        self, chat_id, peticion, resumen_final, category_name, descripcion, aviso, respaldo,
        respuesta_directa: str = "", gui_chat=None, resp_state=None, pedido_voz=None,
    ):
        """Avisa por WhatsApp de la tarea delegada, en segundo plano: redacta y envía.

        No usa `self.turno_origen` ni `_reenviar_a_whatsapp_si_corresponde`: el chat llega en
        `chat_id`.
        """
        texto_ack = respuesta_directa or await self._redactar_ack_rapido(descripcion, aviso, respaldo, pedido_voz)
        if not self._asentar_acuse_de_delegacion(resumen_final, texto_ack, gui_chat, resp_state):
            return

        gui = gui_chat or (getattr(self.agent, "gui", None) if self.agent else None)
        bridge = getattr(gui, "whatsapp_bridge", None) if gui else None
        if bridge and chat_id:
            # Por `_enviar_a_whatsapp`, que limpia el texto. Si no queda nada, va el respaldo.
            # La burbuja y el historial guardan el original.
            limpio = self._limpio_para_whatsapp(texto_ack).strip()
            if limpio and limpio != respaldo:
                # `pedido_voz` se pasa solo si el usuario lo pidió; ver
                # `_reenviar_a_whatsapp_si_corresponde`.
                await (self._enviar_a_whatsapp(bridge, chat_id, limpio) if pedido_voz is None
                       else self._enviar_a_whatsapp(bridge, chat_id, limpio, pedido_voz=pedido_voz))
            else:
                # El respaldo siempre sale como texto, aunque se haya pedido respuesta por voz.
                await self._enviar_a_whatsapp(bridge, chat_id, respaldo, pedido_voz=False)

        self._al_fondo(self._save_and_sync_memory(peticion, texto_ack, category_name), "Memoria")

    async def _redactar_ack_rapido(self, descripcion: str, aviso: str, texto_de_respaldo: str,
                                   pedido_voz=None) -> str:
        """Redacta el aviso de tarea delegada con una llamada ligera al modelo: sin historial ni
        córtex.

        Tope de 8 s; si no responde a tiempo, devuelve `texto_de_respaldo`.
        """
        # Si el aviso se va a oír, se redacta para el oído, con el acento configurado. La etiqueta
        # de voz decide si sale hablado; sin ella, va escrito.
        para_el_oido = ""
        try:
            from modulos.whatsapp import configuracion as _conf_ack
            _acento = _conf_ack.nombre_y_acento()[1]
            if pedido_voz:
                para_el_oido = ("Se la vas a decir en una nota de voz, con tu voz, que habla "
                                f"{_acento}: escríbela como se dice, con su punto y sin "
                                "emojis, abreviaturas ni símbolos. ")
            else:
                para_el_oido = (f"Va escrita, pero con las palabras de tu voz, que habla {_acento}, sin modismos "
                                "metidos para que se note. ")
        except Exception:
            pass
        mensajes = [
            {"role": "system", "content": (
                f"Eres Atlas, la asistente de {_nombre_del_usuario()}, escribiéndole por WhatsApp. "
                "Acabas de delegarle una tarea a otro de tus sistemas y vas a seguir "
                "disponible mientras se hace. Dile, en UNA frase corta y natural -- "
                "nunca la misma fórmula dos veces -- que ya te pusiste con ello y que "
                "le avisas cuando esté listo. No prometas ningún resultado ni digas "
                "que ya terminó: recién empieza. " + para_el_oido +
                'Responde SOLO con este JSON: {"response": "tu frase acá"}'
            )},
            {"role": "user", "content": f"Delegaste: {descripcion}. {aviso}"},
        ]
        try:
            resp = await asyncio.wait_for(
                self.api.chat_completion(
                    mensajes, parse_json=True, agent_source="conversational",
                    # Usa `reasoning_effort="none"`: `disable_thinking=True` pisa la configuración
                    # del usuario. Con 120 tokens y 8 s, un razonamiento alto no deja margen.
                    max_tokens=120, reasoning_effort="none",
                ),
                timeout=8.0,
            )
        except asyncio.TimeoutError:
            console.print("[bold red][WhatsApp][/bold red] Aviso rápido de delegación sin respuesta en 8 s, uso el de respaldo.")
            return texto_de_respaldo
        except Exception as e:
            console.print(f"[bold red][WhatsApp][/bold red] Aviso rápido de delegación falló ({e!r}), uso el de respaldo.")
            return texto_de_respaldo

        if not resp or not resp.get("success"):
            return texto_de_respaldo
        datos = resp.get("data")
        texto = (datos.get("response") if isinstance(datos, dict) else None) or (datos if isinstance(datos, str) else None)
        # Se limpia aquí porque `send_text` ya no lo hace. Con `max_tokens=120` el sobre JSON puede
        # cortarse y dejar texto crudo.
        try:
            from modulos.whatsapp.puente_go import limpiar_texto_para_whatsapp
            texto = limpiar_texto_para_whatsapp(texto or "")
        except Exception:
            pass
        return (texto or "").strip() or texto_de_respaldo

    async def _anunciar_tarea_terminada(self, tarea):
        """Cuenta en el chat cómo acabó una tarea de fondo, con la síntesis del turno normal.

        Aparta el vigía de la caché mientras cuenta. Es un contador: las esperas anidadas se
        suman.
        """
        _cache_apartada = None
        try:
            from core import cache_del_prompt as _cache_apartada
            _cache_apartada.empieza("conversational")
        except Exception:
            _cache_apartada = None
        try:
            self._contando_una_tarea = True
        except Exception:
            pass
        try:
            # Se invoca también sobre un objeto que no es instancia de ConversationalLoop.
            await ConversationalLoop._contar_tarea_terminada(self, tarea)
        finally:
            try:
                self._contando_una_tarea = False
            except Exception:
                pass
            if _cache_apartada is not None:
                try:
                    _cache_apartada.termina("conversational")
                except Exception:
                    pass

    async def _contar_tarea_terminada(self, tarea):
        """Cuerpo de `_anunciar_tarea_terminada`; se llama con el vigía de la caché ya apartado."""
        _ilegible = False
        if tarea.error:
            resumen_final = (
                f"La tarea de {nombre_del_carril(tarea.carril)} terminó "
                f"con un error: {tarea.error}"
            )
            resumen_corto = f"Error en {tarea.etiqueta}: {tarea.error}"
        else:
            try:
                resumen_final, resumen_corto = tarea.resumir(tarea.resultado)
            except Exception as e:
                console.print(f"[bold red]No se pudo leer el resultado de {tarea.id}: {e}[/bold red]")
                resumen_final = f"La tarea terminó pero su resultado llegó ilegible: {e}"
                resumen_corto = "La tarea terminó, pero no pude leer el resultado."
                _ilegible = True
        # Tarea detenida que terminó igual, al no soltar la cancelación a tiempo.
        # Ya se contó como detenida: no es trabajo nuevo.
        _resumen_visto = resumen_final
        self._parte_que_se_cuenta = str(resumen_final or "")
        if getattr(tarea, "tras_detener", False):
            resumen_final = ("[OJO: el usuario pidió detener esta tarea y se le contó como detenida, pero no "
                             "soltó a tiempo y terminó igual. Díselo así, sin contradecirte: lo que sigue es lo "
                             "que llegó a hacer después de la parada.]\n" + str(resumen_final or ""))
        # El desenlace de una misión de escritorio se calcula una sola vez: lo usan la tarjeta,
        # el silencio de las vigilancias y lo visto.
        _desenlace_esc = (self._desenlace_del_escritorio(resumen_final)
                          if tarea.category_name == "Escritorio" and not tarea.error and not _ilegible else "")

        if tarea.id_en_gui and self.agent and getattr(self.agent, "gui", None):
            try:
                estado, progreso = ("error" if tarea.error else "completed"), 100
                # Sin acabar no es «completada»: el estado sale de `- Estado:`; «a medias» es
                # interrumpida (progreso 0 sin cifra) y «no se pudo», fallida.
                if _desenlace_esc == "a medias":
                    _tarjeta_fin = self.tareas._tarjeta(tarea) or {}
                    estado = "interrupted"
                    progreso = 0 if _tarjeta_fin.get("indeterminado") else int(_tarjeta_fin.get("progress") or 0)
                elif _desenlace_esc == "no se pudo":
                    estado = "error"
                self.agent.gui.update_task_signal.emit(tarea.id_en_gui, progreso, estado, "")
            except Exception:
                pass

        console.print(Panel(
            f"[bold green]TERMINÓ:[/bold green] {tarea.etiqueta}\n"
            f"[white]{tarea.descripcion}[/white]\n"
            f"[dim]Tardó {int(tarea.segundos)} s[/dim]",
            border_style="green"
        ))

        # Recuerda el texto que pidió la tarea, no el último mensaje (pudo cambiar de tema).
        # Una misión incompleta vuelve a Atlas con lo que faltó.
        parte_incompleto = None
        # Viene del orquestador que corrió la misión: con varios equipos, cada uno deja su
        # parte en el suyo, no en el principal.
        _orq_tarea = self._orquestador_de_la_tarea(tarea)
        if tarea.category_name == "OS Developer" and not tarea.error and _orq_tarea:
            parte_incompleto = getattr(_orq_tarea, "ultima_mision_incompleta", None)
            # El parte se consume una sola vez; si no, la misma misión incompleta reabriría el
            # tema en cada aviso posterior.
            try:
                _orq_tarea.ultima_mision_incompleta = None
            except Exception:
                pass

        # Lo visto de una programada es su resultado, con el que se compara la próxima vez.
        # Con error o resultado ilegible se conserva lo anterior.
        _programada = getattr(tarea, "programada", "") or ""
        # Una misión de escritorio que «no se pudo» tampoco actualiza lo visto.
        if _programada and not tarea.error and not _ilegible and _desenlace_esc != "no se pudo":
            try:
                self.programadas.anotar_visto(_programada, _resumen_visto)
            except Exception as e:
                console.print(f"[yellow]⚠️ No pude guardar lo visto de {_programada}: {e}[/yellow]")

        # Los dos caminos comparten el `try`: el cierre del turno es igual en ambos.
        # Lo que se añada al final vale para los dos.
        self.turno_origen = tarea.origen
        # Puede callar si no hay nada nuevo; con fallo o misión a medias no calla.
        # La guarda de `send_whatsapp` mira lo pedido al programarla, no la página.
        self._programada_del_turno = _programada
        self._sin_callar = bool(tarea.error or _ilegible or parte_incompleto
                                or _desenlace_esc in ("a medias", "no se pudo"))
        try:
            if parte_incompleto:
                fallida = parte_incompleto.get("estado") != "con_pendientes"
                rotulo = ("LA MISIÓN NO SE COMPLETÓ." if fallida else
                          "LA MISIÓN TERMINÓ, PERO QUEDARON CABOS SUELTOS.")

                # Primero se escribe lo hecho, con la etiqueta del camino normal.
                # El parte completa el relato de `resumen_final`; no lo reemplaza.
                self._anotar_resultado(tarea.action_label, resumen_final)
                lineas = [
                    f"   [RESULTADO DE DESARROLLO]: {rotulo}",
                    f"   Encargo: {parte_incompleto.get('task', '')}",
                    f"   Turnos usados: {parte_incompleto.get('turnos', '?')}",
                    f"   Carpeta: {parte_incompleto.get('workspace', '(ninguna)')}",
                    f"   {parte_incompleto.get('motivo', '')}",
                ]
                if parte_incompleto.get("problemas"):
                    lineas.append("   Roto ahora mismo: " + "; ".join(parte_incompleto["problemas"][:4]))
                if parte_incompleto.get("falta_verificar"):
                    lineas.append("   Sin verificar: " + "; ".join(parte_incompleto["falta_verificar"]))
                if parte_incompleto.get("se_puede_continuar"):
                    lineas.append("   La sesión sigue viva: se puede retomar donde se quedó.")
                from core.tareas import es_carril_de_equipo, nombre_del_equipo_del_carril
                if es_carril_de_equipo(tarea.carril):
                    # Corrió en otro equipo: para retomarla allí hay que decir cuál.
                    _eq_inc = nombre_del_equipo_del_carril(tarea.carril)
                    lineas.append(f"   Equipo: «{_eq_inc}». Para retomarla ahí, `continue` con "
                                  f"\"dispositivo\": \"{_eq_inc}\".")
                lineas.append("   Sigue siendo tu turno: contesta al usuario y decide si se "
                              "continúa o se para.")
                self.memory.compact_history += "\n".join(lineas) + "\n\n"
                self.memory.chat_turn += 1
                self.active_mode = "conversational"
                console.print(Panel(
                    f"[bold yellow]{rotulo}[/bold yellow]\n"
                    f"[dim]{str(parte_incompleto.get('motivo', ''))[:300]}[/dim]\n\n"
                    f"[bold cyan]Se le devuelve el turno a Atlas para que conteste y decida.[/bold cyan]",
                    title="[bold yellow]↩️ DEVOLVIENDO EL TURNO A ATLAS[/bold yellow]",
                    border_style="yellow"
                ))
                # El parte no lo escribe el usuario, así que no autoriza envíos.
                # Solo sale lo pedido o el destinatario de `para_whatsapp`, heredado al continuar.
                _declarado = getattr(tarea, "para_whatsapp", "") or ""
                self._peticion_de_la_mision_incompleta = (
                    str(tarea.peticion or "") + (f" «{_declarado}»" if _declarado else ""))
                self._para_whatsapp_del_turno = _declarado
                try:
                    await self.process_conversational(tarea.peticion, recursion_level=1)
                finally:
                    self._peticion_de_la_mision_incompleta = None
                    self._para_whatsapp_del_turno = ""

                # Reenvía aquí los entregables de `con_pendientes`; el camino normal ya los envía.
                # Va tras contestar y antes del `finally`, que borra `turno_origen`.
                self._reenviar_archivos_si_corresponde(resumen_final)
            else:
                texto_peticion = tarea.peticion
                if tarea.category_name == "Agentes":
                    # El parte final de un agente es un evento, no una petición nueva.
                    # No reabre el encargo original.
                    texto_peticion = (
                        f"[EVENTO DEL SISTEMA: TU AGENTE TERMINÓ] Tu agente ha terminado el "
                        f"encargo que le diste («{str(tarea.peticion)[:200]}»). Abajo tienes su "
                        f"parte final tal cual: qué hizo, qué dejó escrito y, si no llegó al "
                        f"final, qué le faltó. Cuéntaselo al usuario con tus palabras —lo que "
                        f"encontró, dónde quedó lo que dejó y qué falta— y, si crees que hay "
                        f"que seguir, dilo y pregunta; NO lo des por terminado si el parte dice "
                        f"que no lo está, y no vuelvas a crearlo en esta respuesta."
                    )
                    if _programada:
                        # En una tarea programada el evento se manda entero.
                        # Si no, se contaría de nuevo lo ya visto en la vuelta anterior.
                        texto_peticion += "\n\nEra para esta tarea programada:\n" + str(tarea.peticion)
                elif tarea.category_name == "Escritorio":
                    # El aviso de un agente de escritorio es un evento, no la frase original.
                    # Un encargo corto, como «pausa», se leería como nuevo.
                    texto_peticion = (
                        f"[EVENTO DEL SISTEMA: TU AGENTE DE ESCRITORIO TERMINÓ] Esto NO es un mensaje nuevo del "
                        f"usuario: es el aviso de que ya terminó lo que delegaste para su petición "
                        f"(«{str(tarea.peticion)[:300]}»). El resultado está justo arriba, en el bloque "
                        f"[{tarea.action_label}]. Cuéntaselo ahora, en pasado o en presente: qué quedó hecho y "
                        f"cómo se comprobó en la ventana, o qué no salió. Solo `response`: aquí no se lanza nada, "
                        f"así que no delegues otra vez ni repitas la frase con la que arrancaste."
                        # El parte (estado, foto final y ficheros guardados) se añade al prompt.
                        # `entregar` se permite aquí para mandar los ficheros pedidos.
                        f" Si va adjunta su foto final, es cómo quedó su PC al terminar: mírala y cuenta lo que VES en "
                        f"ella (lo que no se ve, no lo afirmes). Si el parte dice «a medias» o «no se pudo», dile qué "
                        f"falta y ofrécele seguir: seguir lo decide él. Y si trae una foto final o ficheros guardados "
                        f"en su PC y él pidió que se los mandaras, añade `entregar` con esa ruta (si el parte ya los "
                        f"trae como entregable, le llegan solos)."
                    )
                    if _programada:
                        # Una vuelta programada va entera: el historial guarda una sola línea. Sin
                        # el final del encargo ni la opción de callar, el modelo sigue al
                        # historial.
                        _vigila = _es_la_ultima = False
                        try:
                            _vigila = bool(self.programadas.es_vigilancia(_programada))
                            _ultima_de = getattr(self.programadas, "es_la_ultima_vez", None)
                            _es_la_ultima = bool(_ultima_de and _ultima_de(_programada))
                        except Exception:
                            pass
                        # En la última vuelta el evento manda decírselo siempre: el aviso no invita a callar.
                        if _vigila and not self._sin_callar and not _es_la_ultima:
                            texto_peticion = (
                                f"[EVENTO DEL SISTEMA: TU AGENTE DE ESCRITORIO TERMINÓ] Esto NO es un mensaje nuevo "
                                f"del usuario: es el aviso de que ya terminó lo que delegaste para tu vigilancia "
                                f"programada {_programada}. Lo que trajo está justo arriba, en el bloque "
                                f"[{tarea.action_label}]. Qué hacer con ello lo dice el evento de esa vigilancia, "
                                f"que va entero aquí abajo: cuéntale en `response` lo que pide contarle (lo que "
                                f"cambió, o aquello de lo que pidió que le avisaras); y si no hay nada de eso, no "
                                f"le escribas: `{{\"callar\": true}}` y nada más. Aquí no se lanza nada: no "
                                f"delegues otra vez ni repitas la frase con la que arrancaste."
                            )
                        texto_peticion += "\n\nEra para esta tarea programada:\n" + str(tarea.peticion)
                elif tarea.category_name == "Generador de Imágenes" and not tarea.error:
                    # Solo si no hubo error: con un fallo no se debe afirmar la entrega.
                    texto_peticion = (
                        f"Terminaste de generar y entregar exitosamente la imagen solicitada por el usuario ('{tarea.peticion}'). "
                        f"El archivo ya fue entregado y está disponible en su chat o pantalla."
                    )
                if getattr(tarea, "para_whatsapp", "") and not tarea.error:
                    # Con error no hay nada que enviar. El destinatario declarado lo lee
                    # `_relevar_a_whatsapp`. Con varios, `to` es una lista de nombres.
                    _varios_wa = _los_declarados(tarea.para_whatsapp)
                    _to_wa = (f"«{tarea.para_whatsapp}» tal cual" if len(_varios_wa) < 2 else
                              "una lista con cada nombre tal cual: " + ", ".join(f"«{n}»" for n in _varios_wa))
                    texto_peticion += (
                        f" Al encargarlo declaraste que el resultado era para «{tarea.para_whatsapp}» "
                        f"por WhatsApp: mándaselo en esta misma respuesta con `send_whatsapp` (`to` "
                        f"{_to_wa}, en `adjuntos` la ruta que trae el resultado "
                        f"y un `message` de qué es y de parte de quién).")
                # La foto final va solo a esta síntesis, para describir lo que muestra.
                # Pillow la reduce en otro hilo: este bucle atiende el chat y WhatsApp.
                _foto_final = None
                if tarea.category_name == "Escritorio" and not tarea.error:
                    try:
                        _foto_final = await asyncio.to_thread(self._imagen_del_resultado, resumen_final)
                    except Exception:
                        _foto_final = None
                await self._synthesize_and_respond(
                    text=texto_peticion,
                    action_label=tarea.action_label,
                    resumen_final=resumen_final,
                    category_name=tarea.category_name,
                    default_summary=resumen_corto,
                    peticion_del_dueno=(self.programadas.peticion_del_dueno(_programada)
                                        if _programada else None),
                    **({"imagen_del_resultado": _foto_final} if _foto_final else {}),
                )
        finally:
            self.turno_origen = None
            self._programada_del_turno = ""
            self._sin_callar = False
            self._parte_que_se_cuenta = ""
            # La vuelta de una programada termina cuando acaba la última tarea que delegó
            # su turno, y tras contar su resultado o su fallo.
            if _programada:
                try:
                    self.programadas.termino_una_delegacion(_programada)
                except Exception as e:
                    console.print(f"[yellow]⚠️ No pude cerrar la vuelta de {_programada}: {e}[/yellow]")
        self.tareas.olvidar_las_viejas()

    async def run(self):
        if self.obsidian_memory.git_sync.enabled:
            await self.obsidian_memory.git_sync.git_pull()

        # Resuelve la ubicación al arrancar, para que la ciudad esté en caché cuando
        # haga falta. Hacerlo dentro de un turno lo retrasaría.
        if permissions.has_permission("location"):
            self._al_fondo(get_current_location(), "Ubicación")

        # Se engancha si hay URL del motor, no si hay sesión guardada.
        # El módulo corre aparte y espera el QR; exigir sesión impediría vincularlo.
        if self.agent and getattr(self.agent, "gui", None):
            try:
                from modulos.whatsapp.motor_llamadas import URL_DEL_MOTOR
                # Admite una sola instancia: una nueva echa a la anterior. Si ya hay otra viva,
                # esta arranca sin WhatsApp y lo avisa (ver `core/instancia.py`).
                from core.instancia import puede_con_whatsapp
                from modulos.whatsapp import configuracion as _wa_config
                se_puede, porque = puede_con_whatsapp()
                if not se_puede:
                    console.print(f"[bold yellow][WhatsApp] {porque}[/bold yellow]")
                elif _wa_config.quedarse_desconectado():
                    console.print("[dim][WhatsApp] Sigue desconectado por decisión del usuario "
                                  "(pulsa \"Reconectar\" en la pestaña de WhatsApp para retomar).[/dim]")
                    # Fija el estado `desconectado_manual` para que `instantanea()` no muestre
                    # «no vinculado» cuando el usuario apagó WhatsApp a propósito.
                    router = getattr(self.agent.gui, "whatsapp", None)
                    if router is not None:
                        router.estado["status"] = "desconectado_manual"
                elif URL_DEL_MOTOR:
                    # No se avisa de «reconectando»: ocurre en cada arranque. El «conectado» lo
                    # pinta `RouterDeWhatsApp.procesar` al recibir `connected` del motor.
                    self.agent.gui.start_whatsapp_bridge()
            except Exception as e:
                console.print(f"[bold red][WhatsApp] No pude engancharme al módulo: {e}[/bold red]")

        # Las programadas meten aquí su evento a su hora; lo vencido sale en la primera pasada.
        # `vigilar()` no arranca dos veces si `run()` se relanza.
        _planificador = getattr(self, "programadas", None)
        if _planificador is not None:
            self._al_fondo(_planificador.vigilar(), "Tareas programadas")

        # El Agente OS recupera del disco las misiones a medias al construirse.
        # Aquí entra un evento; Atlas decide si lo cuenta. No se relanza sola.
        self._al_fondo(self._avisar_mision_a_medias(), "Misión a medias")

        try:
            while True:
                try:
                    came_from_gui = bool(
                        self.agent and getattr(self.agent, "gui", None) and hasattr(self.agent.gui, "input_queue")
                    )
                    if came_from_gui:
                        self.agent.gui.set_state_signal.emit("idle")
                        def abrir_escucha():
                            return asyncio.ensure_future(self.agent.gui.input_queue.get())
                    else:
                        loop = asyncio.get_event_loop()
                        def _read_input():
                            try:
                                from rich.console import Console as _C
                                _C().print("\n[bold medium_purple1]>[/bold medium_purple1] ", end="")
                                return input("")
                            except EOFError:
                                import time
                                time.sleep(0.2)
                                return ""
                            except KeyboardInterrupt:
                                return "exit"
                        def abrir_escucha():
                            return loop.run_in_executor(None, _read_input)

                    # Se escuchan a la vez el usuario y las tareas delegadas que van terminando,
                    # para que una misión larga no deje la conversación parada.
                    user_input = await self._escuchar(abrir_escucha)
                    if user_input is None:
                        # None: una tarea terminada ya se anunció; se vuelve a escuchar.
                        continue
                    import time as _t_reloj
                    _llegada_t = _llegada_de(user_input)
                    self._reloj_del_turno = {"llegada": None if _llegada_t is None else _llegada_t[0],
                                             "sacado": _t_reloj.monotonic()}
                    # Momento de llegada del mensaje (None en un evento): hora, orden y texto.
                    # Permite a `agente.es_de_ese_mensaje` saber qué ficheros traía cada uno.
                    self._momento = None if _llegada_t is None else {
                        "llego": _t_reloj.time() - (_t_reloj.monotonic() - _llegada_t[0]),
                        "orden": _llegada_t[1], "previa": _llegada_t[2], "citado": _llegada_t[3] or "",
                        "citado_id": _llegada_t[4] or "",
                        "mensaje": str(user_input),
                        "canal": ("whatsapp" if str(user_input).startswith(WHATSAPP_ADMIN_SENTINEL) else
                                  "evento" if str(user_input).startswith(EVENTO_SISTEMA_SENTINEL) else "panel")}
                    if came_from_gui:
                        self.agent.gui.set_firing_nodes_signal.emit([])

                    if not user_input or not str(user_input).strip():
                        await asyncio.sleep(0.05)
                        continue

                    # Del chat «Tú» de WhatsApp se separa el remitente antes de nada.
                    # El eco, los /comandos y «salir» deben ver el texto limpio, no el marcador.
                    turno_origen_detectado = None
                    es_evento_del_sistema = False
                    programada_del_evento = ""
                    recado_del_evento = ""
                    solo_contar_del_evento = False
                    # Si el mensaje ya trae la delegación (`/os`, `/dev`), el turno la reparte sin
                    # consultar al modelo.
                    delegacion_directa = None
                    if str(user_input).startswith(WHATSAPP_ADMIN_SENTINEL):
                        wa_texto, wa_chat_id = self._separar_chat_admin(user_input)
                        turno_origen_detectado = {"channel": "whatsapp", "chat_id": wa_chat_id}
                        self._ultimo_texto_admin_whatsapp = wa_texto
                        user_input = wa_texto
                        _wa_debug(f"[bold green][WhatsApp][/bold green] Turno detectado como admin (chat={wa_chat_id!r}): {wa_texto[:80]!r}")
                    elif str(user_input).startswith(EVENTO_SISTEMA_SENTINEL):
                        # Sin usuario detrás, la respuesta va al canal del último turno real.
                        # Si nunca hubo ninguno, va a la GUI.
                        evento = self._parsear_evento_del_sistema(user_input)
                        if evento is None:
                            await asyncio.sleep(0.05)
                            continue
                        if evento.get("programada") and getattr(self, "programadas", None) is not None \
                                and not self.programadas.sigue_en_pie(evento["programada"]):
                            console.print(f"[dim][EVENTO DEL SISTEMA] {evento['programada']} se canceló o se "
                                          f"pausó mientras esperaba su turno: no se hace.[/dim]")
                            self.programadas.descartada(evento["programada"])
                            continue
                        if self._parte_de_una_mision_que_acabo(evento):
                            console.print(f"[dim][EVENTO DEL SISTEMA] El parte a mitad de {evento['tarea']} llegó con "
                                          f"la misión ya terminada (su final ya se contó): no se cuenta.[/dim]")
                            continue
                        if self._recado_que_ya_se_cerro(evento):
                            console.print("[dim][EVENTO DEL SISTEMA] El de un recado de llamada que ya se cerró "
                                          "mientras esperaba su turno: no se hace (su aviso ya va aparte).[/dim]")
                            continue
                        if self._retener_si_nadie_lo_oye(evento, user_input):
                            continue
                        es_evento_del_sistema = True
                        user_input = evento["texto"]
                        # El canal: el que trae el evento (una programada) o el del
                        # último turno real. Ver `_origen_del_evento`.
                        turno_origen_detectado = self._origen_del_evento(evento)
                        programada_del_evento = evento.get("programada", "")
                        recado_del_evento = evento.get("recado", "")
                        solo_contar_del_evento = bool(evento.get("solo_contar"))

                    # Los mensajes de la ventana gráfica llegan por cola, no por input(), así que
                    # la terminal no los ecoa: aquí se imprimen a mano.
                    if came_from_gui:
                        if not turno_origen_detectado:
                            turno_origen_detectado = {"channel": "gui", "chat_id": None}
                        es_wa = (turno_origen_detectado.get("channel") == "whatsapp")
                        origen_txt = " [dim](WhatsApp)[/dim]" if es_wa else ""
                        _img_icono = ""
                        _gui_wa = getattr(self.agent, "gui", None) if self.agent else None
                        # Mira la imagen de este turno sin consumirla. Las pendientes de turnos
                        # anteriores no cuentan, así que el texto tras una foto no sale con icono.
                        _wa_mia = tomar_imagen_de_whatsapp(_gui_wa, str(user_input), sacar=False)
                        if _wa_mia:
                            _stk = _wa_mia.get("is_sticker")
                            _img_icono = " [bold magenta][🎨 Sticker][/bold magenta]" if _stk else " [bold magenta][📷 Imagen WhatsApp][/bold magenta]"
                        elif _gui_wa and getattr(_gui_wa, "imagenes_pendientes", None):
                            _img_icono = " [bold magenta][📷 Imagen][/bold magenta]"
                        _eco = str(user_input)
                        if len(_eco) > 400:
                            _eco = f"{_eco[:400]}… [dim](+{len(_eco) - 400} caracteres)[/dim]"
                        if es_evento_del_sistema:
                            # Los eventos del sistema se rotulan como tales, no como mensaje del
                            # usuario. Entran por `input_queue`, no por el cuadro de texto.
                            console.print(f"\n[bold yellow][EVENTO DEL SISTEMA][/bold yellow] {_eco}")
                        else:
                            console.print(f"\n[bold cyan]Tú:[/bold cyan]{_img_icono} {_eco}{origen_txt}")

                    # 'salir' apaga Atlas, así que solo lo acepta quien escribe en la terminal.
                    # Desde WhatsApp es una palabra normal, y un evento del sistema no apaga.
                    _origen_canal = (turno_origen_detectado or {}).get("channel")
                    if (not es_evento_del_sistema and _origen_canal != "whatsapp"
                            and str(user_input).strip().lower() in ['exit', 'quit', 'salir']):
                        if hasattr(sys.stdout, "signal_emitter"):
                            sys.stdout.signal_emitter = None
                        if hasattr(sys.stderr, "signal_emitter"):
                            sys.stderr.signal_emitter = None
                        # La telemetría ya se muestra tras cada turno (`_print_metrics`), así que
                        # no se repite al salir. Para verla bajo demanda: `metricas` o `/stats`.
                        console.print("[dim]Apagando Atlas...[/dim]")
                        break
                    elif str(user_input).strip().lower() == 'metricas':
                        self._print_metrics()
                        continue
                    
                    # Comandos de barra (slash).
                    user_input_strip = user_input.strip()
                    if user_input_strip.startswith("/"):
                        cmd = user_input_strip.split()[0].lower()
                        if cmd == "/init":
                            await self.handle_cmd_init()
                            continue
                        elif cmd == "/models":
                            self.handle_cmd_models()
                            continue
                        elif cmd == "/providers":
                            self.handle_cmd_providers()
                            continue
                        elif cmd == "/stats":
                            self.handle_cmd_stats()
                            continue
                        elif cmd in ["/help", "/ayuda"]:
                            if self.agent and getattr(self.agent, "gui", None):
                                self.agent.gui.append_text_signal.emit(
                                    "\n📖 COMANDOS DISPONIBLES:\n"
                                    "  /help          → Muestra esta ayuda.\n"
                                    "  /os <tarea>    → Ejecuta directamente la tarea en el Agente OS (fast mode).\n"
                                    "  /dev <tarea>   → Alias de /os para desarrollo rápido.\n"
                                    "  /search <algo> → Localiza un archivo o símbolo: ruta, dónde se declara y quién lo usa.\n"
                                    "  /mode [modo]   → Consulta o fija los permisos del Agente OS (plan/manual/accept_edits/auto).\n"
                                    "  /init          → Crea el archivo AGENTS.md.\n"
                                    "  /models        → Lista los modelos NIM.\n"
                                    "  /providers     → Muestra estado de proveedores de API.\n"
                                    "  /stats         → Muestra métricas de la sesión.\n"
                                    "  /heal          → Escanea y auto-repara errores de sintaxis.\n"
                                    "  metricas       → Muestra telemetría del TokenTracker.\n"
                                    "  salir          → Apaga Atlas de forma segura.\n\n"
                                )
                            elif self.agent and hasattr(self.agent, "_print_welcome_message"):
                                self.agent._print_welcome_message()
                            continue
                        elif cmd in ["/search", "/buscar"]:
                            self.handle_cmd_search(user_input_strip[len(cmd):].strip())
                            continue
                        elif cmd in ["/mode", "/modo", "/permisos"]:
                            self.handle_cmd_mode(user_input_strip[len(cmd):].strip())
                            continue
                        elif cmd == "/heal":
                            await self.handle_cmd_heal()
                            continue
                        elif cmd == "/ingest":
                            await self.handle_cmd_ingest(user_input_strip)
                            continue
                        elif cmd in ["/os", "/dev"]:
                            task = user_input_strip[len(cmd):].strip()
                            if not task:
                                console.print("[bold red]❌ Uso: /os <instrucción>[/] (ej: /os crear un documento word sobre...)")
                                continue
                            
                            # /os y /dev siguen el turno normal, con su carril, buzón y tarjeta.
                            # Sin `mode` se salta el enrutamiento de Atlas, no la planificación.
                            delegacion_directa = {"agent": "os_developer", "task": task}
                        else:
                            console.print(f"[bold red]❌ Comando desconocido:[/] {cmd}")
                            continue
                    
                    if not es_evento_del_sistema and turno_origen_detectado:
                        # Solo un turno real mueve el canal "por defecto": el evento
                        # lo hereda, no lo fija.
                        self._ultimo_origen_usuario = dict(turno_origen_detectado)
                    self.turno_origen = turno_origen_detectado
                    self._es_evento_del_sistema = es_evento_del_sistema
                    self._programada_del_turno = programada_del_evento
                    self._recado_del_turno = recado_del_evento
                    self._solo_contar_del_turno = solo_contar_del_evento
                    self._programada_delego = False
                    try:
                        if delegacion_directa is not None:
                            await self.run_step(user_input, data_previa=delegacion_directa)
                        else:
                            await self.process_conversational(user_input, recursion_level=0)
                    finally:
                        self.turno_origen = None
                        self._es_evento_del_sistema = False
                        self._recado_del_turno = ""
                        self._solo_contar_del_turno = False
                        if self._programada_del_turno:
                            self._cerrar_turno_programado()
                    from core.registro import logs_tecnicos
                    if logs_tecnicos():
                        self._print_metrics()
                except KeyboardInterrupt:
                    console.print("\n[red]👋 ¡Hasta la próxima![/red]")
                    break
                except asyncio.CancelledError:
                    console.print("[dim yellow]⚠️ Tarea cancelada. Reanudando bucle de Atlas...[/dim yellow]")
                    await asyncio.sleep(0.1)
                    continue
                except Exception as e:
                    import traceback
                    console.print(f"[bold red]❌ Error en loop principal de Atlas: {e}[/bold red]")
                    traceback.print_exc()
                    if self.agent and getattr(self.agent, "gui", None):
                        # Un error del turno va al chat; no marca la tarjeta de la tarea.
                        # Las tareas informan su error al terminar (`_anunciar_tarea_terminada`).
                        try:
                            self.agent.gui.append_chat_signal.emit("atlas", f"⚠️ Error en ejecución: {e}")
                        except Exception:
                            pass
                    continue
        finally:
            # Devuelve stdout y stderr a la consola para que los logs de apagado salgan en
            # la terminal.
            if hasattr(sys.stdout, "signal_emitter"):
                sys.stdout.signal_emitter = None
            if hasattr(sys.stderr, "signal_emitter"):
                sys.stderr.signal_emitter = None
            # Consolida la memoria de la sesión al cerrar, sea cual sea la causa.
            await self.handle_exit_consolidation()

    # Solo cuentan los agentes de este proceso.
    # La búsqueda rápida y el córtex (`bypass_tracker`) no pasan aquí; el panel lo indica.
    _AGENTES_MEDIBLES = [
        ("Conversacional", "api"),
        ("Agente OS", "api_os_agent"),
        ("Navegación web", "api_navigate"),
        ("Escritorio de la PC", "api_desktop"),
        ("WhatsApp (Contactos)", "api_whatsapp_contacts"),
    ]

    def _clientes_por_agente(self):
        """Devuelve (nombre, cliente) de cada agente con contador propio, sin repetir un cliente."""
        vistos = set()
        salida = []
        for nombre, attr in self._AGENTES_MEDIBLES:
            api = getattr(self.agent, attr, None) if self.agent else (self.api if attr == "api" else None)
            if api is None or id(api) in vistos:
                continue
            vistos.add(id(api))
            salida.append((nombre, api))
        return salida

    def _print_metrics(self):
        from core.config import get_nvidia_max_context
        from core.models import get_model_context_window

        agentes = self._clientes_por_agente()
        previo = getattr(self, "_telemetria_previa", {})

        filas_turno = []
        filas_sesion = []
        gasto_turno = 0
        total_red = 0
        entrada_de_todos = 0
        cache_de_todos = 0
        nuevo_previo = {}

        for nombre, api in agentes:
            st = api.tracker.get_stats()
            modelo = getattr(api, "model", "?")
            proveedor = getattr(api, "provider", "nvidia")
            rol = getattr(api, "role", None)

            techo = get_nvidia_max_context(modelo, role=rol)
            if techo <= 0:
                techo = get_model_context_window(modelo) or 4096
            ventana = get_model_context_window(modelo) or techo

            antes = previo.get(nombre) or {}
            total_red += st["total_tokens"]
            gastado = st["total_tokens"] - antes.get("tokens", 0)
            gasto_turno += gastado
            # Tokens servidos por caché de cualquier proveedor (`api_client.tokens_en_cache`).
            # Si la caché cae de golpe, cambió el inicio de la petición.
            entrada_turno = st["total_prompt"] - antes.get("entrada", 0)
            cache_turno = st.get("total_cached", 0) - antes.get("cache", 0)
            entrada_de_todos += entrada_turno
            cache_de_todos += cache_turno
            nuevo_previo[nombre] = {"tokens": st["total_tokens"], "entrada": st["total_prompt"],
                                    "cache": st.get("total_cached", 0)}

            # Contexto ocupado ahora. Los agentes de misión lo reinician al terminar:
            # sin gasto en el turno quedan inactivos, no con el resto de una misión cerrada.
            activo = gastado > 0
            en_uso = st["last_prompt"] if activo else 0
            pct = (en_uso / techo * 100) if techo else 0
            queda = max(0, techo - en_uso)
            recorte = "" if techo >= ventana else f"\n     [dim]techo ajustado desde {ventana:,} (ventana del modelo)[/dim]"

            # Líneas cortas: el panel se lee en la terminal y una línea larga se partiría
            # en ventanas no maximizadas.
            if activo:
                filas_turno.append(
                    f"  [bold]{nombre}[/bold] [dim]— {modelo} · {proveedor}[/dim]\n"
                    f"     contexto {en_uso:,} / {techo:,} "
                    f"([bold green]{pct:.1f}%[/bold green]) · queda [bold]{queda:,}[/bold]\n"
                    f"     gastó [bold]{gastado:,}[/bold] tokens este turno"
                    + (f"\n     desde caché {cache_turno:,} de {entrada_turno:,} de entrada "
                       f"([bold]{100 * cache_turno // entrada_turno}%[/bold])" if entrada_turno > 0 else "")
                    + recorte
                )
            else:
                filas_turno.append(
                    f"  [dim]{nombre} — {modelo} · {proveedor}[/dim]\n"
                    f"     [dim]sin actividad este turno · techo {techo:,}[/dim]"
                )

            if st["turns"]:
                pico = st.get("pico_prompt", 0)
                pico_pct = (pico / techo * 100) if techo else 0
                plural = "llamada" if st["turns"] == 1 else "llamadas"
                filas_sesion.append(
                    f"  [bold]{nombre}[/bold] — {st['turns']} {plural} · "
                    f"envió {st['total_prompt']:,} · recibió {st['total_completion']:,}\n"
                    + (f"     desde caché {st.get('total_cached', 0):,} de lo enviado "
                       f"([bold]{100 * st.get('total_cached', 0) // st['total_prompt']}%[/bold])\n"
                       if st["total_prompt"] else "")
                    + f"     pico de contexto {pico:,} ([bold]{pico_pct:.1f}%[/bold] de {techo:,})"
                )
            else:
                filas_sesion.append(f"  [dim]{nombre} — 0 llamadas, no se usó en esta sesión[/dim]")

        self._telemetria_previa = nuevo_previo

        # Aviso de gasto acumulado, referido al techo del agente conversacional (el que
        # sostiene toda la conversación).
        conv = agentes[0][1] if agentes else self.api
        techo_conv = get_nvidia_max_context(getattr(conv, "model", None), role=getattr(conv, "role", None)) or 4096
        llamadas_conv = max(conv.tracker.get_stats()["turns"], 1)
        factor = total_red / techo_conv
        aviso = ""
        if factor > 4:
            aviso = (f"\n\n  ⚠️  [bold red]La sesión transfirió {factor:.1f}x el techo del\n"
                     f"      conversacional en {llamadas_conv} llamadas.[/bold red]")
        elif factor > 2:
            aviso = (f"\n\n  ⚠️  [bold yellow]Gasto acumulado de {factor:.1f}x el techo de "
                     f"{techo_conv//1000}k.[/bold yellow]")

        console.print(Panel(
            "[bold cyan]── ESTE TURNO ──[/bold cyan]\n"
            + "\n".join(filas_turno)
            + f"\n\n  🪙  [bold]Gasto de este turno:[/bold] [bold magenta]{gasto_turno:,}[/bold magenta] tokens "
              f"(todos los agentes)\n"
            + (f"  💾  De la entrada, desde caché: [bold]{cache_de_todos:,}[/bold] de {entrada_de_todos:,} "
               f"({100 * cache_de_todos // entrada_de_todos} %)\n" if entrada_de_todos > 0 else "")
            + _renovaciones_de_cache()
            + "\n[bold cyan]── SESIÓN COMPLETA ──[/bold cyan]\n"
            + "\n".join(filas_sesion)
            + f"\n\n  🪙  [bold magenta]TOTAL DE RED ACUMULADO:[/bold magenta] {total_red:,} tokens"
            + aviso
            + "\n\n[dim]Búsqueda Rápida (servicio FastAPI) y Córtex de Memoria no entran en esta "
              "cuenta: corren fuera de este proceso o con el contador desactivado.[/dim]",
            title="[bold yellow]📊 Telemetría por Agente[/bold yellow]",
            border_style="yellow",
            expand=False
        ))


    def _proyecto_activo_para_comando(self, comando: str):
        """Carpeta del proyecto activo para `/init` y `/heal`; None si no hay o es la raíz.
        Avisa en la consola.

        El proyecto puede estar en la PC del usuario; estos comandos trabajan en este servidor.
        """
        from os_agent.mission_setup import _is_system_root
        carpeta = self._obtener_directorio_trabajo_activo()
        if not _is_system_root(carpeta, os.path.abspath(os.getcwd())):
            return carpeta
        en_la_pc = ""
        try:
            from core.node_manager import node_manager as _nm_cmd
            _nodo_cmd = _nm_cmd.obtener_nodo_activo()
            en_la_pc = (getattr(_nodo_cmd, "carpeta_activa", "") or "") if _nodo_cmd is not None else ""
        except Exception:
            en_la_pc = ""
        motivo = (f"el proyecto activo («{en_la_pc}») está en tu PC, y {comando} trabaja en este servidor"
                  if en_la_pc else "no hay ningún proyecto activo")
        console.print(f"[bold yellow]⚠️ {comando}: no lo hago, {motivo}. Activa el proyecto en el espacio "
                      f"de trabajo y vuelve a pedirlo.[/bold yellow]")
        return None

    async def handle_cmd_init(self):
        import os
        workspace_dir = self._proyecto_activo_para_comando("/init")
        if workspace_dir is None:
            return
        # No sobrescribe un AGENTS.md existente: son reglas del proyecto que la misión
        # obedece.
        agents_path = os.path.join(workspace_dir, "AGENTS.md")
        if os.path.exists(agents_path):
            console.print(f"[bold yellow]⚠️ /init: ya hay un AGENTS.md en '{workspace_dir}' y no lo piso. "
                          f"Si quieres otro, bórralo o edítalo a mano.[/bold yellow]")
            return

        is_node = os.path.exists(os.path.join(workspace_dir, "package.json"))
        is_python = (
            os.path.exists(os.path.join(workspace_dir, "requirements.txt")) or
            os.path.exists(os.path.join(workspace_dir, "pyproject.toml")) or
            os.path.exists(os.path.join(workspace_dir, "setup.py"))
        )
        
        rules = []
        rules.append("# Project Rules (AGENTS.md)\n")
        rules.append("Este archivo proporciona instrucciones personalizadas para Atlas sobre cómo interactuar con este proyecto.\n")
        
        # Stack Node solo si hay `package.json`; otros proyectos no reciben reglas de npm
        # ni de React.
        if is_node:
            rules.append("## Entorno y Tecnologías (Stack Node.js)")
            rules.append("- Gestor de Paquetes: npm / yarn")
            rules.append("- Framework: Node.js / React / Express\n")
            rules.append("## Reglas de Código y Estilo")
            rules.append("- Escribir código limpio, modular y ES6+.")
            rules.append("- Utilizar variables descriptivas y comentar secciones clave.")
            rules.append("- Mantener los componentes pequeños y enfocados.")
        
        if is_python:
            if is_node:
                rules.append("")
            rules.append("## Entorno y Tecnologías (Stack Python)")
            rules.append("- Stack Principal: Python 3.x")
            rules.append("- Gestor de Paquetes: pip")
            rules.append("- Framework web/API: FastAPI / Flask / Django\n")
            rules.append("## Reglas de Código y Estilo")
            rules.append("- Escribir código limpio, tipado y bien estructurado.")
            rules.append("- Implementar validación estricta usando Pydantic o Dataclasses.")
            rules.append("- Documentar las funciones públicas utilizando Docstrings (estilo Google).")
            rules.append("- Incluir unit tests en la carpeta `tests/`.")
            
        try:
            with open(agents_path, "w", encoding="utf-8") as f:
                f.write("\n".join(rules) + "\n")
            console.print(f"[bold green][SUCCESS] Se ha inicializado el archivo 'AGENTS.md' en el workspace con reglas del proyecto.[/bold green]")
        except Exception as e:
            console.print(f"[bold red]❌ Error al crear AGENTS.md: {e}[/bold red]")


    def handle_cmd_models(self):
        from core.models import MODEL_REGISTRY
        console.print("\n=========================================")
        console.print("        MODELOS DISPONIBLES EN NIM")
        console.print("=========================================")
        for model_id, cfg in MODEL_REGISTRY.items():
            console.print(f" • {model_id} (Context: {cfg.context_window:,} tokens)")
        console.print("=========================================\n")

    def handle_cmd_providers(self):
        console.print("\n=========================================")
        console.print("        PROVEEDORES CONFIGURADOS")
        console.print("=========================================")
        active_status = "ACTIVO" if self.api.api_key else "INACTIVO"
        provider_name = getattr(self.api, "provider_name", "NVIDIA NIM")
        console.print(f" - {provider_name}: [{active_status}] (Endpoint: {self.api.base_url})")
        import os
        openai_key = os.getenv("OPENAI_API_KEY")
        openai_status = "DISPONIBLE" if openai_key else "NO CONFIGURADO"
        console.print(f" - OpenAI API: [{openai_status}]")
        console.print("=========================================\n")

    def handle_cmd_search(self, query: str):
        """Localiza un archivo o símbolo leyendo el disco, sin LLM: ruta, declaración y referencias.
        """
        if not query:
            console.print(
                "[bold red]❌ Uso:[/] /search <archivo o símbolo>\n"
                "[dim]Ejemplos: /search main.py   ·   /search OSDeveloperOrchestrator[/dim]"
            )
            return

        try:
            from core.code_search import CodeSearch
            import time as _time

            root = os.path.abspath(os.getcwd())
            inicio = _time.perf_counter()
            resultado = CodeSearch(root).search(query)
            transcurrido = _time.perf_counter() - inicio
        except Exception as e:
            console.print(f"[bold red]❌ Fallo en la búsqueda: {e}[/bold red]")
            return

        console.print()
        console.print(resultado.to_console())
        console.print(f"[dim]{resultado.total} coincidencias en {transcurrido:.2f}s[/dim]\n")

        gui = getattr(self.agent, "gui", None) if self.agent else None
        if gui:
            try:
                gui.append_chat_signal.emit("system_search", resultado.to_html())
            except Exception:
                pass

    @staticmethod
    def _fichero_del_modo_fijado() -> str:
        from core.paths import datos_dir
        return os.path.join(datos_dir(), "modo_de_permisos.json")

    def _guardar_modo_fijado(self, modo) -> None:
        """Guarda el modo fijado con el chip del panel o `/mode`; None lo libera.
        Se guarda en disco para sobrevivir a los reinicios.
        """
        import json
        try:
            ruta = self._fichero_del_modo_fijado()
            if modo is None:
                if os.path.exists(ruta):
                    os.remove(ruta)
                return
            with open(ruta, "w", encoding="utf-8") as f:
                json.dump({"modo": getattr(modo, "value", str(modo))}, f)
        except Exception as e:
            console.print(f"[yellow]⚠️ [Permisos] No pude guardar el modo fijado: {e}[/yellow]")

    def _recuperar_modo_fijado(self) -> None:
        import json
        from os_agent.permissions import PermissionMode
        orq = self.os_orchestrator
        if orq is None or getattr(orq, "permissions", None) is None:
            return
        try:
            with open(self._fichero_del_modo_fijado(), encoding="utf-8") as f:
                modo = PermissionMode.parse((json.load(f) or {}).get("modo"), default=None)
        except (OSError, ValueError, AttributeError):
            return
        if modo is not None:
            orq.permissions.set_mode(modo)
            orq.permission_mode_pinned = True

    def _emit_permission_mode(self, mode, pinned: bool):
        """Refleja el modo de permisos activo en el chip de la GUI, si la hay.

        La política está en `os_agent/permissions.py`; esto solo sincroniza el indicador.
        """
        try:
            gui = getattr(self.agent, "gui", None)
            if gui is not None and hasattr(gui, "update_permission_mode_signal"):
                valor = getattr(mode, "value", str(mode))
                gui.update_permission_mode_signal.emit(valor, bool(pinned))
        except Exception:
            pass

    def _orquestadores_os_vivos(self):
        """Devuelve los orquestadores vivos del Agente OS, sin repetir: el principal y los de cada
        equipo.

        Un cambio de permisos en caliente llega así a todas las misiones en curso.
        """
        vistos, orqs = set(), []
        for o in [self.os_orchestrator, *self._orquestadores_por_equipo.values()]:
            if o is not None and hasattr(o, "permissions") and id(o) not in vistos:
                vistos.add(id(o))
                orqs.append(o)
        return orqs

    def handle_cmd_mode(self, arg: str):
        """/mode [plan|manual|accept_edits|auto] — consulta o fija los permisos del Agente OS."""
        orch = self.os_orchestrator
        if orch is None or not hasattr(orch, "permissions"):
            console.print("[bold red]❌ El Agente OS no está disponible en esta sesión.[/bold red]")
            return

        from os_agent.permissions import PermissionMode

        if not arg:
            actual = orch.permissions.mode
            lineas = [
                f"[bold cyan]🔐 Modo de permisos actual:[/bold cyan] [bold]{actual.label}[/bold]",
                f"[dim]{actual.description}[/dim]",
                "",
                "[bold]Modos disponibles:[/bold]",
            ]
            for m in PermissionMode:
                marca = "[bold green]●[/bold green]" if m is actual else "[dim]○[/dim]"
                lineas.append(f"  {marca} [bold]{m.value:<13}[/bold] {m.description}")
            lineas.append("")
            lineas.append("[dim]Fíjalo con: /mode auto   ·   vuelve al automático con: /mode reset[/dim]")
            if orch.permission_mode_pinned:
                lineas.append("[dim]Ahora mismo está fijado a mano; el modo de la misión no lo cambia.[/dim]")
            console.print("\n".join(lineas))
            return

        # «automatico» y «automático» no liberan el modo: son alias de AUTO
        # (`PermissionMode.parse`). Solo las palabras que no son un modo lo liberan.
        if arg.strip().lower() in ("reset", "auto-detect", "seguir", "libera", "liberar"):
            for o in self._orquestadores_os_vivos():
                o.permission_mode_pinned = False
            self._guardar_modo_fijado(None)
            console.print(
                "[bold green]✓[/bold green] Permisos liberados: cada misión volverá a derivar su modo "
                "de su tipo de ejecución (FAST → automático, BUILD → acepta ediciones, etc.)."
            )
            self._emit_permission_mode(orch.permissions.mode, pinned=False)
            return

        anterior = orch.permissions.mode
        nuevo = orch.permissions.set_mode(arg)
        if nuevo is anterior and PermissionMode.parse(arg, default=None) is not nuevo:
            console.print(
                f"[bold yellow]⚠️ No reconozco el modo '{arg}'.[/bold yellow] "
                f"Sigue activo: [bold]{nuevo.label}[/bold]. "
                f"Opciones: {', '.join(m.value for m in PermissionMode)}"
            )
            return

        # Se aplica a todas las misiones vivas (ver `_orquestadores_os_vivos`), no solo
        # a la principal.
        for o in self._orquestadores_os_vivos():
            o.permissions.set_mode(nuevo)
            o.permission_mode_pinned = True
        self._guardar_modo_fijado(nuevo)
        console.print(
            f"[bold green]✓ Modo de permisos:[/bold green] [bold]{nuevo.label}[/bold]\n"
            f"[dim]{nuevo.description}[/dim]\n"
            f"[dim]Queda fijado para todas las misiones hasta que uses /mode reset.[/dim]"
        )
        self._emit_permission_mode(nuevo, pinned=True)

    def handle_cmd_stats(self):
        stats = self.api.tracker.get_stats()
        console.print("\n=========================================")
        console.print("        TELEMETRÍA DE CONSUMO (STATS)")
        console.print("=========================================")
        console.print(f" - Total de llamadas API: {stats['turns']}")
        console.print(f" - Tokens de Entrada (Prompt): {stats['total_prompt']:,}")
        console.print(f" - Tokens de Salida (Completion): {stats['total_completion']:,}")
        console.print(f" - Tokens Totales Acumulados: {stats['total_tokens']:,}")
        if stats.get("total_prompt"):
            console.print(f" - Tokens de Entrada desde caché: {stats.get('total_cached', 0):,} "
                          f"({100 * stats.get('total_cached', 0) // stats['total_prompt']} %)")
        console.print(" -----------------------------------------")
        cost = (stats['total_tokens'] / 1000) * 0.0015
        console.print(f" - Costo Estimado Total: ${cost:.4f} USD")
        console.print("=========================================\n")

    async def handle_cmd_heal(self):
        import os
        import tokenize
        
        workspace_dir = self._proyecto_activo_para_comando("/heal")
        if workspace_dir is None:
            return

        console.print(f"[bold yellow]🩺 [Heal] Iniciando escaneo de salud de archivos en '{workspace_dir}'...[/bold yellow]")
        
        errors_found = []
        for root, dirs, files in os.walk(workspace_dir):
            dirs[:] = [d for d in dirs if d not in [".git", "venv", ".venv", "node_modules", "__pycache__"]]
            for file in files:
                if file.endswith(".py"):
                    filepath = os.path.join(root, file)
                    # Compila en memoria para no escribir bytecode ni `__pycache__` en el
                    # workspace.
                    try:
                        with tokenize.open(filepath) as f:
                            compile(f.read(), filepath, "exec", dont_inherit=True)
                    except SyntaxError as e:
                        errors_found.append((filepath, str(e)))
                    except Exception:
                        pass
                        
        if not errors_found:
            console.print("[bold green]✅ [Heal] El workspace está completamente sano. No se detectaron errores de sintaxis en archivos Python.[/bold green]")
        else:
            console.print(f"[bold red]⚠️ [Heal] Se detectaron {len(errors_found)} archivo(s) con errores de sintaxis:[/bold red]")
            for filepath, err in errors_found:
                rel_path = os.path.relpath(filepath, workspace_dir)
                console.print(f"  • [bold red]{rel_path}[/bold red]: {err}")
                
            filepath, err = errors_found[0]
            rel_path = os.path.relpath(filepath, workspace_dir)
            console.print(f"\n[bold yellow]🔧 [Heal] Intentando auto-sanar el primer error en '{rel_path}'...[/bold yellow]")
            
            prompt = f"El archivo '{rel_path}' tiene el siguiente error de sintaxis al compilar: {err}. Por favor lee el archivo, localiza la línea del error, analízala y corrígela usando la herramienta de edición correspondiente."
            await self.process_conversational(prompt, recursion_level=0)

    async def process_conversational(self, text: str, recursion_level: int = 0):
        """Procesa un turno del usuario y reparte todas sus delegaciones.

        Un mensaje puede pedir cosas a sistemas distintos: todas se reparten, no solo la primera.
        """
        resultado = await self.run_step(text, recursion_level=recursion_level)

        # Tope: con más de unos pocos carriles por turno ya se desborda.
        # Lo ya enviado en piezas previas del turno cuenta (`_misma_vuelta`).
        for _ in range(8):
            if not self._delegaciones_pendientes:
                break
            siguiente = self._delegaciones_pendientes.pop(0)
            misma_antes = getattr(self, "_misma_vuelta", False)
            self._misma_vuelta = True
            try:
                await self.run_step(text, recursion_level=recursion_level,
                                    data_previa=siguiente)
            finally:
                self._misma_vuelta = misma_antes
        self._delegaciones_pendientes = []
        return resultado

    def _emit_thinking_bubble(self, reasoning: str, response: dict = None,
                              seconds: float = None, agent_source: str = "conversational",
                              detail: str = "") -> None:
        """Publica el razonamiento como bloque plegable, con coste y subsistema en la cabecera."""
        gui = getattr(self.agent, "gui", None) if self.agent else None
        if not gui:
            return
        try:
            from core.thinking_view import emit_thinking
            usage = (response or {}).get("usage") or {}
            emit_thinking(
                gui,
                reasoning,
                seconds=seconds,
                tokens=usage.get("completion_tokens") or usage.get("total_tokens"),
                agent_source=agent_source,
                detail=detail,
            )
        except Exception:
            pass

    # Streaming: pensamiento en `thinking_view.py`, respuesta en `response_stream.py`.
    # La burbuja nace con el primer texto de "response".

    def _marcar_hablando(self) -> None:
        """Pasa la animación a hablando: al sonar la voz, o al aparecer el texto si no hay voz.

        El `finally` de `run_step` la devuelve a reposo.
        No usa el «Atlas:» de la terminal, que llega con retraso.
        """
        gui = getattr(self.agent, "gui", None) if self.agent else None
        if gui is not None:
            try:
                gui.set_state_signal.emit("speaking")
            except Exception:
                pass

    def _prepare_live_streaming(self, gui):
        """Prepara el pensamiento y el extractor de respuesta.

        Devuelve (bloque_pensamiento, content_streaming_callback, resp_state,
        stream_restart_callback).
        La burbuja y el bloque nacen con el primer fragmento.
        """
        from core.thinking_view import BloqueDePensamiento
        from core.response_stream import (
            JsonStringFieldStreamer, emit_response_start, emit_response_chunk, emit_response_reset,
        )
        from core.config import current_model_supports_reasoning
        supports_reasoning = current_model_supports_reasoning(role="conversational")
        bloque_pensamiento = BloqueDePensamiento(gui, agent_source="conversational") if supports_reasoning else None
        # Va en una caja mutable: al reiniciar el stream hay que reemplazar el extractor,
        # y una clausura no puede reasignar una variable suelta.
        estado = {"extractor": JsonStringFieldStreamer("response")}
        resp_state = {"block_id": None, "texto": ""}

        async def _on_content_chunk(chunk: str) -> None:
            nuevo = estado["extractor"].feed(chunk)
            if not nuevo:
                return
            primer_trozo = resp_state["block_id"] is None
            if primer_trozo:
                resp_state["block_id"] = emit_response_start(gui)
            resp_state["texto"] += nuevo
            if resp_state["block_id"]:
                emit_response_chunk(gui, resp_state["block_id"], nuevo)
            # La voz se alimenta del mismo texto que se muestra en pantalla:
            # suena lo que el usuario lee, y empieza mientras el modelo sigue escribiendo.
            voz = self._voz()
            if voz and voz.activa:
                await voz.alimentar(nuevo)
            else:
                if primer_trozo:
                    # Sin voz, «hablando» se enciende al aparecer el texto. Con voz, lo hace
                    # `_on_empieza_a_sonar`. El finally de `run_step` lo devuelve a reposo.
                    self._marcar_hablando()
                    if not gui:
                        console.print("\n[bold medium_purple1]Atlas:[/bold medium_purple1] ", end="")
                        if getattr(self, "_consola_en_vivo_estado", None):
                            self._consola_en_vivo_estado["algo_impreso"] = True
                if not gui:
                    console.print(nuevo, end="")

        async def _on_stream_restart() -> None:
            """Reinicia el stream desde cero, y con él el extractor.

            Con su estado anterior, el extractor dejaría de dar texto o mezclaría fragmentos
            del intento descartado con los nuevos.
            """
            estado["extractor"] = JsonStringFieldStreamer("response")
            resp_state["texto"] = ""
            if resp_state["block_id"]:
                emit_response_reset(gui, resp_state["block_id"])
            if not gui and getattr(self, "_consola_en_vivo_estado", None):
                self._consola_en_vivo_estado["algo_impreso"] = False

        return bloque_pensamiento, _on_content_chunk, resp_state, _on_stream_restart

    def _voz(self):
        """Devuelve el locutor de Atlas, o None si la sesión no tiene voz.

        Vive en el agente, una instancia por sesión: el mezclador de audio se abre una vez
        y dura toda la sesión.
        """
        # Con getattr sobre `self`: `core/api_client.py` traga las excepciones del
        # callback, y un AttributeError cortaría texto y voz sin aviso.
        origen = getattr(self, "turno_origen", None)
        if origen and origen.get("channel") == "whatsapp":
            # Un turno de WhatsApp no tiene a nadie delante del altavoz: la respuesta sale por
            # WhatsApp (ver `_finish_response_stream`), no en voz.
            return None
        try:
            # Lo que Atlas dice por su cuenta (un evento, el final de una tarea) no suena sin panel.
            if ((getattr(self, "_es_evento_del_sistema", False) or getattr(self, "_contando_una_tarea", False))
                    and not self._hay_panel()):
                return None
        except Exception:
            pass
        agente = getattr(self, "agent", None)
        return getattr(agente, "voz", None) if agente else None

    def _preparar_consola_en_vivo(self):
        """Imprime la consola al ritmo de la voz. Devuelve `(on_empieza_a_sonar, cerrar_impresion)`:
        el primero va a `voz.iniciar_turno()`; el segundo cierra con el `bot_text` final.
        Si nada sonó, imprime todo.
        """
        estado = {"algo_impreso": False}
        self._consola_en_vivo_estado = estado

        async def _on_empieza_a_sonar(texto: str) -> None:
            if not estado["algo_impreso"]:
                console.print("\n[bold medium_purple1]Atlas:[/bold medium_purple1] ", end="")
                estado["algo_impreso"] = True
                # El orbe pasa a «hablando» cuando suena la voz, no con el texto «Atlas:» de la
                # terminal, que llega con retraso desde el stdout.
                self._marcar_hablando()
            console.print(texto, end=" ")

        def _cerrar_impresion(bot_text: str) -> None:
            if estado["algo_impreso"]:
                console.print()  # cierra la línea que fue goteando
            else:
                console.print(f"\n[bold medium_purple1]Atlas:[/bold medium_purple1] {bot_text}")

        return _on_empieza_a_sonar, _cerrar_impresion

    def nota_de_voz(self) -> str:
        """Devuelve lo que la voz debe contarle al modelo en este turno; vacío si no hay nada.

        Solo incluye la interrupción, así que el bucle no necesita saber qué registra el
        locutor.
        """
        voz = self._voz()
        if not voz or not voz.activa:
            return ""
        return voz.nota_de_interrupcion()

    def _make_thinking_chunk_cb(self, gui, bloque_pensamiento):
        from core.config import current_model_supports_reasoning
        if not current_model_supports_reasoning(role="conversational"):
            return None

        primer_chunk = [True]
        self._thinking_chunks_printed = False

        async def _on_reasoning_chunk(chunk: str) -> None:
            if not chunk:
                return
            if bloque_pensamiento and getattr(bloque_pensamiento, "gui", None):
                bloque_pensamiento.chunk(chunk)
            elif not gui:
                if primer_chunk[0]:
                    console.print("\n[bold blue]Razonamiento de Atlas:[/bold blue]\n[dim]", end="")
                    primer_chunk[0] = False
                    self._thinking_chunks_printed = True
                console.print(f"[dim]{chunk}[/dim]", end="")

        return _on_reasoning_chunk

    def _finish_thinking_stream(self, gui, bloque_pensamiento, response, seconds, reasoning):
        from core.config import current_model_supports_reasoning
        if not current_model_supports_reasoning(role="conversational"):
            return
        if bloque_pensamiento and getattr(bloque_pensamiento, "gui", None):
            uso = response.get("usage") or {}
            tokens = uso.get("completion_tokens") or uso.get("total_tokens")
            bloque_pensamiento.finish(seconds=seconds, tokens=tokens, fallback_reasoning=reasoning or "")
        elif not gui:
            if getattr(self, "_thinking_chunks_printed", False):
                console.print("[/dim]\n")
                self._thinking_chunks_printed = False
            elif reasoning:
                console.print(f"\n[bold blue]Razonamiento de Atlas:[/bold blue]\n[italic dim]{reasoning}[/italic dim]\n")
        elif reasoning:
            self._emit_thinking_bubble(reasoning, response, seconds=seconds, agent_source="conversational")

    def _finish_response_stream(self, gui, resp_state, final_text: str) -> bool:
        """Cierra la burbuja en vivo con el texto final. Devuelve True si la cerró, para no
        emitir otra estática duplicada.

        Guarda el texto definitivo del turno; todas las ramas de respuesta pasan aquí.
        """
        con_nota = self._con_lo_no_verificado(final_text, getattr(self, "_parte_que_se_cuenta", ""))
        if con_nota != final_text:
            self._voz_del_turno = False  # La nota la escribe el sistema: sale escrita.
        final_text = con_nota
        self._texto_atlas_del_turno = final_text or ""
        # Único punto para reenviar a WhatsApp un turno de WhatsApp, sea cual sea la
        # rama de respuesta (directa, delegación o tarea terminada).
        self._reenviar_a_whatsapp_si_corresponde(final_text or "")
        return self._cerrar_burbuja_en_vivo(gui, resp_state, final_text)

    def _cerrar_burbuja_en_vivo(self, gui, resp_state, texto_final: str) -> bool:
        """Solo cierra la burbuja de la GUI, sin reenviar a WhatsApp.
        Devuelve True si la cerró.

        Lo usa `_avisar_delegacion_whatsapp`: `_finish_response_stream` enviaría dos veces
        si cambia `self.turno_origen`.
        """
        if not resp_state or not resp_state.get("block_id"):
            return False
        from core.response_stream import emit_response_finish
        emit_response_finish(gui, resp_state["block_id"], texto_final)
        return True

    def _pregunta_por_whatsapp(self, origen: dict, mision: str = "de escritorio"):
        """Envía a WhatsApp la pregunta de una misión, además del panel: al chat de origen o
        a su chat propio. Sale al instante: espera respuesta.

        `origen` es una copia del `turno_origen` de cuando se delegó.
        """
        origen = origen if isinstance(origen, dict) else {}

        def _pregunta_al_telefono(texto: str) -> None:
            gui_p = getattr(self.agent, "gui", None) if self.agent else None
            puente = getattr(gui_p, "whatsapp_bridge", None) if gui_p else None
            if not puente:
                return
            chat = origen.get("chat_id") or (getattr(gui_p, "whatsapp_state", None) or {}).get("self_chat")
            limpio = self._limpio_para_whatsapp(texto)
            if chat and str(limpio or "").strip():
                self._al_fondo(puente.send_text(chat, limpio), f"Pregunta de la misión {mision} por WhatsApp")

        return _pregunta_al_telefono

    @staticmethod
    def _limpio_para_whatsapp(texto: str) -> str:
        """Deja el texto del modelo legible en el chat «Tú» de WhatsApp.

        Todas las limpiezas del envío viven aquí, también para el acuse de una delegación.
        """
        # Quita el sobre JSON antes que las demás limpiezas: si no, WhatsApp muestra el
        # sobre tal cual.
        try:
            from modulos.whatsapp.puente_go import limpiar_texto_para_whatsapp
            texto = limpiar_texto_para_whatsapp(texto)
        except Exception:
            pass
        if not texto:
            return ""
        # Sin enlaces `file:///` ni rutas de disco: no son clicables y exponen la carpeta
        # local. El enlace queda como texto; los ficheros van como adjuntos.
        texto = str(texto)
        texto = re.sub(r'\[([^\]]+)\]\s*\(\s*file:///[^)]+\)', r'*\1*', texto, flags=re.DOTALL)
        texto = re.sub(r'\[([^\]]+)\]\s*\(\s*[a-zA-Z]:[\\/][^)]+\)', r'*\1*', texto, flags=re.DOTALL)
        texto = re.sub(r'file:///\S+', '', texto)
        return texto

    def _reenviar_a_whatsapp_si_corresponde(self, texto: str) -> None:
        """Envía la respuesta también por WhatsApp si el turno vino de su canal admin. En otro
        caso no hace nada.

        No es async porque quien la llama es síncrono. El envío va como tarea de fondo.
        """
        # La petición de voz vale solo para esta respuesta: se toma y se borra aquí, venga de donde
        # venga el turno, para que no pase al siguiente.
        pedido_voz = getattr(self, "_voz_del_turno", None)
        self._voz_del_turno = None
        origen = getattr(self, "turno_origen", None)
        if not origen or origen.get("channel") != "whatsapp":
            return
        texto = ConversationalLoop._limpio_para_whatsapp(texto)
        # Mira el texto tras desenvolver el sobre. Si queda vacío en un evento del sistema,
        # avisa en consola: perderlo es peor que no contestar.
        if not texto or not str(texto).strip():
            if getattr(self, "_es_evento_del_sistema", False):
                console.print("[bold red][WhatsApp/Admin][/bold red] Un EVENTO DEL SISTEMA se quedó sin "
                              "respuesta: no sale nada a tu WhatsApp y el aviso se pierde.")
            else:
                console.print("[dim yellow][WhatsApp/Admin] El turno se quedó sin texto; no hay nada "
                              "que mandar a tu WhatsApp.[/dim yellow]")
            return
        gui = getattr(self.agent, "gui", None) if self.agent else None
        bridge = getattr(gui, "whatsapp_bridge", None) if gui else None
        chat_id = origen.get("chat_id")
        if not bridge:
            console.print("[bold red][WhatsApp][/bold red] Turno de WhatsApp sin puente activo (gui.whatsapp_bridge es None) -- no se pudo contestar por ahí.")
            return
        if not chat_id:
            console.print("[bold red][WhatsApp][/bold red] Turno de WhatsApp sin chat_id en el origen -- no se pudo contestar por ahí.")
            return
        _wa_debug(f"[bold green][WhatsApp][/bold green] Enviando respuesta a {chat_id!r}: {texto[:80]!r}")
        # Solo se pasa `pedido_voz` si Atlas lo pidió, para que los dobles de prueba de
        # `_enviar_a_whatsapp` con la firma antigua sigan funcionando.
        envio = (self._enviar_a_whatsapp(bridge, chat_id, texto) if pedido_voz is None
                 else self._enviar_a_whatsapp(bridge, chat_id, texto, pedido_voz=pedido_voz))
        antes, ahora = getattr(self, "_ultimo_envio", None), self._al_fondo(envio, "Respuesta por WhatsApp")
        # Con texto y voz en un mismo turno, la escrita puede acabar antes que la hablada: el
        # fichero espera a las dos.
        self._ultimo_envio = (asyncio.gather(antes, ahora, return_exceptions=True)
                              if antes is not None and ahora is not None and not antes.done() else ahora)

    async def _que_salga_el_mensaje(self) -> None:
        """Espera, con tope, a que salga la última respuesta por WhatsApp.

        Una nota de voz tarda varios segundos; el fichero va tras el mensaje que lo explica
        (`entrega.Entregador._repartir`).
        """
        envio = getattr(self, "_ultimo_envio", None)
        if envio is not None and not envio.done():
            await asyncio.wait({envio}, timeout=60.0)

    def _lo_que_mando_el_dueno(self) -> list:
        """Devuelve los mensajes enviados hace poco desde la propia cuenta, o [] si no hay WhatsApp.
        """
        agente_wa = getattr(getattr(getattr(self, "agent", None), "gui", None), "whatsapp_agente", None)
        lista = getattr(agente_wa, "_lo_que_mando_el_dueno", None)
        return lista if isinstance(lista, list) else []

    def _ficheros_de_este_mensaje(self, momento=None) -> list:
        """Devuelve las rutas de los ficheros de este mensaje (o de `momento`), según
        `agente.es_de_ese_mensaje`.

        No se leen del texto: una cita o un volcado puede citar otra ruta.
        """
        momento = momento or getattr(self, "_momento", None)
        if not momento:
            return []
        try:
            from modulos.whatsapp.agente import es_de_ese_mensaje
            return [x["ruta"] for x in ConversationalLoop._lo_que_mando_el_dueno(self)
                    if x.get("tipo") != "sticker" and es_de_ese_mensaje(x, momento)
                    and os.path.isfile(x.get("ruta") or "")]
        except Exception:
            return []

    def _ficheros_entrando(self) -> int:
        """Devuelve cuántos ficheros sin texto propio llegados por WhatsApp siguen leyéndose
        (`router._ficheros_en_vuelo`).
        """
        gui = getattr(getattr(self, "agent", None), "gui", None)
        try:
            return len(getattr(getattr(gui, "_whatsapp", None), "_ficheros_en_vuelo", None) or ())
        except Exception:
            return 0

    async def _esperar_lo_que_entra(self, momento=None) -> int:
        """Espera a los ficheros sin texto propio (p. ej. un álbum cuyo texto va en la primera
        foto). Devuelve cuántos seguían entrando; 0 si entraron todos.

        Solo WhatsApp: el chat «Tú» va en orden estricto.
        """
        if ((momento or getattr(self, "_momento", None)) or {}).get("canal") != "whatsapp":
            return 0
        router = getattr(getattr(getattr(self, "agent", None), "gui", None), "_whatsapp", None)
        esperar = getattr(router, "esperar_lo_que_entra", None)
        if callable(esperar):
            try:
                return int(await esperar() or 0)
            except Exception:
                return 0
        return 0

    def _hay_algo_generico(self, ficheros) -> bool:
        """Indica si la petición tiene algo genérico («el documento», «esto») que se resuelve con
        lo último enviado, no solo rutas.

        Solo entonces vale la pena esperar a los ficheros que entran.
        """
        agente_wa = getattr(getattr(getattr(self, "agent", None), "gui", None), "whatsapp_agente", None)
        resolver = getattr(agente_wa, "_lo_ultimo_del_dueno", None)
        for f in (ficheros if isinstance(ficheros, (list, tuple)) else [ficheros]):
            f = str(f or "").strip()
            try:
                if f and (_llano_de_lo_pedido(f) in _ESTO + _TODO_ESTO
                          or (callable(resolver) and resolver(f) is not None)):
                    return True
            except Exception:
                continue
        return False

    def _ficheros_para_el_escritorio(self, ficheros, momento=..., programada=..., entrando: int = 0):
        """Devuelve los `ficheros` de una delegación al escritorio, con lo genérico resuelto
        con lo último de «Tú» (última media hora). Una ruta concreta pasa tal cual; si no
        está claro, se deja como vino.
        """
        if not ficheros:
            return ficheros
        lista = ficheros if isinstance(ficheros, (list, tuple)) else [ficheros]
        if programada is ...:
            programada = getattr(self, "_programada_del_turno", "")
        if programada:
            # En una programada, lo genérico no se resuelve con lo último que se mandó: la ruta
            # viene en el evento.
            return list(lista)
        if momento is ...:
            momento = getattr(self, "_momento", None)
        agente_wa = getattr(getattr(self.agent, "gui", None), "whatsapp_agente", None) if self.agent else None
        resolver = getattr(agente_wa, "_lo_ultimo_del_dueno", None)
        if not callable(resolver):
            return list(lista)
        salida = []
        for f in lista:
            f = str(f or "").strip()
            if not f:
                continue
            try:
                hallados = resolver(f) if momento is None else resolver(f, momento=momento)
                # «Esto» y «eso» resuelven a lo último enviado (foto o documento, sin stickers). En
                # plural («estos», «todo») se toma la tanda de envíos seguidos.
                llano = _llano_de_lo_pedido(f)
                varios = llano in _TODO_ESTO
                if hallados is None and (varios or llano in _ESTO):
                    # Si el mensaje cita un fichero, «esto» es ese fichero por su id; sin id a mano
                    # se deja como vino. Misma regla que `agente.lo_de_esto`.
                    from modulos.whatsapp.agente import lo_de_esto
                    hallados = lo_de_esto(ConversationalLoop._lo_que_mando_el_dueno(self), varios, momento) or None
                if hallados and entrando:
                    from modulos.whatsapp.agente import es_de_ese_mensaje
                    if not all(es_de_ese_mensaje(x, momento) for x in hallados):
                        hallados = None
            except Exception:
                hallados = None
            if hallados:
                rutas = [x.get("ruta") for x in hallados if x.get("ruta")]
                console.print(f"[dim][Escritorio] «{f}» es lo que él acaba de mandar: "
                              f"{', '.join(os.path.basename(r) for r in rutas)}[/dim]")
                salida.extend(r for r in rutas if r not in salida)
            elif f not in salida:
                salida.append(f)
        return salida

    def _anotar_voz(self, data, de_el: bool = True) -> None:
        """Guarda la `etiqueta` de la respuesta («voz»; sin ella, escrito) y `avisar_llamadas`.
        No lanza excepciones.

        `modo_voz` se ignora. `avisar_llamadas` solo se guarda si lo escribió el usuario
        (`de_el`).
        """
        try:
            from modulos.whatsapp import notas_de_voz
            piezas = data if isinstance(data, list) else [data]
            piezas = [p for p in piezas if isinstance(p, dict)]
            pedido = next((notas_de_voz.etiqueta_de(p) for p in piezas
                           if notas_de_voz.etiqueta_de(p) is not None), None)
            self._voz_del_turno = pedido
            avisar = next((v for v in (_si_o_no(p.get("avisar_llamadas")) for p in piezas) if v is not None), None)
            if avisar is not None:
                from modulos.whatsapp import configuracion as _conf_voz
                if (not de_el or getattr(self, "_es_evento_del_sistema", False)
                        or getattr(self, "_peticion_de_la_mision_incompleta", None) is not None):
                    console.print("[dim][WhatsApp] `avisar_llamadas` en un turno que no escribió él: no se "
                                  "guarda.[/dim]")
                    avisar = None
            if avisar is not None and avisar != _conf_voz.avisar_llamadas():
                _conf_voz.poner_avisar_llamadas(avisar)
                console.print("[bold green][WhatsApp][/bold green] Desde ahora, avisos de llamadas: "
                              + ("sí." if avisar else "no."))
        except Exception as e:
            console.print(f"[yellow][WhatsApp/Voz] No pude leer `voz` de la respuesta: {type(e).__name__}: {e}[/yellow]")

    async def _enviar_a_whatsapp(self, bridge, chat_id: str, texto: str, pedido_voz=None) -> None:
        from rich.markup import escape as _esc_wa
        usuario = _nombre_del_usuario()
        input_recibido = getattr(self, "_ultimo_texto_admin_whatsapp", "(texto no capturado)")
        # Solo el último envío anota cómo llegó: los envíos de fondo pueden terminar en otro orden.
        mio = self._envio_n = getattr(self, "_envio_n", 0) + 1
        entregada = False

        def anota(como: str) -> None:
            if self._envio_n == mio:
                self._entrega_anterior = como

        try:
            # Lo decide la `etiqueta` de la respuesta, no la longitud ni un modo guardado. Si falla
            # la voz, el texto sale escrito (`mandar_o_escribir`).
            from modulos.whatsapp import notas_de_voz
            # Anota cómo le llega la respuesta para el turno siguiente (`COMO_LE_LLEGO`).
            # «grabando» se anota antes de esperar: grabar tarda varios segundos.
            iba_en_voz = notas_de_voz.decidir(texto, pedido_voz)[0]
            anota("grabando" if iba_en_voz else "")
            hablado, salio = await notas_de_voz.mandar_o_escribir(bridge, chat_id, texto, pedido=pedido_voz)
            entregada = True
            anota("no salió" if not salio else "voz" if hablado else "escrita" if iba_en_voz else "")
            como = "en notas de voz" if hablado else "escrita"
            # Se escapa antes de imprimir: un «[/srv/…]» al inicio rompe la consola
            # y, en el mismo `try`, daría por no enviada una respuesta ya entregada.
            if salio:
                console.print(f"[bold green][WhatsApp/Admin][/bold green] Respuesta enviada {como} a tu WhatsApp ({usuario}): {_esc_wa(repr(texto[:80]))}")
            else:
                # Solo se anuncia como entregada una respuesta que salió. Sin conexión con el motor
                # (`websocket not connected`), el texto queda sin entregar.
                console.print(f"[bold red][WhatsApp/Admin][/bold red] La respuesta NO salió a tu WhatsApp ({usuario}): "
                              f"no hay conexión con WhatsApp. Queda sin entregar: {_esc_wa(repr(texto[:80]))}")
            try:
                from modulos.whatsapp import depuracion
                # Para comprobar en el log que el chat «Tú» usa el prompt universal, no el de
                # contactos.
                depuracion.log_admin_chat(
                    chat_id, usuario, input_recibido, respuesta_generada=texto,
                    prompt_sistema=getattr(self, "_ultimo_prompt_sistema", None))
            except Exception:
                pass
        except Exception as e:
            if not entregada:
                anota("no salió")
            console.print(f"[bold red]No se pudo responder por WhatsApp: {_esc_wa(str(e))}[/bold red]")
            try:
                from modulos.whatsapp import depuracion
                depuracion.log_admin_chat(chat_id, usuario, input_recibido, error=f"Error enviando respuesta por puente: {e}")
            except Exception:
                pass

    def _relevar_a_whatsapp(self, data, text: str, peticion_del_dueno=None,
                            node_id: str = "") -> None:
        """Envía a un contacto de WhatsApp un mensaje, bloqueo o fichero, en segundo plano.

        Desde una síntesis solo sale lo que pidió el usuario (`peticion_del_dueno`); un adjunto
        genérico no sale.
        """
        # En un turno sin petición del usuario (`peticion_del_dueno` vacío) no se hereda lo
        # declarado en el turno anterior.
        if not peticion_del_dueno:
            self._para_whatsapp_del_turno = ""
        if not getattr(self, "_misma_vuelta", False):
            self._envios_del_turno = []
        envios = envios_a_contactos(data)
        if isinstance(data, dict):
            # Distingue un envío que el modelo no pidió de uno pedido que falló después.
            _wa_debug(f"[bold green][WhatsApp][/bold green] JSON del turno: claves={sorted(data.keys())} "
                      f"| send_whatsapp={'sí' + (f' ({len(envios)} personas)' if len(envios) > 1 else '') if envios else 'NO'}")
        no_salieron = []
        if peticion_del_dueno is not None and len(envios) > _TOPE_DE_PERSONAS_POR_TURNO:
            envios, sobran = envios[:_TOPE_DE_PERSONAS_POR_TURNO], envios[_TOPE_DE_PERSONAS_POR_TURNO:]
            ConversationalLoop._anotar_sistema(
                self, "NO se mandó nada por WhatsApp a " + ", ".join(
                    f"«{e.get('to') or e.get('nombre') or '(sin nombre)'}»" for e in sobran)
                + f": fuera de un turno en que {_nombre_del_usuario()} te lo pide salen como mucho "
                  f"{_TOPE_DE_PERSONAS_POR_TURNO} personas a la vez")
            no_salieron += [{"a_quien": str(e.get("to") or e.get("nombre")), "motivo": "tope",
                             "que": str(e.get("message") or e.get("instruccion") or e.get("nota") or ""),
                             "adjuntos": []} for e in sobran if (e.get("to") or e.get("nombre")) and _lleva_algo(e)]
        declarados = []
        for _envio in envios:
            declarado = ConversationalLoop._relevar_uno(self, _envio, text, peticion_del_dueno, node_id, no_salieron)
            if declarado and declarado not in declarados:
                declarados.append(declarado)
        if no_salieron:
            ConversationalLoop._avisar_de_lo_que_no_salio(self, no_salieron)
        if declarados:
            # Se unen con `_ENTRE_DECLARADOS`, no con coma: un nombre con coma («Daya, la de la
            # tienda») no se parte en dos.
            self._para_whatsapp_del_turno = _ENTRE_DECLARADOS.join(declarados)

    def _relevar_uno(self, _envio: dict, text: str, peticion_del_dueno=None, node_id: str = "",
                     no_salieron: list = None) -> str:
        """Envía un `send_whatsapp` a una persona, con su guarda. Devuelve el nombre de quien
        no existe aún, o cadena vacía.

        Con `no_salieron` acumula los bloqueados para un aviso final; si no, avisa al momento.
        """
        _a_quien = _envio.get("to") or _envio.get("nombre")
        _chat = _envio.get("chat_id")
        _que = (_envio.get("message") or _envio.get("instruccion")
                or _envio.get("nota") or "")
        # Bloquear y mandar adjuntos pasan también por `transmitir`, que resuelve a la persona
        # una vez. Un `adjuntos` en cadena es una lista de uno.
        _accion = str(_envio.get("accion") or "").strip().lower()
        _adjuntos = _envio.get("adjuntos") or []
        if isinstance(_adjuntos, str):
            _adjuntos = [_adjuntos]
        _adjuntos = [str(a) for a in _adjuntos if str(a or "").strip()] if isinstance(_adjuntos, list) else []
        if (peticion_del_dueno is None and _a_quien and not _chat
                and not (_que or _accion or _adjuntos)):
            return str(_a_quien).strip()
        _agente_whatsapp = getattr(getattr(self.agent, "gui", None), "whatsapp_agente", None) if self.agent else None
        # Adjuntos de una programada: solo por sus rutas exactas, nunca por la carpeta. Se miran
        # antes de la guarda, que no los quita.
        _programada = str(getattr(self, "_programada_del_turno", "") or "")
        _ficheros_de = getattr(getattr(self, "programadas", None), "ficheros_de", None)
        _rutas = []
        if _adjuntos and _programada and callable(_ficheros_de):
            try:
                _rutas = [str(r) for r in (_ficheros_de(_programada) or []) if str(r or "").strip()]
            except Exception:
                _rutas = []
        if peticion_del_dueno is not None:
            from modulos.whatsapp import agenda as _agenda_wa
            _pedido = " ".join(_agenda_wa.sin_tildes(str(peticion_del_dueno or "")).split())
            _dicho = " ".join(_agenda_wa.sin_tildes(str(_a_quien or "")).split())
            _digitos = _agenda_wa.solo_digitos(_dicho)
            if _digitos and sum(1 for c in _dicho if c.isalpha()) <= 2:
                _sale = len(_digitos) >= 7 and _digitos in _agenda_wa.solo_digitos(_pedido)
            else:
                _sale = bool(_dicho) and re.search(
                    rf"(?<!\w){re.escape(_dicho)}(?!\w)", _pedido) is not None
                # Un nombre de agenda distinto del pedido (p. ej. «Juan Diego Pérez» frente a
                # «Juandi») vale si la agenda registra que así lo pidió el usuario.
                if not _sale and _dicho:
                    _sale = _agenda_wa.nombrado_en(str(_a_quien), str(peticion_del_dueno or ""))
            _hechos = []
            if _accion:
                _hechos.append(f"la acción «{_accion}» que pusiste al contar el resultado NO se hizo: "
                               f"bloquear o desbloquear solo sale de un turno en que "
                               f"{_nombre_del_usuario()} te lo pide")
            # En un recado de llamada, la guarda deja pasar solo el chat del recado
            # (`_guarda_del_recado`).
            _fijo = (str(getattr(self, "_chat_del_recado", "") or "")
                     if getattr(self, "_recado_del_turno", "") else "")
            _chat, _accion = (_chat if _fijo and _chat == _fijo else None), ""
            if not _sale:
                _hechos.append(f"NO se mandó nada por WhatsApp a «{_a_quien or '(sin nombre)'}»: ese "
                               f"destinatario no sale de lo que {_nombre_del_usuario()} pidió en esta "
                               f"tarea. Si él lo quiere, que te lo diga y lo mandas en tu turno")
            # Al contar un resultado se quitan «la foto» y «esto»: no hay mensaje del dueño
            # con que resolverlos. Con rutas guardadas, no se quitan.
            _es_lo_suyo = getattr(_agente_whatsapp, "_lo_ultimo_del_dueno", None)
            _suyos = [] if _rutas else [a for a in _adjuntos if (_es_lo_suyo and _es_lo_suyo(a) is not None)
                                        or _llano_de_lo_pedido(a) in _ESTO + _TODO_ESTO]
            if _suyos:
                _adjuntos = [a for a in _adjuntos if a not in _suyos]
                _hechos.append(f"{', '.join(f'«{a}»' for a in _suyos)} NO se le mandó: "
                               + (f"a la hora de una tarea programada solo sale lo que {_nombre_del_usuario()} "
                                  f"guardó con ella, y no guardó nada" if _programada else
                                  f"al contar un resultado va la ruta que trae el resultado, no lo último que "
                                  f"{_nombre_del_usuario()} te mandó por su chat"))
            for _hecho in _hechos:
                # Usa la clase y no `self`: este método también se llama desde un bucle a medias.
                ConversationalLoop._anotar_sistema(self, _hecho)
            if _hechos:
                _wa_debug("[bold yellow][WhatsApp][/bold yellow] Relevo desde la síntesis recortado: "
                          + " | ".join(_hechos))
            # Lo que la respuesta da por mandado y no salió se avisa al dueño.
            # Si era solo un adjunto o «esto», su mensaje tampoco sale; el aviso sí.
            _sin_lo_suyo = bool(_suyos) and not _adjuntos
            if _a_quien and (_que or _adjuntos or _suyos) and (not _sale or _sin_lo_suyo):
                _no = {"a_quien": str(_a_quien), "que": str(_que or ""),
                       "adjuntos": list(_suyos if _sale else _adjuntos),
                       "motivo": "lo_suyo" if _sale else "no_nombrado"}
                if no_salieron is None:
                    ConversationalLoop._avisar_de_lo_que_no_salio(self, [_no])
                else:
                    no_salieron.append(_no)
            if _sin_lo_suyo:
                _que = ""
            if not _sale or not (_que or _adjuntos):
                return ""
        if not _agente_whatsapp:
            console.print("[bold red][WhatsApp][/bold red] Atlas pidió mandarle algo a "
                          f"{_a_quien or _chat!r} pero el módulo de WhatsApp no está listo -- no se mandó nada.")
            return ""
        if not (_a_quien or _chat):
            console.print("[bold red][WhatsApp][/bold red] Atlas pidió mandar un mensaje "
                          "pero sin decir a quién -- no se mandó nada.")
            return ""
        _wa_debug(f"[bold green][WhatsApp][/bold green] Relevo a {_a_quien or _chat!r}: {_que[:80]!r}"
                  + (f" | accion={_accion}" if _accion else "")
                  + (f" | adjuntos={_adjuntos}" if _adjuntos else ""))
        try:
            _base_adjuntos = self._obtener_directorio_trabajo_activo() if _adjuntos else ""
        except Exception:
            _base_adjuntos = ""
        # Se guarda la referencia hasta `_al_fondo`: sin ella el recolector puede
        # llevarse el envío a medias. `momento` solo vale en un turno del dueño.
        _momento = getattr(self, "_momento", None) if peticion_del_dueno is None else None
        # «Lo que pidió» es lo que escribió el dueño, no el texto de los documentos
        # (el orden cambia según el canal). Con adjuntos, el `pie` apuntado al entrar.
        _con_el = []
        if _momento:
            from modulos.whatsapp.agente import es_de_ese_mensaje
            _con_el = [x for x in ConversationalLoop._lo_que_mando_el_dueno(self) if es_de_ese_mensaje(x, _momento)]
        _lo_que_dijo = str(_con_el[-1].get("pie") or "") if _con_el else str(text or "")
        # Rutas exactas que el dueño guardó con la programada de este turno, y nada más.
        _extra = {}
        if _rutas and _adjuntos:
            _extra["rutas_suyas"] = _rutas
        # Si lo pidió desde el panel, lo que pasó le llega también por WhatsApp (`avisos`).
        # El chat «Tú» solo no basta, y sin WhatsApp vinculado tampoco llega.
        if (getattr(self, "turno_origen", None) or {}).get("channel") == "gui":
            _extra["al_panel"] = True
        # La llamada espera al envío del turno (`transmitir`), que se guarda en `_envio_del_turno`,
        # o en `_envios_del_turno` con varias personas.
        self._envio_del_turno = ConversationalLoop._al_fondo(self, _agente_whatsapp.transmitir(
            _a_quien, _chat, _que,
            accion=_accion, adjuntos=_adjuntos,
            contexto=_lo_que_dijo[:1500], base_adjuntos=_base_adjuntos,
            node_id=str(node_id or ""), **({} if _momento is None else {"momento": _momento}), **_extra,
        ), "Recado por WhatsApp")
        try:
            self._envios_del_turno.append((" ".join(str(_a_quien or "").split()), self._envio_del_turno))
        except AttributeError:
            self._envios_del_turno = [(" ".join(str(_a_quien or "").split()), self._envio_del_turno)]
        return ""

    def _avisar_de_lo_que_no_salio(self, no_salieron: list) -> None:
        """Avisa al dueño de lo que la respuesta dio por mandado y no salió
        (`send_whatsapp`). Un aviso por persona.

        Cada entrada trae `a_quien`, `que`, `adjuntos` y `motivo`: `no_nombrado`,
        `lo_suyo` o `tope`.
        """
        _agente_whatsapp = getattr(getattr(self.agent, "gui", None), "whatsapp_agente", None) if self.agent else None
        _canal = getattr(_agente_whatsapp, "canal_admin", None)
        if _canal is None or not no_salieron:
            return
        usuario = _nombre_del_usuario()

        def cosas(x) -> str:
            return ", ".join(f"«{a}»" for a in x["adjuntos"]) or "eso"

        por_que = {"no_nombrado": lambda x: f"al pedirlo {usuario} no nombró a esa persona y tú no la declaraste al "
                                            f"encargarlo",
                   "lo_suyo": lambda x: f"lo que ibas a mandarle era {cosas(x)}, y eso es lo que {usuario} te mandó "
                                        f"por su chat, no lo de ahora: no sale, y el mensaje que lo anunciaba tampoco",
                   "tope": lambda x: f"eran demasiadas personas a la vez (salen como mucho "
                                     f"{_TOPE_DE_PERSONAS_POR_TURNO})"}
        respaldos = {"no_nombrado": lambda x: f"no le mandé nada a {x['a_quien']}; al pedírmelo no quedó dicho que "
                                              f"era para esa persona",
                     "lo_suyo": lambda x: f"no le mandé {cosas(x)} a {x['a_quien']}: no estaba claro cuál era",
                     "tope": lambda x: f"no le mandé nada a {x['a_quien']}: eran demasiadas personas a la vez"}
        quienes = list(dict.fromkeys(x["a_quien"] for x in no_salieron))
        ques = list(dict.fromkeys(x["que"] for x in no_salieron if x["que"]))
        adjuntos = list(dict.fromkeys(a for x in no_salieron for a in x["adjuntos"]))
        contexto = (f"En este turno le diste a entender a {usuario} que se lo mandabas, pero NO salió: "
                    + "; ".join(f"a {x['a_quien']}, porque {por_que[x['motivo']](x)}" for x in no_salieron)
                    + ". Díselo en una frase, sin rodeos, y pregúntale si se lo mandas.")
        respaldo = "Ojo: " + ". Y ".join(respaldos[x["motivo"]](x) for x in no_salieron) + ". ¿Se lo mando?"
        try:
            from modulos.whatsapp.avisos import con_el_panel
        except Exception:
            con_el_panel = None
        del_panel = (getattr(self, "turno_origen", None) or {}).get("channel") == "gui"
        aviso = _canal.avisar(contexto, respaldo=respaldo, sobre=", ".join(quienes),
                              recado=ques[0] if len(ques) == 1 else None,
                              accion=("mandarle " + ", ".join(f"«{a}»" for a in adjuntos)) if adjuntos else None)
        if con_el_panel is None:
            ConversationalLoop._al_fondo(self, aviso, "Aviso por WhatsApp")
            return
        with con_el_panel(del_panel):
            ConversationalLoop._al_fondo(self, aviso, "Aviso por WhatsApp")

    def _guarda_del_recado(self, data, clave: str):
        """Guarda de `send_whatsapp` para un recado de llamada: solo sale hacia el
        chat de esa persona.

        El tope y el cierre los lleva `router.anotar_mensaje_del_recado`; cada
        envío cuenta aparte.
        """
        router = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if self.agent else None
        envios = envios_a_contactos(data) if isinstance(data, dict) else []
        _peticion = getattr(router, "peticion_del_recado", None)
        peticion = str(_peticion(clave) or "") if callable(_peticion) else ""
        if not envios:
            return peticion, data
        sin_envio = {k: v for k, v in data.items() if k not in ("send_whatsapp", "mensaje_a_contacto")}
        if not peticion:
            ConversationalLoop._anotar_sistema(self, "NO se mandó nada por WhatsApp: ese recado de llamada ya "
                                                     "está cerrado")
            return "", sin_envio
        _anotar = getattr(router, "anotar_mensaje_del_recado", None)
        # No se busca otra vez por nombre (podría ser otra persona): `_relevar_uno`
        # deja pasar solo el `chat_id` del recado.
        _abiertos = getattr(router, "_recados_de_llamada", None)
        _el_recado = (_abiertos() or {}).get(clave) if callable(_abiertos) else None
        _su_chat = str(_el_recado.get("chat") or "") if isinstance(_el_recado, dict) else ""
        self._chat_del_recado = _su_chat
        salen, sin_ficheros = [], False
        for envio in envios:
            # Aquí no sale ningún fichero. Un envío con adjuntos sale solo con su texto,
            # o no sale.
            if envio.get("adjuntos"):
                envio, sin_ficheros = {k: v for k, v in envio.items() if k != "adjuntos"}, True
                if not str(envio.get("message") or envio.get("instruccion") or "").strip():
                    continue
            ok, porque = (_anotar(clave, str(envio.get("to") or envio.get("nombre") or ""),
                                  str(envio.get("message") or envio.get("instruccion") or ""))
                          if callable(_anotar) else (True, ""))
            if ok:
                if _su_chat:
                    envio = dict(envio, to=str(_el_recado.get("nombre") or envio.get("to") or ""), chat_id=_su_chat)
                salen.append(envio)
            else:
                ConversationalLoop._anotar_sistema(self, porque)
        if sin_ficheros:
            ConversationalLoop._anotar_sistema(self, "NO se le mandó ningún fichero: desde el evento de un recado de "
                                                     "llamada solo se le escribe")
        if (not sin_ficheros and not _su_chat and len(salen) == len(envios)
                and isinstance(data.get("send_whatsapp") or data.get("mensaje_a_contacto"), dict)):
            return peticion, data
        if not salen:
            return peticion, sin_envio
        return peticion, dict(sin_envio, send_whatsapp=salen if len(salen) > 1 else salen[0])

    def _es_cosa_de_llamar(self, data: dict) -> bool:
        """Un `contestar_llamada` se trata como `llamar` si pide insistir o si la
        persona tiene un recado abierto (`router._recado_por_nombre`).

        Sin nombre va a quien acaba de colgar (`router._ultimas_colgadas`).
        """
        try:
            intentos = int(float(data.get("intentos") or 0))
        except (TypeError, ValueError):
            intentos = 0
        if _si_o_no(data.get("hasta_que_conteste")) is True or intentos > 1:
            return True
        a_quien = " ".join(str(data.get("a_quien") or "").split())
        router = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if self.agent else None
        por_nombre = getattr(router, "_recado_por_nombre", None)
        if not a_quien or not callable(por_nombre):
            return False
        try:
            return por_nombre(a_quien) is not None
        except Exception:
            return False

    def _programada_puede_llamar(self, programada: str, a_quien: str) -> bool:
        """Indica si la tarea programada puede llamar a `a_quien`: nunca en una
        vigilancia ni en el repaso; si no, solo si lo pedido al programarla nombra
        a esa persona. Es la guarda de `send_whatsapp`.
        """
        if not programada or not str(a_quien or "").strip():
            return False
        try:
            if self.programadas.es_vigilancia(programada):
                return False
            _es_repaso = getattr(self.programadas, "es_repaso", None)
            if _es_repaso and _es_repaso(programada):
                return False
            pedido = str(self.programadas.peticion_del_dueno(programada) or "")
        except Exception:
            return False
        return _nombrado_en_lo_pedido(a_quien, pedido)

    async def _pedir_la_llamada(self, data: dict, text: str) -> str:
        """Comando `llamar`: pone o quita la llamada en el router y deja en
        `response` lo que pasa. Devuelve el recado sin mandar, o «».
        Nunca lo piden páginas, partes ni vigilancias; nunca dice «ya se lo dije».
        """
        router = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if self.agent else None
        a_quien = " ".join(str(data.get("a_quien") or data.get("to") or data.get("nombre") or "").split())
        encargo = " ".join(str(data.get("encargo") or data.get("message") or data.get("recado") or "").split())
        dejar = _si_o_no(data.get("dejar")) is True or _si_o_no(data.get("cancelar")) is True
        intentos = (_TODAS_LAS_LLAMADAS if _si_o_no(data.get("hasta_que_conteste")) is True
                    else data.get("intentos"))
        del_recado = str(getattr(self, "_recado_del_turno", "") or "")
        programada = str(getattr(self, "_programada_del_turno", "") or "")
        de_un_evento = bool(getattr(self, "_es_evento_del_sistema", False)
                            or str(text).startswith("[EVENTO DEL SISTEMA")
                            or getattr(self, "_peticion_de_la_mision_incompleta", None) is not None)
        dijo = str(data.get("response") or data.get("text") or "").strip()
        # En el seguimiento de un recado, su `response` no llega al dueño; el aviso final lo
        # escribe Atlas, también si el recado queda sin mandar.
        seguimiento = bool(del_recado) and _es_seguimiento_del_recado(text)
        dado = _si_o_no(data.get("dado")) is True
        motivo, _sin_mandar_del_recado = "", ""
        if router is None or not callable(getattr(router, "llamar_por_encargo", None)):
            ok, parte, motivo = False, "No puedo llamar: WhatsApp no está conectado aquí.", "sin_whatsapp"
        elif de_un_evento and not del_recado and not (programada and not dejar
                                                      and self._programada_puede_llamar(programada, a_quien)):
            ok, parte, motivo = False, "Una llamada solo la hago si me la pides tú.", "evento"
        elif dejar:
            # Lo que encargó el dueño, por si queda sin mandar: `dejar_el_recado` lo cierra.
            _abiertos = getattr(router, "_recados_de_llamada", None)
            _el_recado = (_abiertos() or {}).get(del_recado) if del_recado and callable(_abiertos) else None
            _kw = {"dado": True} if dado else {}
            ok, parte, motivo = router.dejar_el_recado(a_quien, del_recado=del_recado,
                                                       avisar=bool(del_recado) and (seguimiento or not dijo), **_kw)
            if ok and del_recado and dijo and not seguimiento and motivo != "dado" and isinstance(_el_recado, dict):
                # Si la persona lo cuenta en su `response` («te escribió»), el recado queda sin
                # mandar en el historial, para que un «sí, escríbeselo» lo envíe.
                _sin_mandar_del_recado = (
                    f"   Recado de {_nombre_del_usuario()} que quedó SIN MANDAR hasta que conteste: "
                    f"«{_el_recado.get('encargo') or ''}» · para {_el_recado.get('nombre') or a_quien}\n")
        else:
            antes = None
            if _si_o_no(data.get("tras_enviar")) is True:
                # Sin envío de este turno a esa misma persona no se llama; con varios, vale
                # el que salió hacia ella.
                antes = False
                envios = list(getattr(self, "_envios_del_turno", None) or [])
                if not envios and getattr(self, "_envio_del_turno", None) is not None:
                    envio = data.get("send_whatsapp") if isinstance(data.get("send_whatsapp"), dict) else {}
                    envios = [(" ".join(str(envio.get("to") or envio.get("nombre") or "").split()),
                               self._envio_del_turno)]
                for para, tarea_del_envio in envios:
                    if tarea_del_envio is not None and (not para or not a_quien
                                                        or _nombrado_en_lo_pedido(para, a_quien)
                                                        or _nombrado_en_lo_pedido(a_quien, para)):
                        antes = tarea_del_envio
                        break
            if antes is False:
                ok, parte, motivo = False, ("No llamo: lo que tenía que salir antes de la llamada no salió en "
                                            "este mismo mensaje."), "envio"
            else:
                pedido = (str(self.programadas.peticion_del_dueno(programada) or "")
                          if programada and de_un_evento else str(text or ""))
                try:
                    ok, parte, motivo = await router.llamar_por_encargo(
                        a_quien, encargo="" if del_recado else encargo, intentos=intentos,
                        en_minutos=data.get("en_minutos"), origen=getattr(self, "turno_origen", None),
                        programada=programada, antes=antes, contexto=pedido[:1500], del_recado=del_recado)
                except Exception as e:
                    ok, parte, motivo = False, "No pude llamar: %s" % e, "fallo"
        console.print("[bold cyan]☎️ [Llamada][/bold cyan] %s" % parte)
        if del_recado:
            # El aviso final del recado cuenta lo que pasó y lo que no. Sin vuelta
            # posible (sin llamadas o caducado), el recado se cierra con él.
            if not ok:
                ConversationalLoop._anotar_sistema(self, parte)
                if motivo in ("tope", "caducado") and callable(getattr(router, "dejar_el_recado", None)):
                    # Siempre con su aviso. Si la respuesta de la persona cuenta una llamada que el
                    # router acaba de negar, esa respuesta no sale: solo sale el aviso.
                    router.dejar_el_recado(a_quien, del_recado=del_recado, como=parte, avisar=True)
                    data["response"] = ""
                    data.pop("text", None)
                elif dijo and not seguimiento:
                    # En el «te escribió», su `response` le llega al dueño; lo que pasó de verdad
                    # va detrás.
                    data["response"] = (dijo + "\n\n" + parte).strip()
            return _sin_mandar_del_recado
        if de_un_evento:
            # En una programada, lo que no pasó va detrás de `response` y no se da por
            # hecho: el texto del router sustituye a un «ya le dije».
            if not ok:
                data["response"] = (dijo + "\n\n" + parte).strip() if dijo else parte
            elif _lo_que_dice_de_la_llamada(dijo, parte) != dijo:
                data["response"] = _lo_que_dice_de_la_llamada(dijo, parte)
            return ""
        recado_sin_mandar = ""
        if not ok:
            if encargo and not dejar and motivo in ("sin_telefono", "sin_whatsapp", "envio", "fallo"):
                recado_sin_mandar = (f"   Recado de {_nombre_del_usuario()} que quedó SIN MANDAR hasta que "
                                     f"conteste: «{encargo}»" + (f" · para {a_quien}" if a_quien else "") + "\n")
                parte = parte.rstrip() + " ¿Quieres que se lo escriba?"
            data["response"] = parte
        elif _lo_que_dice_de_la_llamada(dijo, parte) != dijo:
            data["response"] = _lo_que_dice_de_la_llamada(dijo, parte)
        return recado_sin_mandar

    def _entrega_al_fondo(self, quien, corutina):
        """Lanza una entrega sin esperarla, con referencia fuerte: sin ella el
        recolector puede llevarse la entrega a medias. Un fallo sale por
        `quien._decir`.

        `quien` es el `Entregador`.
        """
        try:
            # El adjunto espera a que salga el mensaje que lo explica.
            quien.espera_al_mensaje = lambda: ConversationalLoop._que_salga_el_mensaje(self)
        except Exception:
            pass                             # un doble que no deja ponerlo: va como antes

        async def _con_red():
            try:
                return await corutina
            except Exception as e:
                console.print(f"[bold red][Entrega][/bold red] La entrega falló antes de salir: "
                              f"{type(e).__name__}: {e}")
                decir = getattr(quien, "_decir", None)
                if decir is not None:
                    try:
                        await decir(f"No pude preparar lo que había que entregarle: {e}")
                    except Exception:
                        pass
                return {"ok": False, "error": str(e)}

        return self._al_fondo(_con_red(), "Entrega")

    def _al_fondo(self, corutina, que: str):
        """Lanza `corutina` sin esperarla y la sujeta en `_envios_whatsapp` hasta que
        acabe: asyncio solo guarda referencias débiles. `que` sale en la consola.
        """
        tarea = asyncio.create_task(corutina)
        vivas = getattr(self, "_envios_whatsapp", None)
        if vivas is None:
            vivas = self._envios_whatsapp = set()
        vivas.add(tarea)

        def _al_acabar(t):
            vivas.discard(t)
            if t.cancelled():
                return
            e = t.exception()
            if e is not None:
                console.print(f"[bold red]❌ {que}: se cayó en segundo plano --[/bold red] "
                              f"{type(e).__name__}: {e}")

        tarea.add_done_callback(_al_acabar)
        return tarea

    def _reenviar_archivos_si_corresponde(self, resumen_final: str, anunciada: bool = False) -> None:
        """Entrega el ` - Entregable:` del parte: adjunto por WhatsApp si el usuario
        habló por ahí, y siempre enlace.

        Con `anunciada=True`, si la charla no avanzó, no abre otro turno; no se pasa con cabos
        sueltos.
        """
        from core import entrega
        pedido = entrega.entregable_del_parte(resumen_final or "")
        if pedido is None:
            return
        gui = getattr(self.agent, "gui", None) if self.agent else None
        bridge = getattr(gui, "whatsapp_bridge", None) if gui else None
        ya_dicha = None
        memoria = getattr(self, "memory", None)
        if anunciada and memoria is not None:
            def _marca():
                # Añadir al historial o reescribirlo hace que la conversación ya no acabe en ese
                # mensaje. Las reescrituras se cuentan en `SessionMemory.reescrituras`.
                return (len(getattr(memoria, "compact_history", "") or ""),
                        getattr(memoria, "reescrituras", 0))
            antes = _marca()
            # Un mensaje que no toca el historial («/help», «/stats») sustituye la escucha,
            # y eso también cuenta como seguir la conversación.
            escucha_antes = getattr(self, "_escucha_del_usuario", None)
            dicho = (getattr(memoria, "compact_history", "") or "")[-4000:].casefold()

            def _ya_dicha(hecho: str) -> bool:
                escucha = getattr(self, "_escucha_del_usuario", None)
                if escucha is None or escucha is not escucha_antes or escucha.done() or _marca() != antes:
                    return False      # un turno en marcha, algo en la cola o la conversación siguió
                # Lo que llegó debe ser el fichero que nombra el mensaje. Si no coincide, la
                # entrega no se da por contada y el aviso sale.
                m = re.search(r"«([^»]+)»", hecho or "")
                nombre = (m.group(1) if m else "").strip().casefold()
                raiz = os.path.splitext(nombre)[0]
                if not nombre or (nombre not in dicho and (len(raiz) < 4 or raiz not in dicho)):
                    return False
                self._anotar_resultado("ENTREGA HECHA", hecho)
                return True
            ya_dicha = _ya_dicha
        quien = entrega.Entregador(getattr(self, "turno_origen", None), gui=gui, bridge=bridge,
                                   avisar=_wa_debug, ya_dicha=ya_dicha)
        self._entrega_al_fondo(quien, quien.segun_parte(pedido))

    # Solo va al servidor lo que no puede hacerse en la PC: compilar documentos (los
    # compiladores viven ahí) y lo que debe seguir vivo con la PC apagada.
    _PATRON_NECESITA_VPS = re.compile(
        r"\b(docx?|word|xlsx?|excel|pptx?|powerpoint|pdf|informe|documento|planilla|"
        r"hoja de c[aá]lculo|presentaci[oó]n|diapositivas|"
        r"en el (servidor|vps)|en la nube|aqu[ií] en el servidor|"
        r"segundo plano|siga (corriendo|vivo|activo)|aunque (se )?apague|bot de telegram|"
        r"cron|daemon|servicio permanente)\b",
        re.IGNORECASE,
    )

    def _tarea_necesita_vps(self, task: str) -> str:
        """Motivo por el que la tarea debe ir al servidor, o `""` si va a la PC.

        Solo se queda en el servidor lo que la PC no puede hacer: compilar
        documentos, lo que vive con la PC apagada o proyectos del servidor.
        """
        texto = (task or "").strip()
        if not texto:
            return ""
        if self._PATRON_NECESITA_VPS.search(texto):
            return "documento a compilar o proceso que debe seguir vivo en el servidor"
        try:
            from core.paths import app_root
            base = os.path.join(app_root(), "workspace")
            limpio = re.split(r"\[Documentos\s+de\s+trabajo", texto, flags=re.IGNORECASE)[0]
            if os.path.isdir(base):
                for entrada in os.scandir(base):
                    if not entrada.is_dir() or entrada.name.lower() in ("", "tmp"):
                        continue
                    patron = r"\b" + re.escape(entrada.name) + r"(?!\.[a-zA-Z0-9]+)\b"
                    if re.search(patron, limpio, re.IGNORECASE):
                        return f"el proyecto '{entrada.name}' ya vive en el workspace del servidor"
        except Exception:
            pass
        return ""

    def _thinking_session(self, activa: bool) -> None:
        """Enciende o apaga el indicador vivo de la cabecera del chat."""
        gui = getattr(self.agent, "gui", None) if self.agent else None
        if not gui:
            return
        try:
            gui.run_js_signal.emit(
                "startThinkingSession();" if activa else "stopThinkingSession();"
            )
            if activa:
                return
            from core.thinking_view import update_session_counters
            # Suma los clientes con `tokens_del_dia`; el total de uno solo bajaría la
            # cabecera tras una misión. Sin el método, vale el contador propio.
            total = None
            del_dia = getattr(self.api, "tokens_del_dia", None)
            if callable(del_dia):
                try:
                    total = int(del_dia())
                except Exception:
                    total = None
            if total is None:
                total = self.api.tracker.get_stats().get("total_tokens", 0)
            update_session_counters(gui, 0, total)
        except Exception:
            pass

    @staticmethod
    def _clean_reasoning(reasoning: str) -> str:
        """Quita del razonamiento los bloques JSON y los espacios sobrantes."""
        if not reasoning:
            return ""
        import re
        cleaned = re.sub(r'```(?:json)?\s*\{.*?\}\s*```', '', reasoning, flags=re.DOTALL)
        cleaned = re.sub(r'\{\s*"response"\s*:\s*".*?"\s*\}', '', cleaned, flags=re.DOTALL)
        return re.sub(r'\n{3,}', '\n\n', cleaned).strip()

    @staticmethod
    def _con_lo_no_verificado(respuesta: str, resumen: str) -> str:
        """Añade al mensaje lo que el parte declara sin verificar, aunque el modelo no
        lo diga; no se repite si ya aparece. Incluye `- SIN VERIFICAR:` del escritorio.
        """
        lineas = re.findall(r"(?:REFERENCIA SIN VERIFICAR|DATO SIN FUENTE|SIN VERIFICAR)\s*:\s*([^\n]+)",
                            str(resumen or "").split("HISTORIAL TÉCNICO")[0])
        vistas = list(dict.fromkeys(" ".join(l.split())[:140] for l in lineas))
        bajo = str(respuesta or "").lower()
        if not vistas or "sin verificar" in bajo or "no pude verificar" in bajo or "no pude comprobar" in bajo:
            return respuesta
        return (f"{respuesta}\n\n⚠️ Ojo, sin verificar ({len(vistas)}): " + "; ".join(vistas[:5])
                + (f"; y {len(vistas) - 5} más." if len(vistas) > 5 else "."))

    @staticmethod
    def _lo_fijo_del_parte(parte: str) -> str:
        """Devuelve el texto fijo del parte que va antes de su historial técnico."""
        texto = str(parte or "")
        corte = texto.rfind("\nHISTORIAL TÉCNICO (Pasos por Turno):")
        return texto if corte < 0 else texto[:corte]

    @staticmethod
    def _lo_que_el_parte_no_trae(que, objetivos: list):
        """Quita de `que` lo que ya es el entregable del parte
        (`entregable_del_parte(...)`), para no mandarlo dos veces. Compara por ruta
        y nombre, en llano. Devuelve lo que queda, del mismo tipo que vino.
        """
        def llana(ruta) -> str:
            return str(ruta or "").strip().strip("`'\"").replace("/", "\\").rstrip("\\").lower()

        rutas = {llana(o) for o in objetivos or [] if llana(o)}
        nombres = {r.rsplit("\\", 1)[-1] for r in rutas}

        def declarado(ruta) -> bool:
            r = llana(ruta)
            return bool(r) and (r in rutas or r.rsplit("\\", 1)[-1] in nombres)
        if isinstance(que, (list, tuple)):
            return [q for q in que if not declarado(q)]
        return "" if declarado(que) else que

    @staticmethod
    def _desenlace_del_escritorio(parte: str) -> str:
        """Devuelve «completa», «a medias», «no se pudo» o `""` si falta. Lee la última
        línea « - Estado:» que escribe `escritorio/agente.py::_parte`, antes del
        historial: una igual en la prosa del DONE no cuenta.
        """
        hallados = re.findall(r"^ - Estado:[ \t]*(completa|a medias|no se pudo)\b",
                              ConversationalLoop._lo_fijo_del_parte(parte), re.M)
        return hallados[-1] if hallados else ""

    @staticmethod
    def _imagen_del_resultado(parte: str):
        """Devuelve la imagen para `get_chat_messages`, o None. Sale de « - Foto final:»
        del parte; solo acepta fotos de la carpeta de vistas del escritorio.

        Se reduce a 1.280 px; `sin_ojos` es el texto sin imagen.
        """
        hallados = re.findall(r"^ - Foto final:[ \t]*(.+?)(?:[ \t]+\((.*)\))?[ \t]*$",
                              ConversationalLoop._lo_fijo_del_parte(parte), re.M)
        if not hallados:
            return None
        dicha, de_antes = hallados[-1]
        dicha = dicha.strip().strip("`'\"")
        try:
            from core.paths import app_root
            from escritorio.agente import AgenteDeEscritorio, _carpeta_de_las_vistas
            carpeta = _carpeta_de_las_vistas()
            if not carpeta or not dicha:
                return None
            carpeta = os.path.abspath(carpeta)
            ruta = os.path.abspath(dicha if os.path.isabs(dicha) else os.path.join(app_root(), "workspace", dicha))
            if os.path.commonpath([ruta, carpeta]) != carpeta or not os.path.isfile(ruta):
                return None
            b64 = AgenteDeEscritorio._reducida(ruta)
        except Exception:
            return None
        if not b64:
            return None
        if de_antes:
            nota = (f"[ÚLTIMA VISTA DE TU AGENTE DE ESCRITORIO ({de_antes}). Mírala sabiendo que puede ser de antes del "
                    f"final: lo que no se ve en ella no lo afirmes. Está en {dicha}: si él la quiere, se la mandas con "
                    f"`entregar` y esa ruta.]")
        else:
            nota = (f"[FOTO FINAL DE TU AGENTE DE ESCRITORIO: así quedó su PC al terminar (la tomó el sistema tras su "
                    f"última acción). Mírala tú y cuenta lo que VES; lo que no se ve en ella no lo afirmes. Está en "
                    f"{dicha}: si él la quiere, se la mandas con `entregar` y esa ruta.]")
        return {"b64": b64, "mime": "image/jpeg" if b64.startswith("/9j/") else "image/png", "ruta": ruta, "nota": nota,
                "sin_ojos": (f"[La misión de escritorio dejó su foto final en {dicha}, pero tu modelo no mira imágenes: "
                             f"no la ves y no puedes decir qué muestra. Cuenta lo que dice el parte y, si él quiere "
                             f"verla, mándasela con `entregar` y esa ruta.]")}

    @staticmethod
    def _recado_para_la_mision(texto: str, data) -> tuple:
        """Devuelve `(recado, nota)`. El recado son siempre las palabras del usuario;
        la nota, si Atlas la escribió, aclara lo que necesita y no lo sustituye.
        """
        nota = " ".join(str(data.get("nota_para_la_mision") or "").split())[:500] if isinstance(data, dict) else ""
        if not nota:
            return texto, ""
        return f"{texto}\n(Atlas lo entiende así: {nota} Si no cuadra con sus palabras, mandan sus palabras.)", nota

    @staticmethod
    def _es_charla_conversacional(texto: str) -> bool:
        """Determina si el mensaje del usuario es charla casual, saludo o confirmación."""
        t = (texto or "").strip().lower()
        if not t:
            return True
        preguntas_estado = (
            "como vas", "cómo vas", "como va", "cómo va", "que tal", "qué tal",
            "que haces", "qué haces", "cuanto falta", "cuánto falta",
            "sigues ahi", "sigues ahí", "estas ahi", "estás ahí",
            "me avisas", "avísame", "avisame", "me cuentas"
        )
        confirmaciones = (
            "dale", "ok", "okay", "vale", "listo", "gracias", "muchas gracias",
            "perfecto", "genial", "excelente", "bueno", "bien", "entendido",
            "tranquilo", "de una", "dale pues", "va", "si", "sí", "no"
        )
        saludos = (
            "hola", "buenas", "buenos dias", "buenos días", "buenas tardes",
            "buenas noches", "hey", "hola atlas"
        )
        limpio = " ".join(t.strip("?¿!¡., ").split())
        if limpio in preguntas_estado or limpio in confirmaciones or limpio in saludos:
            return True
        # Charla: frase con a lo sumo una palabra de más que el patrón. Más ancho, las
        # peticiones reales no consultarían la memoria (`_run_step`).
        palabras = len(limpio.split())
        for p in preguntas_estado:
            if f" {p} " in f" {limpio} " and palabras <= len(p.split()) + 1:
                return True
        for c in confirmaciones + saludos:
            if limpio.startswith(c + " ") and palabras <= len(c.split()) + 1:
                return True
        return False

    @staticmethod
    def _respuesta_sin_contenido(response: dict) -> bool:
        """Indica si la llamada respondió sin contenido: HTTP 200, cero tokens y
        respuesta hueca.

        No es un error de comunicación: `_handle_api_error` no lo ve y el turno
        acaba en «Sin respuesta».
        """
        if not response or not response.get("success"):
            return False  # un fallo de verdad ya tiene su propio tratamiento
        data = response.get("data")
        if isinstance(data, dict) and any(str(v).strip() for v in data.values()):
            return False
        if isinstance(data, (list, str)) and data:
            return False
        return not str(response.get("raw") or "").strip()

    async def _completar_sin_dejar_el_turno_en_blanco(
        self,
        messages,
        *,
        streaming_callback=None,
        content_streaming_callback=None,
        stream_restart_callback=None,
        es_utilizable=None,
        intentos: int = 3,
        espera: float = 4.0,
    ) -> dict:
        """Pide la respuesta y reintenta si llega vacía, esperando entre intentos.

        Los reintentos avisan con `stream_restart_callback` para vaciar lo ya
        pintado. `es_utilizable` define qué respuesta vale.
        """
        if es_utilizable is None:
            es_utilizable = lambda r: not self._respuesta_sin_contenido(r)

        response = None
        ultimo_error = None
        for intento in range(1, intentos + 1):
            try:
                if intento > 1 and stream_restart_callback:
                    # Reemplaza el intento anterior: borra lo pintado.
                    await stream_restart_callback()
                response = await self.api.chat_completion(
                    messages, parse_json=True, agent_source="conversational",
                    streaming_callback=streaming_callback,
                    content_streaming_callback=content_streaming_callback,
                    stream_restart_callback=stream_restart_callback,
                    # Caché del prompt fijo y del historial durante la conversación.
                    mantener_cache=True,
                )
            except Exception as llm_err:
                ultimo_error = llm_err
                response = None
                console.print(f"[dim yellow]⚠️ Error llamando al modelo conversacional: {llm_err}.[/dim yellow]")

            # Una lista de una sola orden se desenvuelve, porque la síntesis solo
            # reconoce el objeto. Con varias, `_run_step` la reparte con
            # `partir_delegaciones`.
            if (response is not None and isinstance(response.get("data"), list) and len(response["data"]) == 1
                    and isinstance(response["data"][0], dict)):
                response["data"] = response["data"][0]

            # Un fallo declarado (404, sin permisos) no se reintenta. Su motivo se muestra
            # en consola, para no confundirlo con una respuesta vacía.
            if response is not None and not response.get("success"):
                console.print(
                    "[bold red]⚠️ El modelo conversacional no contestó este turno:[/bold red] "
                    f"{str(response.get('error') or 'sin motivo')[:200]}"
                )
                return response
            if response is not None and es_utilizable(response):
                self._ya_puede_pensar()
                return response

            if intento < intentos:
                console.print(
                    f"[dim yellow]⚠️ El modelo no devolvió contenido; reintentando en {espera:.0f}s "
                    f"(intento {intento + 1}/{intentos})...[/dim yellow]"
                )
                await asyncio.sleep(espera)

        if response is None or not es_utilizable(response):
            return {
                "success": False,
                "error": str(ultimo_error or "El modelo no devolvió contenido utilizable tras varios intentos."),
                "data": None,
                "raw": "",
                "reasoning": (response.get("reasoning", "") if response else "")
            }
        return response

    def _handle_api_error(self, response: dict) -> None:
        """Muestra los errores estructurados de comunicación con la API del modelo."""
        error_msg = response.get("error", "")
        error_lower = error_msg.lower()
        title = "[bold red]❌ Error de Comunicación de Atlas[/bold red]"

        if response.get("sin_cuenta_viva"):
            # Sin cuenta de Google viva: no aplican otros proveedores ni `setup_atlas.py`.
            msg = (
                f"[bold red]SIN NINGUNA CUENTA DE GOOGLE VIVA EN EL PROXY DE ANTIGRAVITY[/bold red]\n\n"
                f"{error_msg}\n\n"
                f"[bold green]Solución:[/bold green] vincula otra en Ajustes → Proxy de Antigravity → "
                f"«Vincular cuenta de Google» (abre Google en tu PC con Atlas Sentinel), o dile a Atlas «vincular»."
            )
            border_style = "red"
        elif "404" in error_lower or "not found" in error_lower or "ee47df99" in error_lower:
            msg = (
                f"[bold red]EL MODELO CONFIGURADO NO ESTÁ DISPONIBLE[/bold red]\n\n"
                f"El modelo [bold yellow]'{self.api.model}'[/bold yellow] no pudo ser localizado o tu API Key/cuenta no tiene permisos para usarlo.\n\n"
                f"[bold green]Solución recomendada:[/bold green]\n"
                f"1. Ejecuta [bold yellow]python setup_atlas.py[/bold yellow]\n"
                f"2. Ingresa tu API Key y deja que el asistente escanee y filtre los modelos.\n"
                f"3. Selecciona un modelo disponible."
            )
            border_style = "red"
        elif "401" in error_lower or "unauthorized" in error_lower or "credentials" in error_lower:
            msg = (
                f"[bold red]API KEY DE NVIDIA INVÁLIDA O EXPIRADA[/bold red]\n\n"
                f"La API Key no es correcta o ha sido desactivada en los servidores de NVIDIA NIM.\n\n"
                f"[bold green]Solución recomendada:[/bold green]\n"
                f"1. Consigue una API Key válida en el panel de NVIDIA Build.\n"
                f"2. Ejecuta [bold yellow]python setup_atlas.py[/bold yellow] y escribe la nueva API Key."
            )
            border_style = "red"
        elif "429" in error_lower or "rate limit" in error_lower or "quota" in error_lower:
            msg = (
                f"[bold orange3]LÍMITE DE TASA EXCEDIDO O SIN CRÉDITOS[/bold orange3]\n\n"
                f"Se ha alcanzado el límite de llamadas permitidas por minuto (RPM) o te has quedado sin créditos gratuitos.\n\n"
                f"[bold green]Solución recomendada:[/bold green]\n"
                f"1. Espera unos segundos e intenta nuevamente.\n"
                f"2. Revisa el estado de tus créditos en tu perfil de desarrollador de NVIDIA."
            )
            border_style = "orange3"
        elif "timeout" in error_lower or "connection" in error_lower or "dns" in error_lower or "status_error" in error_lower:
            msg = (
                f"[bold red]ERROR DE CONEXIÓN DE RED[/bold red]\n\n"
                f"No se pudo establecer conexión con [italic]integrate.api.nvidia.com[/italic].\n\n"
                f"[bold green]Solución recomendada:[/bold green]\n"
                f"1. Verifica tu conexión a internet.\n"
                f"2. Comprueba si los servidores de NVIDIA NIM están caídos o bajo mantenimiento."
            )
            border_style = "red"
        else:
            msg = (
                f"[bold red]ERROR INESPERADO EN LA API[/bold red]\n\n"
                f"Detalle técnico:\n[dim]{error_msg}[/dim]"
            )
            border_style = "red"
            
        console.print(Panel(msg, title=title, border_style=border_style, expand=False))

    # Sin cuentas vivas en el proxy, el aviso es un texto fijo: no lo redacta el modelo.
    # Sale una vez por motivo y, como mucho, cada 30 minutos por chat.
    _AVISO_SIN_PENSAR_CADA_SEG = 30 * 60
    _OFERTA_SENTINEL_SEG = 10 * 60
    # Más que lo que tarda la compilación (240 s + 240 s), para que un cerrojo olvidado no
    # bloquee siempre.
    _SENTINEL_FIJO_TOPE_SEG = 15 * 60
    # Tras un 429 con el proxy en «ok» (Google frenando), la puerta sigue cerrada sin
    # volver a pagar el turno.
    _LIMITADA_SEG = 3 * 60
    # «ninguna_cuenta»: ninguna cuenta puede contestar.
    # Algunas están tapadas porque Google pide verificarlas; ver `ninguna_puede`.
    _MOTIVOS_SIN_PENSAR = ("caido", "sin_datos", "sin_cuentas", "deshabilitadas", "sin_cuota", "ninguna_cuenta")
    # Con el proxy en esos estados no se ofrecen vincular ni el ejecutable.
    _PROXY_SIN_SERVIR = ("caido", "sin_datos")
    # «ok», «listo», «vale», «bueno» o «va» son acuses de recibo, no un sí:
    # «listo, ya la prendí» no pide un ejecutable.
    _SI_SIN_PENSAR = frozenset(("si", "sii", "sip", "dale", "hazlo", "generalo", "genera", "claro", "porfa",
                                "mandamelo", "mandalo", "envialo", "yes"))
    _NO_SIN_PENSAR = frozenset(("no", "nop", "nel", "nada", "dejalo", "olvidalo", "tranquilo"))
    # Lo que niega lo que viene detrás: «no vincules nada», «ya tengo el sentinel», «nunca».
    _NIEGA_SIN_PENSAR = re.compile(r"\b(no|nunca|jamas|tampoco|ni|todavia no|aun no|ahora no|ya tengo|ya lo tengo|"
                                   r"ya la tengo|sin)\b")
    # Orden de vincular (imperativo o infinitivo), no un pasado ni un participio
    # («vinculada», «la vinculé»).
    _ORDEN_VINCULAR = re.compile(r"\b(re)?vincul(a|ar|ame|amela|amelo|ala|alo|emos|en)\b")
    # Frases como «pon otra cuenta» o «agrega una cuenta de Google».
    _ORDEN_OTRA_CUENTA = re.compile(r"^(por favor )?(pon|poner|agrega|agregar|anade|anadir|mete|meter|usa|usar)"
                                    r"(me)? (otra|una) cuenta\b")
    # Vincular el WhatsApp o el ejecutable no es una cuenta de Google.
    # Un equipo solo cuenta si es lo vinculado: «vincula la PC del proyector».
    _OTRA_COSA_VINCULAR = re.compile(r"\b(desvincul\w*|whatsapp|qr|numero|telefono|celular|movil|ejecutable|"
                                     r"sentinel|exe)\b|\bvincul\w* (?:(?:la|el|mi|un|una|otra|otro|este|esta|ese|"
                                     r"esa) )?(?:pc|equipo|portatil|proyector|computador\w*|ordenador|dispositivo)\b")
    # Pide el ejecutable; nombrarlo no basta: «¿qué es Atlas Sentinel?» o «ya abrí el sentinel» no
    # lo piden.
    _PIDE_SIN_PENSAR = re.compile(r"\b(manda\w*|envia\w*|pasa(me|melo)?|dame|damelo|genera\w*|crea(me|lo|melo)?|"
                                  r"compila\w*|haz(me|lo|melo)?|quiero|necesito|descarga\w*)\b")
    # Lo que pide generarlo, no «ya la encendí»: con la PC apagada, la oferta es por si perdió el
    # ejecutable.
    _GENERA_SIN_PENSAR = re.compile(r"\b(genera\w*|nuevo|otro|mandamelo|mandalo|envialo|pasamelo|hazlo|crealo)\b")
    # Pide repetirla aunque haya una en curso.
    _OTRA_VEZ_SIN_PENSAR = re.compile(r"\b(otra vez|de nuevo|nuevamente|revincul\w*)\b")

    @staticmethod
    def _conversa_por_el_proxy() -> bool:
        """Si el modelo de conversar va por Antigravity: solo entonces el proxy la deja sin pensar."""
        try:
            from core import servicios
            return "conversational" in servicios.roles_de_antigravity()
        except Exception:
            return False

    @staticmethod
    async def _diagnostico_sin_pensar(leer: str = "nada"):
        """Consulta `servicios.diagnostico_del_proxy()` sin preguntar a Google, en un hilo. Con
        `leer` a «todas», lee antes en Google la cuota de las cuentas vivas. Devuelve None si no
        se pudo.
        """
        try:
            from core import servicios
            if leer != "nada":
                return await asyncio.to_thread(servicios.diagnostico_del_proxy, leer=leer)
            return await asyncio.to_thread(servicios.diagnostico_del_proxy)
        except Exception as e:
            console.print(f"[dim yellow]🔌 [Sin poder pensar] No pude preguntar al proxy cómo está: "
                          f"{type(e).__name__}[/dim yellow]")
            return None

    @classmethod
    def _motivo_sin_pensar(cls, diag, response=None) -> str:
        """Motivo por el que el proxy impide pensar, o «» si puede pedir.

        Con diagnóstico «ok», un 429 es «limitada»: hay cuota y Google frena.
        Sin diagnóstico es «sin_cuota»; `sin_cuenta_viva` decide solo entonces.
        """
        motivo = diag.get("motivo") if isinstance(diag, dict) else None
        if motivo in cls._MOTIVOS_SIN_PENSAR:
            return motivo
        if motivo == "no_se_usa":
            return ""
        response = response if isinstance(response, dict) else {}
        if response.get("sin_cuenta_viva") and motivo is None:
            dicho = str(response.get("motivo") or "")
            return dicho if dicho in ("sin_cuentas", "deshabilitadas", "ninguna_cuenta") else "sin_cuentas"
        if response.get("cuota_agotada"):
            return "limitada" if motivo == "ok" else "sin_cuota"
        return ""

    @staticmethod
    def _hora_de_vuelta(iso) -> str:
        """Hora de vuelta en lenguaje natural, según el reloj del usuario; «» si no hay hora."""
        if not iso:
            return ""
        try:
            import datetime as _dt
            from core.entorno import en_hora_del_usuario, zona_del_usuario
            ts = _dt.datetime.fromisoformat(str(iso).strip().replace("Z", "+00:00")).timestamp()
            vuelve, ahora = en_hora_del_usuario(ts), en_hora_del_usuario(_dt.datetime.now().timestamp())
            utc = "" if getattr(zona_del_usuario(), "tz", None) is not None else " UTC"
        except Exception:
            return ""
        dias = (vuelve.date() - ahora.date()).days
        cuando = "" if dias <= 0 else ("mañana " if dias == 1 else f"el {vuelve:%d/%m} ")
        return f"{cuando}a las {vuelve:%H:%M}{utc}"

    def _por_que_no_piensa(self, motivo: str, diag) -> str:
        diag = diag if isinstance(diag, dict) else {}
        if motivo == "caido":
            return ("el proxy de Antigravity, que está en otra máquina, no responde" if diag.get("remoto")
                    else "el proxy de Antigravity no responde")
        if motivo == "sin_datos":
            return "el proxy de Antigravity responde, pero no me da sus cuentas"
        if motivo == "sin_cuentas":
            return "no hay ninguna cuenta de Google vinculada al proxy de Antigravity"
        if motivo == "deshabilitadas":
            n = diag.get("deshabilitadas") or 0
            return ("Google deshabilitó " + (f"las {n} cuentas vinculadas" if n > 1 else
                                             "la cuenta vinculada" if n == 1 else "las cuentas vinculadas")
                    + " al proxy y no queda ninguna viva")
        if motivo == "sin_cuota":
            hora = self._hora_de_vuelta(diag.get("sin_cuota_hasta"))
            return ("todas las cuentas de Google del proxy se quedaron sin cuota"
                    + (f" (la primera vuelve {hora})" if hora else ""))
        if motivo == "limitada":
            return "Google me está frenando ahora mismo (demasiadas peticiones seguidas)"
        if motivo == "ninguna_cuenta":
            # Cuenta por cuenta y tapadas, como lo dice el proxy.
            porque = str(diag.get("ninguna_puede") or "").strip()
            return "ninguna cuenta de Google del proxy puede contestar" + (f" ({porque})" if porque else "")
        return "el proxy de Antigravity no tiene con qué pedir"

    @staticmethod
    def _equipo_para_vincular() -> tuple:
        """(motivo, texto, nombre) de `tunnel_server.equipo_para_vincular`: «ok» y el nombre de su PC, o por qué no."""
        try:
            from core import tunnel_server
            nodo, que, texto = tunnel_server.equipo_para_vincular()
            return que, texto, (tunnel_server._nombre_de_equipo(nodo) if nodo is not None else "")
        except Exception:
            return "", "", ""

    @staticmethod
    def _con_la_oferta(texto: str, que: str) -> tuple:
        """Devuelve (texto, de qué es la oferta de ejecutable), o «» si no queda ninguna.

        Se ofrece sin PC, con un Sentinel viejo o con la PC apagada. Con la PC apagada,
        «sí, ya la prendí» no es «genéralo».
        """
        if que in ("sin_pc", "sentinel_viejo"):
            return texto.rstrip() + " ¿Te lo genero? Responde sí o no.", que
        if que == "apagada":
            return texto.rstrip() + " Si lo perdiste, ¿te genero uno nuevo? Responde sí o no.", que
        return texto, ""

    def _texto_sin_pensar(self, motivo: str, diag) -> tuple:
        """Devuelve (texto fijo, de qué es la oferta de ejecutable que deja, o «»):
        por qué no puede pensar y qué hacer.
        """
        razon = self._por_que_no_piensa(motivo, diag)
        if motivo in self._PROXY_SIN_SERVIR or motivo == "limitada":
            # Vincular no lo arregla (o no hace falta: el freno de Google pasa solo): no se ofrece nada.
            return f"No puedo pensar ahora: {razon}. Escríbeme en unos minutos.", ""
        if motivo == "ninguna_cuenta":
            # Lo arregla verificar la cuenta: una frase, sin ofrecer nada más.
            return (f"No puedo pensar: {razon}. Verifícala en Ajustes → Modelos (tarjeta del proxy, «Verificar en "
                    f"Google») y escríbeme: vuelvo a usarla en cuanto Google la deje generar."), ""
        que, texto_eq, nombre = self._equipo_para_vincular()
        base = f"No puedo pensar: {razon}."
        if que == "ok":
            return (base + (" Si no quieres esperar, dime" if motivo == "sin_cuota" else " Dime")
                    + f" «vincular» y te abro Google en tu PC «{nombre}» para vincular otra cuenta."), ""
        if motivo == "sin_cuota":
            return base + " Escríbeme cuando vuelva.", ""
        if que == "apagada" and self._ejecutable_viejo():
            # Con la PC encendida, el Atlas Sentinel llama a una dirección vieja del servidor.
            # Lo arregla un ejecutable nuevo (`sentinel_builder.esta_al_dia`).
            texto_eq = ("Tu PC no puede conectarse: el servidor cambió de dirección y tu Atlas Sentinel sigue llamando "
                        "a la de antes. Hace falta uno nuevo.")
            que = "sentinel_viejo"
        return self._con_la_oferta(base + (" " + texto_eq if texto_eq else ""), que)

    @staticmethod
    def _ejecutable_viejo() -> bool:
        """Indica si el último veredicto del supervisor dice que el Atlas Sentinel llama a una
        dirección del servidor que ya no existe; no mira la red, usa
        `sentinel_builder.ultimo_veredicto`.
        """
        try:
            from core import sentinel_builder
            return sentinel_builder.ultimo_veredicto() is False
        except Exception:
            return False

    @staticmethod
    def _lo_que_dijo_sin_pensar(texto) -> str:
        """Lo que dijo el usuario, sin el envoltorio del router: sin la cita de WhatsApp, la
        etiqueta «(nota de voz)» ni la nota de una imagen. Esas partes no son respuesta: el aviso
        citado trae «sí o no» y no es de él.
        """
        t = str(texto or "").strip()
        t = re.sub(r'^\([^\n]{0,200}? citó/respondió a este mensaje anterior: ".*?"\)\s*\n\s*\n', "", t,
                   count=1, flags=re.S)
        t = re.sub(r"^\((nota de voz|imagen|sticker|documento|video|audio)\)\s*", "", t.strip(), flags=re.I)
        t = re.sub(r"\n\[(imagen|sticker) adjunta, para que quede en tu memoria:.*\]\s*$", "", t, flags=re.S)
        return t.strip()

    @classmethod
    def _normalizar_sin_pensar(cls, texto) -> str:
        """Minúsculas, sin tildes y sin signos (el punto se queda: «.exe»)."""
        import unicodedata
        t = unicodedata.normalize("NFD", str(texto or "").lower())
        t = "".join(c for c in t if unicodedata.category(c) != "Mn")
        return " ".join(re.sub(r"[^\w\s.]", " ", t).split()).strip(" .")

    @classmethod
    def _es_palabra_de_si(cls, palabra: str) -> bool:
        """Reconoce «sí», «dale», «claro» y alargamientos como «siii»."""
        return palabra in cls._SI_SIN_PENSAR or bool(re.fullmatch(r"s+i+p?", palabra))

    @classmethod
    def _es_si_sin_pensar(cls, limpio: str, crudo: str = "") -> bool:
        palabras = limpio.split()
        if not palabras:
            return False
        # Si la primera parte es un sí, la negación tras la coma no lo anula: «sí, no lo tengo» es
        # un sí. Sin coma, «si no…» sigue siendo una condición.
        delante = re.split(r"[,.;:!]", str(crudo or "").strip().lstrip("¡¿ "), maxsplit=1)
        if len(delante) > 1 and len(palabras) <= 14:
            primera = cls._normalizar_sin_pensar(delante[0]).split()
            if primera and all(cls._es_palabra_de_si(p) or p in ("por", "favor") for p in primera):
                return True
        if len(palabras) > 5 or cls._NIEGA_SIN_PENSAR.search(limpio):
            return False
        return cls._es_palabra_de_si(palabras[0]) or limpio.startswith(("de una", "por favor"))

    @classmethod
    def _si_a_generar_sin_pensar(cls, limpio: str) -> bool:
        """Con la PC apagada, indica si el «sí» pide generar un ejecutable nuevo y no encenderla.
        Vale un «sí» a secas o uno que diga generar; «sí, ya la prendí» no vale.
        """
        palabras = limpio.split()
        return (bool(palabras) and all(cls._es_palabra_de_si(p) or p in ("por", "favor") for p in palabras)
                or bool(cls._GENERA_SIN_PENSAR.search(limpio)))

    @classmethod
    def _es_no_sin_pensar(cls, limpio: str) -> bool:
        palabras = limpio.split()
        if not palabras or len(palabras) > 8:
            return False
        return palabras[0] in cls._NO_SIN_PENSAR or limpio.startswith(
            ("ahora no", "mejor no", "todavia no", "aun no", "por ahora no", "ya tengo", "ya lo tengo"))

    @classmethod
    def _pide_vincular_sin_pensar(cls, limpio: str, crudo: str = "") -> bool:
        """Detecta la orden de vincular una cuenta de Google («vincúlame otra cuenta», «pon otra
        cuenta de Google»). Descarta negaciones, preguntas y pasados. Vincular el WhatsApp o un
        equipo no cuenta.
        """
        palabras = limpio.split()
        if not palabras or len(palabras) > 10 or "?" in str(crudo or ""):
            return False
        if cls._NIEGA_SIN_PENSAR.search(limpio) or cls._OTRA_COSA_VINCULAR.search(limpio):
            return False
        if limpio.startswith(("que es", "que significa", "como ", "para que", "por que")):
            return False
        return bool(cls._ORDEN_VINCULAR.search(limpio) or cls._ORDEN_OTRA_CUENTA.search(limpio)
                    or (palabras[0] == "vincule" and len(palabras) > 1))

    @classmethod
    def _nombra_ejecutable_sin_pensar(cls, limpio: str) -> bool:
        """Habla del ejecutable sin negarlo («¿y el ejecutable?», «ya abrí el sentinel»)."""
        return (bool(re.search(r"\b(ejecutable|sentinel|instalador|exe)\b", limpio))
                and not cls._NIEGA_SIN_PENSAR.search(limpio))

    @classmethod
    def _pide_ejecutable_sin_pensar(cls, limpio: str, crudo: str = "") -> bool:
        """Detecta una petición del ejecutable, no una mención: hace falta un verbo de pedir.
        «mándame el ejecutable» sí; «ya tengo el sentinel» o «¿qué es Atlas Sentinel?» no.
        """
        if not cls._nombra_ejecutable_sin_pensar(limpio) or "?" in str(crudo or ""):
            return False
        if limpio.startswith(("que es", "que significa", "como ", "para que", "por que", "cual ", "donde ")):
            return False
        return bool(cls._PIDE_SIN_PENSAR.search(limpio))

    def _canal_del_turno(self) -> tuple:
        origen = getattr(self, "turno_origen", None) or {}
        return (origen.get("channel") or "gui", origen.get("chat_id") or None)

    def _es_un_chat_suyo(self, origen) -> bool:
        """Lo fijo del sistema solo va al administrador: el panel o el chat «Tú» de WhatsApp, nunca
        a un contacto. El chat «Tú» es el del último turno del administrador (`_al_canal_admin`);
        otro chat no recibe nada.
        """
        origen = origen if isinstance(origen, dict) else {}
        if origen.get("channel") != "whatsapp":
            return True
        chat = origen.get("chat_id")
        if not chat:
            return False
        ultimo = getattr(self, "_ultimo_origen_usuario", None) or {}
        if ultimo.get("channel") == "whatsapp" and ultimo.get("chat_id") == chat:
            return True
        gui = getattr(self.agent, "gui", None) if self.agent else None
        try:
            propio = (getattr(gui, "whatsapp_state", None) or {}).get("self_chat") if gui is not None else None
        except Exception:
            propio = None
        return bool(propio) and chat == propio

    def _ya_avise_sin_pensar(self, motivo: str, una_por_apagon: bool = False) -> bool:
        """Indica si a este chat ya se le dijo `motivo` en los últimos 30 minutos. Con
        `una_por_apagon` cuenta cualquier aviso del apagón, sin límite de tiempo. Se vacía al
        volver a pensar.
        """
        import time as _t
        t = self.__dict__.setdefault("_avisos_sin_pensar", {}).get((self._canal_del_turno(), motivo))
        return t is not None and (una_por_apagon or _t.time() - t < self._AVISO_SIN_PENSAR_CADA_SEG)

    def puede_oir(self) -> bool:
        """Indica si un evento encolado le llegaría ahora a Atlas (`tunnel_server.atlas_puede_oir`).
        Con `_sin_poder_pensar` puesto, lo calla. Un freno «limitada» ya vencido no cuenta.
        """
        import time as _t
        estado = getattr(self, "_sin_poder_pensar", None)
        if not estado:
            return True
        return estado.get("motivo") == "limitada" and _t.time() >= float(estado.get("hasta") or 0)

    def _sentinel_en_camino(self) -> bool:
        """Indica si ya se compila un Atlas Sentinel permanente, por la vía fija o el comando
        `ejecutable`. El cerrojo es común a las dos y tiene tope, por si se quedara puesto.
        """
        import time as _t
        desde = getattr(self, "_sentinel_fijo_desde", None)
        return desde is not None and _t.time() - desde < self._SENTINEL_FIJO_TOPE_SEG

    @staticmethod
    def _vinculacion_en_curso():
        """La vinculación con Google que espera en su PC ({"equipo", "caduca_en"}), o None."""
        try:
            from core import tunnel_server
            return tunnel_server.estado_de_la_vinculacion().get("en_curso")
        except Exception:
            return None

    def _soltar_adjuntos_sin_pensar(self, text: str) -> int:
        """Suelta los adjuntos de un turno que no se atiende y devuelve cuántos son. Si no se
        sueltan, quedan en `imagenes_pendientes` y se pegan al siguiente mensaje de Atlas.
        """
        if getattr(self, "_es_evento_del_sistema", False) or str(text).startswith("[EVENTO DEL SISTEMA"):
            return 0
        gui = getattr(self.agent, "gui", None) if self.agent else None
        n = 0
        if gui is not None:
            try:
                adjuntos = getattr(gui, "imagenes_pendientes", None)
                if adjuntos:
                    n += sum(1 for im in adjuntos if isinstance(im, dict) and im.get("b64"))
                    gui.imagenes_pendientes = None
                n += len(tomar_imagenes_de_whatsapp(gui, text, sacar=True))
            except Exception as e:
                console.print(f"[dim yellow]🔌 [Sin poder pensar] No pude soltar los adjuntos: {e}[/dim yellow]")
        self._adjuntos_sin_mirar = n
        return n

    def anotar_aviso_del_sistema(self, que: str, aviso: str) -> None:
        """Anota en el historial un aviso fijo del sistema enviado fuera de un turno. Se anota como
        los de `_anotar_sin_pensar`: Atlas sabe qué se le dijo sin creer que lo dijo ella.
        """
        self._anotar_sin_pensar(que, aviso)

    def _oferta_de_este_chat(self) -> bool:
        """Indica si hay una oferta de ejecutable vigente (10 min) hecha a este chat."""
        import time as _t
        oferta = getattr(self, "_oferta_sentinel", None)
        if not oferta:
            return False
        if _t.time() - float(oferta.get("t") or 0) > self._OFERTA_SENTINEL_SEG:
            self._oferta_sentinel = None
            return False
        return (oferta.get("canal"), oferta.get("chat_id")) == self._canal_del_turno()

    def _ofrecer_sentinel(self, que: str = "") -> None:
        """`que`: de qué es la oferta (`_con_la_oferta`): «apagada», «sin_pc» o «sentinel_viejo»."""
        import time as _t
        canal, chat = self._canal_del_turno()
        self._oferta_sentinel = {"canal": canal, "chat_id": chat, "t": _t.time(), "que": str(que or "")}

    @staticmethod
    def _texto_del_no_sin_pensar(que: str) -> str:
        """Devuelve la respuesta al «no» según de qué era la oferta (`_con_la_oferta`)."""
        if que == "apagada":
            return "Vale. Cuando la enciendas (o abras Atlas Sentinel en ella), dime «vincular»."
        return "Vale, no lo genero. Si cambias de idea, pídemelo."

    def _poner_sin_poder_pensar(self, motivo: str, diag, hasta=None) -> None:
        """Con «limitada», fija hasta cuándo sigue cerrada la puerta aunque el diagnóstico diga
        «ok»:
        el 429 es de Google, no de la cuota del proxy. Sin `hasta` se mantiene el valor anterior.
        """
        import time as _t
        previo = getattr(self, "_sin_poder_pensar", None) or {}
        if previo.get("motivo") != motivo:
            console.print(f"[bold yellow]🔌 [Sin poder pensar][/bold yellow] {self._por_que_no_piensa(motivo, diag)}: "
                          f"hasta que vuelva, contesta el sistema con un texto fijo.")
        guardado = ({k: diag.get(k) for k in ("deshabilitadas", "sin_cuota_hasta", "remoto", "ninguna_puede")}
                    if isinstance(diag, dict) else previo.get("diag"))
        self._sin_poder_pensar = {"motivo": motivo, "desde": previo.get("desde") or _t.time(), "diag": guardado,
                                  "hasta": hasta if hasta is not None else previo.get("hasta")}

    def _ya_puede_pensar(self) -> None:
        """Tras un turno correcto limpia estado, oferta y avisos dados,
        para que un apagón nuevo vuelva a avisar.
        """
        if getattr(self, "_sin_poder_pensar", None):
            console.print("[bold green]🔌 [Sin poder pensar][/bold green] Atlas vuelve a pensar.")
        self._sin_poder_pensar = None
        self._oferta_sentinel = None
        self._avisos_sin_pensar = {}

    def _anotar_sin_pensar(self, text: str, aviso: str) -> None:
        """Anota en el historial, como mensaje del sistema, lo que dijo el usuario y el aviso fijo.
        Como turno de Atlas la imitaría; sin anotarlo, no sabría qué se le ofreció.
        """
        evento = getattr(self, "_es_evento_del_sistema", False) or str(text).startswith("[EVENTO DEL SISTEMA")
        dicho = (str(text).splitlines() or [""])[0] if evento else self._para_el_historial(text)
        if evento:
            # Del aviso de un recado sin mandar se copia solo la línea del rótulo
            # (`_es_rotulo_sin_mandar`). El resto lo escribió esa persona.
            dicho += "".join("\n" + linea for linea in str(text).splitlines()[1:] if _es_rotulo_sin_mandar(linea))
        adjuntos, self._adjuntos_sin_mirar = getattr(self, "_adjuntos_sin_mirar", 0), 0
        if adjuntos and not evento:
            dicho += (f" [mandó {adjuntos} {'imágenes' if adjuntos > 1 else 'imagen'}, que no se "
                      f"{'miraron' if adjuntos > 1 else 'miró'}: no podías pensar]")
        if aviso:
            atlas = ("**ATLAS**: (no contestaste tú: no podías pensar)\n"
                     f"   [AVISO DEL SISTEMA, escrito sin ti porque no podías pensar]:\n   {aviso.strip()}\n")
        else:
            atlas = "**ATLAS**: (no contestaste: no podías pensar, y el sistema ya le había avisado)\n"
        try:
            self.memory.compact_history += (f"### Turno {self.memory.chat_turn}\n**USER**: {dicho}\n" + atlas
                                            + "------------------------------------------\n\n")
            self.memory.chat_turn += 1
        except Exception as e:
            console.print(f"[dim yellow]🔌 [Sin poder pensar] No quedó en el historial: {e}[/dim yellow]")

    def _decir_sin_pensar(self, aviso: str, text: str, gui_chat=None, resp_state=None) -> bool:
        """El texto fijo por el canal del turno, escrito (sin su voz), y al historial. False si no salió."""
        if not self._es_un_chat_suyo(getattr(self, "turno_origen", None)):
            console.print("[bold yellow]🔌 [Sin poder pensar][/bold yellow] El aviso no sale: ese chat de "
                          "WhatsApp no es el tuyo.")
            if resp_state:
                self._cerrar_burbuja_en_vivo(gui_chat, resp_state, "")
            return False
        gui = gui_chat if gui_chat is not None else (getattr(self.agent, "gui", None) if self.agent else None)
        if gui is not None and not self._cerrar_burbuja_en_vivo(gui, resp_state, aviso):
            try:
                gui.append_chat_signal.emit("atlas", aviso)
            except Exception:
                pass
        self._voz_del_turno = False      # lo escribe el sistema: sale escrito, nunca con su voz
        self._reenviar_a_whatsapp_si_corresponde(aviso)
        console.print(f"[bold yellow]🔌 [Sin poder pensar][/bold yellow] {aviso}")
        self._anotar_sin_pensar(text, aviso)
        return True

    def _callar_sin_pensar(self, text: str, gui_chat=None, resp_state=None, por_que: str = "",
                           anotar: bool = True) -> None:
        """Nada que decir (ya avisado, o un evento): cierra la burbuja en vivo, si la hay.
        Un turno suyo (`anotar`) queda igualmente en el historial.
        """
        if resp_state:
            self._cerrar_burbuja_en_vivo(gui_chat, resp_state, "")
        console.print(f"[dim yellow]🔌 [Sin poder pensar] {por_que or 'Sin respuesta'}: Atlas no puede pensar."
                      f"[/dim yellow]")
        if anotar:
            self._anotar_sin_pensar(text, "")

    @staticmethod
    def _lanzar_vinculacion(origen) -> tuple:
        """Lanza `tunnel_server.lanzar_vinculacion_google` con el canal del turno: (ok, texto,
        motivo). La URL de Google no sale de allí: solo vale en la PC del Sentinel. Bloquea ~40
        s; va en un hilo.
        """
        try:
            from core import tunnel_server
            return tunnel_server.lanzar_vinculacion_google(
                dict(origen) if isinstance(origen, dict) else {"channel": "gui", "chat_id": None})
        except Exception as e:
            return False, f"No pude abrir la vinculación con Google ({type(e).__name__}).", "otro"

    def _lanzar_sentinel_fijo(self) -> str:
        """Compila el Atlas Sentinel permanente de su PC y lo envía por este canal, sin Atlas.
        Con uno en camino, un segundo «sí» no compila otro. Devuelve el texto a decir.
        """
        import time as _t
        if self._sentinel_en_camino():
            return "Ya te lo estoy preparando: te llega por aquí en cuanto esté."
        self._sentinel_fijo_desde = _t.time()
        canal, chat = self._canal_del_turno()
        gui = getattr(self.agent, "gui", None) if self.agent else None
        puente = getattr(gui, "whatsapp_bridge", None) if (gui is not None and canal == "whatsapp") else None
        usuario = str(_nombre_del_usuario() or "").strip() or "Usuario"

        async def _y_soltar():
            try:
                await self._entregar_sentinel("permanente", 4.0, f"PC-{usuario}", usuario, puente,
                                              chat if puente else None, gui, apodo=f"PC de {usuario}", voz="fijo")
            finally:
                self._sentinel_fijo_desde = None

        self._al_fondo(_y_soltar(), "Sentinel (sin Atlas)")
        return "Te lo genero; tarda un par de minutos y te llega por aquí."

    async def _contestar_sin_pensar(self, text: str, motivo: str, diag, gui_chat=None, resp_state=None) -> None:
        """Contesta a este turno sin Atlas."""
        import time as _t
        aviso, oferta, clave, una_por_apagon = "", "", "", False
        if getattr(self, "_es_evento_del_sistema", False) or str(text).startswith("[EVENTO DEL SISTEMA"):
            razon = self._por_que_no_piensa(motivo, diag)
            # Un evento no se contesta, salvo «PC conectada»: es el momento de vincular.
            if str(text).startswith("[EVENTO DEL SISTEMA: PC CONECTADA") and motivo not in self._PROXY_SIN_SERVIR:
                que, texto_eq, nombre = self._equipo_para_vincular()
                if que == "ok":
                    aviso = (f"Tu PC «{nombre}» ya está conectada, pero sigo sin poder pensar: {razon}. Dime "
                             f"«vincular» y te abro Google en ella para vincular otra cuenta.")
                elif que == "sentinel_viejo":
                    aviso, oferta = self._con_la_oferta(
                        f"Tu PC ya está conectada, pero sigo sin poder pensar: {razon}. {texto_eq}", que)
                clave = "pc_conectada:" + que
            # Un recordatorio suyo no se calla: sale lo que encargó, tal cual.
            encargo = self._encargo_de_la_programada(text)
            if not aviso and encargo:
                programada = str(getattr(self, "_programada_del_turno", "") or "")
                clave = "programada:" + programada
                if self._vuelve_varias_veces_al_dia(programada):
                    # Una vigilancia repetida avisa una vez por apagón y no la hará hasta volver a
                    # pensar.
                    aviso = (f"Aviso del sistema: tenías programado «{encargo}», que se repite, pero no puedo pensar: "
                             f"{razon}. Mientras no pueda, no lo haré; vuelvo a hacerlo cuando pueda.")
                    una_por_apagon = True
                else:
                    aviso = f"Aviso del sistema: tenías programado «{encargo}» para ahora, pero no puedo pensar: {razon}."
            # El final de un recado se avisa aunque no pueda pensar; nadie escribe a esa persona.
            # El recado queda abierto. Con «limitada» se aplaza una vez.
            cierre = self._cierre_del_recado(text) if not aviso else {}
            if cierre:
                clave = "recado:" + cierre["nombre"] + ":" + cierre["encargo"]
                if motivo == "limitada" and self._aplazar_el_cierre(text, clave):
                    self._callar_sin_pensar(text, gui_chat, resp_state, "El final de un recado espera a que Google "
                                                                        "deje de frenar", anotar=False)
                    return
                aviso = self._aviso_del_cierre(cierre, razon)
            # El resultado de vincular con Google se cuenta a Atlas aunque no pueda pensar.
            # Usa el texto fijo del túnel, como cuando no hay Atlas.
            vinculacion = self._resultado_de_la_vinculacion(text) if not aviso else None
            if vinculacion is not None:
                from core.tunnel_server import texto_fijo_de_la_vinculacion
                aviso = texto_fijo_de_la_vinculacion(vinculacion) + f" Pero sigo sin poder pensar: {razon}."
                clave = "vinculacion:" + str(vinculacion.get("cuenta") or vinculacion.get("motivo") or "")[:80]
            # Avisa de que el ejecutable de la PC quedó viejo y ofrece uno nuevo.
            # Lo encola el supervisor al arrancar (`sentinel_builder.poner_al_dia`).
            if not aviso and str(text).startswith("[EVENTO DEL SISTEMA: EL EJECUTABLE DE LA PC SE QUEDÓ VIEJO"):
                aviso = (f"Aviso del sistema: el servidor cambió de dirección y el Atlas Sentinel de tu PC sigue "
                         f"llamando a la de antes: por eso tu PC no aparece conectada. No puedo pensar: {razon}.")
                if motivo not in self._PROXY_SIN_SERVIR:
                    aviso, oferta = self._con_la_oferta(aviso, "sentinel_viejo")
                clave = "sentinel_viejo"
            if not aviso or self._ya_avise_sin_pensar(clave, una_por_apagon):
                self._callar_sin_pensar(text, gui_chat, resp_state, "Un evento del sistema se queda sin respuesta",
                                        anotar=False)
                return
        else:
            # Lo que dijo, sin la cita ni la etiqueta de la nota de voz. El «no» se comprueba antes
            # que el «sí»: nombrar el ejecutable no es pedirlo si lo niega.
            dicho = self._lo_que_dijo_sin_pensar(text)
            limpio = self._normalizar_sin_pensar(dicho)
            oferta_viva = self._oferta_de_este_chat()
            de_que = str((getattr(self, "_oferta_sentinel", None) or {}).get("que") or "") if oferta_viva else ""
            sirve = motivo not in self._PROXY_SIN_SERVIR
            es_no = self._es_no_sin_pensar(limpio)
            es_si = self._es_si_sin_pensar(limpio, dicho)
            nombra_exe = self._nombra_ejecutable_sin_pensar(limpio)
            # Con la PC apagada, el «sí» a «enciéndela» no compila: solo vale un sí a secas o uno
            # que diga generar.
            si_a_generar = es_si and (de_que != "apagada" or self._si_a_generar_sin_pensar(limpio))
            quiere_exe = not es_no and (si_a_generar or self._pide_ejecutable_sin_pensar(limpio, dicho))
            if oferta_viva and es_no:
                self._oferta_sentinel = None
                aviso = self._texto_del_no_sin_pensar(de_que)
            elif (quiere_exe or nombra_exe) and self._sentinel_en_camino():
                # Uno ya en camino: ni se compila otro ni se vuelve a ofrecer.
                self._oferta_sentinel = None
                aviso = "Ya te lo estoy preparando: te llega por aquí en cuanto esté."
            elif (oferta_viva and sirve and quiere_exe
                  and not (de_que == "apagada" and self._equipo_para_vincular()[0] == "ok")):
                # Con la PC apagada, si ya se conectó, lo trata la rama de vincular y no se
                # compila.
                self._oferta_sentinel = None
                aviso = self._lanzar_sentinel_fijo()
            elif self._pide_vincular_sin_pensar(limpio, dicho):
                en_curso = self._vinculacion_en_curso() if sirve else None
                if not sirve:
                    aviso = (f"No puedo pensar ahora: {self._por_que_no_piensa(motivo, diag)}. Vincular otra cuenta "
                             f"no lo arregla: escríbeme en unos minutos.")
                elif en_curso and not self._OTRA_VEZ_SIN_PENSAR.search(limpio):
                    # Una pregunta de seguimiento no sustituye la que está terminando en su PC.
                    import datetime as _dt
                    try:
                        iso = _dt.datetime.fromtimestamp(float(en_curso.get("caduca_en") or 0),
                                                         _dt.timezone.utc).isoformat()
                    except (TypeError, ValueError, OverflowError, OSError):
                        iso = ""
                    cuando = self._hora_de_vuelta(iso) if iso else ""
                    cuando = cuando[2:] if cuando.startswith("a ") else cuando
                    aviso = (f"Ya te abrí la página de Google en tu PC «{en_curso.get('equipo') or ''}»: elige ahí la "
                             f"cuenta" + (f" (espera hasta {cuando})" if cuando else "")
                             + ". Si la cerraste, dime «vincular otra vez».")
                else:
                    ok, aviso, que = await asyncio.to_thread(self._lanzar_vinculacion,
                                                             getattr(self, "turno_origen", None))
                    if not ok:
                        aviso, oferta = self._con_la_oferta(aviso, que)
            elif quiere_exe and sirve:
                # Si lo pide él, o dice «sí» sin oferta viva, se contesta aunque ya se avisara.
                # Con la PC apagada pero conectada, dice «vincular»; no compila nada.
                aviso, oferta = self._texto_sin_pensar(motivo, diag)
                clave = motivo
            else:
                clave = motivo
                # Responder al aviso (sí, no, el ejecutable o vincular una cuenta) no se calla: se
                # repite. Vincular otra cosa, como el WhatsApp, no es responder.
                responde = (es_si or es_no or nombra_exe
                            or ("vincul" in limpio and not self._OTRA_COSA_VINCULAR.search(limpio)))
                if self._ya_avise_sin_pensar(clave) and not responde:
                    self._callar_sin_pensar(text, gui_chat, resp_state, "Ya se le avisó hace menos de 30 min")
                    return
                aviso, oferta = self._texto_sin_pensar(motivo, diag)
        if self._decir_sin_pensar(aviso, text, gui_chat, resp_state):
            if clave:
                self.__dict__.setdefault("_avisos_sin_pensar", {})[(self._canal_del_turno(), clave)] = _t.time()
            if oferta:
                self._ofrecer_sentinel(oferta)
            else:
                # Un aviso sin oferta anula la anterior: un «sí» a «dime vincular» no compila.
                self._oferta_sentinel = None

    def _vuelve_varias_veces_al_dia(self, programada: str) -> bool:
        """Una vigilancia o una repetición de menos de un día (`Programadas.vuelve_varias_veces_al_dia`)."""
        try:
            return bool(programada) and bool(self.programadas.vuelve_varias_veces_al_dia(programada))
        except Exception:
            return False

    def _encargo_de_la_programada(self, text: str) -> str:
        """Lo que encargó él, si el turno es una tarea programada suya (no el repaso de la mañana).
        Sale de la segunda línea del evento (`Programadas.texto_del_evento`).
        """
        programada = str(getattr(self, "_programada_del_turno", "") or "")
        if not programada or not str(text).startswith("[EVENTO DEL SISTEMA: TAREA PROGRAMADA"):
            return ""
        try:
            if self.programadas.es_repaso(programada):
                return ""
        except Exception:
            pass
        lineas = str(text).splitlines()
        hallado = re.search(r"«(.*)»\.\s*$", lineas[1]) if len(lineas) > 1 else None
        encargo = " ".join(hallado.group(1).split()) if hallado else ""
        return encargo if len(encargo) <= 200 else encargo[:199] + "…"

    @staticmethod
    def _cierre_del_recado(text: str) -> dict:
        """Cierre de un recado si este turno es su aviso del final; si no, {}.
        {nombre, encargo, sin_mandar, para_el}, de las líneas del router (`_texto_del_cierre`).
        Sin «Cómo acabó»: dicho a él diría que habló él.
        """
        lineas = str(text or "").splitlines()
        cabecera = (re.match(r"^\[EVENTO DEL SISTEMA: RECADO PARA (.+) · TERMINADO\]$", lineas[0].strip())
                    if lineas else None)
        if not cabecera:
            return {}
        pedido = (re.search(r"te pidió llamar a (.+?) para decirle: «(.*)»\.\s*$", lineas[1])
                  if len(lineas) > 1 else None)
        # Las líneas del router van en columna 0: el diario les pone «- » y las junta.
        para_el = next((linea.split(" de la llamada: ", 1)[1].strip() for linea in lineas
                        if linea.startswith("Lo que quedó para ") and " de la llamada: " in linea), "")
        encargo = " ".join(pedido.group(2).split()) if pedido else ""
        return {"nombre": (pedido.group(1) if pedido else cabecera.group(1)).strip(),
                "encargo": encargo if len(encargo) <= 200 else encargo[:199] + "…",
                "sin_mandar": any(_es_rotulo_sin_mandar(linea) for linea in lineas),
                "para_el": para_el if len(para_el) <= 400 else para_el[:399] + "…"}

    @staticmethod
    def _aviso_del_cierre(cierre: dict, razon: str) -> str:
        """Aviso fijo del final de un recado, dicho a él: si le llegó, lo que esa persona le
        dejó y por qué no puede pensar. Sin preguntas.
        """
        recado = f"el recado para {cierre['nombre']}" + (f" («{cierre['encargo']}»)" if cierre["encargo"] else "")
        quedo = (f" Lo que {cierre['nombre']} dejó para ti en la llamada: «{cierre['para_el']}»."
                 if cierre.get("para_el") else "")
        if cierre["sin_mandar"]:
            return (f"Aviso del sistema: {recado} no le llegó.{quedo} No puedo pensar: {razon}. Queda apuntado: "
                    f"cuando vuelva a pensar, si me lo pides, se lo escribo.")
        return f"Aviso del sistema: {recado} ya le llegó.{quedo} No puedo pensar: {razon}."

    def _aplazar_el_cierre(self, text: str, clave: str) -> bool:
        """Con «limitada», reencola el aviso del final de un recado al vencer el freno, una sola
        vez, para que Atlas lo cuente con su pregunta. Devuelve True si se aplazó; si no, sale el
        texto fijo.
        """
        import time as _t
        estado = getattr(self, "_sin_poder_pensar", None) or {}
        hasta = float(estado.get("hasta") or 0)
        aplazados = self.__dict__.setdefault("_cierres_aplazados", set())
        if estado.get("motivo") != "limitada" or hasta <= _t.time() or clave in aplazados:
            return False
        try:
            bucle = asyncio.get_running_loop()
        except RuntimeError:
            return False
        aplazados.add(clave)
        origen = getattr(self, "turno_origen", None)
        datos = {"solo_contar": True}
        if isinstance(origen, dict):
            datos["origen"] = dict(origen)

        def _otra_vez():
            try:
                from core.tunnel_server import _encolar_evento_del_sistema
                if not _encolar_evento_del_sistema("recado_terminado", text, datos=datos):
                    console.print("[yellow]🔌 [Sin poder pensar] El final del recado no se pudo volver a encolar."
                                  "[/yellow]")
            except Exception as e:
                console.print(f"[yellow]🔌 [Sin poder pensar] El final del recado no se pudo volver a encolar: "
                              f"{type(e).__name__}[/yellow]")

        bucle.call_later(max(1.0, hasta - _t.time()) + 5.0, _otra_vez)
        return True

    @staticmethod
    def _resultado_de_la_vinculacion(text: str):
        """Resultado del evento de vinculación con Google (`tunnel_server._contar_por_su_canal`):
        {ok, cuenta} o {ok: False, motivo}; None si el evento no lo es. Sale de su línea
        «terminó: <qué>».
        """
        lineas = str(text or "").splitlines()
        if len(lineas) < 2 or not lineas[0].strip().startswith("[EVENTO DEL SISTEMA: VINCULACIÓN DE GOOGLE]"):
            return None
        partes = lineas[1].split(" terminó: ", 1)
        if len(partes) < 2:
            return None
        que = partes[1].strip()
        if que.startswith("no se vinculó ninguna cuenta: "):
            return {"ok": False, "motivo": que[len("no se vinculó ninguna cuenta: "):].strip()[:300]}
        cuenta = re.match(r"la cuenta (\S+) quedó vinculada", que)
        return {"ok": True, "cuenta": cuenta.group(1)} if cuenta else None

    async def _atender_sin_poder_pensar(self, text: str) -> bool:
        """Puerta antes del córtex: con `_sin_poder_pensar` puesto, vuelve a preguntar al proxy. Si
        ya tiene con qué pedir, quita el estado y el turno sigue a Atlas (False); si no, contesta
        el sistema (True).
        """
        estado = getattr(self, "_sin_poder_pensar", None)
        if not estado:
            return False
        if not self._conversa_por_el_proxy():
            self._sin_poder_pensar = None
            return False
        import time as _t
        diag = await self._diagnostico_sin_pensar()
        if diag is None or diag.get("motivo") == "sin_datos":
            # Sin diagnóstico, o con el proxy sin cuentas, el estado no se cierra: lo decide la
            # respuesta real. Si el turno falla, `_si_no_pudo_pensar` lo repone.
            console.print("[dim yellow]🔌 [Sin poder pensar] El proxy no dice cómo está: el turno se intenta con "
                          "Atlas.[/dim yellow]")
            return False
        motivo = self._motivo_sin_pensar(diag)
        if not motivo and estado.get("motivo") == "limitada" and _t.time() < float(estado.get("hasta") or 0):
            motivo = "limitada"  # diagnóstico no ve el freno de Google: esperar unos minutos
        if not motivo:
            console.print("[dim green]🔌 [Sin poder pensar] El proxy vuelve a tener con qué pedir: el turno va a "
                          "Atlas.[/dim green]")
            self._sin_poder_pensar = None
            # Al volver a pensar se olvidan avisos y oferta: un apagón nuevo se avisa otra vez
            # (`_ya_puede_pensar`).
            self._avisos_sin_pensar = {}
            self._oferta_sentinel = None
            return False
        self._poner_sin_poder_pensar(motivo, diag)
        self._soltar_adjuntos_sin_pensar(text)
        await self._contestar_sin_pensar(text, motivo, diag)
        return True

    async def _si_no_pudo_pensar(self, text: str, response: dict, recursion_level: int, gui_chat,
                                 resp_state) -> bool:
        """Si el fallo es falta de cuota del proxy, pone el estado y contesta el sistema (True); si
        no, False.

        Solo consulta al proxy ante `sin_cuenta_viva`, un 429 o una conexión fallida.
        """
        e = str(response.get("error") or "").lower()
        if not (response.get("sin_cuenta_viva") or response.get("cuota_agotada")
                or "connection" in e or "conexión" in e or "connect" in e):
            return False
        if not self._conversa_por_el_proxy():
            return False
        import time as _t
        diag = await self._diagnostico_sin_pensar()
        motivo = self._motivo_sin_pensar(diag, response)
        if not motivo:
            return False
        if motivo == "limitada":
            # Un 429 suele ser cuota agotada: se lee la cuota en Google sin generar nada. Si todas
            # están a 0, «sin_cuota» se mantiene hasta que vuelva.
            leido = await self._diagnostico_sin_pensar(leer="todas")
            if isinstance(leido, dict) and leido.get("motivo") == "sin_cuota":
                motivo, diag = "sin_cuota", leido
        self._poner_sin_poder_pensar(motivo, diag,
                                     hasta=(_t.time() + self._LIMITADA_SEG) if motivo == "limitada" else None)
        if recursion_level != 0:
            self._callar_sin_pensar(text, gui_chat, resp_state, "Un paso anidado se queda sin respuesta",
                                    anotar=False)
            return True
        await self._contestar_sin_pensar(text, motivo, diag if diag is not None else self._sin_poder_pensar["diag"],
                                         gui_chat, resp_state)
        return True
    async def _entregar_sentinel(self, tipo, horas, nodo_nombre, user_dest, bridge_wa, chat_id_wa, gui_ref,
                                 apodo: str = "", encerrado: bool = False, voz: str = "atlas",
                                 cerrojo: bool = False) -> None:
        """Compila el Atlas Sentinel y lo entrega por su canal de origen; un fallo también se
        comunica.

        Con `voz="fijo"` o sin poder pensar, salen textos fijos. `cerrojo` libera
        `_sentinel_fijo_desde`.
        """
        def _contarselo_a_atlas(texto: str) -> bool:
            """Cuenta el resultado a Atlas para que lo comunique ella; False si no hay a quién. Con
            `voz="fijo"` o sin poder pensar no envía nada. Mismo encolado que
            `entrega._contar_a_atlas`.
            """
            if voz == "fijo" or getattr(self, "_sin_poder_pensar", None):
                return False
            from core import entrega as _entrega_exe
            return _entrega_exe._contar_a_atlas("sentinel_listo", texto)

        try:
            from core.sentinel_builder import compilar_sentinel_permanente, compilar_sentinel_temporal
            console.print(f"[bold green]🛡️ [Atlas Sentinel] Compilando ejecutable ({tipo}) para {user_dest}...[/bold green]")
            loop = asyncio.get_running_loop()
            if tipo == "temporal":
                res_comp = await loop.run_in_executor(None, lambda: compilar_sentinel_temporal(
                    name=nodo_nombre, ttl_horas=horas, apodo=apodo, encerrado=encerrado))
            else:
                res_comp = await loop.run_in_executor(None, lambda: compilar_sentinel_permanente(
                    name=nodo_nombre, apodo=apodo))

            if res_comp.get("ok"):
                exe_path = res_comp["path"]
                exe_name = res_comp["filename"]
                console.print(f"[bold green]✓ Sentinel compilado con éxito:[/] {exe_path}")

                # Pausa de 1.5 s para que el primer mensaje ya esté entregado en WhatsApp.
                await asyncio.sleep(1.5)

                # Al chat solo va lo que el usuario debe hacer; la dirección del servidor va a la
                # consola.
                aviso_listo = ("Listo, el ejecutable está listo. Ábrelo en la máquina "
                               "que quieres conectar y ya está: se enlaza solo.")
                if res_comp.get("url_local"):
                    # Con `url_local` el ejecutable solo sirve en el propio servidor: se avisa sin
                    # direcciones.
                    aviso_listo += (
                        "\n⚠️ Ojo: este solo podrá conectar desde el propio servidor, "
                        "porque no sé con qué dirección se me ve desde fuera. "
                        "Dime si lo necesitas para otra máquina."
                    )
                console.print(
                    f"[dim]🛡️ [Atlas Sentinel] Sellado hacia {res_comp.get('server_url')}"
                    + ("  |  ⚠️ enlace SIN cifrar (ws://): define ATLAS_PUBLIC_URL con https:// para TLS"
                       if res_comp.get("insecure") else "")
                    + "[/dim]"
                )
                # Atlas cuenta el resultado antes que las entregas, para que el fichero no llegue
                # antes. El texto fijo sale solo si a ella no se le pudo contar.
                contado = _contarselo_a_atlas(
                    "[EVENTO DEL SISTEMA: EJECUTABLE LISTO]\n"
                    f"Ya está compilado y entregado el ejecutable ({tipo}"
                    + (", encerrado en su carpeta" if encerrado else
                       (", sin encierro" if tipo == "temporal" else ""))
                    + ") del Sentinel "
                    f"para «{apodo or nodo_nombre}»: «{exe_name}». El enlace de descarga está en el panel"
                    + (" y también se le manda por WhatsApp" if (bridge_wa and chat_id_wa) else "")
                    + ".\nCuéntaselo tú en una línea: que ya lo tiene y que solo debe abrirlo en la "
                      "máquina que quiere conectar, que se enlaza solo. Nada de rutas del servidor "
                      "ni de direcciones."
                    + ("\nAvísale además de que ese ejecutable solo podrá conectar desde el propio "
                       "servidor, porque no sabes con qué dirección se te ve desde fuera."
                       if res_comp.get("url_local") else "")
                )

                # Entrega por WhatsApp si la solicitud vino por ese canal.
                # Tiene su propio try: si el envío falla, el enlace al panel sigue saliendo.
                if bridge_wa and chat_id_wa:
                    # Si el envío devuelve False, el fallo se cuenta a Atlas.
                    # Si devuelve None (sin acuse a tiempo) no se reintenta: duplicaría el envío.
                    fallo_wa = ""
                    try:
                        if not contado:
                            await bridge_wa.send_text(chat_id_wa, aviso_listo)
                            await asyncio.sleep(0.5)
                        if await bridge_wa.send_file(
                            chat_id_wa,
                            exe_path,
                            caption=""
                        ) is False:
                            fallo_wa = "el motor de WhatsApp no lo aceptó"
                    except Exception as e_wa:
                        fallo_wa = str(e_wa) or type(e_wa).__name__
                    if fallo_wa:
                        console.print(f"[bold red]❌ No se pudo entregar el ejecutable por WhatsApp:[/] {fallo_wa}")
                        if not _contarselo_a_atlas(
                            "[EVENTO DEL SISTEMA: EJECUTABLE SIN WHATSAPP]\n"
                            f"El ejecutable «{exe_name}» NO le llegó por WhatsApp ({fallo_wa}). "
                            "El enlace de descarga sí está en el panel.\n"
                            "Corrígelo tú en una línea: no se lo des por entregado en su WhatsApp."
                        ):
                            # Si Atlas no puede, el sistema corrige el aviso: el «listo» ya salió.
                            try:
                                await bridge_wa.send_text(
                                    chat_id_wa, "⚠️ No pude mandarte el ejecutable por aquí: descárgalo desde el "
                                                "panel de Atlas o pídemelo otra vez.")
                            except Exception as e_aviso:
                                console.print(f"[yellow]⚠️ Tampoco salió el aviso por WhatsApp: {e_aviso}[/]")

                if gui_ref and hasattr(gui_ref, "append_chat_signal"):
                    # La descarga exige sesión o un ticket de un solo uso: el ticket se pide aquí.
                    enlace_descarga = f"/api/sentinels/download/{exe_name}"
                    try:
                        from core.web_server import _crear_ticket_descarga
                        enlace_descarga += f"?ticket={_crear_ticket_descarga(exe_name)}"
                    except Exception as e_tk:
                        console.print(f"[yellow]⚠️ No se pudo emitir ticket de descarga del Sentinel: {e_tk}[/]")
                    # El panel es la vista del administrador: aquí sí va el detalle técnico que no
                    # va al chat.
                    detalle = f"\n\n*Sellado hacia* `{res_comp.get('server_url')}`"
                    if res_comp.get("insecure"):
                        detalle += ("\n*Enlace sin cifrar (ws://). Para TLS, define "
                                    "`ATLAS_PUBLIC_URL` con https://.*")
                    gui_mensaje = (
                        (f"{aviso_listo}\n\n" if not contado else "")
                        + f"🛡️ **[{exe_name}]({enlace_descarga})**\n\n"
                        f"*(Haz clic sobre el enlace para descargarlo directamente a tu máquina y dale doble clic para conectar)*\n\n"
                        f"📁 Ruta local/servidor: `{exe_path}`"
                        f"{detalle}"
                    )
                    gui_ref.append_chat_signal.emit("atlas", gui_mensaje)
            else:
                err_comp = res_comp.get("error", "Error desconocido en compilación")
                console.print(f"[bold red]❌ Error compilando Sentinel:[/] {err_comp}")
                _contarselo_a_atlas(
                    "[EVENTO DEL SISTEMA: EJECUTABLE FALLIDO]\n"
                    f"No se pudo compilar el ejecutable del Sentinel: {err_comp}. "
                    "Díselo tú, sin tecnicismos, y no lo des por hecho."
                )
                if bridge_wa and chat_id_wa:
                    await bridge_wa.send_text(chat_id_wa, f"❌ No pude compilar el ejecutable: {err_comp}")
                if gui_ref and hasattr(gui_ref, "append_chat_signal"):
                    gui_ref.append_chat_signal.emit("atlas", f"❌ Error compilando ejecutable: {err_comp}")
        except Exception as e_task:
            # `create_task` traga las excepciones que nadie recoge: aquí se capturan.
            # Así un fallo de la entrega no queda mudo en el log.
            console.print(f"[bold red]❌ La entrega del ejecutable se cayó:[/] {e_task}")
            if not _contarselo_a_atlas(
                "[EVENTO DEL SISTEMA: EJECUTABLE FALLIDO]\n"
                f"La entrega del ejecutable se cortó por un fallo: {e_task}. "
                "Díselo tú y ofrécele volver a intentarlo."
            ):
                # Si Atlas no puede, el fallo se avisa por el canal de origen.
                fallo = f"❌ La entrega del ejecutable se cortó por un fallo: {e_task}. Pídemelo otra vez."
                try:
                    if bridge_wa and chat_id_wa:
                        await bridge_wa.send_text(chat_id_wa, fallo)
                    if gui_ref and hasattr(gui_ref, "append_chat_signal"):
                        gui_ref.append_chat_signal.emit("atlas", fallo)
                except Exception:
                    pass
        if cerrojo:
            self._sentinel_fijo_desde = None

    async def _synthesize_and_respond(
        self,
        text: str,
        action_label: str,
        resumen_final: str,
        category_name: str,
        default_summary: str = "",
        relevar: bool = True,
        peticion_del_dueno: "str | None" = None,
        imagen_del_resultado: "dict | None" = None,
    ) -> str:
        """Registra el resultado de una tarea y genera la respuesta conversacional de Atlas.

        Con `relevar=False` no se ejecuta su send_whatsapp. `peticion_del_dueno` lo guarda cuando
        no es `text`.
        """
        self.active_mode = "conversational"

        self._anotar_resultado(action_label, resumen_final)

        # Por WhatsApp no se pide enlace local: el archivo va aparte como adjunto. La nota va con
        # lo del turno, no en el system, porque depende del canal.
        nota_whatsapp = ""
        origen_del_turno = getattr(self, "turno_origen", None)
        if origen_del_turno and origen_del_turno.get("channel") == "whatsapp":
            nota_whatsapp = (
                "NOTA WHATSAPP: si mencionas un archivo que acabas de crear, di solo "
                "su nombre en negrita (ej. **nombre.docx**) -- NUNCA escribas su ruta completa "
                "del disco ni un link file:///... Por WhatsApp ese link no sirve de nada y "
                "expone la carpeta del proyecto sin necesidad. El archivo de verdad ya se manda "
                "aparte, como documento adjunto directo, en este mismo chat."
            )
        # `es_delegacion=True`: contar un resultado no es un mensaje nuevo del usuario.
        # Por eso no se llevan sus imágenes subidas (ver `get_chat_messages`).
        messages = await self.get_chat_messages(text, bypass_cortex=True, es_delegacion=True,
                                                notas_del_turno=nota_whatsapp,
                                                **({"imagen_del_resultado": imagen_del_resultado}
                                                   if imagen_del_resultado else {}))

        gui_chat = getattr(self.agent, "gui", None) if self.agent else None
        bloque_pensar, resp_cb, resp_state, resp_reset = self._prepare_live_streaming(gui_chat)

        # `resp_cb` alimenta `voz.alimentar()`; sin turno de voz abierto se descarta.
        voz = self._voz()
        on_empieza_a_sonar, cerrar_impresion_consola = self._preparar_consola_en_vivo()
        if voz and voz.activa:
            # Con un turno de voz abierto, `iniciar_turno` cortaría la frase: se usa
            # `cerrar_turno`, que espera a que suene lo que queda.
            if getattr(self, "_cerrar_voz_del_turno", None):
                try:
                    await voz.cerrar_turno()
                except Exception:
                    pass
            await voz.iniciar_turno(on_empieza_a_sonar=on_empieza_a_sonar)

        def _respuesta_bien_formada(resp: dict) -> str:
            """La síntesis pide un JSON con `response`: prosa escrita a propósito."""
            if not resp or not resp.get("success"):
                return ""
            datos = resp.get("data")
            return (datos.get("response") or "") if isinstance(datos, dict) else ""

        def _texto_redactado(resp: dict) -> str:
            """Devuelve la respuesta bien formada o, si no la hay, el texto suelto recibido.

            Si el JSON no parsea, `data` es la salida cruda, que puede ser razonamiento: último
            recurso.
            """
            estructurada = _respuesta_bien_formada(resp)
            if estructurada:
                return estructurada
            datos = (resp or {}).get("data")
            return datos if isinstance(datos, str) else ""

        _resp = await self._completar_sin_dejar_el_turno_en_blanco(
            messages,
            streaming_callback=self._make_thinking_chunk_cb(gui_chat, bloque_pensar),
            content_streaming_callback=resp_cb,
            stream_restart_callback=resp_reset,
            # Un JSON con `callar: true` también vale, pero solo en una tarea programada.
            # Ver `_callar_esta_vez`.
            es_utilizable=lambda r: bool(_respuesta_bien_formada(r).strip()) or self._callar_esta_vez(r),
        )

        # Contar un resultado no lanza nada: si el modelo vuelve a delegar, se le pide de nuevo; si
        # insiste, sale tal cual. Solo con `relevar`.
        if relevar and self._es_otra_delegacion(_resp):
            console.print("[yellow]⚠️ Al contar el resultado, el modelo volvió a delegar en vez de contarlo: "
                          "se le dice y se le pide de nuevo.[/yellow]")
            try:
                await resp_reset()
            except Exception:
                pass
            _resp = await self._completar_sin_dejar_el_turno_en_blanco(
                self._con_nota_al_final(messages, _NOTA_DE_QUE_YA_TERMINO),
                streaming_callback=self._make_thinking_chunk_cb(gui_chat, bloque_pensar),
                content_streaming_callback=resp_cb,
                stream_restart_callback=resp_reset,
                es_utilizable=lambda r: ((bool(_respuesta_bien_formada(r).strip()) and not self._es_otra_delegacion(r))
                                         or self._callar_esta_vez(r)),
                intentos=2,
            )
            if self._es_otra_delegacion(_resp):
                try:
                    await resp_reset()
                except Exception:
                    pass
                _resp = {"success": True, "data": {}, "usage": (_resp or {}).get("usage")}
        # La respuesta que cuenta el resultado decide si va en voz.
        # `avisar_llamadas` no se guarda aquí: el resultado puede venir de una página o agente.
        self._anotar_voz((_resp or {}).get("data"), de_el=False)

        # Una vigilancia sin novedades no dice nada: lo recibido ya quedó anotado como visto.
        if self._callar_esta_vez(_resp):
            self._anotar_que_callo()
            self._si_callo_en_su_ultima_vuelta()
            self._anotar_resultado(None, None, respuesta="(no le dijiste nada: no había nada nuevo)")
            self._finish_thinking_stream(gui_chat, bloque_pensar, _resp or {}, seconds=None, reasoning="")
            if voz and voz.activa:
                try:
                    await voz.cerrar_turno()
                except Exception:
                    pass
            self._cerrar_impresion_consola_del_turno = None
            self._cerrar_voz_del_turno = None
            console.print("[dim]🔕 [Programadas] Nada nuevo: esta vez Atlas no le dice nada.[/dim]")
            return ""
        conversational_response = _texto_redactado(_resp)

        # Último recurso con los intentos agotados: los datos salen en crudo, no como respuesta de
        # Atlas.
        if not conversational_response:
            # Nombra el origen de los datos, que no siempre es la búsqueda: puede ser el Agente OS.
            conversational_response = (
                f"No conseguí redactar la respuesta, pero esto es lo que devolvió "
                f"{category_name}:\n\n"
                + (default_summary or resumen_final)
            )
            # Son datos en crudo, no palabras de Atlas: van escritos, aunque se pidan notas de voz.
            self._voz_del_turno = False

        con_nota = self._con_lo_no_verificado(conversational_response, resumen_final)
        if con_nota != conversational_response:
            self._voz_del_turno = False  # La nota la escribe el sistema: sale escrita.
        conversational_response = con_nota

        self._anotar_resultado(None, None, respuesta=conversational_response)
        
        # Usar `or {}`, no `.get("usage", {})`: con streaming la clave puede existir con None, y el
        # valor por defecto solo cubre la clave ausente.
        _prompt_tokens = ((_resp or {}).get("usage") or {}).get("prompt_tokens", 0)
        await self.memory.prune_history(self.api, current_prompt_tokens=_prompt_tokens)
        
        _reasoning = self._clean_reasoning((_resp or {}).get("reasoning", ""))
        from core.config import current_model_supports_reasoning
        if _reasoning and current_model_supports_reasoning(role="conversational"):
            console.print(f"\n[bold blue]🧠 Pensamiento de Atlas:[/bold blue]\n[italic dim]{_reasoning}[/italic dim]")
        self._finish_thinking_stream(gui_chat, bloque_pensar, _resp or {}, seconds=None, reasoning=_reasoning)

        # Cierra el turno de voz con el texto definitivo. El try/except cubre errores de
        # codificación de algunas consolas de Windows.
        if voz and voz.activa:
            try:
                await voz.asegurar_dicho(conversational_response)
                await voz.cerrar_turno()
            except Exception:
                pass
        try:
            cerrar_impresion_consola(conversational_response)
        except Exception:
            try:
                console.print(conversational_response)
            except Exception:
                sys.stdout.write(str(conversational_response).encode('ascii', errors='ignore').decode('ascii') + "\n")
                sys.stdout.flush()

        # La respuesta ya se imprime aquí con su propio cierre de consola: el del turno
        # envolvente (`_run_step`) se desactiva para no imprimirla dos veces.
        self._cerrar_impresion_consola_del_turno = None
        self._cerrar_voz_del_turno = None

        if self.agent and getattr(self.agent, "gui", None):
            gui = self.agent.gui
            if not self._finish_response_stream(gui, resp_state, conversational_response):
                gui.append_chat_signal.emit("atlas", conversational_response)

        # El archivo va después del texto, para que no llegue antes que la explicación.
        # `anunciada=True` evita otro turno si nada cambió.
        self._reenviar_archivos_si_corresponde(resumen_final, anunciada=True)

        # Un encargo para otra persona se manda tras el texto y el archivo, al equipo del parte.
        # Con `relevar=False` no se manda nada.
        if relevar:
            # Un fallo aquí no debe impedir guardar la conversación: si no se guarda, el turno
            # siguiente no sabría que existió.
            try:
                from core import entrega as _entrega_sint
                _del_parte = (_entrega_sint.entregable_del_parte(resumen_final) or {}).get("remoto") or {}
                self._relevar_a_whatsapp((_resp or {}).get("data"), text,
                                         peticion_del_dueno=(text if peticion_del_dueno is None
                                                             else peticion_del_dueno),
                                         node_id=_del_parte.get("node_id", ""))
            except Exception as _e_relevo:
                console.print(f"[bold red][WhatsApp][/bold red] El envío al contar el resultado "
                              f"falló: {type(_e_relevo).__name__}: {_e_relevo}")

        # Entregar lo que pide la respuesta final solo con un resultado delante (`relevar`). Se
        # mira también `data` de la síntesis, no solo su `response`.
        if relevar:
            _datos_sint = (_resp or {}).get("data")
            try:
                from core import entrega as _ent_7d
                _declarado_7d = (_ent_7d.entregable_del_parte(resumen_final) or {})
            except Exception:
                _declarado_7d = {}
            # Lo declarado en el parte sale en el paso 7b, no aquí. Solo se entrega algo concreto:
            # un `que` por defecto mandaría el proyecto entero.
            _que_7d = (_datos_sint or {}).get("que") or (_datos_sint or {}).get("ruta") or (_datos_sint or {}).get("archivo") \
                if isinstance(_datos_sint, dict) else None
            if _declarado_7d.get("carpeta_entera"):
                _que_7d = None  # Carpeta entera: sale con el 7b, lo de dentro incluido.
            elif _que_7d and _declarado_7d:
                _que_7d = self._lo_que_el_parte_no_trae(_que_7d, _declarado_7d.get("objetivos") or [])
            if (isinstance(_datos_sint, dict) and _que_7d
                    and str(_que_7d).strip().lower() not in ("proyecto", "activo", "pc")
                    and str(_datos_sint.get("command") or "").strip().lower() in (
                    "entregar", "enviar_archivo", "send_file")):
                try:
                    self._lanzar_entrega(dict(_datos_sint, que=_que_7d) if _declarado_7d else _datos_sint)
                except Exception as _e_ent:
                    console.print(f"[bold red][Entrega][/bold red] La entrega pedida al contar el resultado "
                                  f"falló: {type(_e_ent).__name__}: {_e_ent}")

        self._al_fondo(self._save_and_sync_memory(text, conversational_response, category_name), "Memoria")
        return conversational_response

    def _avisar_si_hubo_relevo(self, desde: float) -> None:
        """Avisa del relevo del conversacional por falta de cuota: una vez por episodio, y otra si
        baja un escalón.

        Un episodio dura hasta que el elegido vuelve a contestar (`client.ULTIMA_RESPUESTA`,
        `indice` 0).
        """
        try:
            from modulos.antigravity_bridge import client as _cli
            ultimo = getattr(_cli, "ULTIMO_RELEVO", {}) or {}
            recientes = list(getattr(_cli, "RELEVOS_RECIENTES", None) or [])
        except Exception:
            return
        self._avisar_si_se_aparto_una_cuenta(recientes)
        mi_rol_ = str(getattr(getattr(self, "api", None), "role", None) or "conversational")
        ultima = (getattr(_cli, "ULTIMA_RESPUESTA", None) or {}).get(mi_rol_) or {}
        if (isinstance(ultima, dict) and float(ultima.get("t") or 0) >= desde and int(ultima.get("indice") or 0) == 0
                and ultima.get("modelo")):
            # Si el modelo elegido contestó este turno, el episodio se cierra sin aviso de vuelta.
            self.__dict__.setdefault("_relevos_avisados", set()).clear()
            self.__dict__["_avisos_del_episodio"] = 0
            return
        # Toma el relevo más reciente del conversacional en este turno: el último anotado puede ser
        # de otra petición. Los `tipo: "cuenta"` no cuentan.
        mi_rol = str(getattr(getattr(self, "api", None), "role", None) or "conversational")
        candidatos = [x for x in recientes + ([ultimo] if not any(x is ultimo for x in recientes) else [])
                      if isinstance(x, dict) and x and float(x.get("t") or 0) >= desde
                      and x.get("rol") in (None, "", mi_rol) and x.get("tipo") != "cuenta"]
        if not candidatos:
            return
        r = dict(max(candidatos, key=lambda x: float(x.get("t") or 0)))
        # Si el relevo no llegó a contestar (`contesto` es False), no se avisa: el aviso diría
        # que responde con él. Sin esa marca, se avisa igual.
        if r.get("contesto") is False:
            return
        pedido = str(getattr(self.api, "model", "") or "").lower()
        de = str(r.get("de") or "").lower()
        if not pedido or not (pedido in de or de.startswith(pedido.split("-thinking")[0])):
            return
        ya = self.__dict__.setdefault("_relevos_avisados", set())
        clave = (de, str(r.get("a") or ""))
        if clave in ya:
            return
        # Dentro de un episodio, otro aviso solo si baja un escalón de la cadena, y dos como
        # mucho en total. Si sube, se apunta sin avisar.
        antes = [a for (d, a) in ya if d == de]
        ya.add(clave)
        if not antes:
            self.__dict__["_avisos_del_episodio"] = 0
        elif (int(self.__dict__.get("_avisos_del_episodio") or 0) >= 2
              or not any(_cli.razona_menos(a, str(r.get("a") or "")) for a in antes)):
            return
        self.__dict__["_avisos_del_episodio"] = int(self.__dict__.get("_avisos_del_episodio") or 0) + 1
        # «Razona menos» viene en el relevo (`razona_menos`) o se pregunta a `client.razona_menos`;
        # no se deduce del nombre del modelo.
        menos = r.get("razona_menos")
        if menos is None:
            menos = _cli.razona_menos(str(r.get("de") or ""), str(r.get("a") or ""))
        hasta = self._hasta_cuando_sin_el_elegido(_cli, str(r.get("de") or ""))
        sin_cuota = "cuota" in str(r.get("motivo") or "")
        vuelta = ((f" Vuelvo a él en cuanto tenga cuota{' (' + hasta + ')' if hasta else ''}; lo compruebo cada "
                   f"15 min.") if sin_cuota else " En el turno siguiente vuelvo a probar el que elegiste.")
        aviso = (f"⚠️ {r.get('de')} no está disponible ({r.get('motivo')}): estoy respondiendo con "
                 f"{r.get('a')}" + (", que razona menos. Si algo sale raro, es por esto." if menos else ".")
                 + vuelta)
        self._decir_aviso_de_relevo(aviso)
        # El aviso por WhatsApp lo redacta el modelo; el respaldo usa los datos: modelo caído,
        # sustituto y hasta cuándo. Sin nombres de personas ni correos.
        respaldo = (f"Ahora te contesto con {r.get('a')}, un modelo de reserva: {r.get('de')} "
                    + (f"está sin cuota{' hasta ' + hasta if hasta else ''}" if sin_cuota else "no está disponible")
                    + ("; razona menos, así que si algo sale raro es por esto." if menos else ".")
                    + (" Vuelvo a él en cuanto tenga cuota." if sin_cuota else ""))
        contexto = (f"El modelo con el que piensas normalmente ({r.get('de')}) no está disponible "
                    + (f"porque se quedó sin cuota{' hasta ' + hasta if hasta else ''}" if sin_cuota
                       else "ahora mismo")
                    + f", y estás contestando con un modelo de reserva ({r.get('a')})"
                    + (", que razona menos" if menos else "")
                    + ". El sistema vuelve solo al de siempre en cuanto pueda; él no tiene que hacer nada. Díselo en "
                      "una o dos frases, con los nombres de los modelos tal como están aquí.")
        self._mandar_aviso_por_whatsapp(contexto, respaldo, "Aviso de modelo de reserva")

    @staticmethod
    def _hasta_cuando_sin_el_elegido(_cli, de: str) -> str:
        """Devuelve hasta cuándo el elegido no tiene cuota (hora del usuario), o cadena vacía si no
        se sabe. Solo mira lo apuntado: no hace red.
        """
        try:
            from modulos.antigravity_bridge.oauth_auth import listar_cuentas
            backend = _cli.resolver_nombre_backend(de)[0]
            activa = next((f for f in listar_cuentas() if isinstance(f, dict) and f.get("activa")), None)
            hasta = _cli._hasta_sin_cuota(str((activa or {}).get("id") or ""), activa, backend)[0]
        except Exception:
            return ""
        if not hasta:
            return ""
        import datetime as _dt
        iso = _dt.datetime.fromtimestamp(hasta, _dt.timezone.utc).isoformat()
        cuando = ConversationalLoop._hora_de_vuelta(iso)
        return cuando.replace("a las", "las", 1) if cuando.startswith("a las") else cuando

    def _decir_aviso_de_relevo(self, aviso: str) -> None:
        """Muestra el aviso de relevo en consola y, en el panel, como aviso flotante."""
        console.print(f"[bold yellow]{aviso}[/bold yellow]")
        gui = getattr(self.agent, "gui", None) if getattr(self, "agent", None) else None
        if gui is not None and hasattr(gui, "run_js"):
            import json as _json_aviso
            gui.run_js(f"showToast({_json_aviso.dumps(aviso)}, 'warning');")

    def _avisar_si_se_aparto_una_cuenta(self, recientes: list) -> None:
        """Avisa de que Google pide verificar una cuenta y el asistente sigue con otra.

        Una vez por cuenta y episodio. Solo avisa si otra cuenta contestó después (`contesto`).
        """
        ya = self.__dict__.setdefault("_cuentas_avisadas", set())
        for r in recientes:
            if not isinstance(r, dict) or r.get("tipo") != "cuenta" or not r.get("contesto"):
                continue
            clave = (str(r.get("de") or ""), r.get("episodio"))
            if clave in ya:
                continue
            ya.add(clave)
            sigo = f"sigo con {r.get('a')}" if r.get("a") else "sigo con otra cuenta"
            respaldo = f"Google pide verificar la cuenta {r.get('de')}; {sigo}. Se verifica en Ajustes → Modelos."
            self._decir_aviso_de_relevo("⚠️ " + respaldo)
            self._avisar_por_whatsapp_de_la_cuenta(r, respaldo)

    def _avisar_por_whatsapp_de_la_cuenta(self, r: dict, respaldo: str) -> None:
        """Manda el aviso de cuenta apartada al chat de WhatsApp; un toast del panel no llega allí.

        Lo redacta el modelo (`CanalAdmin.avisar`) o sale `respaldo`. Corre en `_al_fondo`; sin
        bucle asyncio, queda la consola.
        """
        sigue = f"y sigue contestando con {r.get('a')}" if r.get("a") else "y sigue contestando con otra cuenta"
        contexto = (f"Google pide verificar una de las cuentas de Google con las que piensas (la {r.get('de')}): "
                    f"el sistema la ha apartado {sigue}, sin que él tenga que hacer nada para que sigas contestando. "
                    f"Para volver a usarla tiene que verificarla en Ajustes → Modelos (tarjeta del proxy, «Verificar "
                    f"en Google» y luego «Ya la verifiqué: probar ahora»). Díselo en una o dos frases, con la cuenta "
                    f"tal como está escrita aquí (tapada).")
        self._mandar_aviso_por_whatsapp(contexto, respaldo, "Aviso de cuenta por verificar")

    def _mandar_aviso_por_whatsapp(self, contexto: str, respaldo: str, que: str) -> None:
        """Manda un aviso del sistema al chat de WhatsApp: cuenta apartada o modelo de reserva.

        Lo redacta el modelo (`CanalAdmin.avisar`) o sale `respaldo`. Sin bucle asyncio, `gui` o
        WhatsApp no hace nada, sin error.
        """
        gui = getattr(self.agent, "gui", None) if getattr(self, "agent", None) else None
        if gui is None:
            return
        try:
            asyncio.get_running_loop()
            from modulos.whatsapp.avisos import CanalAdmin
        except (RuntimeError, ImportError):
            return
        try:
            self._al_fondo(CanalAdmin(gui).avisar(contexto, respaldo=respaldo), que)
        except Exception as e:
            console.print(f"[dim yellow]El aviso ({que.lower()}) no salió por WhatsApp: {type(e).__name__}[/dim yellow]")

    def _lanzar_entrega(self, data: dict) -> None:
        """Lanza `entregar` (de un turno o de una tarea): único camino de entrega."""
        from core import entrega as _entrega
        _que = data.get("que") or data.get("ruta") or data.get("archivo") or data.get("archivos") or "proyecto"
        _canal = str(data.get("canal") or "auto").strip().lower()
        _gui_e = getattr(self.agent, "gui", None) if self.agent else None
        _bridge_e = getattr(_gui_e, "whatsapp_bridge", None) if _gui_e else None
        _origen_e = dict(getattr(self, "turno_origen", None) or {})
        if _canal == "whatsapp" and not _origen_e.get("chat_id"):
            # Sin chat de origen en WhatsApp, se toma el último chat usado.
            _origen_e = dict(getattr(self, "_ultimo_origen_usuario", None) or _origen_e)
        _quien = _entrega.Entregador(_origen_e, gui=_gui_e, bridge=_bridge_e,
                                     canal=_canal, avisar=_wa_debug)
        self._entrega_al_fondo(_quien, _quien.a_peticion(
            _que, base=self._obtener_directorio_trabajo_activo(),
            nombre=str(data.get("nombre") or "")))

    async def run_step(self, text: str, recursion_level: int = 0, data_previa=None):
        """Envoltorio que cierra el turno de voz en cualquier salida del cuerpo (comandos, errores,
        delegaciones).

        El cierre va aquí y no en cada salida anticipada, donde es fácil olvidarlo.
        """
        self._texto_atlas_del_turno = ""
        # Durante el turno el vigía de la caché queda apartado: no debe competir por el proxy con
        # la petición (ver `renovar`).
        _cache_apartada = None
        try:
            from core import cache_del_prompt as _cache_apartada
            _cache_apartada.empieza("conversational")
        except Exception:
            _cache_apartada = None
        import time as _time_turno
        _t0_turno = _time_turno.time()
        try:
            return await self._run_step(text, recursion_level, data_previa)
        finally:
            try:
                self._avisar_si_hubo_relevo(_t0_turno)
            except Exception:
                pass
            if _cache_apartada is not None:
                try:
                    _cache_apartada.termina("conversational")
                except Exception:
                    pass
            # Vuelve a "conversational" en cualquier salida. Si quedara en otro modo, los turnos
            # siguientes saltarían el córtex, sin memoria de largo plazo.
            self.active_mode = "conversational"
            cerrar = getattr(self, "_cerrar_voz_del_turno", None)
            if cerrar:
                self._cerrar_voz_del_turno = None
                try:
                    # Texto definitivo del turno, venga de la rama que sea.
                    # La red de seguridad lo usa si el streaming no entregó nada.
                    await cerrar(getattr(self, "_texto_atlas_del_turno", ""))
                except Exception:
                    pass
            # Se cierra cuando la voz termina: antes, `algo_impreso` podría seguir en False y el
            # texto saldría dos veces. Ver `_run_step`.
            cerrar_impresion = getattr(self, "_cerrar_impresion_consola_del_turno", None)
            if cerrar_impresion:
                self._cerrar_impresion_consola_del_turno = None
                try:
                    cerrar_impresion(getattr(self, "_texto_atlas_del_turno", ""))
                except Exception:
                    pass

            # Pasa la animación a reposo cuando la respuesta termina de verdad: tras el audio si
            # hay voz. Solo en el turno más externo (`recursion_level == 0`).
            if recursion_level == 0 and self.agent and getattr(self.agent, "gui", None):
                voz = self._voz()
                if not (voz and getattr(voz, "activa", False) and (voz.hablando or getattr(voz, "_audio_pendiente", 0) > 0)):
                    try:
                        self.agent.gui.set_state_signal.emit("idle")
                    except Exception:
                        pass

    async def _run_step(self, text: str, recursion_level: int = 0, data_previa=None):
        if self.agent and getattr(self.agent, "gui", None):
            self.agent.gui.set_state_signal.emit("thinking")
            
        if recursion_level > 3:
            console.print("[bold red]⚠️ Bloqueo de Recursividad:[/bold red] El modelo intentó capturar pantalla demasiadas veces. Abortando bucle para evitar crash.")
            # El corte se avisa también en el chat y en WhatsApp, no solo en la consola;
            # si no, el turno se queda sin nada.
            aviso_corte = ("⚠️ Corté este turno: el mismo paso se repitió demasiadas veces seguidas "
                           "sin llegar a una respuesta.")
            if self.agent and getattr(self.agent, "gui", None):
                try:
                    self.agent.gui.append_chat_signal.emit("atlas", aviso_corte)
                except Exception:
                    pass
            self._voz_del_turno = False  # Lo escribe el sistema: no se lee en voz alta.
            self._reenviar_a_whatsapp_si_corresponde(aviso_corte)
            return

        # Si no se puede pensar (sin cuentas vivas en el proxy), contesta el sistema
        # antes del córtex. Ver `_atender_sin_poder_pensar`.
        if recursion_level == 0 and data_previa is None and await self._atender_sin_poder_pensar(text):
            return

        # El córtex se omite en modo agente, en recursión, con delegación decidida y en charla
        # trivial: no hay memoria que evaluar.
        bypass_mode = (
            (self.active_mode != "conversational")
            or (recursion_level > 0)
            or (data_previa is not None)
            or self._es_charla_conversacional(text)
        )
        # La nota del historial va junto a lo del turno, no en un system aparte: Llama 3.x puede
        # confundirse. La síntesis de una misión no la lleva.
        nota_historial = (
            "NOTA IMPORTANTE: El historial de conversación de arriba es solo contexto. "
            "NO repitas respuestas anteriores ni mezcles temas viejos. "
            "Responde únicamente a la última pregunta del usuario."
        ) if self.memory.compact_history else ""
        # Con la delegación decidida no se arma el prompt: `get_chat_messages` emite memorias y
        # nodos al panel y consume las imágenes pendientes.
        if data_previa is not None:
            messages = []
        else:
            messages = await self.get_chat_messages(text, bypass_cortex=bypass_mode,
                                                    notas_del_turno=nota_historial)
        import time as _time
        _t_inicio = _time.perf_counter()
        self._thinking_session(True)

        gui_chat = getattr(self.agent, "gui", None) if self.agent else None
        bloque_pensar, resp_cb, resp_state, resp_reset = self._prepare_live_streaming(gui_chat)

        voz = self._voz()
        on_empieza_a_sonar, cerrar_impresion_consola = self._preparar_consola_en_vivo()
        if voz and voz.activa:
            await voz.iniciar_turno(on_empieza_a_sonar=on_empieza_a_sonar)
        else:
            # Traza de diagnóstico: si la voz no suena, distingue entre locutor no
            # construido y voz desactivada.
            import logging as _log
            _log.getLogger("AtlasVoz").debug(
                "Voz: turno sin locutor "
                f"(voz={'existe' if voz else 'None'}, activa={getattr(voz, 'activa', None)})"
            )

        # El turno de voz se cierra al final del método, junto con la red de seguridad: el texto
        # definitivo se conoce más abajo, no en un finally.
        async def _cerrar_voz(texto_final: str = ""):
            if not (voz and voz.activa):
                return
            try:
                await voz.asegurar_dicho(texto_final)
                await voz.cerrar_turno()
            except Exception:
                pass
        self._cerrar_voz_del_turno = _cerrar_voz
        # `cerrar_impresion_consola` va tras `_cerrar_voz_del_turno` (`run_step()`): si fuera
        # antes, `algo_impreso` podría ser False y saldría dos veces.
        self._cerrar_impresion_consola_del_turno = cerrar_impresion_consola

        if data_previa is not None:
            # Delegación ya decidida: el modelo pidió varias cosas en el mismo turno.
            # No se le vuelve a consultar; se atiende directamente.
            self._thinking_session(False)
            data = data_previa
            reasoning = ""
            response = {"success": True, "data": data, "raw": ""}
            # La burbuja de pensamiento la abre `_prepare_live_streaming`. Aquí no hay nada
            # que pensar, pero debe cerrarse: si no, queda girando en la interfaz.
            self._finish_thinking_stream(gui_chat, bloque_pensar, response,
                                         seconds=0.0, reasoning="")
        else:
            # El reloj del turno que vino de la cola (no el de un paso anidado):
            # cuándo sale la petición y cuándo llega el primer trozo del modelo.
            _reloj = getattr(self, "_reloj_del_turno", None) if recursion_level == 0 else None
            _cb_pensar = self._make_thinking_chunk_cb(gui_chat, bloque_pensar)
            _cb_respuesta = resp_cb
            if isinstance(_reloj, dict):
                _reloj["pedido"] = _time.monotonic()
                _cb_pensar = _con_marca_del_primer_trozo(_reloj, _cb_pensar)
                _cb_respuesta = _con_marca_del_primer_trozo(_reloj, _cb_respuesta)
            else:
                _reloj = None
            try:
                response = await self._completar_sin_dejar_el_turno_en_blanco(
                    messages,
                    streaming_callback=_cb_pensar,
                    content_streaming_callback=_cb_respuesta,
                    stream_restart_callback=resp_reset,
                )
            except BaseException:
                await _cerrar_voz()
                raise
            finally:
                self._thinking_session(False)
            _elapsed = _time.perf_counter() - _t_inicio
            if _reloj is not None:
                _reloj["fin"] = _time.monotonic()
                _contar_el_reloj_del_turno(_reloj)
                self._reloj_del_turno = None

            reasoning = self._clean_reasoning(response.get("reasoning"))
            from core.config import current_model_supports_reasoning
            if reasoning and current_model_supports_reasoning(role="conversational") and gui_chat:
                console.print(f"[bold blue]Razonamiento de Atlas:[/bold blue]\n[italic dim]{reasoning}[/italic dim]")
            self._finish_thinking_stream(gui_chat, bloque_pensar, response, seconds=_elapsed, reasoning=reasoning)

            origen_wa = getattr(self, "turno_origen", None)
            if origen_wa and origen_wa.get("channel") == "whatsapp":
                try:
                    from modulos.whatsapp import depuracion
                    wa_chat = origen_wa.get("chat_id") or ""
                    usuario = _nombre_del_usuario()
                    depuracion.log_llamada_modelo(
                        wa_chat, usuario, messages[0], messages[1:],
                        text, rol_modelo="conversational"
                    )
                    depuracion.log_respuesta_modelo(
                        wa_chat, usuario, response.get("success", False),
                        response, datos_parseados=response.get("data"),
                        duracion_s=_elapsed
                    )
                except Exception:
                    pass

            if not response["success"]:
                self._handle_api_error(response)
                # Sin cuentas vivas en el proxy (o sin proxy), contesta el sistema por el mismo
                # canal.
                if await self._si_no_pudo_pensar(text, response, recursion_level, gui_chat, resp_state):
                    return
                self._finish_response_stream(gui_chat, resp_state, "")
                return

            data = response["data"]
            # Anota `etiqueta` y `avisar_llamadas` antes de fusionar o partir la lista.
            self._anotar_voz(data, de_el=not str(text).startswith("[EVENTO DEL SISTEMA"))
            if isinstance(data, list) and len(data) > 0 and all(isinstance(x, dict) for x in data):
                first_item = data[0]
                common_agent = first_item.get("agent") or first_item.get("action")

                # No se fusionan delegaciones de equipos distintos; sin destino es la principal
                # («PC primero»): fusionada con la de otro equipo, se iría entera a ese.
                def _destino_de(x):
                    try:
                        from os_agent.remote_dispatch import normalizar_target as _nt
                        crudo = x.get("target") or x.get("destino") or x.get("maquina")
                        t = _nt(crudo) or ""
                        if crudo and not t:
                            # Un target distinto de pc/vps solo separa si nombra un equipo
                            # («proyector»); «auto» o «PC del usuario» no separan. Ver
                            # `_equipo_de_la_delegacion`.
                            from core.node_manager import node_manager as _nm_fus
                            _r_fus = _nm_fus.resolver_dispositivo(crudo)
                            if _r_fus.get("nodo") is not None or _r_fus.get("candidatos"):
                                t = str(crudo).strip().lower()
                    except Exception:
                        t = str(x.get("target") or "").strip().lower()
                    return (t, str(x.get("dispositivo") or "").strip().lower())

                _destinos = {_destino_de(x) for x in data}
                if not any(d[1] or d[0] not in ("", "pc", "vps") for d in _destinos):
                    _destinos -= {("", "")}
                if common_agent and len(_destinos) <= 1 and all((x.get("agent") or x.get("action")) == common_agent for x in data):
                    combined_tasks = []
                    for x in data:
                        t = x.get("task") or x.get("query")
                        if t:
                            combined_tasks.append(t)
                
                    try:
                        max_complexity = max(int(x.get("complexity", 1)) for x in data)
                    except:
                        max_complexity = 2
                
                    has_alto = any(str(x.get("nivel")).lower() == "alto" for x in data)
                    has_medio = any(str(x.get("nivel")).lower() == "medio" for x in data)
                    nivel_val = "Alto" if has_alto else ("Medio" if has_medio else "Bajo")
                
                    mode_val = "fast" if all(str(x.get("mode")).lower() == "fast" for x in data) else "build"

                    # Conserva todos los campos de las delegaciones, sin lista fija de claves,
                    # para no perder campos nuevos: gana el primero que traiga cada uno.
                    fusion = {}
                    for x in data:
                        for k, v in x.items():
                            if k not in fusion and v not in (None, "", [], {}):
                                fusion[k] = v
                    respuestas = []
                    for x in data:
                        r = str(x.get("response") or "").strip()
                        if r and r not in respuestas:
                            respuestas.append(r)
                    fusion.update({
                        "agent": common_agent,
                        "task": " y también, ".join(combined_tasks),
                        "reason": "Consolidación de tareas paralelas: " + " | ".join(x.get("reason", "") for x in data if x.get("reason")),
                        "complexity": max_complexity,
                        "nivel": nivel_val,
                        "mode": mode_val,
                        # Dónde se ejecuta (pc | vps); la fusión lo conserva.
                        "target": next((x.get("target") for x in data if x.get("target")), None),
                        "mcp": next((x.get("mcp") for x in data if x.get("mcp")), None),
                    })
                    if respuestas:
                        fusion["response"] = " ".join(respuestas)
                    _de_todas = []
                    for x in data:
                        _f = x.get("ficheros")
                        _de_todas.extend(y for y in (_f if isinstance(_f, (list, tuple)) else [_f])
                                         if y and y not in _de_todas)
                    if _de_todas:
                        fusion["ficheros"] = _de_todas
                    _envios_de_todas = envios_a_contactos(data)
                    fusion.pop("mensaje_a_contacto", None)
                    if _envios_de_todas:
                        fusion["send_whatsapp"] = (_envios_de_todas if len(_envios_de_todas) > 1
                                                   else _envios_de_todas[0])
                    data = fusion

            # Con agentes distintos no se fusiona: se atienden todas por separado.
            data, self._delegaciones_pendientes = partir_delegaciones(
                data, anotar=lambda hecho: ConversationalLoop._anotar_sistema(self, hecho))

        if not isinstance(data, dict):
            data = {"response": str(data) if data else response.get("raw", "Sin respuesta")}
        # Cada pieza lleva su `etiqueta`, sin heredarla de otra. Si la respuesta suelta se descarta
        # (`partir_delegaciones`), su etiqueta no es del acuse.
        self._voz_del_turno = _etiqueta_de(data)
        agent = data.get("agent")
        command = data.get("command")
        action = data.get("action")
        
        # Unificar la identificación del agente o acción (retrocompatibilidad)
        target_agent = agent or action
        if target_agent:
            ta_lower = str(target_agent).strip().lower().replace("-", "_").replace(" ", "_")
            if ta_lower in ["os_developer", "os_agent", "os", "developer", "os_dev", "agente_3", "agent_3", "3"]:
                target_agent = "os_developer"
            elif ta_lower in ["fast_search", "web_search", "busqueda_rapida", "search", "busqueda", "agente_1", "agent_1", "1"]:
                target_agent = "fast_search"
            elif ta_lower in ["navigate", "navegacion", "browser", "navegador", "agente_2", "agent_2", "2"]:
                target_agent = "navigate"
            elif ta_lower in ["skills_installer", "skill_installer", "install_skill", "skills"]:
                target_agent = "skills_installer"
            elif ta_lower in ["desktop", "escritorio", "desktop_agent", "agente_escritorio", "agente_de_escritorio",
                              "agente_4", "agent_4", "4"]:
                target_agent = "desktop"
            elif target_agent == action and ta_lower in ACCIONES_DE_CONTINUAR + ("new",):
                # `action` indica si la misión continúa o empieza de cero. Sin `agent`, «continue»
                # no es nombre de agente; comandos y destinos web no cambian.
                target_agent = None

        if not target_agent and isinstance(data, dict) and data.get("task"):
            if data.get("complexity") or data.get("nivel") or data.get("mode") in ["fast", "build", "build_with_plan"]:
                target_agent = "os_developer"

        target_command = command or (action if action in [
            "screenshot", "open_url", "ejecutable", "generate_sentinel", "generar_sentinel",
            "vincular_google", "vincular_cuenta_google",
            "limpiar_nodos", "limpiar_dispositivos", "clean_nodes",
            "dispositivo", "nombrar_dispositivo", "equipo",
            "entregar", "enviar_archivo", "send_file",
            "generar_imagen", "generate_image", "imagen", "create_image",
            "crear_agente", "create_agent", "nuevo_agente",
            "activar_agente", "reactivar_agente", "relanzar_agente", "activate_agent",
            "susurrar_agente", "whisper_agent", "hablar_agente",
            "parar_agente", "stop_agent", "detener_agente",
            "equipo_de_agentes", "equipo_agentes", "crear_equipo", "team",
            "programar", "programar_tarea", "recordatorio", "schedule",
            "detener", "detener_tarea", "parar_tarea", "stop_task",
            "contestar_llamada",
            "llamar", "llamar_a", "call",
        ] else None)
        if target_command in ["programar_tarea", "recordatorio", "schedule"]:
            target_command = "programar"
        if target_command in ["llamar_a", "call"]:
            target_command = "llamar"
        if target_command in ["detener_tarea", "parar_tarea", "stop_task"]:
            target_command = "detener"
        if target_command in ["create_agent", "nuevo_agente"]:
            target_command = "crear_agente"
        elif target_command in ["reactivar_agente", "relanzar_agente", "activate_agent"]:
            target_command = "activar_agente"
        elif target_command in ["whisper_agent", "hablar_agente"]:
            target_command = "susurrar_agente"
        elif target_command in ["stop_agent", "detener_agente"]:
            target_command = "parar_agente"
        elif target_command in ["equipo_agentes", "crear_equipo", "team"] or (
                target_command == "equipo" and isinstance(data, dict) and isinstance(data.get("etapas"), list)):
            # `equipo` es alias de `dispositivo`. Solo es un equipo de agentes si trae la lista
            # `etapas`.
            target_command = "equipo_de_agentes"
        elif target_command in ["nombrar_dispositivo", "equipo"]:
            target_command = "dispositivo"
        if target_command in ("crear_agente", "activar_agente") and pide_verificar(data):
            # Con "verificar": true, el agente y luego `verificador` intentan refutarlo
            # (`core/agentes.py::GestorDeAgentes._plan_con_verificacion`).
            data = dict(data, _verificar=target_command)
            target_command = "equipo_de_agentes"
        if not target_command and any(k in data for k in ["generar_imagen", "generate_image", "imagen", "create_image"]):
            target_command = "generar_imagen"
        if target_command in ["generate_image", "imagen", "create_image"]:
            target_command = "generar_imagen"

        # En un recado de llamada solo valen `llamar` (no en `solo_contar`), escribir a esa persona
        # con `_guarda_del_recado`, callar o decir.
        _de_un_recado = (getattr(self, "_recado_del_turno", "") or getattr(self, "_solo_contar_del_turno", False)) \
            and not getattr(self, "_programada_del_turno", "") and isinstance(data, dict)
        if _de_un_recado:
            _vale_l = ("llamar",) if getattr(self, "_recado_del_turno", "") else ()
            # En el aviso final tampoco se escribe a nadie: `send_whatsapp` se quita de la lista,
            # porque la guarda enviaría un segundo aviso falso.
            _vale_r = (_VALE_EN_EL_RECADO if getattr(self, "_recado_del_turno", "")
                       else tuple(k for k in _VALE_EN_EL_RECADO if k not in ("send_whatsapp", "mensaje_a_contacto")))
            _quitado = [str(x) for x in (target_agent, target_command if target_command not in _vale_l else None)
                        if x] + [k for k in ("location_permission_action", "ejecutable", "generate_sentinel",
                                             "generar_sentinel", "sentinel", "generar_imagen", "generate_image",
                                             "imagen", "create_image", "send_whatsapp", "mensaje_a_contacto")
                                 if data.get(k) and k not in _vale_r]
            if _quitado:
                console.print("[yellow]⚠️ [Recado de llamada] En este evento no vale: %s. Se quita.[/yellow]"
                              % ", ".join(dict.fromkeys(_quitado)))
                ConversationalLoop._anotar_sistema(
                    self, "NO se hizo: " + ", ".join(dict.fromkeys(_quitado)) + (
                        " (en el evento de un recado de llamada solo valen `llamar` y escribirle a esa persona, sin "
                        "ficheros)" if _vale_l else " (en el aviso de que el recado terminó solo se le cuenta a él: "
                                                    "ni llamar ni escribir a nadie)"))
            # Las demás piezas de la respuesta también pasan por aquí.
            # `process_conversational` las reparte con este turno aún activo.
            data = {k: v for k, v in data.items()
                    if k in _vale_r + (_VALE_EN_EL_LLAMAR if target_command in _vale_l else ())}
            target_agent = None
            target_command = target_command if target_command in _vale_l else None

        # Una decisión sobre un permiso se atiende antes de repartir por ramas: una negativa llega
        # sin delegación y un «sí» llega junto a ella.
        _accion_permiso = str((data.get("location_permission_action") or "")).lower()
        if _accion_permiso == "grant":
            permissions.grant_permission("location")
        elif _accion_permiso == "deny":
            permissions.deny_permission("location")
            console.print("[dim yellow]🔒 Permiso de ubicación denegado y recordado.[/dim yellow]")
        elif _accion_permiso == "revoke":
            permissions.revoke_permission("location")
            console.print("[dim yellow]🔓 Permiso de ubicación retirado; se volverá a preguntar si hace falta.[/dim yellow]")

        # Un acuse en «response» antes de delegar deja la burbuja en vivo abierta: aquí se cierra
        # con lo transmitido.
        if (target_agent or (target_command and target_command not in ["ejecutable", "generate_sentinel", "generar_sentinel"])) and self.agent and getattr(self.agent, "gui", None):
            self._cerrar_burbuja_en_vivo(self.agent.gui, resp_state, resp_state.get("texto", ""))

        if target_command in ["list_directory", "read_file", "grep", "glob", "execute_command", "edit_file_patch", "apply_patch"]:
            target_agent = "os_developer"
            if not data.get("task"):
                path_str = data.get("path") or data.get("target") or data.get("file") or ""
                if target_command == "list_directory":
                    data["task"] = f"listar todos los archivos y estructura de carpetas dentro del directorio activo {path_str}".strip()
                elif target_command == "read_file":
                    data["task"] = f"leer el contenido del archivo {path_str}".strip()
                elif target_command == "grep":
                    data["task"] = f"buscar patrones usando grep para: {data.get('pattern') or path_str}".strip()
                else:
                    data["task"] = f"ejecutar la acción {target_command} sobre {path_str}".strip()

        # `send_whatsapp` se atiende una vez por turno, antes de las ramas. Guarda: en un evento,
        # nada sale; en una programada, lo pedido al programarla.
        _programada_guarda = getattr(self, "_programada_del_turno", "") or ""
        # En un recado de llamada la guarda es solo esa persona (`_guarda_del_recado`). «Envíale
        # esto y luego llámala» espera a `tras_enviar`.
        _recado_guarda = getattr(self, "_recado_del_turno", "") or ""
        _datos_relevo, _peticion_relevo = data, None
        if _recado_guarda and not _programada_guarda:
            _peticion_relevo, _datos_relevo = ConversationalLoop._guarda_del_recado(self, data, _recado_guarda)
        self._envio_del_turno = None  # Lo asigna `_relevar_a_whatsapp` si sale algo.
        self._relevar_a_whatsapp(
            _datos_relevo, text,
            peticion_del_dueno=(self.programadas.peticion_del_dueno(_programada_guarda) if _programada_guarda
                                else _peticion_relevo if _recado_guarda
                                else "" if (getattr(self, "_es_evento_del_sistema", False)
                                            or str(text).startswith("[EVENTO DEL SISTEMA"))
                                else getattr(self, "_peticion_de_la_mision_incompleta", None)))

        # `en_lugar_de` sustituye a la delegación que nombra; `_delegar_al_fondo` la para antes de
        # lanzar esta. Vacío si no viene; no se hereda.
        self._en_lugar_de_del_turno = (" ".join(str(data.get("en_lugar_de") or "").split())[:200]
                                       if isinstance(data, dict) and target_agent else "")

        if target_agent in ["navigate", "fast_search", "web_search", "scrape", "crawl", "map"]:
            self.active_mode = "navigate" if target_agent == "navigate" else "fast_search"
            # Parámetros estructurados primero, con el texto original de respaldo. `query` cuenta
            # como `task`; se comprueba «fast_search», no «web_search».
            if target_agent == "fast_search" and (data.get("task") or data.get("query")):
                task = data.get("task") or data.get("query")
            elif target_agent == "scrape" and data.get("url"):
                task = f"Extrae el contenido de la URL: {data.get('url')}"
            elif target_agent == "crawl" and data.get("url"):
                limit_str = f" con límite {data.get('limit')}" if data.get("limit") else ""
                task = f"Rastrea el sitio web: {data.get('url')}{limit_str}"
            elif target_agent == "map" and data.get("url"):
                search_str = f" buscando '{data.get('search')}'" if data.get("search") else ""
                task = f"Mapea el sitio web: {data.get('url')}{search_str}"
            elif target_agent == "navigate" and data.get("task"):
                task = data.get("task")
            else:
                task = text

            # El permiso ya se decidió antes de repartir por ramas; aquí solo se sustituye el
            # marcador de ubicación.
            _es_fast_search = target_agent in ["fast_search", "web_search", "scrape", "crawl", "map"]
            _loc_coords = None
            _loc_motivo = ""
            if data.get("needs_location") and "{UBICACION_ACTUAL}" in task:
                if permissions.has_permission("location"):
                    # Ubicación del servicio de Windows, no por IP. Desde el servidor, por el túnel
                    # del Sentinel. El motivo separa equipo apagado de permiso denegado.
                    try:
                        _loc_coords, _loc_motivo = await resolver_posicion()
                    except Exception:
                        _loc_coords, _loc_motivo = None, ""

                if _loc_coords and _es_fast_search:
                    # Las coordenadas van por `SearchModule.user_location`, no en el texto: el
                    # sub-agente lo reformula y podría alterarlas.
                    _loc_text = "la ubicación actual del usuario"
                elif _loc_coords:
                    # navigate escribe el destino en el buscador de Google Maps: ahí las
                    # coordenadas literales son el mejor dato.
                    _loc_text = format_location(_loc_coords)
                elif permissions.has_permission("location"):
                    # Sin coordenadas reales no se usa aproximación ni el último sitio: el
                    # sub-agente pide al usuario su punto de partida, con el motivo.
                    _loc_text = (
                        "[no se pudo comprobar la ubicación real del usuario"
                        + (f": {_loc_motivo}" if _loc_motivo else "")
                        + " -- pide al usuario que indique su dirección o punto de "
                          "partida antes de continuar, y no supongas ninguno]"
                    )
                else:
                    # Si el modelo pide la ubicación sin permiso concedido, no se resuelve nada:
                    # el sub-agente no recibe una posición no autorizada.
                    _loc_text = "[ubicación no autorizada por el usuario]"
                # Si la frase ya empieza por «la ubicación», se quita el artículo que precede al
                # marcador. Con coordenadas o un aviso entre corchetes no se toca.
                if _loc_text.lower().startswith("la ubicaci"):
                    import re as _re
                    task = _re.sub(r"(?i)\bla\s+ubicaci[oó]n\s+(?=\{UBICACION_ACTUAL\})", "", task)
                task = task.replace("{UBICACION_ACTUAL}", _loc_text)

            self._anotar_turno_derivado(text, "Web", f"Activando Navegación Autónoma para: {task}", reasoning)

            modo_desc = "NAVEGACIÓN WEB"
            if target_agent in ["web_search", "fast_search"]:
                modo_desc = "BÚSQUEDA RÁPIDA"
            elif target_agent == "scrape":
                modo_desc = "EXTRACCIÓN RÁPIDA (SCRAPE)"
            elif target_agent == "crawl":
                modo_desc = "RASTREO (CRAWL)"
            elif target_agent == "map":
                modo_desc = "MAPEO DE SITIO (MAP)"

            console.print(Panel(
                f"🚀 [bold magenta]INICIANDO {modo_desc}[/bold magenta]\n"
                f"[white]Tarea a ejecutar:[/white] {task}\n"
                f"[dim]Razón: {data.get('reason', '')}[/dim]", 
                border_style="magenta"
            ))
            gui_mode = "NAVEGACIÓN WEB GRÁFICA" if target_agent == "navigate" else "NAVEGACIÓN WEB"

            # Plan maestro o ejecución directa: el plan lo genera `run_navigation_mode` (vía
            # `requires_plan=req_plan`) si no está en `missions/`.
            mode_req = str(data.get("mode", "")).lower()
            req_plan = data.get("requires_plan", False)
            if mode_req in ["build_with_plan", "plan_and_build", "plan"]:
                req_plan = True
            elif mode_req in ["fast", "fast_search", "build"]:
                req_plan = False

            # Pasa la posición del usuario al buscador solo en esta misión y si la pidió.
            # Se borra al terminar.
            _search_mod = getattr(getattr(self.orchestrator, "controller", None), "search", None)
            if _search_mod is not None and _loc_coords and _es_fast_search:
                _search_mod.user_location = _loc_coords

            # Pasa al navegador la ubicación del usuario con su antigüedad, como contexto:
            # el prompt solo la usa si un campo de la página la pide. Se lee de caché.
            ubicacion_del_usuario = (
                lugar_con_antiguedad() if permissions.has_permission("location") else None
            )
            datos_para_el_navegador = (
                f"- Ubicación: {ubicacion_del_usuario}" if ubicacion_del_usuario else ""
            )

            # Dónde se abre el navegador (`entorno_para_navegacion`). Solo afecta a la navegación
            # gráfica, no a la búsqueda por API.
            target_nav = None
            if not _es_fast_search:
                try:
                    from os_agent.remote_dispatch import normalizar_target
                    target_nav = normalizar_target(
                        data.get("target") or data.get("destino") or data.get("maquina")
                    )
                except Exception:
                    target_nav = None
                # Si el destino es un equipo concreto, se pasa su `node_id` en `target`. Si no
                # está claro o está apagado, no se lanza y el turno vuelve a Atlas.
                _eq_nav, _motivo_nav = self._equipo_de_la_delegacion(data)
                if _motivo_nav:
                    self._anotar_sistema(f"NO se lanzó la navegación: {_motivo_nav}")
                    self._devolver_el_donde_a_atlas("FALTA SABER DÓNDE", _motivo_nav, task)
                    return
                if _eq_nav is not None:
                    target_nav = _eq_nav.node_id
                elif data.get("target") in ("vps", "pc"):
                    # «el servidor» y «mi PC» de `dispositivo` se resuelven en
                    # `_equipo_de_la_delegacion`.
                    target_nav = data["target"]

            # Canal por el que el sub-agente pregunta: Atlas responde si ya lo sabe
            # (core/consulta.py). Se pasa por parámetro para no importar al revés.
            from core.consulta import CanalDeConsulta
            if _es_fast_search:
                # La búsqueda rápida no pregunta: su canal, como siempre.
                canal_de_consulta = CanalDeConsulta(
                    self.api, memoria=self.memory, agente=self.agent, buzon=self.tareas
                )
            else:
                # Las preguntas de la navegación gráfica también salen por WhatsApp y caducan a
                # los 10 min. Al vencer, el navegador lo indica (`SIN_RESPUESTA`).
                canal_de_consulta = CanalDeConsulta(
                    self.api, memoria=self.memory, agente=self.agent, buzon=self.tareas,
                    por_fuera=self._pregunta_por_whatsapp(dict(getattr(self, "turno_origen", None) or {}),
                                                          "de navegación"),
                    plazo=600.0,
                )

            async def _mision_web():
                # Canal de consulta de esta misión. Se crea aquí porque la tarea aún no está
                # registrada al construir la corrutina. Solo para la navegación gráfica.
                _tarea_web = (None if _es_fast_search
                              else self.tareas.carril_ocupado("navegacion_grafica"))
                try:
                    orq_web = (
                        self._fabricar_orquestador_de_busqueda()
                        if _es_fast_search
                        else self.orchestrator
                    ) or self.orchestrator
                    return await orq_web.run_navigation_mode(
                        task,
                        is_fast_search=_es_fast_search,
                        print_response=False,
                        requires_plan=req_plan,
                        datos_del_usuario=datos_para_el_navegador,
                        resolver_consulta=canal_de_consulta.resolver,
                        obtener_susurros=(_tarea_web.tomar_susurros
                                          if _tarea_web else None),
                        target=target_nav,
                    )
                finally:
                    if _search_mod is not None:
                        _search_mod.user_location = None

            nav_tag = "BÚSQUEDA RÁPIDA" if _es_fast_search else "NAVEGACIÓN"

            def _resumir_web(resultado):
                resumen_final, bot_text, _curr_url = resultado
                return resumen_final, bot_text

            await self._delegar_al_fondo(
                carril="busqueda_api" if _es_fast_search else "navegacion_grafica",
                corutina=_mision_web(),
                peticion=text,
                descripcion=task,
                etiqueta=modo_desc,
                action_label=f"RESULTADO DE {nav_tag} EJECUTADA POR ATLAS EN ESTE TURNO",
                category_name="Interacción Web",
                resumir=_resumir_web,
                id_en_gui="",
                respuesta_directa=data.get("response", ""),
                gui_chat=gui_chat,
                resp_state=resp_state,
            )
        elif target_agent == "desktop":
            # Agente de escritorio en carril de fondo: no quita el teclado. Dónde hay ventanas lo
            # decide `donde_hay_escritorio`; en el servidor no hay.
            self.active_mode = "desktop"
            task = data.get("task") or text
            # Anota en el historial lo que pidió el usuario, antes de comprobar si hay PC,
            # para que también la salida sin PC lo conserve.
            self._anotar_turno_derivado(text, "Escritorio", f"Activando el agente de escritorio | Tarea: {task}",
                                        reasoning)
            # Las tareas sin final propio (p. ej. jugar un rato) se limitan por tiempo, que fija
            # Atlas.
            minutos_esc = data.get("minutos")
            target_esc = None
            _eq_esc, _motivo_esc = self._equipo_de_la_delegacion(data)
            if _motivo_esc:
                self._anotar_sistema(f"NO se lanzó el agente de escritorio: {_motivo_esc}")
                self._devolver_el_donde_a_atlas("FALTA SABER DÓNDE", _motivo_esc, task)
                return
            if _eq_esc is not None:
                target_esc = _eq_esc.node_id
            from escritorio.transporte import donde_hay_escritorio
            _modo_esc, _nodo_esc, _motivo_donde = donde_hay_escritorio(target_esc)
            if not _modo_esc:
                self._anotar_sistema(f"NO se lanzó el agente de escritorio: {_motivo_donde}")
                self._devolver_el_donde_a_atlas("NO HAY ESCRITORIO AL QUE LLEGAR", _motivo_donde, task)
                return
            console.print(Panel(
                f"🚀 [bold magenta]INICIANDO AGENTE DE ESCRITORIO[/bold magenta]\n"
                f"[white]Tarea a ejecutar:[/white] {task}\n"
                f"[dim]Razón: {data.get('reason', '')} · {_motivo_donde}[/dim]",
                border_style="magenta"
            ))
            from core.consulta import CanalDeConsulta
            _origen_esc = dict(getattr(self, "turno_origen", None) or {})
            _pregunta_al_telefono = self._pregunta_por_whatsapp(_origen_esc)

            # Las preguntas de la misión caducan a los 10 min, o al tiempo que le quede de sus
            # minutos si es menos (`plazo_para_contestar`).
            _la_mision_esc: dict = {}

            def _plazo_de_la_pregunta() -> float:
                plazo_de_la_mision = getattr(_la_mision_esc.get("agente"), "plazo_para_contestar", None)
                return plazo_de_la_mision() if callable(plazo_de_la_mision) else 600.0

            canal_esc = CanalDeConsulta(self.api, memoria=self.memory, agente=self.agent, buzon=self.tareas,
                                        por_fuera=_pregunta_al_telefono, plazo=_plazo_de_la_pregunta)
            _ubicacion_esc = lugar_con_antiguedad() if permissions.has_permission("location") else None
            _modo_de_permisos = getattr(getattr(self.os_orchestrator, "permissions", None), "mode", None)
            # Lo que emite la misión se firma con el nombre de su tarjeta (`ChatDelAgente`). Un
            # nombre por misión: dos seguidas no se mezclan.
            nombre_esc = "esc-" + format(int(_time.time() * 1000), "x")
            # Se guarda lo que dijo el usuario, tal cual. Los eventos del sistema no cuentan (marca
            # o prefijo «[EVENTO DEL SISTEMA»), y se decide al delegar.
            pedido_esc = (None if (getattr(self, "_es_evento_del_sistema", False)
                                   or str(text).startswith("[EVENTO DEL SISTEMA")) else text)
            # «El documento» o «esto» se resuelven con lo que acaba de llegar por WhatsApp.
            # Si el fichero no trae texto, se espera a que llegue, en segundo plano.
            momento_esc = getattr(self, "_momento", None)
            programada_esc = getattr(self, "_programada_del_turno", "") or ""
            resolucion_esc = None
            if (data.get("ficheros") and (momento_esc or {}).get("canal") == "whatsapp"
                    and ConversationalLoop._ficheros_entrando(self) > 0
                    and ConversationalLoop._hay_algo_generico(self, data.get("ficheros"))):
                _pedidos_esc = data.get("ficheros")

                async def _resolver_ficheros_esc():
                    quedan = await ConversationalLoop._esperar_lo_que_entra(self, momento_esc)
                    return ConversationalLoop._ficheros_para_el_escritorio(
                        self, _pedidos_esc, momento=momento_esc, programada=programada_esc, entrando=quedan)

                resolucion_esc = self._al_fondo(_resolver_ficheros_esc(), "Ficheros para el escritorio")
                ficheros_esc = _pedidos_esc
            else:
                ficheros_esc = self._ficheros_para_el_escritorio(data.get("ficheros"))

            async def _mision_de_escritorio():
                from escritorio.agente import AgenteDeEscritorio
                from core.agentes import ChatDelAgente, anunciar_escritorio
                _tarea_esc = self.tareas.carril_ocupado("escritorio")
                gui_real = getattr(self.agent, "gui", None) if self.agent else None
                gui_esc = ChatDelAgente(gui_real, nombre_esc) if gui_real is not None else None
                if gui_real is not None:
                    # La tarjeta del agente nace al arrancar la misión y sale por la GUI real, que
                    # es su contenedor.
                    anunciar_escritorio(gui_real, nombre_esc, task)
                # Usa el cliente de su rol, «Escritorio de la PC» en Ajustes.
                agente_esc = AgenteDeEscritorio(
                    (getattr(self.agent, "api_desktop", None) if self.agent else None)
                    or getattr(self.orchestrator, "api", None) or self.api,
                    gui=gui_esc)
                if _tarea_esc is not None:
                    # Lo que lleva hecho, para el aviso si él la detiene (`_hecho_y_pendiente`).
                    _tarea_esc.lo_hecho = agente_esc.lo_hecho_hasta_ahora
                    # Por dónde va ahora, para el estado de la tarea («Ahora:» en Tareas en
                    # marcha).
                    _tarea_esc.en_vivo = getattr(agente_esc, "en_vivo", None)
                _la_mision_esc["agente"] = agente_esc
                try:
                    # Dentro del try, para que la tarjeta se cierre aunque la misión se pare
                    # mientras espera los ficheros.
                    ficheros_mision = ficheros_esc
                    if resolucion_esc is not None:
                        try:
                            ficheros_mision = await resolucion_esc
                        except Exception as e:
                            console.print(f"[yellow]⚠️ No pude resolver los ficheros para el escritorio: {e}[/yellow]")
                    return await agente_esc.run(
                        task,
                        target=target_esc,
                        resolver_consulta=canal_esc.resolver,
                        preguntar_al_usuario=canal_esc._preguntar_al_usuario,
                        obtener_susurros=(_tarea_esc.tomar_susurros if _tarea_esc else None),
                        modo_de_permisos=_modo_de_permisos,
                        datos_del_usuario=(f"- Ubicación: {_ubicacion_esc}" if _ubicacion_esc else ""),
                        minutos=minutos_esc,
                        origen=_origen_esc,
                        habilidades=data.get("skills"),
                        # Para un encargo de aspecto: mira el resultado tras cada cambio visible.
                        mirar=data.get("mirar"),
                        # Ficheros del servidor que se llevan a la PC antes de empezar (p. ej. una
                        # foto para el documento). Solo se admiten rutas de archivos/ o workspace/.
                        ficheros=ficheros_mision,
                        # Ventana abierta en la que es el encargo: la misión empieza dentro de
                        # ella, sin gastar un turno en cambiar a ella.
                        ventana=data.get("ventana"),
                        # Si solo quiere ver esa ventana, la misión la fotografía al empezar, sin
                        # turnos del modelo; Atlas la mira al volver.
                        captura=data.get("captura"),
                        pedido=pedido_esc,
                    )
                except asyncio.CancelledError:
                    # Parada antes de que la misión cierre su tarjeta (aún conectando con su PC).
                    # Si ya la cerró, no hace nada.
                    if resolucion_esc is not None and not resolucion_esc.done():
                        resolucion_esc.cancel()
                    agente_esc._cerrar_la_tarjeta("⏹️ La pararon antes de terminar.", 0, estado="parado")
                    raise
                except Exception:
                    agente_esc._cerrar_la_tarjeta("❌ Se cortó por un error.", 0, estado="parado")
                    raise

            await self._delegar_al_fondo(
                carril="escritorio",
                corutina=_mision_de_escritorio(),
                peticion=text,
                descripcion=task,
                etiqueta="ESCRITORIO DE LA PC",
                action_label="RESULTADO DE ESCRITORIO EJECUTADO POR ATLAS EN ESTE TURNO",
                category_name="Escritorio",
                resumir=lambda resultado: (resultado[0], resultado[1]),
                id_en_gui="",
                respuesta_directa=data.get("response", ""),
                gui_chat=gui_chat,
                resp_state=resp_state,
            )
        elif target_agent in ["skills_installer", "skill_installer", "install_skill", "skills"]:
            task = data.get("task", text)
            from modulos.skills_installer import install_skill_command
            import json

            self._anotar_turno_derivado(text, "Skills Installer",
                                        f"Activando Módulo Especializado de Habilidades | Tarea: {task}",
                                        reasoning)

            console.print(Panel(
                f"⚡ [bold cyan]MÓDULO ACTIVO:[/bold cyan] [bold green]SKILLS INSTALLER (Módulo Especializado)[/bold green]\n"
                f"📋 [bold white]Tarea:[/bold white] {task}\n"
                f"💡 [dim]Razón: {data.get('reason', '')}[/dim]",
                title="[bold green]🚀 ACTIVANDO INSTALADOR DE HABILIDADES[/bold green]",
                border_style="cyan"
            ))

            loop = asyncio.get_event_loop()
            # Destino de la habilidad: lo que diga el encargo (`destino`) o, si no, lo decide
            # el modelo. El módulo corre en un hilo: la pregunta cruza a este bucle.
            _destino_hab = str(data.get("destino") or "").strip().lower()

            def _decidir_hab(nombre, descripcion, cuerpo):
                futuro = asyncio.run_coroutine_threadsafe(
                    self._destino_de_una_habilidad(nombre, descripcion, cuerpo), loop)
                return futuro.result(timeout=45)

            def _instalar_hab():
                try:
                    return install_skill_command(task, destino=_destino_hab, decidir=_decidir_hab)
                except TypeError as e:
                    if "unexpected keyword" not in str(e):
                        raise
                    return install_skill_command(task)
            res = await loop.run_in_executor(None, _instalar_hab)

            # Si el módulo directo no trae la habilidad, el turno vuelve a Atlas con el parte.
            # No se escala solo: quien reparte el trabajo es Atlas.
            if res.get("escalar_a_os_agent") and recursion_level < 2:
                console.print(Panel(
                    f"[bold yellow]El módulo directo no pudo traer la habilidad.[/bold yellow]\n"
                    f"[dim]{str(res.get('error', ''))[:500]}[/dim]\n\n"
                    f"[bold cyan]Se le devuelve el turno a Atlas para que decida.[/bold cyan]",
                    title="[bold yellow]↩️ DEVOLVIENDO EL TURNO A ATLAS[/bold yellow]",
                    border_style="yellow"
                ))
                self.memory.compact_history += (
                    f"   [RESULTADO DE LA INSTALACIÓN DE HABILIDAD]: NO se instaló nada.\n"
                    f"   Petición original: {res.get('spec') or task}\n"
                    f"   {res.get('error', '')}\n"
                    f"   La habilidad NO está disponible. Sigue siendo tu turno: decide el "
                    f"siguiente paso.\n\n"
                )
                self.memory.chat_turn += 1
                self.active_mode = "conversational"
                await self.process_conversational(text, recursion_level=recursion_level + 1)
                return

            resumen_final = res.get("resumen_final", res.get("message", ""))
            console.print("[bold green]✅ [ATLAS SKILLS] Módulo de Instalación Finalizado:[/bold green]\n")
            try:
                console.print(resumen_final)
            except Exception:
                try:
                    sys.stdout.write(str(resumen_final).encode('ascii', errors='ignore').decode('ascii') + "\n")
                    sys.stdout.flush()
                except Exception:
                    pass

            if self.agent and getattr(self.agent, "gui", None):
                try:
                    self.agent.gui.run_js(f"showToast({json.dumps(res.get('message', 'Skill procesada'))}, 'success');")
                    self.agent.gui.update_skills_view()
                except Exception:
                    pass

            await self._synthesize_and_respond(
                text=text,
                action_label="RESULTADO DE ACCIÓN EJECUTADA POR ATLAS EN ESTE TURNO",
                resumen_final=resumen_final,
                category_name="Instalación de Skill",
                default_summary=res.get("message", resumen_final),
                # No repetir `send_whatsapp` en la síntesis: el encargo ya lo envió y el contacto
                # lo recibiría dos veces. Vale para agente rechazado y acuse.
                relevar=False,
            )
        elif target_agent in ["os_developer", "os_agent", "os", "developer", "os_dev"]:
            self.active_mode = "os_developer"
            task = data.get("task", text)
            # Complejidad de Atlas: 1 simple, 2 script, 3 proyecto complejo.
            atlas_complexity = data.get("complexity", None)
            # Etiqueta legible que envía Atlas: Bajo, Medio o Alto.
            atlas_nivel = data.get("nivel", None)
            # Modo de ejecución opcional solicitado por el modelo (fast, plan, build)
            mode = data.get("mode", None)
            
            if not atlas_nivel:
                atlas_nivel = {1: "Bajo", 2: "Medio", 3: "Alto"}.get(atlas_complexity, "Desconocido")
            nivel_color = {"Bajo": "green", "Medio": "yellow", "Alto": "red"}.get(atlas_nivel, "white")
            nivel_badge = f"[bold {nivel_color}]{atlas_nivel}[/bold {nivel_color}]"

            self._anotar_turno_derivado(
                text, "OS", f"Activando Agente OS | Nivel: {atlas_nivel} | Modo: {mode or 'AUTO'} | Tarea: {task}",
                reasoning)

            skills = data.get("skills")
            skills_line = ""
            if skills:
                if isinstance(skills, list):
                    skills_str = ", ".join([str(s) for s in skills if s])
                else:
                    skills_str = str(skills)
                if skills_str:
                    skills_line = f"🛠️ [bold cyan]SKILL ACTIVA:[/bold cyan] [bold yellow]{skills_str}[/bold yellow]\n"

            mcp_objetivo = data.get("mcp") or None
            mcp_line = f"🔌 [bold cyan]MCP ACTIVO:[/bold cyan] [bold yellow]{mcp_objetivo}[/bold yellow]\n" if mcp_objetivo else ""

            # Distingue nueva misión de continuación. Va antes que el destino: un
            # «continúa» sin equipo sigue en el de la misión previa, sin preguntar dónde.
            accion_solicitada = str(data.get("action", "new")).lower()
            es_continuacion = (
                accion_solicitada in ACCIONES_DE_CONTINUAR
                or bool(data.get("resume", False))
            )

            def _con_sesion(orq):
                return bool(orq and hasattr(orq, "has_active_session") and orq.has_active_session())

            # Destino: PC del usuario o este servidor (`target`: "pc" | "vps"; `dispositivo`
            # si no es la PC principal). Sin destino claro, no se lanza.
            target_exec = None
            destino_line = ""
            _nodo_destino = None
            _motivo_no_lanzar = ""
            _rotulo_no_lanzar = "FALTA SABER DÓNDE"
            try:
                from os_agent.remote_dispatch import normalizar_target, nodo_online, decidir_nodo_remoto
                from core.node_manager import node_manager as _nm_dest
                # Equipo concreto: `dispositivo`, o un `target` que nombra uno. Se lee antes que
                # `target`: «el servidor» o «mi PC» en `dispositivo` se quedan ahí.
                _eq_pedido, _motivo_eq = self._equipo_de_la_delegacion(data)
                target_exec = normalizar_target(data.get("target") or data.get("destino") or data.get("maquina"))
                if _motivo_eq:
                    _motivo_no_lanzar = _motivo_eq
                elif _eq_pedido is not None:
                    target_exec, _nodo_destino = "pc", _eq_pedido
                elif es_continuacion and target_exec is None:
                    # «Continúa» sin decir dónde retoma la misión más reciente, sea de la principal
                    # o de otro equipo: lo elige `_la_que_retoma_un_continue`.
                    _nid_cont = self._la_que_retoma_un_continue(
                        self._sesiones_de_los_equipos(), self.os_orchestrator)[0]
                    if _nid_cont is not None:
                        _eq_cont = _nm_dest._nodos.get(_nid_cont)
                        if _eq_cont is not None and _eq_cont.online:
                            target_exec, _nodo_destino = "pc", _eq_cont
                        else:
                            _motivo_no_lanzar = ("la misión más reciente es la de «%s», y ese equipo está apagado"
                                                 % (_eq_cont.nombre_visible if _eq_cont is not None
                                                    else _nid_cont))
                # Los equipos en línea se consultan una sola vez por delegación, para que
                # el estado no cambie entre una comprobación y otra.
                _principal = nodo_online()
                _otros_en_linea = _nm_dest.obtener_nodos_online()
                # Un MCP con `cwd` de Windows (ruta con unidad) vive en la PC: el VPS Linux no lo
                # puede arrancar. Sin destino explícito, es la pista definitiva.
                if target_exec is None and mcp_objetivo and not _motivo_no_lanzar:
                    try:
                        from core.mcp_client import mcp_manager
                        _cfg_mcp = (mcp_manager.listar_todos() or {}).get(mcp_objetivo) or {}
                        _cwd_mcp = str(_cfg_mcp.get("cwd") or "")
                        if len(_cwd_mcp) > 1 and _cwd_mcp[1] == ":" and _principal is not None:
                            target_exec = "pc"
                    except Exception:
                        pass
                # Sin destino explícito, la PC va primero. La regla vive en `_destino_por_defecto`.
                _motivo_vps = ""
                if not _motivo_no_lanzar and _nodo_destino is None and target_exec is None \
                        and not (es_continuacion and _con_sesion(self.os_orchestrator)):
                    target_exec, _motivo_vps, _motivo_no_lanzar = self._destino_por_defecto(
                        task, _principal, _otros_en_linea)
                if not _motivo_no_lanzar and _nodo_destino is None:
                    _nodo_destino = decidir_nodo_remoto(target_exec)
                    if target_exec == "pc" and _nodo_destino is None and not es_continuacion:
                        if _otros_en_linea:
                            _motivo_no_lanzar = ("se pidió su PC principal y está apagada, pero hay "
                                                 "otros equipos en línea")
                        else:
                            _rotulo_no_lanzar = "EQUIPO NO CONECTADO"
                            _motivo_no_lanzar = "se pidió su PC y no hay ningún equipo suyo conectado"
                if _motivo_no_lanzar:
                    destino_line = f"🖥️ [bold red]DESTINO: sin decidir — {_motivo_no_lanzar}[/bold red]\n"
                elif target_exec == "pc" and _nodo_destino is None:
                    destino_line = "🖥️ [bold red]DESTINO: PC del usuario — NO CONECTADA[/bold red]\n"
                elif _nodo_destino is not None:
                    destino_line = (f"🖥️ [bold cyan]DESTINO:[/bold cyan] [bold green]«{_nodo_destino.nombre_visible}»"
                                    f"{' (principal)' if _nm_dest.es_principal(_nodo_destino) else ''}[/bold green] "
                                    f"({_nodo_destino.os_info})\n")
                else:
                    destino_line = "🖥️ [bold cyan]DESTINO:[/bold cyan] [bold white]este servidor (VPS)[/bold white]\n"
                    # Si hay una PC conectada y la tarea va al servidor, se dice por qué y cómo
                    # cambiarlo, para que las rutas /root/... no parezcan un error.
                    if _otros_en_linea:
                        destino_line += (
                            "   └─ [dim]tu PC esta conectada, pero esta tarea va al servidor"
                            + (f" porque {_motivo_vps}" if _motivo_vps else "")
                            + ". Si la quieres en tu PC, pidelo asi: 'hazlo en mi PC'.[/dim]\n"
                        )
            except Exception as _e_dest:
                console.print(f"[yellow]⚠️ No se pudo resolver el destino de ejecución: {_e_dest}[/]")

            if _motivo_no_lanzar:
                # No se lanza: una tarea sin destino claro no se delega, para no dejar una
                # tarea fantasma. Se lo cuenta el sistema a Atlas.
                console.print(Panel(
                    f"{destino_line}📋 [bold white]Tarea:[/bold white] {task}\n"
                    f"[bold cyan]No se lanza: se le devuelve a Atlas para que pregunte dónde.[/bold cyan]",
                    title="[bold yellow]↩️ AGENTE OS SIN DESTINO CLARO[/bold yellow]",
                    border_style="yellow"
                ))
                self._anotar_sistema(f"NO se lanzó: {_motivo_no_lanzar}")
                self._devolver_el_donde_a_atlas(_rotulo_no_lanzar, _motivo_no_lanzar, task)
                return

            # Carril y orquestador: la principal y el servidor usan `os_agent`; otro
            # equipo usa su propio carril, para no esperar a las misiones de la principal.
            from core.tareas import carril_del_equipo
            _en_otro_equipo = bool(_nodo_destino is not None and not _nm_dest.es_principal(_nodo_destino))
            carril_os = carril_del_equipo(_nodo_destino.node_id) if _en_otro_equipo else "os_agent"
            orq_os = self._orquestador_del_equipo(_nodo_destino.node_id) if _en_otro_equipo else self.os_orchestrator
            etiqueta_os = f"Agente OS en «{_nodo_destino.nombre_visible}»" if _en_otro_equipo else "Agente OS"
            node_id_os = _nodo_destino.node_id if _nodo_destino is not None else None

            tiene_sesion = _con_sesion(orq_os)
            if es_continuacion and not tiene_sesion:
                es_continuacion = False

            tipo_sesion_str = "[bold green]🔄 CONTINUACIÓN (REANUDAR HISTORIAL)[/bold green]" if es_continuacion else "[bold cyan]✨ NUEVA MISIÓN (INICIO LIMPIO)[/bold cyan]"

            console.print(Panel(
                f"🤖 [bold cyan]AGENTE ACTIVO:[/bold cyan] [bold green]OS DEVELOPER (Agente 3)[/bold green]\n"
                f"📌 [bold white]TIPO DE ACCIÓN:[/bold white] {tipo_sesion_str}\n"
                f"📊 [bold yellow]MODO SOLICITADO:[/bold yellow] [bold magenta]{(mode or 'AUTO').upper()}[/bold magenta]\n"
                f"{skills_line}"
                f"{mcp_line}"
                f"{destino_line}"
                f"📋 [bold white]Tarea:[/bold white] {task}\n"
                f"💡 [dim]Razón: {data.get('reason', '')}[/dim]\n"
                f"⚡ [bold white]Complejidad:[/bold white] {nivel_badge}",
                title="[bold green]🚀 ACTIVANDO AGENTE DE SISTEMA OPERATIVO[/bold green]",
                border_style="green"
            ))
            # El agente OS Developer recibe la tarea directamente, sin historial en archivo
            # temporal.
            pass

            skills = data.get("skills")
            # El origen de la petición viaja en el punto de control: si Atlas se reinicia
            # con la misión a medias, el aviso sale por ahí.
            _origen_os = dict(getattr(self, "turno_origen", None) or {}) or None

            async def _mision_os():
                # La propia tarea es el canal de los susurros de Atlas. `tareas.lanzar` la registra
                # antes de ejecutar esta corrutina.
                tarea_propia = self.tareas.carril_ocupado(carril_os)
                tarea_con_docs = task
                try:
                    from core.documentos import obtener_documentos_recientes, obtener_imagenes_recientes
                    # Se ofrecen también las imágenes recientes: una foto puede ser el origen de
                    # «pásame esto a Word». La misión copia solo lo que pasa el filtro.
                    docs_recientes = (obtener_documentos_recientes(max_edad_segundos=7200)
                                      + obtener_imagenes_recientes(max_edad_segundos=7200))
                    ofrecidos = self.__dict__.setdefault("_documentos_ofrecidos", set())
                    # Se identifica por ruta, no por nombre: una versión nueva se llama igual que
                    # la ya ofrecida y, si la tarea no la nombra, no llegaría a la misión.
                    docs_recientes = [d for d in docs_recientes
                                      if os.path.splitext(str(d.get("nombre") or ""))[0].lower() in task.lower()
                                      or str(d.get("ruta_original") or d.get("nombre") or "") not in ofrecidos]
                    ofrecidos.update(str(d.get("ruta_original") or d.get("nombre") or "") for d in docs_recientes)
                    if docs_recientes:
                        nombres_docs = [d["nombre"] for d in docs_recientes]
                        # Los documentos que nombra la tarea van primero: con varios recibidos, el
                        # agente tomaba el primero de la lista.
                        nombres_docs.sort(key=lambda n: os.path.splitext(n)[0].lower() not in task.lower())
                        if target_exec == "pc":
                            # En una misión remota los documentos siguen en el servidor: no se debe
                            # prometer que estén en la PC, o el agente los buscaría allí.
                            tarea_con_docs = (
                                f"{task}\n\n[Documentos de trabajo disponibles en el SERVIDOR, no en la PC]: "
                                f"{', '.join(nombres_docs)}. Esta misión corre en la PC del usuario; si necesitas su contenido allí, "
                                f"pídelo en el resultado o trabájalo en una misión en el servidor."
                            )
                        else:
                            tarea_con_docs = (
                                f"{task}\n\n[Documentos de trabajo disponibles en el sistema]: "
                                f"{', '.join(nombres_docs)}. Se copiarán automáticamente a tu espacio de trabajo al llamar a create_workspace. "
                                f"Si hay que cambiarlos o hacer otro a partir de ellos, se abren con abrir_documento y se "
                                f"editan con editar_documento (Sección 7): no se reescriben desde su texto."
                            )
                except Exception:
                    pass
                orq_os.origen_del_encargo = _origen_os
                try:
                    return await orq_os.run_os_developer_mode(
                        tarea_con_docs,
                        # Se decide por el texto y no por la bandera del turno: una misión en cola
                        # arranca en el turno de otro.
                        peticion_literal=("" if str(text).lstrip().startswith("[EVENTO") else text),
                        atlas_complexity=atlas_complexity,
                        atlas_nivel=atlas_nivel,
                        mode=mode,
                        skills=skills,
                        gui=getattr(self.agent, "gui", None),
                        obtener_susurros=(tarea_propia.tomar_susurros if tarea_propia else None),
                        # La misión no lee la cola de entrada: marca que espera respuesta y este
                        # bucle, único lector, se la entrega. Mismo camino que `core/consulta.py`.
                        buzon=self.tareas,
                        mcp_objetivo=mcp_objetivo,
                        resume=es_continuacion,
                        target=target_exec,
                        # El destino se resuelve aquí: si la misión espera en cola y cambia la
                        # principal, sigue yendo al equipo pedido.
                        node_id=node_id_os,
                    )
                finally:
                    # Pone a cero el contexto del Agente OS siempre, también si hay error.
                    # Si quedara encendido, la interfaz mostraría una misión que ya no existe.
                    if self.agent and getattr(self.agent, "gui", None):
                        try:
                            if hasattr(self.agent.gui, "update_os_context_signal"):
                                self.agent.gui.update_os_context_signal.emit(0, 0)
                        except Exception:
                            pass

            await self._delegar_al_fondo(
                carril=carril_os,
                corutina=_mision_os(),
                peticion=text,
                descripcion=task,
                etiqueta=etiqueta_os,
                action_label="RESULTADO DE DESARROLLO EJECUTADO POR ATLAS EN ESTE TURNO",
                category_name="OS Developer",
                resumir=lambda r: (r[0], r[1]),
                id_en_gui="",
                respuesta_directa=data.get("response", ""),
                gui_chat=gui_chat,
                resp_state=resp_state,
            )
        elif target_command == "screenshot":
            mode = data.get("mode", "browser")
            reason = data.get("reason", "inspección visual")
            console.print(f"[bold cyan]📸 Modo Visión Rápida ({mode}):[/bold cyan] [dim]{reason}[/dim]")
            
            image_b64 = ""
            fallo_captura = ""
            try:
                if mode == "desktop":
                    from utils.vision import take_desktop_screenshot
                    image_b64 = take_desktop_screenshot()
                else:
                    # Una página cerrada cuenta como no tener página, igual que en `open_url`.
                    if not self.orchestrator.controller.page or self.orchestrator.controller.page.is_closed():
                        await self.orchestrator.controller.start()

                    from browser.watchdogs import ScreenshotWatchdog
                    watchdog = next((w for w in self.orchestrator.controller.watchdogs if isinstance(w, ScreenshotWatchdog)), None)

                    import base64
                    if watchdog:
                        screenshot_bytes = await watchdog.take_screenshot()
                        if screenshot_bytes:
                            image_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
                    else:
                        screenshot_bytes = await self.orchestrator.controller.page.screenshot(type="png")
                        image_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
            except Exception as e_captura:
                fallo_captura = f"{type(e_captura).__name__}: {e_captura}"

            if image_b64:
                self.orchestrator.controller.last_screenshot = image_b64
                console.print("[green]✅ Captura obtenida. Analizando en el siguiente turno...[/green]")
                await self.process_conversational(text, recursion_level=recursion_level + 1)
            else:
                # No relanzar el turno si la captura falla: repetiría la petición hasta el tope de
                # recursión y reenviaría `send_whatsapp`.
                console.print("[bold red]❌ Falló la captura de pantalla.[/bold red]"
                              + (f" [dim]{fallo_captura}[/dim]" if fallo_captura else ""))
                self._anotar_turno_derivado(text, "Captura", f"Capturando la pantalla ({mode}): {reason}",
                                            reasoning)
                await self._synthesize_and_respond(
                    text=text,
                    action_label="RESULTADO DE LA CAPTURA DE PANTALLA",
                    resumen_final=(f"La captura de pantalla ({mode}) falló: "
                                   f"{fallo_captura or 'no devolvió ninguna imagen'}. No hay imagen que "
                                   f"mirar en este turno: explícale al usuario con naturalidad lo ocurrido."),
                    category_name="Captura de pantalla",
                    default_summary="No pude capturar la pantalla.",
                    relevar=False,
                )
        elif target_command == "open_url":
            # Abre una página concreta en el navegador visible, en un solo paso.
            # No usa el sub-agente `navigate`: no hay nada que decidir y sería lento.
            url_destino = str(data.get("url") or "").strip()
            if not url_destino.startswith(("http://", "https://")):
                bot_text = "No pude abrir esa página: la dirección no es válida."
                console.print(f"[bold red]❌ open_url con URL inválida: {url_destino!r}[/bold red]")
            else:
                from browser.commands.navigation import navigate
                from browser.map_view import url_de_vista_limpia
                controller = self.orchestrator.controller
                try:
                    if not controller.page or controller.page.is_closed():
                        await controller.start()
                    # Mapa limpio solo con el navegador local (vista `file://`); con uno remoto se
                    # abre la URL real. Decidir tras `start()`, que fija `modo`.
                    vista_limpia = (None if controller.modo == "remoto"
                                    else url_de_vista_limpia(url_destino))
                    url_abierta = vista_limpia or url_destino
                    resultado_nav = await navigate(controller, url_abierta)
                    # Los fallos de `navigate` vienen en prosa. El éxito es `' completada.` con la
                    # comilla de cierre: sin ella, una URL con ese texto daría falso éxito.
                    _texto_nav = str(resultado_nav or "").lstrip()
                    _fallo_nav = ("' completada." not in _texto_nav
                                  or _texto_nav.startswith(("❌", "⚠️", "🛑")))
                    if _fallo_nav:
                        console.print(f"[bold red]❌ No se pudo abrir:[/bold red] {url_abierta}"
                                      f" [dim]{_texto_nav[:200]}[/dim]")
                    else:
                        console.print(f"[green]🌐 Abierto en el navegador:[/green] {url_abierta}")
                    bot_text = (
                        "No conseguí abrir esa página en el navegador."
                        if _fallo_nav else
                        "Listo, ya lo tienes abierto en el navegador."
                    )
                except Exception as e_open:
                    console.print(f"[bold red]❌ Error abriendo el navegador: {e_open}[/bold red]")
                    bot_text = "No conseguí abrir el navegador para mostrarte esa página."

            self.memory.compact_history += (
                f"[{self.memory.chat_turn} Turno (Chat)]\n"
                f"USER: {self._para_el_historial(text)}\n"
                f"ASSISTANT: {bot_text}\n\n"
            )
            self.memory.chat_turn += 1
            # `bot_text` es un aviso fijo, sin streaming.
            # Cerrar la impresión tras `_cerrar_voz_del_turno`, que dispara el audio: no antes.
            self._voz_del_turno = False  # Por WhatsApp el texto sale escrito, no en voz.
            if self.agent and getattr(self.agent, "gui", None):
                gui = self.agent.gui
                if not self._finish_response_stream(gui, resp_state, bot_text):
                    gui.append_chat_signal.emit("atlas", bot_text)
            await self._cerrar_voz_del_turno(bot_text)
            self._cerrar_voz_del_turno = None
            cerrar_impresion_consola(bot_text)
            # Ya se llamó a mano, con el turno de voz cerrado. Si el wrapper de `run_step()` la
            # llamara otra vez, el texto saldría impreso dos veces.
            self._cerrar_impresion_consola_del_turno = None
        elif target_command == "generar_imagen":
            titulo = (
                data.get("titulo")
                or data.get("title")
                or "Imagen generada"
            ).strip()

            prompt_img = (
                data.get("prompt")
                or data.get("descripcion")
                or data.get("description")
                or data.get("task")
                or (data.get("generar_imagen") if isinstance(data.get("generar_imagen"), str) else None)
                or (data.get("imagen") if isinstance(data.get("imagen"), str) else None)
                or text
            ).strip()

            _origen_turno = getattr(self, "turno_origen", None)
            _chat_id_wa = _origen_turno.get("chat_id") if (_origen_turno and _origen_turno.get("channel") == "whatsapp") else None

            # Foto de referencia: la de `usar_foto` o, si no hay, solo una recibida hace menos
            # de 15 minutos. Su canal solo se usa si es la elegida.
            import time as _t
            _ref = foto_de_referencia(data, getattr(self, "_ultima_imagen_recibida", None), _t.time())
            _ruta_imagen_base, _img_base_b64, _img_base_mime = _ref["ruta"], _ref["b64"], _ref["mime"]
            _cuando = None
            if _ref["descartada_hace"] is not None:
                _hace = _ref["descartada_hace"]
                _cuando = f"hace {int(_hace // 60)} min" if _hace >= 0 else "a una hora que no se sabe"
                console.print(f"[dim][Imagen] La última foto recibida llegó {_cuando} y Atlas no dijo que la imagen "
                              f"saliera de ella (`usar_foto`): se hace sin foto.[/dim]")
            if _ref["contradice"]:
                console.print("[dim][Imagen] Atlas puso `usar_foto: false` pero nombró una imagen en el comando: se usa "
                              "esa imagen.[/dim]")
            _orig_img = _ref["origen"] if isinstance(_ref["origen"], dict) else {}
            if not _chat_id_wa and _orig_img.get("channel") == "whatsapp":
                _chat_id_wa = _orig_img.get("chat_id")

            async def _mision_generar_imagen():
                if _ref["falta"]:
                    # Si se pidió partir de una foto del usuario y no hay ninguna,
                    # se lanza error en lugar de generar una imagen cualquiera.
                    raise RuntimeError(
                        f"No fue posible generar la imagen '{titulo}': tenía que salir de una foto suya y desde que "
                        "Atlas arrancó no ha llegado ninguna; hay que pedirle que la mande otra vez.")
                from core.image_service import generar_imagen_universal
                _gui_act = getattr(self.agent, "gui", None) if self.agent else None

                res = await generar_imagen_universal(
                    prompt=prompt_img,
                    titulo=titulo,
                    ruta_imagen_base=_ruta_imagen_base,
                    imagen_base_b64=_img_base_b64,
                    imagen_base_mime=_img_base_mime,
                    gui=_gui_act,
                    chat_id_wa=_chat_id_wa,
                    origen="conversational"
                )

                if not res.exito:
                    # Un fallo se lanza como excepción: llega como `tarea.error`.
                    # La tarjeta queda en error y el aviso lo cuenta como fallo.
                    raise RuntimeError(f"No fue posible generar la imagen '{titulo}': {res.error}")
                _resumen = res.resumen_conversacional
                if _cuando:
                    # Si la foto se descartó por vieja, el resumen lo dice: la imagen no es su
                    # versión retocada. En la síntesis solo se entrega, no se lanza otra.
                    _resumen = (f"{_resumen}\n\nEsta imagen se hizo sin ninguna foto suya: la última que mandó llegó "
                                f"{_cuando} y el pedido no traía `usar_foto`. Si lo que pidió era retocar esa foto, esta "
                                "imagen no lo es: hay que decírselo y ofrecerle rehacerla; si dice que sí, en ese turno "
                                "va `usar_foto: true`.")
                # Si era para WhatsApp y no salió, la imagen no figura como entregada.
                if getattr(res, "whatsapp", None) is False:
                    return (_resumen,
                            f"Imagen '{titulo}' generada; no salió por WhatsApp, está en el panel.")
                return _resumen, f"Imagen '{titulo}' generada y entregada."

            # El turno se anota como el de cualquier delegación,
            # con la petición del usuario y el encargo, para que la nota del día lo recoja.
            self._anotar_turno_derivado(
                text, "Imagen", f"Activando Generador de Imágenes | Título: {titulo} | Prompt: {prompt_img}",
                reasoning)

            await self._delegar_al_fondo(
                carril="generacion_imagen",
                corutina=_mision_generar_imagen(),
                peticion=text,
                descripcion=f"Generar imagen de {titulo}",
                etiqueta="Generador de Imágenes",
                # Rótulo neutro: sirve igual para un éxito que para un fallo.
                action_label="RESULTADO DEL GENERADOR DE IMÁGENES",
                category_name="Generador de Imágenes",
                resumir=lambda r: (r[0], r[1]),
                id_en_gui="",
                respuesta_directa=data.get("response", ""),
                gui_chat=gui_chat,
                resp_state=resp_state,
            )
        elif target_command in ("crear_agente", "activar_agente"):
            # Crea o activa un agente en ejecución: al crear, trae el manifiesto completo; al
            # activar, nombre y encargo nuevo, lo demás viene del cuaderno.
            import time as _t_ag
            if target_command == "activar_agente":
                manifiesto, orq_agente, motivo = self.agentes.preparar_activacion(
                    data, decidir_destino=self._destino_de_un_agente)
            else:
                manifiesto, orq_agente, motivo = self.agentes.preparar(
                    data, decidir_destino=self._destino_de_un_agente)
            es_activacion = (target_command == "activar_agente")
            if manifiesto is None:
                console.print(f"[bold yellow]🤖 [Agentes][/bold yellow] "
                              + (f"No se pudo activar el agente: {motivo}" if es_activacion
                                 else f"No se creó el agente: {motivo}"))
                # Si el sistema rechaza el agente, el motivo va a la síntesis del asistente, que
                # informa al usuario o corrige el manifiesto.
                await self._synthesize_and_respond(
                    text=text,
                    action_label="INTENTO DE CREAR UN AGENTE: EL SISTEMA LO RECHAZÓ",
                    resumen_final=(f"No se creó el agente: {motivo}. No hay nada corriendo. "
                                   "Si el usuario lo quiere, corrige el manifiesto y emite "
                                   "`crear_agente` otra vez en tu próximo turno."),
                    category_name="Agentes",
                    default_summary=f"No pude crear ese agente: {motivo}.",
                    # Sin resultado no hay nada nuevo que enviar.
                    # El send_whatsapp del turno ya salió antes de las ramas.
                    relevar=False,
                )
            else:
                self._anotar_turno_derivado(
                    text, "Agente",
                    f"{'Activando al agente' if es_activacion else 'Creando agente'} "
                    f"«{manifiesto.nombre}» ({manifiesto.rol}) | "
                    f"Comandos: {', '.join(manifiesto.comandos)} | Turnos: {manifiesto.turnos} | "
                    f"Casa: agentes/{manifiesto.nombre} | Encargo: {manifiesto.encargo}")
                console.print(Panel(
                    f"🤖 [bold cyan]AGENTE:[/bold cyan] [bold green]{manifiesto.nombre}[/bold green] ({manifiesto.rol})\n"
                    f"📝 [bold white]Hace:[/bold white] {manifiesto.descripcion}\n"
                    f"🧰 [bold white]Comandos:[/bold white] {', '.join(manifiesto.comandos)}\n"
                    f"⏱️ [bold white]Turnos:[/bold white] {manifiesto.turnos}  ·  parte cada {manifiesto.reporta_cada}\n"
                    f"🗂️ [bold white]Ficha:[/bold white] agentes/{manifiesto.nombre}/{manifiesto.nombre}.md\n"
                    f"📂 [bold white]Trabaja en:[/bold white] {('PC del usuario (~/.atlas/workspace/' + manifiesto.nombre + ')') if manifiesto.target == 'pc' else ('agentes/' + manifiesto.nombre + '/trabajo (servidor VPS)')}\n"
                    f"📋 [bold white]Encargo:[/bold white] {manifiesto.encargo}",
                    title=(f"[bold green]🔄 ACTIVANDO A «{manifiesto.nombre.upper()}», UN AGENTE QUE YA EXISTÍA[/bold green]"
                           if es_activacion else
                           "[bold green]🚀 CREANDO UN AGENTE DE ATLAS[/bold green]"),
                    border_style="green",
                ))
                id_tarjeta = f"agente-{manifiesto.nombre}-{int(_t_ag.time())}"
                _gui_ag = getattr(self.agent, "gui", None) if self.agent else None
                # La tarjeta la abre `_delegar_al_fondo` con este mismo id.
                # Abrirla también aquí daría dos `start_task` para una sola tarjeta.

                async def _mision_del_agente(m=manifiesto, orq=orq_agente):
                    # La propia tarea, ya registrada por `tareas.lanzar`, recibe los recados que el
                    # asistente decida susurrar. Igual que en `_mision_os`.
                    tarea_propia = self.tareas.carril_ocupado(m.carril)
                    try:
                        return await orq.run_os_developer_mode(
                            m.encargo,
                            gui=_gui_ag,
                            obtener_susurros=(tarea_propia.tomar_susurros if tarea_propia else None),
                            buzon=self.tareas,
                            target=m.target,
                            manifiesto=m,
                        )
                    finally:
                        if _gui_ag:
                            try:
                                if hasattr(_gui_ag, "update_os_context_signal"):
                                    _gui_ag.update_os_context_signal.emit(0, 0)
                            except Exception:
                                pass

                await self._delegar_al_fondo(
                    carril=manifiesto.carril,
                    # Tiene plaza propia en el carril: si está lleno, la petición espera y no se
                    # rechaza.
                    corutina=self.agentes.mision_de_agente(manifiesto, orq_agente, _mision_del_agente()),
                    peticion=text,
                    descripcion=f"{manifiesto.nombre} ({manifiesto.rol}): {manifiesto.encargo}",
                    etiqueta=f"Agente «{manifiesto.nombre}»",
                    action_label=f"PARTE FINAL DE TU AGENTE «{manifiesto.nombre.upper()}»",
                    category_name="Agentes",
                    resumir=lambda r: (r[0], r[1]),
                    id_en_gui=id_tarjeta,
                    respuesta_directa=data.get("response", ""),
                    gui_chat=gui_chat,
                    resp_state=resp_state,
                )
                self.agentes.registrar(manifiesto, orq_agente, self.tareas.carril_ocupado(manifiesto.carril))
        elif target_command == "equipo_de_agentes":
            # Equipo de agentes: un plan en JSON, varias instancias y un solo cierre.
            # Corre en el carril `agente:<equipo>`; un plan inválido devuelve su motivo.
            equipo_ag, motivo_eq = self.agentes.preparar_equipo(
                data, decidir_destino=self._destino_de_un_agente)
            if equipo_ag is None:
                console.print("[bold yellow]🤖 [Agentes][/bold yellow] No se lanzó el equipo: "
                              + str(motivo_eq).replace("[", "\\["))
                await self._synthesize_and_respond(
                    text=text,
                    action_label="EQUIPO DE AGENTES NO LANZADO: EL SISTEMA RECHAZÓ EL PLAN",
                    resumen_final=(f"No se lanzó el equipo: {motivo_eq}. No hay nada corriendo. "
                                   "Si el usuario lo quiere, corrige el plan y emite "
                                   "`equipo_de_agentes` otra vez en tu próximo turno."),
                    category_name="Agentes",
                    default_summary=f"No pude lanzar ese equipo: {motivo_eq}.",
                    # Sin resultado no hay nada nuevo que mandarle a nadie.
                    relevar=False,
                )
            else:
                _n_inst_eq, _n_turnos_eq = equipo_ag.coste()
                self.memory.compact_history += (
                    f"[{self.memory.chat_turn} Turno (Chat -> Equipo de agentes)]\n"
                    f"USER: {self._para_el_historial(text)}\n"
                    f"ASSISTANT:\n"
                    f"   [SISTEMA]: Lanzando el equipo «{equipo_ag.nombre}» | "
                    f"Plan: {equipo_ag.plan_en_una_linea()} | Instancias: {_n_inst_eq} | "
                    f"Turnos como mucho: {_n_turnos_eq} | Casa: agentes/{equipo_ag.nombre} | "
                    f"Objetivo: {equipo_ag.objetivo}\n\n"
                )
                self.memory.chat_turn += 1
                console.print(Panel(
                    equipo_ag.para_consola(),
                    title="[bold green]🚀 LANZANDO UN EQUIPO DE AGENTES DE ATLAS[/bold green]",
                    border_style="green",
                ))
                await self._delegar_al_fondo(
                    carril=equipo_ag.carril,
                    corutina=self.agentes.correr_equipo(
                        equipo_ag, gui=(getattr(self.agent, "gui", None) if self.agent else None)),
                    peticion=text,
                    descripcion=(f"equipo {equipo_ag.nombre} ({equipo_ag.plan_en_una_linea()}): "
                                 f"{equipo_ag.objetivo}"),
                    etiqueta=f"Equipo «{equipo_ag.nombre}»",
                    action_label=f"PARTE FINAL DE TU EQUIPO «{equipo_ag.nombre.upper()}»",
                    category_name="Agentes",
                    resumir=lambda r: (r[0], r[1]),
                    id_en_gui=equipo_ag.id_de_tarjeta,
                    respuesta_directa=data.get("response", ""),
                    gui_chat=gui_chat,
                    resp_state=resp_state,
                )
                self.agentes.registrar_equipo(equipo_ag, self.tareas.carril_ocupado(equipo_ag.carril))
        else:
            # Guarda lo que respondió el modelo, antes de que un comando lo cambie o le añada algo.
            _suyo = data.get("response") or data.get("text")
            # Recado no enviado (p. ej. `contestar_llamada` sobre una llamada que ya no suena):
            # va al historial del turno, sin enviarse.
            _recado_sin_mandar = ""

            # Cada turno conversacional se reenvía al Agente OS sin adivinar a cuál de sus
            # mensajes va. Solo `_escuchar()` lee `gui.input_queue`.

            # Un evento del sistema (parte de un agente, conexión del sentinel, etc.)
            # no se susurra nunca a una tarea activa: no es una directiva del usuario.
            if not getattr(self, "_es_evento_del_sistema", False) and not str(text).startswith("[EVENTO DEL SISTEMA"):
                # Un recado que nombra un equipo («en el proyector pon la 3») va a la misión de ese
                # equipo; la respuesta a «¿dónde?» no es recado, es para Atlas.
                _es_donde = self._es_respuesta_del_donde(text)
                _carriles_eq = []
                _nombrados = []
                _tambien_la_principal = True
                # Con la nota de Atlas también pasa un mensaje corto («eso no»): ella dice a qué se refiere.
                _recado, _nota_rec = self._recado_para_la_mision(text, data)
                _es_charla_rec = self._es_charla_conversacional(text) and not _nota_rec
                if not _es_donde and not _es_charla_rec:
                    try:
                        from core.node_manager import node_manager as _nm_sus
                        from core.tareas import carril_del_equipo
                        _nombrados = _nm_sus.equipos_nombrados(text)
                        _carriles_eq = [carril_del_equipo(n.node_id) for n in _nombrados
                                        if self.tareas.carril_ocupado(carril_del_equipo(n.node_id))]
                        _tambien_la_principal = not _carriles_eq or any(
                            _nm_sus.es_principal(n) for n in _nombrados)
                    except Exception:
                        _carriles_eq, _tambien_la_principal = [], True
                for _carril in ("os_agent", "navegacion_grafica", "escritorio"):
                    if _es_donde:
                        break
                    if _carril == "os_agent" and (_es_charla_rec or not _tambien_la_principal):
                        # El usuario está charlando con Atlas, no con el Agente OS
                        continue
                    self.tareas.susurrar(_carril, _recado)
                for _carril_eq in _carriles_eq:
                    self.tareas.susurrar(_carril_eq, _recado)
                # Sin nombrar equipo y con una única misión viva en otro equipo, el recado va a
                # esa misión. Con varias no se adivina: se pregunta.
                if not _es_donde and not _carriles_eq and not _nombrados and not _es_charla_rec \
                        and self.tareas.carril_ocupado("os_agent") is None:
                    _otros_eq = self.tareas.carriles_de_equipo_ocupados()
                    if len(_otros_eq) == 1:
                        self.tareas.susurrar(_otros_eq[0], _recado)
                    elif _otros_eq:
                        console.print("[bold yellow]💬 Recado sin equipo con varias misiones en marcha: no se "
                                      "le pasa a ninguna.[/bold yellow]")
                        from core.tunnel_server import _encolar_evento_del_sistema
                        _encolar_evento_del_sistema(
                            "recado_sin_destino",
                            f"[EVENTO DEL SISTEMA: RECADO SIN DESTINO]\nEl usuario escribió «{str(text)[:300]}» y hay varias "
                            "misiones en marcha en equipos distintos: a ninguna le llegó, porque no nombra el equipo. "
                            "Pregúntale en una frase a cuál se refiere. Si ya se lo preguntaste, no digas nada: "
                            '{"callar": true}.')

            # `send_whatsapp` no se atiende aquí: sale antes de las ramas, para todas.
            # Ver `_relevar_a_whatsapp`.

            # Entrega pedida por Atlas: indica qué enviar y, si quiere, por dónde. El
            # sistema comprime, elige el canal y deja el enlace. Ver core/entrega.py.
            if target_command in ["entregar", "enviar_archivo", "send_file"]:
                self._lanzar_entrega(data)
                if isinstance(data, dict) and not (data.get("response") or data.get("text")):
                    data["response"] = "Te lo preparo y te lo paso en un momento."

            # Quita de la lista los nodos desconectados (`limpiar_nodos`).
            # Solo llega lo que escribe el usuario; los contactos de WhatsApp van aparte.
            if target_command in ["limpiar_nodos", "limpiar_dispositivos", "clean_nodes"]:
                try:
                    from core.node_manager import node_manager as _nm_limpieza
                    _limpieza = _nm_limpieza.limpiar_nodos_desconectados()
                except Exception as _e_limpieza:
                    _limpieza = {"error": str(_e_limpieza)}

                if _limpieza.get("error"):
                    _parte = "No pude limpiar la lista de dispositivos: %s" % _limpieza["error"]
                elif not _limpieza.get("borrados"):
                    _parte = "No hay ningún dispositivo desconectado que quitar: la lista ya está limpia."
                else:
                    _quitados = ", ".join("'%s' (%s)" % (b["name"], b["tipo"])
                                          for b in _limpieza["borrados"])
                    _parte = "Quité %d de la lista: %s." % (len(_limpieza["borrados"]), _quitados)
                    _cons = _limpieza.get("conservado")
                    if _cons and not _cons.get("online"):
                        _parte += (" Dejé '%s': es el del último ejecutable entregado y figura "
                                   "desconectado solo porque todavía no se ha abierto." % _cons["name"])
                console.print("[bold cyan]🧹 [Dispositivos][/bold cyan] %s" % _parte)
                if isinstance(data, dict):
                    _previa = (data.get("response") or "").strip()
                    data["response"] = (_previa + "\n\n" + _parte).strip() if _previa else _parte

            # Pone apodo a un equipo o lo marca como principal, adonde va lo que se pide sin
            # decir dónde. Solo llega desde el canal del usuario.
            if target_command == "dispositivo":
                _cual = str(data.get("dispositivo") or data.get("equipo") or data.get("cual") or "").strip()
                _partes_eq = []
                try:
                    from core.node_manager import node_manager as _nm_eq
                    _res_eq = _nm_eq.resolver_dispositivo(_cual) if _cual else {"nodo": None, "candidatos": []}
                    _nodo_eq = _res_eq.get("nodo")
                    if _nodo_eq is None:
                        if _res_eq.get("candidatos"):
                            _partes_eq.append("No sé a cuál te refieres con «%s»: puede ser %s." % (
                                _cual, " o ".join("«%s»" % c.nombre_visible for c in _res_eq["candidatos"])))
                        else:
                            _partes_eq.append("No encuentro ningún equipo que se llame «%s»." % (_cual or "?"))
                    else:
                        _antes_eq = _nodo_eq.nombre_visible
                        if "apodo" in data and data.get("apodo") is not None:
                            if _nm_eq.nombrar_nodo(_nodo_eq.node_id, str(data.get("apodo") or "")):
                                _partes_eq.append(("Ahora «%s» se llama «%s»." % (_antes_eq, _nodo_eq.apodo))
                                                  if _nodo_eq.apodo else ("«%s» ya no tiene apodo." % _antes_eq))
                        _hacer_principal = data.get("principal")
                        if isinstance(_hacer_principal, str):
                            _hacer_principal = _hacer_principal.strip().lower() in ("true", "si", "sí", "1")
                        if _hacer_principal is True:
                            if _nm_eq.fijar_nodo_activo(_nodo_eq.node_id):
                                _partes_eq.append("«%s» es ahora tu PC principal." % _nodo_eq.nombre_visible)
                        if not _partes_eq:
                            _partes_eq.append("No había nada que cambiar en «%s»." % _antes_eq)
                    try:
                        from core import web_server as _ws_eq
                        _repintar = getattr(_ws_eq, "_repintar_dispositivos_en_los_paneles", None)
                        if callable(_repintar):
                            _repintar()
                        else:
                            _ws_eq.broadcast_js("if (typeof updateNodesList === 'function') updateNodesList();")
                    except Exception:
                        pass
                except Exception as _e_eq:
                    _partes_eq = ["No pude cambiar ese equipo: %s" % _e_eq]
                _parte_eq = " ".join(_partes_eq)
                console.print("[bold cyan]🖥️ [Dispositivos][/bold cyan] %s" % _parte_eq)
                # Si la respuesta ya dice que salió bien, no se repite. Se añade lo que
                # falló, o todo si la respuesta está vacía.
                _salio_bien_eq = bool(_partes_eq) and all(
                    not p.startswith(("No sé", "No encuentro", "No pude")) for p in _partes_eq)
                if isinstance(data, dict):
                    _previa = (data.get("response") or "").strip()
                    if not _previa:
                        data["response"] = _parte_eq
                    elif not _salio_bien_eq:
                        data["response"] = _previa + "\n\n" + _parte_eq

            # Recordar o vigilar a una hora (`programar`), en datos/programadas.json.
            # A su hora llega un evento al Planificador (core/tareas.py).
            if target_command == "programar":
                # Lo decide `desde_el_turno`. Un turno que no escribió el usuario solo toca
                # su programada; sin id, `cancelar`, `pausar` o `reanudar` no crean nada.
                _de_un_evento_p = bool(getattr(self, "_es_evento_del_sistema", False)
                                       or str(text).startswith("[EVENTO DEL SISTEMA")
                                       or getattr(self, "_peticion_de_la_mision_incompleta", None) is not None)
                # Ficheros del mensaje, para que sigan disponibles a su hora.
                _fich_p = [] if _de_un_evento_p else ConversationalLoop._ficheros_de_este_mensaje(self)
                try:
                    _res_p = self.programadas.desde_el_turno(
                        data, origen=getattr(self, "turno_origen", None), pedido=text,
                        desde_un_evento=_de_un_evento_p,
                        la_del_turno=getattr(self, "_programada_del_turno", "") or "",
                        **({"ficheros": _fich_p} if _fich_p else {}))
                except Exception as _e_p:
                    _res_p = {"ok": False, "parte": str(_e_p), "decir": "No lo pude programar: %s" % _e_p}
                console.print("[bold cyan]⏰ [Programadas][/bold cyan] %s" % _res_p.get("parte", ""))
                if isinstance(data, dict):
                    _previa_p = str(data.get("response") or "").strip()
                    _decir_p = str(_res_p.get("decir") or "").strip()
                    if _decir_p and not _res_p.get("ok") and not (_de_un_evento_p and _previa_p):
                        data["response"] = _decir_p
                    elif _decir_p:
                        # En un evento, `response` es el recordatorio o lo que vio la vigilancia.
                        # Lo que no se pudo hacer se añade detrás, sin sustituirlo.
                        data["response"] = (_previa_p + "\n\n" + _decir_p).strip()
                    elif not _previa_p and _res_p.get("ok"):
                        data["response"] = "Listo, queda programado."

            # Coge la llamada que suena (`contestar_llamada`), solo desde un turno del
            # usuario. Si falla, lo dice el código. Insistir o llamar es `llamar`.
            if target_command == "contestar_llamada" and isinstance(data, dict) \
                    and ConversationalLoop._es_cosa_de_llamar(self, data):
                target_command = "llamar"
            if target_command == "contestar_llamada" and isinstance(data, dict):
                _de_un_evento_c = bool(getattr(self, "_es_evento_del_sistema", False)
                                       or str(text).startswith("[EVENTO DEL SISTEMA")
                                       or getattr(self, "_peticion_de_la_mision_incompleta", None) is not None)
                # El router vive en la GUI; puede no existir en un banco.
                _router_c = getattr(getattr(self.agent, "gui", None), "whatsapp", None) if self.agent else None
                _coger_c = getattr(_router_c, "contestar_la_que_suena", None)
                _motivo_c = ""
                if _de_un_evento_c:
                    _ok_c, _parte_c = False, "Una llamada solo la cojo si me lo pides tú."
                elif not callable(_coger_c):
                    _ok_c, _parte_c = False, "No puedo coger llamadas: WhatsApp no está conectado aquí."
                else:
                    try:
                        _res_c = _coger_c(str(data.get("a_quien") or ""), str(data.get("encargo") or ""))
                        if asyncio.iscoroutine(_res_c):
                            _res_c = await _res_c
                        _ok_c, _parte_c = bool(_res_c[0]), str(_res_c[1] or "")
                        _motivo_c = str(_res_c[2] or "") if len(_res_c) > 2 else ""
                    except Exception as _e_c:
                        _ok_c, _parte_c, _motivo_c = False, "No pude coger la llamada: %s" % _e_c, ""
                # Si ya no suena, es de otra persona o no se pudo devolver, el recado queda
                # sin enviar en el historial; un «sí» lo manda con `send_whatsapp`.
                _encargo_c = str(data.get("encargo") or "").strip()
                if not _ok_c and _encargo_c and _motivo_c in ("ya_no_suena", "otra_persona", "no_se_pudo_devolver"):
                    try:
                        from modulos.whatsapp.avisos import nombre_del_usuario as _usuario_c
                        _quien_pide_c = _usuario_c()
                    except Exception:
                        _quien_pide_c = "él"
                    _a_quien_c = str(data.get("a_quien") or "").strip()
                    _recado_sin_mandar = (f"   Recado de {_quien_pide_c} que quedó SIN MANDAR hasta que conteste: "
                                          f"«{_encargo_c}»" + (f" · para {_a_quien_c}" if _a_quien_c else "") + "\n")
                    _parte_c = _parte_c.rstrip() + " ¿Quieres que se lo escriba?"
                console.print("[bold cyan]☎️ [Llamada][/bold cyan] %s" % _parte_c)
                _dijo_c = str(data.get("response") or data.get("text") or "").strip()
                if not _ok_c:
                    data["response"] = _parte_c
                elif not _dijo_c:
                    data["response"] = _parte_c
                elif _motivo_c == "devuelta" and _dice_que_la_coge(_dijo_c):
                    # Si la llamada ya colgó y se devuelve, el modelo puede haber prometido
                    # cogerla. Si no dice que la devuelve, el texto del router va detrás.
                    data["response"] = _parte_c
                elif _motivo_c == "devuelta" and not _dice_que_la_devuelve(_dijo_c):
                    # Ni dice que la coge ni que se la devuelve: lo que de verdad pasa va detrás.
                    data["response"] = _dijo_c + " " + _parte_c

            # Llama a alguien por encargo del usuario: un recado de llamada por persona
            # en el router. Ver `_pedir_la_llamada`.
            if target_command == "llamar" and isinstance(data, dict):
                _recado_l = await ConversationalLoop._pedir_la_llamada(self, data, text)
                if _recado_l:
                    _recado_sin_mandar = _recado_l

            # Recado a un agente, leído en su siguiente turno (`Tarea.susurros`).
            # Parar cancela su tarea y sus procesos de fondo.
            if target_command in ["susurrar_agente", "parar_agente"]:
                _nombre_ag = data.get("nombre") or data.get("agente") or data.get("name") or ""
                if target_command == "susurrar_agente":
                    _ok_ag, _parte_ag = self.agentes.susurrar(
                        _nombre_ag, str(data.get("texto") or data.get("mensaje") or data.get("recado") or ""))
                else:
                    _ok_ag, _parte_ag = self.agentes.parar(_nombre_ag)
                console.print(f"[bold magenta]🤖 [Agentes][/bold magenta] {_parte_ag}")
                if not _ok_ag:
                    try:
                        from core.tunnel_server import _encolar_evento_del_sistema as _evento_ag
                        _evento_ag("agente_sin_destinatario",
                                   "[EVENTO DEL SISTEMA: RECADO SIN DESTINATARIO]\n" + _parte_ag + "\n"
                                   "Esto no lo escribió el usuario: acabas de dirigirte a un agente que no "
                                   "está vivo. Dile al usuario en una frase qué pasó y, si procede, a quién "
                                   "sí puedes hablarle. No inventes que el recado llegó.")
                    except Exception:
                        pass
                # Si falta `response`, se dice el parte del comando, nunca el JSON crudo.
                if not (data.get("response") or data.get("text")):
                    data["response"] = _parte_ag

            # Detiene ya la tarea de fondo del carril pedido, o la única en marcha.
            # Queda guardada para un «continúa» (ver `_detener_tarea`).
            if target_command == "detener" and isinstance(data, dict):
                await self._detener_tarea(data)

            # Atlas Sentinel para PC remota, activado por `generate_sentinel` o su campo
            # estructurado. Sin listas de palabras: el modelo da los parámetros.
            _sentinel_req = None
            if isinstance(data, dict):
                _sentinel_req = (
                    data.get("ejecutable")
                    or data.get("generate_sentinel")
                    or data.get("generar_sentinel")
                    or data.get("sentinel")
                )
                if not _sentinel_req and (target_command in ["ejecutable", "generate_sentinel", "generar_sentinel"] or data.get("command") in ["ejecutable", "generate_sentinel", "generar_sentinel"]):
                    _sentinel_req = data

            if _sentinel_req is not None:
                _tipo = "permanente"
                _horas = 4.0
                _user_destino = None

                if isinstance(_sentinel_req, dict):
                    _tipo = str(_sentinel_req.get("type") or data.get("type") or "permanente").lower()
                    try:
                        _horas = float(_sentinel_req.get("hours") or data.get("hours") or 4.0)
                    except (ValueError, TypeError):
                        _horas = 4.0
                    _user_destino = _sentinel_req.get("user") or _sentinel_req.get("usuario") or data.get("user")
                elif isinstance(data, dict):
                    _tipo = str(data.get("type") or "permanente").lower()
                    try:
                        _horas = float(data.get("hours") or 4.0)
                    except (ValueError, TypeError):
                        _horas = 4.0
                    _user_destino = data.get("user") or data.get("usuario")

                if not _user_destino:
                    _user_destino = os.getenv("USER_NAME", "Usuario")

                # El apodo se guarda al acuñarlo: el .exe solo muestra el nombre de red.
                # `encerrado` solo si el usuario lo pide; no sale de su carpeta.
                _origen_exe = _sentinel_req if isinstance(_sentinel_req, dict) else data
                _apodo_exe = str(_origen_exe.get("apodo") or data.get("apodo") or "").strip()
                _encerrado_exe = _origen_exe.get("encerrado", data.get("encerrado", False))
                if isinstance(_encerrado_exe, str):
                    _encerrado_exe = _encerrado_exe.strip().lower() in ("true", "si", "sí", "1")
                _encerrado_exe = bool(_encerrado_exe) and _tipo == "temporal"

                _nodo_nombre = f"PC-{_user_destino}".strip()
                _origen_wa = getattr(self, "turno_origen", None)
                _chat_id_wa = _origen_wa.get("chat_id") if _origen_wa else None
                _gui_wa = getattr(self.agent, "gui", None) if self.agent else None
                _bridge_wa = getattr(_gui_wa, "whatsapp_bridge", None) if _gui_wa else None

                # Mensaje inicial de Atlas: sale primero.
                if not (isinstance(data, dict) and (data.get("response") or data.get("text"))):
                    data["response"] = "¡De una! Te estoy generando tu ejecutable para conectar tu máquina sin complicaciones. En unos segundos te lo entrego."

                # Entrega en segundo plano (`_entregar_sentinel`). Un permanente que ya se
                # compila no se lanza otra vez: el cerrojo es común.
                if _tipo == "permanente" and self._sentinel_en_camino():
                    data["response"] = ("Ya estoy preparando un Atlas Sentinel: te llega por aquí en cuanto esté. "
                                        "Si necesitas otro, pídemelo cuando llegue.")
                    console.print("[dim]🛡️ [Atlas Sentinel] Ya hay uno compilándose: no se lanza otro.[/dim]")
                else:
                    if _tipo == "permanente":
                        self._sentinel_fijo_desde = _time.time()
                    self._al_fondo(self._entregar_sentinel(
                        _tipo, _horas, _nodo_nombre, _user_destino, _bridge_wa, _chat_id_wa, _gui_wa,
                        apodo=_apodo_exe, encerrado=_encerrado_exe, cerrojo=_tipo == "permanente"), "Sentinel")

            # Solo desde un turno del usuario. La URL de Google vale solo en el navegador
            # del Sentinel principal (`tunnel_server.lanzar_vinculacion_google`).
            if target_command in ("vincular_google", "vincular_cuenta_google") and isinstance(data, dict):
                _de_un_evento_vg = bool(getattr(self, "_es_evento_del_sistema", False)
                                        or str(text).startswith("[EVENTO DEL SISTEMA")
                                        or getattr(self, "_peticion_de_la_mision_incompleta", None) is not None)
                if _de_un_evento_vg:
                    _ok_vg, _parte_vg, _motivo_vg = False, "Una cuenta de Google solo la vinculo si me lo pides tú.", ""
                else:
                    _ok_vg, _parte_vg, _motivo_vg = await asyncio.to_thread(
                        self._lanzar_vinculacion, getattr(self, "turno_origen", None))
                if not _ok_vg:
                    _parte_vg, _ofrece_vg = self._con_la_oferta(_parte_vg, _motivo_vg)
                    if _ofrece_vg:
                        self._ofrecer_sentinel(_ofrece_vg)
                console.print("[bold cyan]🔑 [Vincular Google][/bold cyan] %s" % _parte_vg)
                if not _ok_vg or not str(data.get("response") or data.get("text") or "").strip():
                    data["response"] = _parte_vg

            # Con `{"callar": true}` el turno no envía nada, ni al panel ni a WhatsApp.
            # Solo vale en una programada (`_callar_esta_vez`).
            if (isinstance(data, dict) and getattr(self, "_recado_del_turno", "")
                    and not getattr(self, "_programada_del_turno", "") and _es_seguimiento_del_recado(text)
                    and str(data.get("response") or data.get("text") or "").strip()):
                console.print("[dim]☎️ [Recado de llamada] Lo que escribió en el seguimiento no se le manda: "
                              "le llega un solo aviso, al final.[/dim]")
                data["response"] = ""
                data.pop("text", None)
                self._cerrar_burbuja_en_vivo(gui_chat, resp_state, "")
            if self._callar_esta_vez(data):
                self._anotar_que_callo()
                self._si_callo_en_su_ultima_vuelta()
                self.memory.compact_history += (
                    f"### Turno {self.memory.chat_turn}\n"
                    f"**USER**: {self._para_el_historial(text)}\n"
                    + ("**ATLAS**: (no le dijiste nada: seguías con el recado de llamada)\n"
                       if getattr(self, "_recado_del_turno", "") else
                       "**ATLAS**: (no le dijiste nada: no había nada nuevo)\n") +
                    "------------------------------------------\n\n"
                )
                self.memory.chat_turn += 1
                console.print("[dim]🔕 [Programadas] Nada nuevo: esta vez Atlas no le dice nada.[/dim]")
                return

            # Algunos modelos devuelven `text` en lugar de `response`. Se acepta ese nombre antes
            # de recurrir a la regex sobre el texto crudo.
            bot_text = (data.get("response") or data.get("text")) if isinstance(data, dict) else None
            if bot_text and not str(bot_text).strip():
                bot_text = None

            if not bot_text or not str(bot_text).strip():
                raw_content = response.get("raw", "")
                if "```" in raw_content:
                    parts = raw_content.split("```", 1)
                    before_code = parts[0].strip()
                    if before_code and len(before_code) > 2:
                        bot_text = before_code
                
                if not bot_text or not str(bot_text).strip():
                    clean_raw = re.sub(r'\{.*\}', '', raw_content, flags=re.DOTALL).strip()
                    clean_raw = re.sub(r'```[a-z]*```?', '', clean_raw).strip()
                    if clean_raw and len(clean_raw) > 2:
                        bot_text = clean_raw
                        
            if not bot_text or not str(bot_text).strip():
                if isinstance(data, dict):
                    cand = data.get("task") or data.get("response") or data.get("text") or response.get("raw")
                    if cand and str(cand).strip():
                        bot_text = str(cand).strip()
                else:
                    cand = response.get("raw")
                    if cand and str(cand).strip():
                        bot_text = str(cand).strip()

            if not bot_text or not str(bot_text).strip():
                bot_text = response.get("raw") or "Sin respuesta"

            # Un sobre JSON sin texto no se muestra tal cual. Se desenvuelve con el limpiador de
            # WhatsApp, para que no salgan restos como «```json».
            if isinstance(bot_text, str) and (
                    bot_text.lstrip().startswith(("{", "```")) or "```json" in bot_text):
                try:
                    from modulos.whatsapp.puente_go import limpiar_texto_para_whatsapp
                    bot_text = limpiar_texto_para_whatsapp(bot_text)
                except Exception:
                    pass
            # Los mensajes del sistema los escribe el código, no el modelo. Si el texto se
            # rescató del crudo, se marca así.
            if not _suyo or (data.get("response") or data.get("text")) != _suyo:
                self._voz_del_turno = False
            # En el historial, el turno de una programada va en una sola línea
            # (`_para_el_historial`).
            _texto_hist = self._para_el_historial(text)
            log_entry = (
                f"### Turno {self.memory.chat_turn}\n"
                f"**USER**: {_texto_hist}\n"
                f"**ATLAS**: {bot_text}\n"
                + _recado_sin_mandar
                + "------------------------------------------\n\n"
            )
            self.memory.compact_history += log_entry
            self.memory.chat_turn += 1
            _chat_prompt_tokens = ((response or {}).get("usage") or {}).get("prompt_tokens", 0)
            await self.memory.prune_history(self.api, current_prompt_tokens=_chat_prompt_tokens)
            self.emit_conversational_context()
            # La impresión de `bot_text` se cierra al terminar el turno de voz (`run_step()`).
            # Cerrarla antes la imprimiría dos veces.

            if self.agent and getattr(self.agent, "gui", None):
                gui = self.agent.gui
                if not self._finish_response_stream(gui, resp_state, bot_text):
                    gui.append_chat_signal.emit("atlas", bot_text)

            self._al_fondo(self._save_and_sync_memory(_texto_hist, bot_text, "Chat"), "Memoria")
            
        # Las métricas se imprimen en el loop principal (run) para evitar duplicados en recursión

    def _cerrojo_de_consolidar(self) -> asyncio.Lock:
        """Devuelve el cerrojo de la consolidación, atado al bucle de eventos actual.

        Un asyncio.Lock queda ligado al bucle donde se creó: se rehace si cambia el bucle.
        """
        try:
            bucle = asyncio.get_running_loop()
        except RuntimeError:
            bucle = None
        if self._consolidando is None or self._bucle_del_cerrojo is not bucle:
            self._consolidando = asyncio.Lock()
            self._bucle_del_cerrojo = bucle
        return self._consolidando

    async def consolidar_pendiente(self, motivo: str, verbose: bool = False) -> bool:
        """Manda a la bóveda la parte del historial que aún no ha viajado.

        Devuelve True si había algo pendiente y se guardó.
        """
        async with self._cerrojo_de_consolidar():
            historial = self.memory.compact_history

            # Una reescritura se detecta por `memory.reescrituras`, no por el largo del
            # historial. Tras ella se consolida desde `largo_tras_reescribir`.
            reescrituras = getattr(self.memory, "reescrituras", None)
            if reescrituras is not None and reescrituras != self._reescrituras_vistas:
                self._reescrituras_vistas = reescrituras
                self._consolidado_hasta = min(
                    getattr(self.memory, "largo_tras_reescribir", len(historial)), len(historial))
            elif len(historial) < self._consolidado_hasta:
                self._consolidado_hasta = len(historial)
                return False

            pendiente = historial[self._consolidado_hasta:].strip()
            if not pendiente:
                return False

            import time
            import datetime

            # Nanosegundos en el nombre: con segundos, dos consolidaciones del mismo segundo
            # pisaban el mismo archivo. El bucle evita choques de nanosegundo.
            base = os.path.join(self.obsidian_memory.raw_dir, f"raw_consolidation_{motivo}")
            raw_path = f"{base}_{time.time_ns()}.txt"
            intento = 0
            while os.path.exists(raw_path):
                intento += 1
                raw_path = f"{base}_{time.time_ns()}_{intento}.txt"
            with open(raw_path, "w", encoding="utf-8") as f:
                f.write(
                    f"--- CONSOLIDACIÓN DE SESIÓN ({motivo}) ---\n"
                    f"Fecha: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                    f"{pendiente}"
                )

            # La marca avanza al escribir el archivo, no al terminar la ingesta: si avanzara
            # después, un fallo de red haría reescribir el mismo trozo en cada turno.
            self._consolidado_hasta = len(historial)

            await self.obsidian_memory.auto_ingest_raw_files(self.api, verbose=verbose)
            return True

    async def handle_exit_consolidation(self):
        """Guarda lo que quede sin consolidar antes de apagar Atlas.

        Suele quedar solo la cola del último turno, no la sesión entera.
        """
        try:
            habia_algo = await self.consolidar_pendiente("cierre", verbose=True)
            if not habia_algo:
                # Si no queda nada por consolidar, todo ya está guardado.
                return

            if self.obsidian_memory.git_sync.enabled:
                console.print("[dim cyan]🔄 Sincronizando con repositorio Git remoto...[/dim cyan]")
                await self.obsidian_memory.git_sync.git_push("ATLAS Session Final Consolidation")
        except Exception as e:
            console.print(f"[bold red]❌ Error al consolidar la memoria de salida: {e}[/bold red]")

    async def _save_and_sync_memory(self, user_input: str, response_text: str, commit_suffix: str):
        """Guarda la interacción en el diario, escribe una fuente cruda y dispara la auto-ingesta."""
        try:
            # 1. Registrar el chat en el diario
            await self.obsidian_memory.log_interaction(user_input, response_text)
            
            # Manda a la bóveda lo nuevo del historial de la sesión, en segundo plano.
            # Consolidar ya ingiere los crudos: no hace falta llamar dos veces.
            if not await self.consolidar_pendiente("sesion"):
                # Sin historial nuevo, aún hay que ingerir los crudos que se
                # quedaron pendientes en otra pasada.
                await self.obsidian_memory.auto_ingest_raw_files(self.api)

            if self.obsidian_memory.git_sync.enabled:
                await self.obsidian_memory.git_sync.git_push(f"ATLAS Auto-Sync: {commit_suffix}")
        except Exception as e:
            console.print(f"[dim yellow]⚠️ Error en bucle de memoria Obsidian: {e}[/dim yellow]")

    async def handle_cmd_ingest(self, user_input_strip: str):
        """Maneja el comando /ingest para compilar un archivo externo de forma inmediata."""
        import os
        import shutil
        
        parts = user_input_strip.split(maxsplit=1)
        if len(parts) < 2:
            console.print("[bold red]❌ Uso del comando:[/] /ingest <ruta_del_archivo_externo>")
            return
            
        file_path = parts[1].strip().strip('"').strip("'")
        if not os.path.exists(file_path):
            console.print(f"[bold red]❌ El archivo no existe:[/] {file_path}")
            return
            
        try:
            filename = os.path.basename(file_path)
            dest_path = os.path.join(self.obsidian_memory.raw_dir, filename)
            
            shutil.copy(file_path, dest_path)
            console.print(f"[green]📥 Copiado '[italic]{filename}[/italic]' a la carpeta raw/ de la bóveda.[/green]")
            
            console.print("[dim cyan]🔄 Iniciando ingesta y compilación del Wiki...[/dim cyan]")
            await self.obsidian_memory.auto_ingest_raw_files(self.api, verbose=True)
        except Exception as e:
            console.print(f"[bold red]❌ Error al ingestar el archivo: {e}[/bold red]")
