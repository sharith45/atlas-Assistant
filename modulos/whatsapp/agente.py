# -*- coding: utf-8 -*-
"""Atiende los chats de contactos de WhatsApp, no el canal admin.

Cada chat va aislado, con su propia llamada al modelo y su rol.
"""
import asyncio
import os
import re
import time
import traceback
from typing import Optional

from core.prompt_manager import PromptManager
from modulos.whatsapp import agenda, almacen, configuracion, depuracion, notas_de_voz
from modulos.whatsapp.almacen import (
    AUTOR_ATLAS, AUTOR_CONTACTO, AUTOR_USUARIO_INSTRUCCION,
)
from modulos.whatsapp.avisos import CanalAdmin, con_el_panel, nombre_del_usuario
from modulos.whatsapp.puente_go import limpiar_texto_para_whatsapp

# Contactos con encargo que se muestran en el prompt, los más recientes primero.
# Los demás se reconocen igual por su encargo.
_CONTACTOS_A_MANO = 20
# Contactos que esperan dirección y se muestran en el prompt, los más recientes.
# El resto va en una línea; todos se resuelven por su nombre.
_PENDIENTES_A_LA_VISTA = 20
# Lo que el córtex trae de los contactos nombrados por el dueño: cuántos se miran,
# cuántos se traen y cuántos encargos por contacto.
_RECORDADOS_QUE_SE_MIRAN = 200
_RECORDADOS_POR_TURNO = 3
_ENCARGOS_RECORDADOS = 3
_CARACTERES_POR_ENCARGO = 220

# Espera tras el último mensaje de un contacto, por si sigue escribiendo.
# Es corta: junta la ráfaga sin notarse como demora en una pregunta suelta.
_SEGUNDOS_PARA_AGRUPAR = 6.0

# Techo de esa espera. Si el contacto escribe sin parar, la espera se reiniciaría
# sin fin y Atlas nunca contestaría.
_MAX_SEGUNDOS_ESPERANDO = 25.0

# Espera para mensajes atrasados. Al arrancar, WhatsApp entrega de golpe
# lo pendiente y conviene juntarlo en una sola respuesta.
_SEGUNDOS_PARA_AGRUPAR_ATRASADOS = 20.0

# Si el usuario escribió en el chat hace menos de esto, Atlas no responde allí.
# Cada mensaje suyo reinicia el reloj. Aparte de `_SEGUNDOS_PARA_AGRUPAR`.
_SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO = 300.0

# Retraso a partir del cual un mensaje cuenta como atrasado (Atlas apagada, sin red o
# WhatsApp reentregando). Por debajo no se menciona.
_SEGUNDOS_PARA_LLAMARLO_ATRASADO = 180

# Tiempo hasta el que se considera la misma conversación. Por debajo, Atlas retoma sin
# saludar; con un chat parado, el saludo es lo normal.
_SEGUNDOS_MISMA_CONVERSACION = 6 * 3600

# Tras tres días sin escribirle a alguien, además del saludo conviene recordar quién es.
# Nunca la presentación formal, que es solo de la primera vez.
_SEGUNDOS_PARA_RECORDAR_QUIEN_ERES = 3 * 24 * 3600

# Solo contesta sola a lo de hasta 24 horas. Lo más viejo va a la libreta
# y se reporta junto. Contestar tarde delataría un bot.
_HORAS_PARA_CONTESTAR_SOLA = 24

# Silencio que da por terminada la sincronización inicial.
# Bajarlo haría decidir con la sincronización aún en marcha.
_SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = 25.0

# Tope duro de la espera de sincronización, por si nunca se queda en silencio (cuentas
# enormes o red inestable). Pasado este tiempo se mira lo que haya.
_MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 300.0

# Máximo de contactos a los que Atlas escribe sola al arrancar.
# Lo que pase del tope se reporta al usuario, no se descarta.
_MAX_CHATS_AL_ARRANCAR = 5

# Espera antes de enviar el resumen de lo que quedó sin contestar.
# Al arrancar llega en ráfaga; sin ella saldría un mensaje por chat.
_SEGUNDOS_PARA_JUNTAR_EL_REPORTE = 15.0

# Intervalo mínimo entre dos avisos urgentes del mismo chat, para que un contacto
# hablador con un modelo que falla no genere un aviso por mensaje.
_MIN_SEGUNDOS_ENTRE_AVISOS = 120

# Reintentos del reporte agrupado. Tras ellos se descarta:
# no hay reintentos sin límite. Con la espera entre intentos cubre una reconexión normal.
_REINTENTOS_DEL_REPORTE = 2

# Máximo de caracteres de una respuesta. Si el modelo se pasa, se corta en el último
# final de frase que quepa. Un muro de texto delata a un bot.
_MAX_CARACTERES_RESPUESTA = 900

#: Cuánto se le da al modelo para redactar una respuesta a un contacto.
_TIMEOUT_MODELO = 45.0

# Cola de chats al modelo a la vez, no un límite de chats.
# Sin ella, las peticiones se acumulan y superan `_TIMEOUT_MODELO`.
_CHATS_A_LA_VEZ = 3

# Se crea al primer uso, no al importar: un `Semaphore` creado fuera del bucle de eventos
# falla solo bajo carga.
_cupo_de_chats: Optional[asyncio.Semaphore] = None


def _cupo() -> asyncio.Semaphore:
    global _cupo_de_chats
    if _cupo_de_chats is None:
        _cupo_de_chats = asyncio.Semaphore(_CHATS_A_LA_VEZ)
    return _cupo_de_chats

# Esperas en segundos entre intentos de entrega; el último 0 no espera.
# Tres intentos, unos 25 s, para cubrir una reconexión del puente.
_ESPERAS_ENTRE_REINTENTOS = (5.0, 20.0, 0.0)

# Rutas de fotos y documentos del dueño que se recuerdan.
# Debe coincidir con `TOPE_DE_FICHEROS` y `DROP_FILE`: con menos se pierden ficheros.
_TOPE_DE_LO_QUE_MANDO_EL_DUENO = 20

# Palabras con las que el dueño nombra lo que acaba de mandar (sin tildes). Lo demás se busca como
# fichero en `core/entrega.py`.
_PALABRAS_DE_IMAGEN = ("foto", "imagen", "captura", "pantallazo", "screenshot", "sticker")
_PALABRAS_DE_DOCUMENTO = ("documento", "archivo", "fichero", "pdf", "word", "excel",
                          "presentacion", "powerpoint")
# Palabras que dicen el tipo de documento. «El pdf» elige el último PDF,
# no el último documento de cualquier tipo.
_EXTENSIONES_DE = {"pdf": (".pdf",), "word": (".doc", ".docx", ".odt", ".rtf"),
                   "excel": (".xls", ".xlsx", ".xlsm", ".csv", ".ods"),
                   "presentacion": (".ppt", ".pptx", ".odp"), "powerpoint": (".ppt", ".pptx", ".odp")}
# Una foto enviada como documento cuenta como foto y como documento.
_EXTENSIONES_DE_FOTO = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic")
_PLURAL_DE_LO_QUE_MANDO = (r"\b(fotos|imagenes|capturas|pantallazos|documentos|archivos"
                           r"|ficheros|pdfs|todas|todos|los|las|estos|estas|esos|esas|mis|ultimos|ultimas)\b")

# «Las fotos» son la última ráfaga: las enviadas dentro de `_SEGUNDOS_DE_UNA_RAFAGA` (dos minutos),
# margen para elegir en la galería.
_SEGUNDOS_DE_UNA_RAFAGA = 120.0

# Ventana de lo reciente (30 minutos) para referencias como «la foto».
# Sin ella, «mándale la foto a Juan» podría enviar una captura de días.
_SEGUNDOS_DE_LO_RECIENTE = 30 * 60.0

# Referencia genérica («la foto») sobre lo reciente, solo si la palabra
# es entera; como subcadena sacaría el último documento.
_REFERENCIA_GENERICA = re.compile(
    r"^(?:tod[oa]s\s+)?(?:(?:la|las|el|los|lo|esta|estas|este|estos|esa|esas|ese|esos"
    r"|mi|mis)\s+)?(?:ultim[oa]s?\s+)?(?P<cosa>[a-z]+)"
    r"(?:\s+que\s+te\s+(?:acabo\s+de\s+)?[a-z]+)?(?:\s+(?:por\s+aqui|por\s+aca|ahora|antes))?$")

# Bloqueo que Atlas decide y WhatsApp no confirma: se recuerda 10 minutos por chat; si no, cada
# mensaje nuevo lo repetiría.
_SEGUNDOS_TRAS_UN_BLOQUEO_FALLIDO = 10 * 60.0


# Lo que llega pegado detrás de un mensaje suyo, sin texto escrito, es de
# ese mensaje; lo que llegó justo antes por el mismo canal, también.
_SEGUNDOS_DEL_MISMO_MENSAJE = 60.0
# Sin orden exacto, un fichero es del mensaje con su mismo texto si se
# apuntó hasta `_SEGUNDOS_DEL_MISMO_MENSAJE` antes de que entrara.
_SEGUNDOS_DEL_MISMO_ENVIO = 2.0
# Por delante, solo del mismo envío. Cada foto lleva su hora de envío
# (`enviado`), no la de llegada; con la de llegada se colarían mensajes ajenos.
_SEGUNDOS_DE_UN_ENVIO = 5.0


def _llego_antes(x: dict, momento: dict) -> bool:
    """Si `x` se apuntó antes de que entrara el mensaje de `momento`.
    Usa el orden exacto (`perf_counter` de `conversational_loop.anotar_llegada`)
    o, sin él, la hora.
    """
    if x.get("orden") is not None and momento.get("orden") is not None:
        return x["orden"] <= momento["orden"]
    return x["ts"] <= momento["llego"]


def es_de_ese_mensaje(x: dict, momento: Optional[dict]) -> bool:
    """Si `x` vino CON el mensaje de `momento`: mismo texto exacto (`con`) y
    apuntado entre `previa` y la llegada de este. El texto solo no basta:
    dos fotos sin pie llevan el mismo.
    """
    if not momento or not x.get("con") or x["con"] != momento.get("mensaje"):
        return False
    if x.get("orden") is not None and momento.get("orden") is not None:
        return ((momento.get("previa") is None or x["orden"] > momento["previa"])
                and x["orden"] <= momento["orden"])
    return 0 <= momento["llego"] - x["ts"] <= _SEGUNDOS_DEL_MISMO_ENVIO


def los_de_ese_mensaje(suyos: list, en_plural: bool, momento: Optional[dict] = None,
                       mejor_documento: bool = False, neutro: bool = False) -> list:
    """De `suyos`, a cuáles se refiere su mensaje; [] si no está claro.
    Se decide por `con`, no por la hora: lo que vino con él es seguro;
    lo pegado detrás cuenta solo si no hay nada antes.
    """
    def ultimo(lista):
        documentos = [x for x in lista if x["tipo"] == "documento"] if mejor_documento else []
        return [(documentos or lista)[-1]]

    def rafaga(lista):
        return [x for x in lista if lista[-1]["ts"] - x["ts"] <= _SEGUNDOS_DE_UNA_RAFAGA]

    if not suyos:
        return []
    if not momento:
        return rafaga(suyos) if en_plural else ultimo(suyos)
    canal = momento.get("canal", "whatsapp")
    antes = [x for x in suyos if _llego_antes(x, momento)]
    detras = encadenados([x for x in suyos if not _llego_antes(x, momento)], momento["llego"], canal)
    con_el = [x for x in antes if es_de_ese_mensaje(x, momento)]
    if con_el:
        if en_plural or neutro:
            primero = antes.index(con_el[0])
            delante = encadenados(antes[:primero][::-1], con_el[0].get("enviado"), canal, delante=True)[::-1]
            return delante + con_el + detras
        documentos = [x for x in con_el if x["tipo"] == "documento"] if mejor_documento else []
        elegibles = documentos or con_el
        # Con dos PDF en el mismo mensaje, «el pdf» no identifica ninguno: no se elige.
        return elegibles if len(elegibles) == 1 else []
    if not detras:
        return (rafaga(antes) if en_plural else ultimo(antes)) if antes else []
    if not antes:
        return detras if en_plural or len(detras) == 1 else []
    return []


def clase_de_la_cita(momento: Optional[dict]) -> str:
    """Clase de la cita según la etiqueta `citadoDe` de Go: "documento",
    "imagen" o "" si no hay fichero citado.
    """
    cita = str((momento or {}).get("citado") or "")
    if re.search(r"\(un archivo(: [^)]*)?\)\s*$", cita):
        return "documento"
    if re.search(r"\(una imagen\)\s*$", cita):
        return "imagen"
    return ""


def lo_citado(lista: list, momento: Optional[dict]) -> Optional[dict]:
    """Entrada de `lista` a la que responde su mensaje, por `citado_id`, o None.
    No se busca por nombre: dos archivos pueden llamarse igual. La cita llega
    aparte del texto (`anotar_llegada`).
    """
    cid = str((momento or {}).get("citado_id") or "")
    if not cid:
        return None
    return next((x for x in reversed(lista) if x.get("message_id") == cid), None)


def lo_de_ahora(todos: list, momento: Optional[dict]) -> list:
    """Lo que vino con el mensaje de `momento` o se pegó detrás, sea del tipo que sea."""
    if not momento:
        return []
    return ([x for x in todos if es_de_ese_mensaje(x, momento)]
            + encadenados([x for x in todos if not _llego_antes(x, momento)], momento["llego"],
                          momento.get("canal", "whatsapp")))


def lo_de_esto(todos: list, en_plural: bool, momento: Optional[dict] = None, para_otro: bool = False) -> list:
    """Resuelve «esto», «estos» o «todo» a lo que él mandó; [] si no está claro.
    Solo fotos y documentos de la última media hora. Para otra persona no es
    «lo último»; sin `momento`, [].
    """
    ahora = time.time()
    recientes = [x for x in todos if x.get("tipo") != "sticker" and os.path.isfile(x.get("ruta") or "")
                 and ahora - x.get("ts", 0) <= _SEGUNDOS_DE_LO_RECIENTE]
    if not en_plural and clase_de_la_cita(momento):
        citado = lo_citado(todos, momento)
        return [citado] if citado is not None and citado in recientes else []
    if para_otro and not lo_de_ahora(recientes, momento):
        if not momento:
            return []
        antes = [x for x in recientes if _llego_antes(x, momento)]
        return encadenados(antes[::-1], momento["llego"], momento.get("canal", "whatsapp"))[::-1]
    return los_de_ese_mensaje(recientes, en_plural, momento, neutro=True)


def _entrada_de_ruta(ruta: str) -> dict:
    """Entrada de una ruta, con la forma de `recordar_lo_que_mando_el_dueno`.
    Una foto se reconoce por su extensión, aunque llegue como documento.
    """
    extension = os.path.splitext(ruta)[1].lower()
    return {"ruta": ruta, "nombre": os.path.basename(ruta), "ts": time.time(), "orden": None,
            "tipo": "imagen" if extension in _EXTENSIONES_DE_FOTO else "documento",
            "sin_texto": False, "pie": "", "con": "", "canal": "whatsapp", "enviado": None, "message_id": ""}


def es_esto(referencia: str) -> Optional[bool]:
    """«esto» (False), «estos» o «todo» (True), o ninguna (None).
    Usa las palabras de `_ESTO` y `_TODO_ESTO` del conversacional.
    """
    from core.conversational_loop import _ESTO, _TODO_ESTO, _llano_de_lo_pedido
    llano = _llano_de_lo_pedido(referencia)
    return True if llano in _TODO_ESTO else False if llano in _ESTO else None


def encadenados(lista: list, desde: Optional[float], canal: str = "whatsapp", delante: bool = False) -> list:
    """Lo pegado a un mensaje (sin texto, por `canal`) desde `desde`.
    Detrás: sin huecos mayores que `_SEGUNDOS_DEL_MISMO_MENSAJE`.
    Delante: solo del mismo envío (`_SEGUNDOS_DE_UN_ENVIO`); sin `desde`, nada.
    """
    if canal == "panel" or desde is None:
        return []
    pegados, previo = [], desde
    hueco = _SEGUNDOS_DE_UN_ENVIO if delante else _SEGUNDOS_DEL_MISMO_MENSAJE
    for x in lista:
        if not x.get("sin_texto") or x.get("canal", "whatsapp") != canal:
            break
        cuando = x.get("enviado") if delante else x["ts"]
        if cuando is None or abs(cuando - previo) > hueco:
            break
        pegados.append(x)
        previo = cuando
    return pegados


def describir_demora(segundos: float) -> str:
    """Devuelve la demora en palabras («hace 40 minutos»), no en segundos."""
    minutos = int(segundos // 60)
    if minutos < 60:
        return f"hace {minutos} minuto{'s' if minutos != 1 else ''}"
    horas = minutos // 60
    if horas < 24:
        return f"hace {horas} hora{'s' if horas != 1 else ''}"
    dias = horas // 24
    return f"hace {dias} día{'s' if dias != 1 else ''}"


def _recortar(texto: str) -> str:
    """Recorta un texto largo en el último final de frase que quepa,
    nunca a media palabra.
    """
    if not texto or len(texto) <= _MAX_CARACTERES_RESPUESTA:
        return texto
    recorte = texto[:_MAX_CARACTERES_RESPUESTA]
    corte = max(recorte.rfind(". "), recorte.rfind("? "), recorte.rfind("! "),
                recorte.rfind("\n"))
    if corte > _MAX_CARACTERES_RESPUESTA // 3:
        return recorte[:corte + 1].strip()
    return recorte.rsplit(" ", 1)[0].strip()


def _etiquetas(nombre_contacto: str) -> dict:
    """Turnos del dueño (lo que escribe y sus órdenes). Leyenda idéntica a LO DE AHORA
    de `prompts/whatsapp/whatsapp.md`. Nombre: `core.config.nombre_del_usuario`, no el
    de `almacen`, que antepone la cuenta.
    """
    usuario = nombre_del_usuario()
    return {
        almacen.AUTOR_USUARIO_DIRECTO:
            f"{usuario} (ADMIN, dueño de Atlas — escribió él mismo en este chat)",
        AUTOR_USUARIO_INSTRUCCION:
            f"{usuario} (ADMIN, dueño de Atlas — instrucción para ti, no la ve {nombre_contacto})",
    }


def _cuando_se_dijo(ts: float) -> str:
    """Fecha y hora de un mensaje, como `27/08/2026 07:55`, o "" si no se sabe.
    Sale del reloj del usuario (`core/entorno.py`): el sello del turno y la hora
    del prompt deben salir del mismo reloj.
    """
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    # Misma función que el sello de los ficheros (`almacen._fecha_legible`):
    # si cambia una, los dos sellos dejan de coincidir.
    return almacen._fecha_legible(ts)


def _ultimo_recado(chat_id: str) -> str:
    """Último recado del dueño a Atlas para este chat (mensaje marcado como
    instrucción), o "" si no hay. Se pone delante del modelo, literal, en el turno
    que lo transmite.
    """
    for m in reversed(almacen.historial(chat_id)):
        if almacen.autor_normalizado(m.get("quien") or "") == AUTOR_USUARIO_INSTRUCCION:
            return (m.get("texto") or "").strip()
    return ""


def _palabras_que_cuentan(texto: str) -> set:
    """Palabras con contenido de un texto, sin tildes, de cuatro letras o más,
    recortadas a su raíz corta. Cinco letras bastan para que «esperando» case con
    «espera».
    """
    fuera = set(agenda._PALABRAS_DE_RELLENO) | {
        "atlas", "este", "esta", "esto", "estoy", "esta", "pero", "como", "dile",
        "decirle", "sobre", "hola", "porque", "tambien", "ahora", "entonces"}
    fuera |= set(agenda.sin_tildes(nombre_del_usuario()).lower().split())
    palabras = re.findall(r"[a-zñ]+", agenda.sin_tildes(texto or "").lower())
    return {p[:5] for p in palabras if len(p) >= 4 and p not in fuera}


def _lleva_el_recado(respuesta: str, recado: str) -> bool:
    """Si la respuesta comparte alguna palabra con el recado; si no, se pide otra.
    Sin palabras que cuenten en el recado («ok», «ya»), se da por buena.
    """
    del_recado = _palabras_que_cuentan(recado)
    if not del_recado:
        return True
    return bool(del_recado & _palabras_que_cuentan(respuesta))


def _turnos_del_chat(chat_id: str, nombre_contacto: str) -> list:
    """Turnos reales: contacto como `user`, Atlas como `assistant`. Como solo hay dos
    roles, el texto dice quién habla: el contacto, el dueño desde el teléfono, o el
    dueño a Atlas (admin, oculto al contacto).
    """
    mensajes = almacen.historial(chat_id)
    if not mensajes:
        return []
    del_dueno = _etiquetas(nombre_contacto)
    turnos = []
    for m in mensajes:
        quien = almacen.autor_normalizado(m.get("quien") or "")
        texto = (m.get("texto") or "").strip()
        if not texto:
            continue

        # Sello de fecha al principio de cada turno, con el mismo formato en todos,
        # para distinguir mensajes recientes de antiguos.
        cuando_lo_dijo = _cuando_se_dijo(m.get("ts") or 0)
        sello = f"[{cuando_lo_dijo}] " if cuando_lo_dijo else ""

        marcas = []
        if m.get("editado"):
            marcas.append("lo corrigió después; esta es la versión buena")
        if m.get("citado"):
            marcas.append(f'respondiendo a: "{str(m["citado"])[:120]}"')
        if m.get("demora"):
            marcas.append(f"te llegó con retraso, lo mandó {m['demora']}")
        detalle = f" [{'; '.join(marcas)}]" if marcas else ""

        if quien == AUTOR_ATLAS:
            # Atlas también lleva sello: la espera del contacto depende de cuándo contestó
            # ella. Es solo contexto; el modelo no lo escribe en la respuesta.
            turnos.append({"role": "assistant", "content": f"{sello}{texto}"})
            continue
        if quien in del_dueno:
            quien_dice = del_dueno[quien]
        else:
            # El nombre tal cual lo tenga guardado el usuario, sin recortar sufijos: un
            # nombre como "Ana | Trabajo" o "Luis/Marta" se usa entero.
            quien_dice = m.get("de") or nombre_contacto or "El contacto"
        turnos.append({"role": "user", "content": f"{sello}{quien_dice}{detalle}: {texto}"})
    return turnos


def _hora_de_ahora() -> str:
    """Hora actual del dueño desde `core/entorno.py`, sin zona horaria.
    El formato acaba en segundos: `llamadas.py` y `_redactar_y_enviar` le quitan
    los tres últimos caracteres.
    """
    try:
        from core.entorno import fecha_y_hora_del_usuario
        return fecha_y_hora_del_usuario()
    except Exception:
        import datetime
        ahora = datetime.datetime.now()
        dia = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"][ahora.weekday()]
        return f"{dia}, {ahora.strftime('%Y-%m-%d %H:%M:%S')}"


# Marca en `prompts/whatsapp/whatsapp.md` donde empieza lo que cambia de un chat
# a otro y de un minuto a otro, y la sección que le sigue en el fichero.
_MARCA_LO_DE_AHORA = "\n## LO DE AHORA"
_MARCA_DEL_FORMATO = "\n## 6. FORMATO DE RESPUESTA"


def _lo_de_ahora_al_final(prompt: str) -> str:
    """Prompt de contactos con LO DE AHORA al final: la caché solo reaprovecha el
    inicio idéntico. En el .md va antes de «## 6. FORMATO DE RESPUESTA», donde
    corta `llamadas.py`; ambas marcas deben existir.
    """
    corte = prompt.find(_MARCA_LO_DE_AHORA)
    fin = prompt.find(_MARCA_DEL_FORMATO, corte + 1)
    if corte <= 0 or fin < 0:
        return prompt
    lo_de_ahora = prompt[corte:fin].strip().rstrip("-").rstrip()
    return prompt[:corte].rstrip() + "\n" + prompt[fin:].rstrip() + "\n\n---\n\n" + lo_de_ahora


def prompt_de_sistema_del_contacto(nombre: str) -> dict:
    """Prompt de sistema para contestar a un contacto, con la hora al minuto y lo
    que cambia al final. Es el único punto que lo arma: `revisar.py` y
    `pruebas/modelos.py` usan esta función.
    """
    prompt = PromptManager.get_whatsapp_contact_prompt(
        nombre, local_time_str=_hora_de_ahora()[:-3])
    return dict(prompt, content=_lo_de_ahora_al_final(prompt.get("content", "")))


class AgenteDeContactos:
    """Una instancia por sesión de Atlas, colgada de `gui.whatsapp_agente`:
    contactos y canal admin comparten la misma.
    """

    def __init__(self, gui, router=None):
        self.gui = gui
        # Router de esta clase. La barra usa el barrido para saber si terminó: sin él,
        # `hasattr(self, "router")` es falso y la barra nunca llega al 100 %.
        self.router = router
        self.canal_admin = CanalAdmin(gui)
        # Pendientes: `{chat_id: {"nombre", "nota", "ts"}}`. Solo en memoria;
        # tras un reinicio, el aviso ya enviado sigue en WhatsApp.
        self._pendientes: dict = {}
        # Última pregunta «¿a cuál?» al usuario: `(lo_preguntado, [(chat_id, nombre)])`.
        # Si responde con uno de los candidatos, ese es el chat.
        self._ofrecidos: tuple = ("", [])
        #: Último aviso urgente por chat, para no repetirlo si el contacto
        #: insiste en menos de `_MIN_SEGUNDOS_ENTRE_AVISOS`.
        self._ultimo_aviso: dict = {}
        # Espera abierta de cada chat antes de contestar: `{chat_id: Task}`.
        self._esperas: dict = {}
        # Chats en los que ya se avisó por consola de la espera al usuario, para no repetirlo.
        self._anunciada_la_cortesia: dict = {}
        # Momento del primer mensaje del grupo que se está esperando: `{chat_id: float}`.
        self._inicio_del_grupo: dict = {}
        # Contador de mensajes por chat: `{chat_id: int}`. Si cambia mientras el modelo redacta,
        # la respuesta ya es vieja y se descarta.
        self._generacion: dict = {}
        # Referencia fuerte a cada tarea de fondo mientras corre: `asyncio` solo guarda
        # referencias débiles y el recolector puede destruirla a mitad.
        self._tareas_vivas: set = set()
        #: Chats cuyo grupo en espera trae mensajes atrasados.
        self._grupos_atrasados: set = set()
        # Lista de `(nombre, texto, demora, es_nota, esperan_respuesta)` con lo que se
        # cuenta al usuario sin interrumpirlo. Ver `_anotar_para_reportar`.
        self._por_reportar: list = []
        self._tarea_del_reporte = None
        # Un cerrojo por chat: nunca hay dos respuestas a la vez para la misma persona.
        self._cerrojos: dict = {}
        # Momento de llegada de lo último de la sincronización inicial.
        # Ver `anotar_actividad_de_sincronizacion` y `revisar_al_conectar`.
        self._ultima_actividad_de_sync = time.time()
        # Fotos y documentos enviados por «Tú»: `[{"ruta", "tipo", "nombre", "ts"}]`.
        # Resuelven «esta foto» después; la imagen se consume al mirarla.
        self._lo_que_mando_el_dueno: list = []
        # Bloqueos decididos por Atlas que WhatsApp no confirmó: `{chat_id: ts}`.
        # Ver `_SEGUNDOS_TRAS_UN_BLOQUEO_FALLIDO`.
        self._bloqueo_fallido: dict = {}
        # Chats con un recado en envío en `_transmitir`, que espera el resultado. Un fallo
        # fuera de aquí es un reintento del router, que nadie espera.
        self._recados_en_mano: set = set()
        # Chats con un reintento del router pendiente por un recado fallido. Un reloj
        # propio no basta: el router no programa otro mientras exista.
        self._recado_en_reintento: set = set()
        self._reintentos_del_reporte = 0
        # Cliente de System One para elegir contacto. None usa el del rol `search_cortex` en
        # Ajustes (ver `agenda.resolver`). En pruebas, uno falso.
        self.jev = None

    # Canal admin

    def resumen_pendientes(self) -> str:
        """Devuelve lo que se inyecta en el prompt principal: nombres y lo que necesita
        cada contacto en espera.
        """
        # Un contacto bloqueado no espera respuesta. Se filtra aquí por si la marca llegó por
        # otra vía; `router._ev_blocklist` ya lo quita de la lista.
        esperando = {chat_id: info for chat_id, info in self._pendientes.items()
                     if not almacen.esta_bloqueado(chat_id)}
        # Muestra solo los pendientes más recientes (`_PENDIENTES_A_LA_VISTA`); el resto se cuenta
        # y se busca por nombre con `_pendiente_por_nombre`.
        sobran = max(0, len(esperando) - _PENDIENTES_A_LA_VISTA)
        if sobran:
            recientes = set(sorted(esperando, key=lambda c: float(esperando[c].get("ts") or 0.0),
                                   reverse=True)[:_PENDIENTES_A_LA_VISTA])
            esperando = {c: info for c, info in esperando.items() if c in recientes}
        bloques = []
        if esperando:
            lineas = ["## CONTACTOS DE WHATSAPP ESPERANDO TU DIRECCIÓN", ""]
            for info in esperando.values():
                lineas.append(f"- **{info['nombre']}**: {info['nota']}")
            if sobran:
                lineas.append(f"- …y {sobran} más, que esperan desde antes. Si {nombre_del_usuario()} "
                              f"nombra a uno que no salga aquí, usa su nombre igual: el sistema lo "
                              f"encuentra.")
            lineas.append(
                f"\nSi {nombre_del_usuario()} te dice qué hacer con alguno de estos, usa el "
                "campo `send_whatsapp` con el NOMBRE tal como aparece arriba -- ver "
                "\"Contactos de WhatsApp\" en tus instrucciones."
            )
            bloques.append("\n".join(lineas))
        # Contactos con encargo reciente, sin caducidad. Salen de la libreta
        # (`almacen.encargos_recientes`), no de la memoria del proceso.
        ya_arriba = {agenda.plano(str(info.get("nombre") or "")) for info in esperando.values()}
        a_mano = [fila for fila in almacen.encargos_recientes(_CONTACTOS_A_MANO + len(esperando))
                  if fila[0] not in esperando and agenda.plano(fila[1]) not in ya_arriba]
        a_mano = a_mano[:_CONTACTOS_A_MANO]
        if a_mano:
            ahora = time.time()
            lineas = ["## CONTACTOS DE WHATSAPP QUE YA TIENES A MANO", ""]
            for chat_id, nombre, ts, como_lo_llama in a_mano:
                otros = [d for d in reversed(como_lo_llama) if d != agenda.plano(nombre)][:2]
                dices = f"le dices {' o '.join(f'«{d}»' for d in otros)}; " if otros else ""
                marca = ", bloqueado" if almacen.esta_bloqueado(chat_id) else ""
                lineas.append(f"- **{nombre}** ({dices}le hiciste un encargo "
                              f"{describir_demora(ahora - ts)}{marca})")
            lineas.append(
                "\nPara cualquiera de estos, en `to` va el nombre TAL CUAL aparece aquí (o como "
                "le dices): se reconoce al momento, sin volver a buscar ni a preguntar. Y lo mismo "
                "con cualquiera al que ya le hayas hecho un encargo aunque no salga aquí: si lo "
                "recuerdas de esta conversación o de tu memoria de otros días, pon ese nombre."
            )
            bloques.append("\n".join(lineas))
        return "\n\n".join(bloques)

    def recuerdo_de_contactos(self, texto: str) -> tuple:
        """Devuelve `(bloque, nombres)` de los contactos que `texto` nombra, solo entre los
        de encargo reciente.

        Del encargo se guardan solo las instrucciones del usuario (`AUTOR_USUARIO_INSTRUCCION`).
        """
        dicho = f" {agenda.plano(texto)} "
        if not dicho.strip():
            return "", []
        candidatos = []
        for chat_id, nombre, ts, como_lo_llama in almacen.encargos_recientes(_RECORDADOS_QUE_SE_MIRAN):
            completo = agenda.plano(nombre)
            enteros = {completo, *como_lo_llama} - {""}
            sueltas = {p for p in completo.split() if len(p) >= 3} - enteros
            casan = [(1, len(f.split())) for f in enteros if f" {f} " in dicho]
            casan += [(0, 1) for p in sueltas if f" {p} " in dicho]
            if casan:
                candidatos.append((max(casan), chat_id, nombre, ts, como_lo_llama))
        if not candidatos:
            return "", []
        mejor = max(c[0] for c in candidatos)
        elegidos = [c for c in candidatos if c[0] == mejor][:_RECORDADOS_POR_TURNO]
        ahora = time.time()
        usuario = nombre_del_usuario()
        lineas = ["## LO QUE RECUERDAS DE QUIEN NOMBRA (WHATSAPP)", "",
                  f"{usuario} nombra en este mensaje a alguien a quien ya le hiciste un encargo por "
                  "WhatsApp. Ya lo tienes: en `to` va el nombre tal cual sale aquí y se reconoce al "
                  "momento, sin buscarlo ni preguntar a cuál.", ""]
        if len(elegidos) > 1:
            lineas += ["Casan varios con lo que dijo: pon el que corresponda y, si por el mensaje "
                       "no se sabe cuál, pregúntale.", ""]
        for _casa, chat_id, nombre, ts, como_lo_llama in elegidos:
            otros = [d for d in reversed(como_lo_llama) if d != agenda.plano(nombre)][:2]
            dices = f"le dices {' o '.join(f'«{d}»' for d in otros)}; " if otros else ""
            marca = ", bloqueado" if almacen.esta_bloqueado(chat_id) else ""
            lineas.append(f"- **{nombre}** ({dices}último encargo {describir_demora(ahora - ts)}{marca})")
            encargos = [m for m in almacen.historial(chat_id)
                        if m.get("quien") == AUTOR_USUARIO_INSTRUCCION and str(m.get("texto") or "").strip()]
            if encargos:
                lineas.append(f"  Lo que {usuario} te encargó para esta persona:")
            for m in encargos[-_ENCARGOS_RECORDADOS:]:
                encargo = " ".join(str(m.get("texto")).split())
                if len(encargo) > _CARACTERES_POR_ENCARGO:
                    encargo = encargo[:_CARACTERES_POR_ENCARGO].rsplit(" ", 1)[0] + "…"
                lineas.append(f"  - {m.get('cuando') or '?'} · «{encargo}»")
        return "\n".join(lineas), [c[2] for c in elegidos]

    def resolver_pendiente(self, chat_id: str) -> None:
        """Quita un contacto de la lista de espera sin enviarle nada.

        Lo llama el usuario cuando lo resuelve desde su teléfono; si no se avisa, el contacto
        queda pendiente para siempre.
        """
        self._pendientes.pop(chat_id, None)

    def _pendiente_por_nombre(self, nombre: str) -> Optional[str]:
        """Devuelve el chat_id del contacto en espera que es `nombre`, o None si no hay
        exactamente uno.

        Coincide con el nombre entero, sin tildes ni mayúsculas, o si todas sus palabras
        están en el pendiente.
        """
        buscado = agenda.sin_tildes(nombre or "").split()
        if not buscado:
            return None
        encontrados = []
        for chat_id, info in self._pendientes.items():
            suyo = agenda.sin_tildes(str(info.get("nombre") or "")).split()
            if (suyo and (suyo == buscado or set(buscado) <= set(suyo))
                    and not almacen.esta_bloqueado(chat_id)):
                encontrados.append(chat_id)
        return encontrados[0] if len(encontrados) == 1 else None

    def _candidato_ofrecido(self, nombre: str):
        """Devuelve `(chat_id, nombre)` si `nombre` es un candidato de la última pregunta
        «¿a cuál?», o None.

        Sin reloj: vale hasta la siguiente pregunta o hasta que `_resolver_destinatario`
        lo quita.
        """
        dicho = agenda.plano(nombre)
        _preguntado, candidatos = self._ofrecidos
        if not dicho or not candidatos:
            return None
        exactos = [c for c in candidatos if agenda.plano(c[1]) == dicho]
        if len(exactos) == 1:
            return exactos[0]
        palabras = set(dicho.split())
        encajan = [c for c in candidatos if palabras <= set(agenda.plano(c[1]).split())]
        return encajan[0] if len(encajan) == 1 else None

    async def _resolver_destinatario(self, nombre: Optional[str], chat_id: Optional[str],
                                     que_pidio: str, contexto: str = "",
                                     recado: str = "", accion: str = ""):
        """Devuelve (chat_id, nombre, info_pendiente, dichos), o None si no hay nadie, hay
        varios parecidos o es el chat propio.

        Único punto que decide el destinatario: la guarda del chat propio va aquí.
        """
        usuario = nombre_del_usuario()
        del_pendiente = None if chat_id else self._pendiente_por_nombre(nombre or "")
        chat_resuelto = chat_id or del_pendiente
        info_pendiente = self._pendientes.get(chat_resuelto) if chat_resuelto else None
        # Si el chat salió de la lista de espera, el nombre es el de esa persona y no
        # el buscado: los avisos deben decir a quién afectan.
        nombre_resuelto = ((info_pendiente or {}).get("nombre") if del_pendiente else None) or nombre
        recado = (recado or "").strip() or None
        accion = (accion or "").strip() or None

        # Lo que dijo el usuario al preguntarle «¿a cuál?», si lo actual es su respuesta.
        # Así, «Dani» seguido de «J-Daniel» deja aprendido qué Dani es J-Daniel.
        preguntado = ""
        if not chat_resuelto:
            elegido = self._candidato_ofrecido(nombre or "")
            if elegido:
                chat_resuelto, nombre_resuelto = elegido
                preguntado = self._ofrecidos[0]
                self._ofrecidos = ("", [])
                print(f"[WhatsApp/Agente] '{nombre}' -> uno (decidió: lo eligió él entre los "
                      f"que se le ofrecieron)")

        if not chat_resuelto:
            # La agenda (`agenda.resolver`) decide quién es, nunca el modelo conversacional.
            # jev solo desempata con lo dicho y con la acción del recado.
            para_jev = "\n".join(x for x in (
                contexto,
                f"Recado para esa persona: {recado}" if recado else "",
                f"Lo que hay que hacer: {accion}" if accion else "") if x)
            t0 = time.perf_counter()
            resuelto = await agenda.resolver(nombre or "", contexto=para_jev, api=self.jev)
            print(f"[WhatsApp/Agente] '{nombre}' -> {resuelto.get('estado')} "
                  f"(decidió: {resuelto.get('por')}, {(time.perf_counter() - t0) * 1000:.0f} ms)")
            if resuelto["estado"] == "ninguno":
                await self.canal_admin.avisar(
                    f"{usuario} te pidió {que_pidio} a '{nombre}' pero no encontraste ningún "
                    f"chat de WhatsApp con ese nombre. Dile que no tienes registrado a nadie "
                    f"así, y pregúntale si esa persona ya te ha escrito antes o si te puede "
                    f"confirmar el nombre exacto.",
                    respaldo=f"No tengo ningún chat guardado con el nombre '{nombre}'. "
                             f"¿Te ha escrito antes, o me confirmas cómo se llama?",
                    sobre=nombre, recado=recado, accion=accion,
                )
                return None
            if resuelto["estado"] == "varios":
                self._ofrecidos = (nombre or "", list(resuelto["candidatos"][:5]))
                listado = ", ".join(n for _cid, n in resuelto["candidatos"][:5])
                await self.canal_admin.avisar(
                    f"{usuario} te pidió {que_pidio} a '{nombre}' pero encontraste más de un "
                    f"contacto que podría ser ese: {listado}. Pregúntale a cuál se refería.",
                    respaldo=f"Tengo varios que podrían ser '{nombre}': {listado}. ¿A cuál?",
                    sobre=listado, recado=recado, accion=accion,
                )
                return None
            chat_resuelto, nombre_resuelto = resuelto["chat"], resuelto["nombre"]

        # Nunca se envía al chat propio: el canal admin lo leería como dicho por el usuario
        # y se crearía un bucle.
        if self._es_el_chat_propio(chat_resuelto):
            print(f"[WhatsApp/Agente] '{nombre}' resolvió al chat propio del usuario; no se hace nada (sería un bucle).")
            await self.canal_admin.avisar(
                f"{usuario} te pidió {que_pidio} a '{nombre}', pero eso apunta a su propio "
                f"chat contigo, no al de otra persona. Dile que no le encontraste ese contacto "
                f"y pregúntale a quién se refería.",
                respaldo=f"No encontré a '{nombre}' entre tus contactos, eso apunta a tu propio chat. ¿A quién te refieres?",
                recado=recado, accion=accion,
            )
            return None

        de_verdad = (nombre_resuelto
                     or (info_pendiente["nombre"] if info_pendiente else None)
                     or almacen.nombre_de(chat_resuelto))
        nombre_final = de_verdad or "el contacto"
        # Lo resuelto no caduca ni se vuelve a buscar: `_transmitir` lo anota con
        # `almacen.anotar_encargo` al confirmar a quién se refería.
        dichos = [agenda.plano(d) for d in dict.fromkeys((preguntado, nombre, de_verdad))
                  if d and not agenda.parece_telefono(d)]
        return chat_resuelto, nombre_final, info_pendiente, [d for d in dichos if d]

    async def transmitir(self, nombre: Optional[str], chat_id: Optional[str],
                         instruccion: str, accion: str = "", adjuntos=None,
                         contexto: str = "", base_adjuntos: str = "",
                         node_id: str = "", momento: Optional[dict] = None,
                         rutas_suyas: Optional[list] = None, al_panel: bool = False) -> bool:
        """Hace llegar al contacto algo que pidió el usuario; devuelve si el envío salió.

        Corre como tarea que nadie espera: un fallo se comunica al usuario.
        `rutas_suyas` limita los ficheros que pueden salir.
        """
        # La marca de panel vale solo para esta tarea y lo que ella espera; otro encargo
        # a la vez no la hereda. La pone `avisos.con_el_panel`.
        with con_el_panel(al_panel):
            try:
                return bool(await self._transmitir(nombre, chat_id, instruccion, accion=accion,
                                                   adjuntos=adjuntos, contexto=contexto,
                                                   base_adjuntos=base_adjuntos, node_id=node_id,
                                                   momento=momento,
                                                   **({"rutas_suyas": list(rutas_suyas)} if rutas_suyas else {})))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[WhatsApp/Agente] Falló el encargo para '{nombre or chat_id}': "
                      f"{type(e).__name__}: {e}")
                traceback.print_exc()
                quien = nombre or almacen.nombre_de(chat_id or "") or "ese contacto"
                try:
                    await self.canal_admin.avisar(
                        f"{nombre_del_usuario()} te pidió hacerle llegar algo a {quien} por WhatsApp y "
                        f"falló por dentro ({type(e).__name__}: {e}), así que no sabes si le llegó. "
                        f"Díselo en una frase, sin dar nada por hecho, y pregúntale si lo intentas otra vez.",
                        respaldo=f"Se me cruzó un error al mandarle eso a {quien} y no sé si le llegó. "
                                 f"¿Lo intento otra vez?",
                        sobre=quien)
                except Exception as e2:
                    print(f"[WhatsApp/Agente] Y tampoco se le pudo avisar al dueño: {e2}")
                return False

    async def _transmitir(self, nombre: Optional[str], chat_id: Optional[str],
                          instruccion: str, accion: str = "", adjuntos=None,
                          contexto: str = "", base_adjuntos: str = "",
                          node_id: str = "", momento: Optional[dict] = None,
                          rutas_suyas: Optional[list] = None) -> bool:
        """Hace llegar al contacto lo pedido; si el nombre no se resuelve, avisa.
        Sin `instruccion` y con `chat_id`, solo limpia el pendiente.
        Con mensaje, el orden es: desbloquear, mensaje, ficheros y bloquear.
        """
        usuario = nombre_del_usuario()
        instruccion = (instruccion or "").strip()
        accion = str(accion or "").strip().lower()
        if accion not in ("bloquear", "desbloquear"):
            accion = ""
        adjuntos = [str(a).strip() for a in (adjuntos or []) if str(a or "").strip()]

        pendiente = []
        if accion:
            pendiente.append(f"{accion}le en WhatsApp")
        if adjuntos:
            pendiente.append("mandarle " + ", ".join(f"«{a}»" for a in adjuntos))
        que_pidio = ("avisarle algo" if instruccion or not pendiente
                     else " y ".join(pendiente))
        destino = await self._resolver_destinatario(
            nombre, chat_id, que_pidio, contexto=contexto,
            recado=instruccion, accion=" y ".join(pendiente))
        if destino is None:
            return False
        chat_resuelto, nombre_final, _info, dichos = destino

        if accion == "desbloquear" and not almacen.esta_bloqueado(chat_resuelto):
            # No se manda el desbloqueo si el contacto no está bloqueado: el motor lo daría por
            # aplicado y el aviso sería falso. Se avisa en su lugar.
            print(f"[WhatsApp/Agente] {nombre_final} no figura bloqueado; no se manda el desbloqueo.")
            await self.canal_admin.avisar(
                f"{usuario} te pidió desbloquear a '{nombre}' en WhatsApp. Ese nombre te lleva a "
                f"{nombre_final}, pero {nombre_final} NO figura como bloqueado, así que no mandaste "
                f"ninguna orden. Díselo, y pregúntale si se refería a otra persona.",
                respaldo=f"{nombre_final} no figura como bloqueado, así que no hice nada. "
                         f"¿Te referías a otra persona?",
                sobre=nombre_final, recado=instruccion or None,
                accion=" y ".join(pendiente) or None)
            return False
        # Guarda el encargo en `almacen.anotar_encargo`: sobrevive a un reinicio de Atlas.
        almacen.anotar_encargo(chat_resuelto, dichos)
        if accion == "desbloquear":
            if not await self.bloquear_contacto(chat_resuelto, nombre_final,
                                                por="usuario", bloquear=False):
                return False
        elif almacen.esta_bloqueado(chat_resuelto) and (instruccion or adjuntos):
            # A un contacto bloqueado no se le envía nada, ni siquiera por encargo: WhatsApp
            # no lo entregaría y el aviso al usuario sería falso.
            print(f"[WhatsApp/Agente] {nombre_final} está bloqueado; no se le manda nada.")
            await self.canal_admin.avisar(
                f"{usuario} te pidió hacerle llegar algo a {nombre_final}, pero lo tienes "
                f"BLOQUEADO en WhatsApp y no le llega nada. Díselo, y que si quiere que se lo "
                f"mandes te diga primero «desbloquea a {nombre_final}».",
                respaldo=f"{nombre_final} está bloqueado, así que no le llega nada. Si quieres "
                         f"que se lo mande, dime «desbloquea a {nombre_final}».",
                sobre=nombre_final, recado=instruccion or None,
                accion=("mandarle " + ", ".join(f"«{a}»" for a in adjuntos)) if adjuntos else None,
            )
            return False

        self._pendientes.pop(chat_resuelto, None)
        salio_el_recado = True
        salieron = []
        if instruccion:
            salio_el_recado = await self._llevar_el_recado(chat_resuelto, nombre_final, instruccion)
            if (salio_el_recado is False and accion != "bloquear"
                    and chat_resuelto not in self._recado_en_reintento):
                # Si el recado no salió y el router no tiene reintento para el chat, se avisa al
                # usuario. Un reloj vivo no cuenta como reintento.
                await self._avisar_que_el_recado_no_salio(chat_resuelto, nombre_final, instruccion)
        if adjuntos:
            salieron = await self._mandar_adjuntos(chat_resuelto, nombre_final, adjuntos,
                                                   base_adjuntos, node_id=node_id, momento=momento,
                                                   **({"rutas_suyas": rutas_suyas} if rutas_suyas else {}))
            if salieron and not instruccion and not accion:
                # Un fichero no se envía suelto: sin `message`, el agente del chat redacta la
                # frase. Va después de los ficheros y solo si salió algo.
                await self._llevar_el_recado(
                    chat_resuelto, nombre_final,
                    self._recado_de_lo_que_le_llega(salieron, contexto))
        # Cuenta como salido el recado escrito, no el susurro encolado (None, aún no dicho). Si
        # había ficheros, también debe haber salido alguno.
        salio = ((not instruccion or salio_el_recado is True)
                 and (not adjuntos or bool(salieron)))
        if accion == "bloquear" and salio_el_recado is None:
            # Si está al teléfono, el recado va encolado en la llamada. No se bloquea a mitad:
            # cortar lo dejaría a medias.
            print(f"[WhatsApp/Agente] {nombre_final} está al teléfono; el recado va en la llamada "
                  f"y no se le bloquea a mitad.")
            await self.canal_admin.avisar(
                f"{usuario} te pidió decirle algo a {nombre_final} y después bloquearle en WhatsApp. "
                f"{nombre_final} está al teléfono contigo: el recado se lo dices en la llamada, y NO "
                f"le bloqueaste a mitad de ella. Cuéntaselo en una frase y que te diga si le "
                f"bloqueas al colgar.",
                respaldo=f"{nombre_final} está al teléfono: el recado se lo digo en la llamada, pero "
                         f"no le bloqueé a mitad. ¿Le bloqueo cuando cuelgue?",
                sobre=nombre_final, accion="bloquearle en WhatsApp")
            return False
        if accion == "bloquear" and not salio_el_recado:
            # Si el recado no salió, no se bloquea: el bloqueo cancelaría el reintento y el recado
            # nunca llegaría. Se avisa con las dos cosas pendientes.
            router = getattr(self, "router", None)
            if hasattr(router, "olvidar_la_entrega_fallida"):
                router.olvidar_la_entrega_fallida(chat_resuelto)
            print(f"[WhatsApp/Agente] El recado para {nombre_final} no salió; no se le bloquea.")
            await self.canal_admin.avisar(
                f"{usuario} te pidió decirle algo a {nombre_final} y después bloquearle en WhatsApp, "
                f"pero el recado NO salió, así que tampoco le bloqueaste: bloqueado ya no le "
                f"llegaría nunca. Cuéntaselo en una o dos frases y que decida.",
                respaldo=f"El recado para {nombre_final} no salió, así que todavía no le bloqueé. "
                         f"¿Lo intento otra vez, o le bloqueo sin más?",
                sobre=nombre_final, recado=instruccion, accion="bloquearle en WhatsApp")
            return False
        if accion == "bloquear":
            await self.bloquear_contacto(chat_resuelto, nombre_final, por="usuario")
        return salio

    async def _llevar_el_recado(self, chat_resuelto: str, nombre_final: str,
                                instruccion: str) -> Optional[bool]:
        """Lleva el recado a un chat ya resuelto.

        Devuelve True si salió por escrito, False si no salió y None si está al teléfono: el
        susurro queda en la llamada, aún no dicho.
        """
        usuario = nombre_del_usuario()
        depuracion.log_instruccion_usuario(chat_resuelto, nombre_final, usuario, instruccion)
        almacen.anotar_mensaje(chat_resuelto, AUTOR_USUARIO_INSTRUCCION, instruccion)

        # Al teléfono, el recado se susurra en la llamada, nunca por escrito: `_responder`
        # escribiría a quien está hablando con Atlas.
        if self._susurrar_en_la_llamada(chat_resuelto, instruccion, nombre_final):
            return None

        self._recados_en_mano.add(chat_resuelto)
        self._recado_en_reintento.discard(chat_resuelto)
        try:
            return bool(await self._responder(chat_resuelto, nombre_final, transmitiendo=True))
        finally:
            self._recados_en_mano.discard(chat_resuelto)

    def _susurrar_en_la_llamada(self, chat_id: str, instruccion: str,
                                nombre_contacto: str) -> bool:
        """Mete el susurro en la llamada viva de ese chat; devuelve si lo consiguió.

        El turno se arma como `_turnos_del_chat`, sin que el contacto lo vea; la etiqueta
        sale de `_etiquetas`.
        """
        whatsapp = getattr(self.gui, "whatsapp", None)
        cabeza = getattr(whatsapp, "_llamada_en_curso", None)
        if cabeza is None:
            return False
        # Se compara la persona, no la cadena: el JID del teléfono y el `@lid` (o el
        # sufijo del aparato) pueden referirse al mismo chat.
        suyo = str(getattr(cabeza, "chat_id", None) or "")
        if suyo != chat_id and not (
                agenda.identificador_base(suyo)
                and agenda.identificador_base(suyo) == agenda.identificador_base(chat_id or "")) \
                and not almacen._es_el_mismo_chat(almacen._sin_dispositivo(suyo),
                                                  almacen._sin_dispositivo(chat_id or "")):
            return False
        # Solo se susurra con la llamada descolgada (`contesto`): si sigue sonando, nadie la oye.
        # Sin atendedora se escribe como siempre.
        atendedora = getattr(whatsapp, "_atendedora", None)
        if atendedora is not None and not getattr(atendedora, "contesto", False):
            print(f"[WhatsApp] La llamada con {nombre_contacto} aún no está descolgada: se le escribe.")
            return False
        try:
            cabeza.turnos.append({
                "role": "user",
                "content": f"{_etiquetas(nombre_contacto)[AUTOR_USUARIO_INSTRUCCION]}: {instruccion}",
            })
            print(f"[WhatsApp] Susurro entregado a la llamada con "
                  f"{nombre_contacto}: '{instruccion[:60]}'")
            return True
        except Exception as e:
            print(f"[WhatsApp] No pude susurrarle en la llamada: {e}")
            return False

    def _se_puede_bloquear(self, chat_id: str) -> bool:
        """Indica si se puede bloquear el chat: solo a una persona, nunca a un grupo ni al
        chat propio.

        El motor lo vuelve a comprobar (`chatABloquear`).
        """
        return (bool(chat_id) and chat_id.endswith(("@lid", "@s.whatsapp.net"))
                and not self._es_el_chat_propio(chat_id))

    def _olvidar_el_chat(self, chat_id: str) -> None:
        """Cancela lo pendiente con el chat: el conversacional, la espera de agrupar mensajes
        y el reintento fallido.

        Tras bloquear, no queda nada que le pueda volver a llegar.
        """
        self._pendientes.pop(chat_id, None)
        espera = self._esperas.pop(chat_id, None)
        if espera is not None and not espera.done():
            espera.cancel()
        self._inicio_del_grupo.pop(chat_id, None)
        self._grupos_atrasados.discard(chat_id)
        self._anunciada_la_cortesia.pop(chat_id, None)
        router = getattr(self, "router", None)
        if hasattr(router, "olvidar_la_entrega_fallida"):
            router.olvidar_la_entrega_fallida(chat_id)

    async def bloquear_contacto(self, chat_id: str, nombre: str, motivo: str = "",
                                por: str = "atlas", bloquear: bool = True):
        """Bloquea o desbloquea el chat de WhatsApp y avisa al dueño.

        Devuelve True si WhatsApp lo aplicó, False si no, None si no confirmó. Solo True marca el
        contacto como bloqueado.
        """
        usuario = nombre_del_usuario()
        verbo = "bloquear" if bloquear else "desbloquear"
        hecho = "bloqueado" if bloquear else "desbloqueado"
        if not self._se_puede_bloquear(chat_id):
            print(f"[WhatsApp/Agente] No se bloquea {chat_id!r}: no es una persona, o es el chat propio.")
            if por == "usuario":
                await self.canal_admin.avisar(
                    f"{usuario} te pidió {verbo} a {nombre}, "
                    f"pero ese chat no es el de una persona (es un grupo, o es su propio chat) y "
                    f"eso no se bloquea. Díselo corto.",
                    respaldo=f"A {nombre} no lo puedo {verbo}: "
                             f"no es el chat de una persona.",
                    sobre=nombre)
            return False

        puente = getattr(self.gui, "whatsapp_bridge", None)
        if not hasattr(puente, "bloquear"):
            ok = False
            print("[WhatsApp/Agente] El puente no sabe bloquear (motor sin `block`).")
        else:
            try:
                ok = await puente.bloquear(chat_id, bool(bloquear))
            except Exception as e:
                ok = False
                print(f"[WhatsApp/Agente] Falló la orden de {verbo} a {nombre}: {e}")
        depuracion.log_accion_ejecutada(
            chat_id, nombre, "Bloqueo" if bloquear else "Desbloqueo",
            {True: "CONFIRMADO", False: "FALLO", None: "SIN CONFIRMAR"}.get(ok, str(ok)),
            f"por={por} motivo={motivo!r}")

        if ok is True:
            almacen.marcar_bloqueado(chat_id, bool(bloquear), por=por)
            self._bloqueo_fallido.pop(chat_id, None)
            if bloquear:
                self._olvidar_el_chat(chat_id)
            print(f"[WhatsApp/Agente] {nombre} {hecho} en WhatsApp (lo decidió: {por}).")
            if por == "atlas":
                porque = motivo or "la conversación se volvió acoso"
                await self.canal_admin.avisar(
                    f"Acabas de BLOQUEAR en WhatsApp a {nombre}, por tu cuenta, porque: {porque}. "
                    f"Cuéntaselo a {usuario} YA, en una o dos frases: a quién bloqueaste, por qué, "
                    f"y que si quiere deshacerlo te diga «desbloquea a {nombre}».",
                    respaldo=f"Bloqueé a {nombre} en WhatsApp: {porque}. Si quieres deshacerlo, "
                             f"dime «desbloquea a {nombre}».",
                    sobre=nombre)
            elif bloquear:
                await self.canal_admin.avisar(
                    f"Hiciste lo que {usuario} te pidió: {nombre} ya está bloqueado en WhatsApp. "
                    f"Confírmaselo en una frase, y que se deshace diciéndote «desbloquea a {nombre}».",
                    respaldo=f"Listo, bloqueé a {nombre} en WhatsApp. Si cambias de idea, "
                             f"dime «desbloquea a {nombre}».",
                    sobre=nombre)
            else:
                await self.canal_admin.avisar(
                    f"Hiciste lo que {usuario} te pidió: {nombre} ya está desbloqueado en "
                    f"WhatsApp y puede volver a escribirle. Confírmaselo en una frase.",
                    respaldo=f"Listo, desbloqueé a {nombre}: ya puede escribirte otra vez.",
                    sobre=nombre)
            return ok

        # Con False o None la acción no se aplicó, y el aviso lo dice.
        # Si la decidió Atlas, el aviso incluye el motivo.
        print(f"[WhatsApp/Agente] WhatsApp no confirmó el {'bloqueo' if bloquear else 'desbloqueo'} "
              f"de {nombre} (acuse={ok}).")
        porque = f" porque {motivo}" if (motivo and por == "atlas") else ""
        await self.canal_admin.avisar(
            f"Intentaste {verbo} a {nombre} en WhatsApp{porque}, "
            f"pero WhatsApp no lo confirmó, así que NO está {hecho}. Díselo a {usuario} en una o "
            f"dos frases, sin dar por hecho nada, y que si quiere lo haga él desde el teléfono.",
            respaldo=(f"No pude confirmar que {nombre} quedara {hecho} en WhatsApp{porque}. "
                      f"Si quieres, hazlo tú desde el teléfono."),
            sobre=nombre)
        return ok

    # Fotos y documentos para un contacto

    def recordar_lo_que_mando_el_dueno(self, ruta: str, tipo: str = "imagen",
                                       nombre: str = "", pie: Optional[str] = None,
                                       con: str = "", canal: str = "whatsapp",
                                       enviado: Optional[float] = None, message_id: str = "") -> None:
        """Registra cada foto o documento que envía el dueño. `con`: texto exacto con que entra en
        la cola. `pie`: lo escrito con el fichero, "" si nada, None si no se sabe. `enviado`:
        hora según WhatsApp.
        """
        if not ruta or not os.path.isfile(ruta):
            return
        self._lo_que_mando_el_dueno.append({
            "ruta": ruta, "tipo": tipo, "ts": time.time(),
            # Orden de llegada (`conversational_loop.anotar_llegada`).
            "orden": time.perf_counter(),
            "nombre": nombre or os.path.basename(ruta),
            "sin_texto": pie is not None and not str(pie).strip(),
            "pie": str(pie or "").strip()[:1500], "con": con, "canal": canal,
            "enviado": float(enviado) if enviado else None, "message_id": str(message_id or "")})
        del self._lo_que_mando_el_dueno[:-_TOPE_DE_LO_QUE_MANDO_EL_DUENO]

    def lo_que_mando_hace_poco(self, momento: Optional[dict] = None, entrando: int = 0) -> str:
        """Devuelve lo que el dueño mandó en la última media hora, con su ruta, o "" si nada.

        Con varios no elige: lo decide quien llama. Con `momento`, incluye los pegados a
        ese mensaje.
        """
        ahora = time.time()
        recientes = [x for x in self._lo_que_mando_el_dueno
                     if x["tipo"] != "sticker" and os.path.isfile(x["ruta"])
                     and ahora - x["ts"] <= _SEGUNDOS_DE_LO_RECIENTE]
        pegados = []
        if momento:
            antes = [x for x in recientes if _llego_antes(x, momento)]
            pegados = encadenados([x for x in recientes if not _llego_antes(x, momento)], momento["llego"],
                                  momento.get("canal", "whatsapp"))
            recientes = antes + pegados
        lineas = []
        for x in recientes:
            hace = ahora - x["ts"]
            # Nombre puesto por quien creó el fichero: se limpia para no cerrar las comillas.
            nombre = re.sub(r"[`«»]", "'", " ".join(str(x["nombre"]).split()))[:120]
            cuando = "ahora mismo" if hace < 60 else describir_demora(hace)
            if es_de_ese_mensaje(x, momento):
                cuando = "viene con este mensaje"
            elif x in pegados:
                cuando = "llegó justo detrás de este mensaje, sin nada escrito"
            lineas.append(f"- {'foto' if x['tipo'] == 'imagen' else 'documento'} «{nombre}» ({cuando}): `{x['ruta']}`")
        if entrando > 0:
            lineas.append(f"- Y ahora mismo te {'está entrando 1 más' if entrando == 1 else f'están entrando {entrando} más'} "
                          "sin nada escrito, que mandó después de este mensaje. Si lo que pide va con eso, nómbralo como "
                          "él («las fotos», «el documento») y no con una ruta: antes de mandarlo o de llevarlo, el sistema "
                          "espera a que termine de entrar.")
        if not lineas:
            return ""
        return ("## LO QUE TE MANDÓ HACE POCO\nEn la última media hora, por WhatsApp o por el panel, del más viejo al "
                "más nuevo. La ruta es la que va en `ficheros`:\n" + "\n".join(lineas))

    def _lo_ultimo_del_dueno(self, referencia: str, momento: Optional[dict] = None,
                             para_otro: bool = False, entre: Optional[list] = None) -> Optional[list]:
        """Devuelve los ficheros recientes que `referencia` nombra de forma genérica, o None.

        Solo mira los últimos `_SEGUNDOS_DE_LO_RECIENTE` segundos. Manda el tipo que dice
        la palabra: "el pdf" es un PDF.
        """
        texto = " ".join(agenda.sin_tildes(referencia).split())
        if re.search(r"[\\/]|\.[a-z0-9]{1,5}$", texto):
            return None
        generica = _REFERENCIA_GENERICA.match(texto)
        if not generica:
            return None
        cosa = generica.group("cosa")
        # El plural con la misma lista: "fotos" -> "foto", "imagenes" -> "imagen".
        formas = {cosa, cosa[:-1] if cosa.endswith("s") else cosa,
                  cosa[:-2] if cosa.endswith("es") else cosa}
        extensiones = next((_EXTENSIONES_DE[f] for f in formas if f in _EXTENSIONES_DE), ())
        lo_que_sea = bool(formas & {"archivo", "fichero"}) and not para_otro
        desde_el_panel = (momento or {}).get("canal") == "panel"

        def vale(x) -> bool:
            extension = os.path.splitext(x["ruta"])[1].lower()
            if "sticker" in formas:
                return x["tipo"] == "sticker"
            if formas & set(_PALABRAS_DE_IMAGEN):
                return x["tipo"] == "imagen" or (x["tipo"] == "documento" and extension in _EXTENSIONES_DE_FOTO)
            if extensiones:
                return extension in extensiones
            return x["tipo"] != "sticker" if lo_que_sea else x["tipo"] == "documento"

        if not formas & set(_PALABRAS_DE_IMAGEN + _PALABRAS_DE_DOCUMENTO):
            return None
        ahora = time.time()
        suyos = [x for x in (self._lo_que_mando_el_dueno if entre is None else entre)
                 if vale(x) and os.path.isfile(x["ruta"])
                 and ahora - x["ts"] <= _SEGUNDOS_DE_LO_RECIENTE]
        en_plural = bool(cosa not in _PALABRAS_DE_IMAGEN + _PALABRAS_DE_DOCUMENTO
                         or re.search(_PLURAL_DE_LO_QUE_MANDO, texto))
        # Si el mensaje cita un fichero, manda la cita (por id), no «lo último».
        # Lo citado que no encaja no cuenta; si podría encajar y no está, se pregunta.
        clase = clase_de_la_cita(momento) if not en_plural else ""
        if clase:
            citado = lo_citado(self._lo_que_mando_el_dueno, momento)
            if citado is not None and vale(citado):
                if not (os.path.isfile(citado["ruta"]) and ahora - citado["ts"] <= _SEGUNDOS_DE_LO_RECIENTE):
                    return []
                if para_otro and not desde_el_panel and citado.get("canal") == "panel":
                    return []
                return [citado]
            if citado is None:
                archivo = re.search(r"\(un archivo: ([^)]*)\)\s*$", str(momento.get("citado") or ""))
                podria = vale({"ruta": "x.jpg" if clase == "imagen" else (archivo.group(1) if archivo else "x.pdf"),
                               "tipo": clase})
                if podria or (clase == "documento" and not archivo):
                    return []
        # Para otra persona, «el archivo» nunca es una foto suya. En plural, los archivos del
        # mensaje que pide el envío; si no trae, los documentos del dueño.
        if para_otro and en_plural and momento and formas & {"archivo", "fichero"}:
            todos = [x for x in self._lo_que_mando_el_dueno
                     if x["tipo"] != "sticker" and os.path.isfile(x["ruta"])
                     and ahora - x["ts"] <= _SEGUNDOS_DE_LO_RECIENTE]
            if any(es_de_ese_mensaje(x, momento) for x in todos):
                suyos = todos
        elegidos = los_de_ese_mensaje(suyos, en_plural, momento, mejor_documento=lo_que_sea)
        # Lo que vino con el mensaje (o pegado detrás) manda, aunque sea de otro tipo.
        # Si lo elegido no es eso, se pregunta.
        if momento and "sticker" not in formas:
            de_ahora = lo_de_ahora([x for x in self._lo_que_mando_el_dueno
                                    if x["tipo"] != "sticker" and os.path.isfile(x["ruta"])
                                    and ahora - x["ts"] <= _SEGUNDOS_DE_LO_RECIENTE], momento)
            if de_ahora and not any(x in de_ahora for x in elegidos):
                return []
        # Lo del panel se filtra después de elegir. Si lo elegido viene del panel y no
        # se pidió desde el panel, no sale nada y se pregunta.
        if para_otro and not desde_el_panel and any(x.get("canal") == "panel" for x in elegidos):
            return []
        return elegidos

    def _por_su_nombre(self, referencia: str, momento: Optional[dict] = None,
                       con_el_panel: bool = False) -> Optional[list]:
        """Busca por nombre (`referencia`) entre lo que el dueño mandó en la última media hora.

        Devuelve None si no hay ninguno; [] si hay varios sin cuál claro, o es del panel sin
        `con_el_panel`.
        """
        nombre = " ".join(str(referencia or "").split()).casefold()
        if not nombre or re.search(r"[\\/]", nombre):
            return None
        ahora = time.time()
        iguales = [x for x in self._lo_que_mando_el_dueno
                   if x["tipo"] != "sticker" and os.path.isfile(x["ruta"])
                   and ahora - x["ts"] <= _SEGUNDOS_DE_LO_RECIENTE
                   and nombre in (str(x.get("nombre") or "").casefold(), os.path.basename(x["ruta"]).casefold())]
        if not iguales:
            return None
        # Un mismo fichero repetido cuenta una vez. Si hay dos distintos con el mismo
        # nombre y ninguno vino con el mensaje, no se puede elegir.
        unicos = list({x["ruta"]: x for x in iguales}.values())
        elegidos = los_de_ese_mensaje(unicos, False, momento)
        if len(unicos) > 1 and not all(es_de_ese_mensaje(x, momento) for x in elegidos):
            return []
        if (not con_el_panel and (momento or {}).get("canal") != "panel"
                and any(x.get("canal") == "panel" for x in elegidos)):
            return []
        return elegidos

    def _por_su_ruta(self, referencia: str, momento: Optional[dict] = None,
                     rutas_suyas: Optional[list] = None) -> Optional[list]:
        """Devuelve el fichero cuya ruta exacta es `referencia`, si es suyo y puede salir. Nunca por
        carpeta.

        Solo rutas de `rutas_suyas` o del dueño en su turno (`momento`). None si no es suya; []
        si no sale.
        """
        texto = str(referencia or "").strip().strip("`'\"«»").strip()
        if not texto or not re.search(r"[\\/]", texto):
            return None

        def es_esa(ruta: str) -> bool:
            try:
                return os.path.normcase(os.path.abspath(ruta)) == os.path.normcase(os.path.abspath(texto))
            except (TypeError, ValueError):
                return False

        for ruta in rutas_suyas or ():
            ruta = str(ruta or "")
            if ruta and es_esa(ruta) and os.path.isfile(ruta):
                return [_entrada_de_ruta(ruta)]
        if not momento:
            return None
        for x in reversed(self._lo_que_mando_el_dueno):
            if x["tipo"] != "sticker" and es_esa(x["ruta"]) and os.path.isfile(x["ruta"]):
                if momento.get("canal") != "panel" and x.get("canal") == "panel":
                    return []
                return [x]
        return None

    def _de_la_programada(self, referencia: str, rutas_suyas: Optional[list]) -> Optional[list]:
        """Elige de `rutas_suyas` lo que `referencia` nombra de forma genérica. Nunca lo último de
        su chat.

        None si no es genérica; [] si lo es y no hay nada así.
        """
        entradas = [_entrada_de_ruta(str(r)) for r in rutas_suyas or () if str(r or "") and os.path.isfile(str(r))]
        if es_esto(referencia) is not None:
            return entradas
        return self._lo_ultimo_del_dueno(referencia, None, para_otro=True, entre=entradas)

    def _por_que_no_sale(self, referencia: str, momento: Optional[dict] = None) -> str:
        """Motivo, en texto, por el que «la foto» o «contrato.pdf» no salió hacia un contacto."""
        ahora = time.time()
        todos = [x for x in self._lo_que_mando_el_dueno
                 if x["tipo"] != "sticker" and os.path.isfile(x["ruta"])
                 and ahora - x["ts"] <= _SEGUNDOS_DE_LO_RECIENTE]
        if clase_de_la_cita(momento) and lo_citado(todos, momento) is None:
            return ("citaste algo que me mandaste y no lo tengo a mano (es de hace más de media hora, o no es "
                    "tuyo): mándamelo otra vez")
        de_ahora = lo_de_ahora(todos, momento)
        if de_ahora:
            que = "una foto" if all(x["tipo"] == "imagen" for x in de_ahora) else "un fichero"
            return f"con tu mensaje (o justo detrás) me llegó {que} y me pediste «{referencia}»: dime si es eso y lo mando"
        # Lo que encaja, sin el filtro del panel ni las dudas.
        cualquiera = self._lo_ultimo_del_dueno(referencia, None)
        # Se llama por la clase y no por `self`: puede llamarse también con un agente a medias.
        esto = es_esto(referencia) if cualquiera is None else None
        suya = (AgenteDeContactos._por_su_ruta(self, referencia, {"canal": "panel"})
                if cualquiera is None and esto is None else None)
        if esto is not None:
            # «Esto», «estos», «todo»: ver `lo_de_esto`.
            cualquiera = lo_de_esto(self._lo_que_mando_el_dueno, esto, None)
        elif suya:
            # Una ruta suya se usa sin el filtro del panel; si es del panel, se dice abajo.
            cualquiera = suya
        elif cualquiera is None:
            nombre = " ".join(str(referencia or "").split()).casefold()
            cualquiera = [x for x in todos
                          if nombre in (str(x.get("nombre") or "").casefold(), os.path.basename(x["ruta"]).casefold())]
        if (momento or {}).get("canal") != "panel" and any(x.get("canal") == "panel" for x in cualquiera):
            return ("lo último que me mandaste así fue por el panel, y a otra persona solo se lo mando si me lo "
                    "pides desde el panel")
        if esto is not None and cualquiera:
            # Hacia otra persona, «esto» es lo que vino con ese mensaje. Lo anterior, con
            # texto propio o de hace rato, no sale sin preguntar.
            return ("con ese mensaje no me llegó nada, y a otra persona «esto» solo es lo que viene con tu mensaje "
                    "(o lo que me mandas justo antes sin escribir nada): dime cuál es, o mándamelo otra vez")
        # Para otra persona, «el archivo» son documentos, no fotos.
        para_el = self._lo_ultimo_del_dueno(referencia, None, para_otro=True)
        if para_el if para_el is not None else cualquiera:
            return "hay más de uno que podría ser y no sé cuál es: dime cuál, o mándamelo otra vez"
        return "no tengo ninguna reciente que me hayas mandado por aquí"

    @staticmethod
    def _recado_de_lo_que_le_llega(nombres: list, contexto: str = "") -> str:
        """Redacta la instrucción para que el agente acompañe con sus palabras lo que llega al
        contacto.

        Describe cada cosa (una imagen, un PDF), no su nombre técnico. `contexto` dice de qué va.
        """
        clases = {
            (".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"): "una imagen",
            (".mp4", ".mov", ".webm", ".mkv"): "un vídeo",
            (".mp3", ".ogg", ".m4a", ".wav", ".opus"): "un audio",
            (".pdf",): "un PDF",
            (".doc", ".docx"): "un documento de Word",
            (".xls", ".xlsx", ".csv"): "una hoja de cálculo",
            (".ppt", ".pptx"): "una presentación",
            (".zip",): "un proyecto comprimido",
        }
        que = []
        for n in nombres:
            ext = os.path.splitext(str(n).lower())[1]
            clase = next((c for exts, c in clases.items() if ext in exts), None)
            que.append(clase if clase else f"el archivo «{os.path.basename(str(n))}»")
        lo_que = ", ".join(dict.fromkeys(que)) or "lo que te pidió"
        usuario = nombre_del_usuario()
        pidio = f" Lo que pidió {usuario}: «{str(contexto).strip()[:300]}»." if str(contexto or "").strip() else ""
        return (f"Acabas de mandarle, de parte de {usuario}, {lo_que}.{pidio} Escríbele unas "
                f"palabras tuyas que lo acompañen: qué le llega y que se lo manda {usuario}. "
                f"Corto y natural, como quien le pasa algo a un conocido.")

    async def _mandar_adjuntos(self, chat_id: str, nombre: str, adjuntos: list,
                               base: str = "", node_id: str = "",
                               momento: Optional[dict] = None,
                               rutas_suyas: Optional[list] = None) -> list:
        """Envía al contacto lo pedido por el dueño; devuelve los nombres enviados (lista vacía si
        nada).

        Si `momento` no deja claro qué pidió, no manda nada y pregunta. Nunca resuelve por
        carpeta.
        """
        from core import entrega
        usuario = nombre_del_usuario()
        puente = getattr(self.gui, "whatsapp_bridge", None)
        quien = entrega.Entregador({"channel": "whatsapp", "chat_id": chat_id},
                                   gui=self.gui, bridge=puente, canal="contacto",
                                   avisar=depuracion.log)
        salieron, fallaron, nombres = [], [], []
        # Se espera a que lleguen los ficheros que el dueño manda sin texto después.
        # Solo por WhatsApp, donde «Tú» va en orden estricto.
        def suelto(r):
            return bool(re.search(r"\.[A-Za-z0-9]{1,5}$", str(r or "").strip())) and not re.search(r"[\\/]", str(r))

        quedan = 0
        if (momento or {}).get("canal") == "whatsapp" and any(
                self._lo_ultimo_del_dueno(r) is not None or suelto(r) or es_esto(r) is not None
                for r in adjuntos):
            esperar = getattr(getattr(self, "router", None), "esperar_lo_que_entra", None)
            if callable(esperar):
                try:
                    quedan = int(await esperar() or 0)
                except Exception as e:
                    print(f"[WhatsApp/Agente] No pude esperar a lo que estaba entrando: {e}")
        fuera, enviadas = [], set()
        for referencia in adjuntos:
            # A la hora de una programada, «la foto» y «esto» son lo que se guardó con
            # el mensaje (`rutas_suyas`), y nunca lo último de su chat.
            de_la_programada = bool(rutas_suyas) and not momento
            if de_la_programada:
                del_dueno, esto = self._de_la_programada(referencia, rutas_suyas), None
            else:
                del_dueno = self._lo_ultimo_del_dueno(referencia, momento, para_otro=True)
                esto = es_esto(referencia) if del_dueno is None else None
            if esto is not None:
                # «Envíale esto»: lo que vino con ese mensaje. A otra persona nunca se manda
                # «lo último»; lo del panel solo sale si lo pide desde el panel.
                del_dueno = lo_de_esto(self._lo_que_mando_el_dueno, esto, momento, para_otro=True)
                if (momento or {}).get("canal") != "panel" and any(x.get("canal") == "panel" for x in del_dueno):
                    del_dueno = []
            if del_dueno is None:
                # Un nombre de algo suyo reciente resuelve a ese elemento, y no a otro que se
                # llame igual en workspace/ o en su PC.
                del_dueno = self._por_su_nombre(referencia, momento)
            por_su_ruta = False
            if del_dueno is None:
                # Su ruta exacta no es «lo último», así que lo que siga entrando no la cambia.
                del_dueno = self._por_su_ruta(referencia, momento, rutas_suyas)
                por_su_ruta = del_dueno is not None
            # Si la espera se rinde con algo aún entrando, no sale nada que no venga
            # entero con su propio mensaje.
            if quedan and not por_su_ruta and ((del_dueno is None and suelto(referencia)) or (
                    del_dueno is not None and not (del_dueno and all(es_de_ese_mensaje(x, momento)
                                                                     for x in del_dueno)))):
                fallaron.append(f"«{referencia}» (todavía me está entrando lo que me mandaste después de pedírmelo: "
                                f"dímelo otra vez cuando termine de llegar)")
                continue
            if del_dueno is not None and not del_dueno:
                fallaron.append(f"«{referencia}» ("
                                + ("con la tarea programada no me dejaste nada así" if de_la_programada
                                   else self._por_que_no_sale(referencia, momento)) + ")")
                continue
            if del_dueno:
                # No se envía dos veces lo mismo en un mismo envío: «esto» y su ruta, o
                # «la foto» y «las fotos».
                del_dueno = [x for x in del_dueno if x["ruta"] not in enviadas]
                if not del_dueno:
                    continue
            quien.ultimo_motivo = ""
            try:
                if del_dueno:
                    resultados = [await quien.fichero(x["ruta"], nombre_visible=x["nombre"])
                                  for x in del_dueno]
                else:
                    resultados = [await quien.a_peticion(
                        referencia, base=base or entrega.raiz_del_workspace(),
                        node_id=node_id)]
            except Exception as e:
                resultados = [{"ok": False}]
                quien.ultimo_motivo = f"{type(e).__name__}: {e}"
            if resultados and all(r.get("ok") for r in resultados):
                # Se nombra lo que salió, no lo pedido: así se ve qué archivo llegó de verdad
                # a esa persona.
                salieron.append(", ".join(f"«{r.get('nombre') or referencia}»"
                                          for r in resultados))
                nombres.extend(str(r.get("nombre") or referencia) for r in resultados)
                enviadas.update(x["ruta"] for x in del_dueno or ())
                # A otra persona: los documentos y las fotos de ese mensaje; lo demás queda fuera y
                # se informa. A una programada no aplica.
                if del_dueno and not de_la_programada \
                        and re.search(r"\b(archivos|ficheros)\b", agenda.sin_tildes(referencia)):
                    for x in self._lo_ultimo_del_dueno(referencia, momento) or []:
                        if x not in del_dueno and x["tipo"] == "imagen" and f"«{x['nombre']}»" not in fuera:
                            fuera.append(f"«{x['nombre']}»")
            else:
                fallaron.append(f"«{referencia}» ({quien.ultimo_motivo or 'no salió'})")

        # No se marca como fuera lo que salió por otra referencia del mismo pedido.
        fuera = [f for f in fuera if f[1:-1] not in nombres]
        print(f"[WhatsApp/Agente] Adjuntos para {nombre}: salieron {len(salieron)}, "
              f"fallaron {len(fallaron)}" + (f", fuera {len(fuera)}." if fuera else "."))
        if salieron:
            lista = ", ".join(salieron)
            resto = f" Lo que NO salió: {'; '.join(fallaron)}." if fallaron else ""
            sin_ir = (f" Y NO le mandaste {', '.join(fuera)}: "
                      + ("es una foto suya que no vino" if len(fuera) == 1 else "son fotos suyas que no vinieron")
                      + " con el mensaje en que lo pidió, y a otra persona «los archivos» son sus documentos. "
                        "Díselo, por si también iba." if fuera else "")
            await self.canal_admin.avisar(
                f"Le mandaste a {nombre} por WhatsApp lo que {usuario} pidió: {lista}.{resto}{sin_ir} "
                f"Confírmaselo en una frase, sin rutas.",
                respaldo=f"Listo, le mandé a {nombre} {lista}."
                         + (f" No pude con: {'; '.join(fallaron)}." if fallaron else "")
                         + (f" No le mandé {', '.join(fuera)}: no vino con ese mensaje; si también va, dímelo."
                            if fuera else ""),
                sobre=nombre)
        elif fallaron:
            await self.canal_admin.avisar(
                f"{usuario} te pidió mandarle a {nombre} {', '.join(adjuntos)} por WhatsApp y no "
                f"salió: {'; '.join(fallaron)}. Díselo con naturalidad, sin dar por hecho que llegó.",
                respaldo=f"No pude mandarle nada a {nombre}: {'; '.join(fallaron)}.",
                sobre=nombre)
        return nombres

    # Lo que ve el contacto

    async def atender(self, chat_id: str, nombre: str, texto: str, citado: str = "",
                      message_id: str = "", enviado_en: float = 0.0) -> None:
        """Guarda el mensaje de un contacto y espera un momento por si vienen más; no contesta en el
        acto.

        `enviado_en` (marca de WhatsApp) distingue un mensaje recién llegado de uno que esperó.
        """
        from modulos.whatsapp import configuracion
        if configuracion.modo() == "personal":
            # Modo personal: los demás chats se ignoran sin leerlos. «Tú» no pasa por aquí.
            # El aviso sale aunque los logs estén apagados.
            print(f"[WhatsApp] modo personal: mensaje de {nombre} no administrado.")
            return
        if almacen.esta_bloqueado(chat_id):
            # Bloqueado: no se anota ni se contesta. WhatsApp puede entregar algo de un
            # bloqueado un momento; se comprueba aquí, antes de gastar un modelo.
            print(f"[WhatsApp] {nombre} está bloqueado: su mensaje no se atiende.")
            return
        if message_id and almacen.ya_procesado(chat_id, message_id):
            depuracion.log_accion_ejecutada(chat_id, nombre, "Mensaje ignorado", "Ya procesado anteriormente (reentrega)", message_id)
            return

        # No se le pasa nombre: `registrar_contacto` toma el pushName, y un `nombre` externo lo
        # pisaría en cada mensaje.
        almacen.registrar_contacto(chat_id)

        atraso = max(0.0, time.time() - enviado_en) if enviado_en else 0.0
        atrasado = atraso >= _SEGUNDOS_PARA_LLAMARLO_ATRASADO
        demora = describir_demora(atraso) if atrasado else ""

        almacen.anotar_mensaje(chat_id, AUTOR_CONTACTO, texto, citado=citado,
                               message_id=message_id, demora=demora,
                               ts=enviado_en or 0.0)

        if atraso >= _HORAS_PARA_CONTESTAR_SOLA * 3600:
            # Demasiado viejo para contestar solo: se anota en la libreta y `_pendientes`, sin
            # aviso. Ver `_anotar_para_reportar`.
            depuracion.log(f"[WhatsApp/Agente] Mensaje de {nombre} de {demora}: fuera de la ventana "
                           f"de {_HORAS_PARA_CONTESTAR_SOLA}h; queda anotado, sin avisar.")
            depuracion.log_accion_ejecutada(
                chat_id, nombre, "Fuera de la ventana",
                f"Demora de {demora} (>= {_HORAS_PARA_CONTESTAR_SOLA}h) -> anotado como pendiente, sin aviso"
            )
            self._recordar_pendiente(chat_id, nombre, texto, demora)
            return

        self._generacion[chat_id] = self._generacion.get(chat_id, 0) + 1

        espera = self._esperas.pop(chat_id, None)
        if espera and not espera.done():
            espera.cancel()
        else:
            self._inicio_del_grupo[chat_id] = time.time()
        if atrasado:
            self._grupos_atrasados.add(chat_id)

        self._esperas[chat_id] = self._lanzar(self._esperar_y_responder(chat_id, nombre))

    def registrar_mensaje_propio(self, chat_id: str, texto: str, citado: str = "",
                                 message_id: str = "", enviado_en: float = 0.0) -> None:
        """Registra un mensaje que el usuario escribió desde su teléfono a este contacto.

        No hay nada que contestar: el chat queda atendido y el agente sigue el hilo real.
        """
        if not chat_id:
            return
        almacen.registrar_contacto(chat_id)
        # Sin texto cuenta como contestado: la etiqueta va entre paréntesis, `(sticker)`.
        # No corchetes: en el historial del modelo, `[COLGAR]` es una marca.
        almacen.anotar_mensaje(chat_id, almacen.AUTOR_USUARIO_DIRECTO,
                               texto or "(mandó algo que no es texto)",
                               citado=citado, message_id=message_id,
                               ts=enviado_en or 0.0)
        self.resolver_pendiente(chat_id)

    # Al conectar: retomar lo pendiente

    def anotar_actividad_de_sincronizacion(self) -> None:
        """Avisa de actividad de la sincronización inicial; lo llama el router con cada tanda.

        Mientras llegue material, `revisar_al_conectar` no decide nada.
        """
        self._ultima_actividad_de_sync = time.time()

    def _falta_historial_reciente(self) -> bool:
        """Lo pregunta al router, que es quien ve las tandas del historial."""
        return bool(hasattr(self, "router") and hasattr(self.router, "falta_historial_reciente")
                    and self.router.falta_historial_reciente())

    def _cerrar_la_barra(self) -> None:
        """Cierra la barra (100 %) y sale el aviso pendiente. Usar
        `router.marcar_sincronizacion_completada`.

        Lo llaman ambos finales de `revisar_al_conectar`; si no, la barra gira para siempre.
        """
        if hasattr(self, "router") and hasattr(self.router, "marcar_sincronizacion_completada"):
            self.router.marcar_sincronizacion_completada()

    async def revisar_al_conectar(self) -> None:
        """Retoma al conectar los chats sin responder, cuando la sincronización se calla; uno a uno.

        La barra se cierra en cada conexión; este barrido, una vez por arranque
        (`router.toca_barrer`).
        """
        try:
            limite = time.time() + _MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION
            inicio_espera = time.time()
            minimo_espera = 10.0
            while True:
                await asyncio.sleep(0.8)
                ahora = time.time()
                callado = ahora - self._ultima_actividad_de_sync
                # Sin el historial reciente no se decide nada. El reloj de espera arranca cuando
                # termina ese historial; el tope duro, no.
                if self._falta_historial_reciente() and ahora < limite:
                    inicio_espera = ahora
                    continue
                tiempo_transcurrido = ahora - inicio_espera
                fraccion = min(1.0, tiempo_transcurrido / 20.0)
                progreso = int(80 + fraccion * 18)
                if hasattr(self, "router") and hasattr(self.router, "actualizar_progreso_procesamiento"):
                    self.router.actualizar_progreso_procesamiento(progreso)
                # Salvo el tope, sale solo tras el mínimo y el silencio
                # `_SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR`; más corto, la libreta se lee a medias.
                if (tiempo_transcurrido >= minimo_espera
                        and callado >= _SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR) \
                        or ahora >= limite:
                    break
        except asyncio.CancelledError:
            # La cancelación también cierra la barra. Si otro vigilante relevara esta espera,
            # habría que cerrarla en `router._retomar_pendientes`.
            self._cerrar_la_barra()
            return

        # Índice completo en disco antes de leer: la sincronización agrupa escrituras.
        # La barra se cierra aunque falle una pasada.
        try:
            almacen.sincronizar()
            almacen.migrar_nombres_de_historiales()
            # Corrige notas de voz sin transcribir que quedaron con etiqueta de texto.
            # Solo corre con la sincronización callada.
            arreglados = almacen.corregir_etiquetas_de_voz()
            if arreglados:
                print(f"[WhatsApp] {arreglados} nota(s) de voz sin transcribir estaban "
                      f"etiquetadas como si tuvieran texto; corregidas.")
        except Exception as e:
            print(f"[WhatsApp] El repaso de la libreta falló ({type(e).__name__}: {e}); "
                  f"se sigue igual -- los datos ya están en disco.")
        finally:
            self._cerrar_la_barra()
        if not (hasattr(self, "router") and hasattr(self.router, "toca_barrer")
                and self.router.toca_barrer()):
            # Una reconexión del puente no es un arranque: la barra ya está cerrada, y
            # barrer la libreta entera otra vez podría escribir a varios contactos.
            return
        pendientes = almacen.chats_sin_responder()
        # En modo personal no se barre: `atender()` ignora los mensajes en directo, y el barrido no
        # debe saltarse esa puerta con `_responder`.
        if configuracion.modo() == "personal":
            print(f"[WhatsApp] modo personal: {len(pendientes)} chat(s) sin responder "
                  f"al conectar; no se le contesta a nadie.")
            return
        # Los chats con respuesta en curso no se tocan: su propio flujo ya los atiende. Si no, dos
        # caminos contestarían al mismo chat.
        en_marcha = set(self._esperas) | {c for c, k in self._cerrojos.items() if k.locked()}
        pendientes = [p for p in pendientes if p[0] not in en_marcha]
        if not pendientes:
            return

        limite = _HORAS_PARA_CONTESTAR_SOLA * 3600
        contestables = [p for p in pendientes if p[3] < limite]
        viejos = [p for p in pendientes if p[3] >= limite]
        depuracion.log(f"[WhatsApp/Agente] Al conectar: {len(pendientes)} chat(s) sin responder "
                       f"({len(contestables)} dentro de la ventana de {_HORAS_PARA_CONTESTAR_SOLA}h, "
                       f"{len(viejos)} más viejos: se anotan sin avisar).")

        # Tope de seguridad: no se contesta a todos los pendientes de golpe. Lo que pase del tope
        # se reporta, porque la gente espera.
        desbordados = []
        if len(contestables) > _MAX_CHATS_AL_ARRANCAR:
            desbordados = contestables[_MAX_CHATS_AL_ARRANCAR:]
            contestables = contestables[:_MAX_CHATS_AL_ARRANCAR]

        for chat_id, nombre, texto, edad in contestables:
            # Mirar justo antes de escribir: el usuario pudo contestar desde su teléfono mientras
            # tanto.
            if not almacen.sigue_pendiente(chat_id):
                depuracion.log(f"[WhatsApp/Agente] '{nombre}' ya se resolvió mientras "
                               f"se recorría la lista; no se le escribe.")
                continue
            hist = almacen.historial(chat_id)
            if not hist:
                if texto:
                    almacen.anotar_mensaje(chat_id, AUTOR_CONTACTO, texto, ts=time.time() - edad)
                elif hasattr(self, "router") and hasattr(self.router, "_pedir_historial"):
                    self.router._pedir_historial(chat_id)
                    await asyncio.sleep(1.0)
            self._grupos_atrasados.add(chat_id)
            self._generacion[chat_id] = self._generacion.get(chat_id, 0) + 1
            depuracion.log(f"[WhatsApp/Agente] Atendiendo chat pendiente al conectar: '{nombre}' ({chat_id})")
            # Lanzar con `_lanzar`, no con `create_task`: sin referencia viva, el recolector puede
            # descartar la tarea.
            self._lanzar(self._responder(chat_id, nombre))

        for chat_id, nombre, texto, edad in desbordados:
            demora = describir_demora(edad)
            self._recordar_pendiente(chat_id, nombre, texto, demora)
            self._anotar_para_reportar(nombre, texto, demora)

        for chat_id, nombre, texto, edad in viejos:
            self._recordar_pendiente(chat_id, nombre, texto, describir_demora(edad))

    # Pendientes sin contestar

    def _recordar_pendiente(self, chat_id: str, nombre: str, texto: str,
                            demora: str) -> None:
        """Anota en `_pendientes` que la persona quedó esperando, sin avisar. Lo lee
        `resumen_pendientes`.

        Avisar solo es para lo que importa ahora.
        """
        self._pendientes.setdefault(chat_id, {
            "nombre": nombre,
            "nota": f'te escribió {demora} y quedó sin respuesta: "{texto[:120]}"',
            "ts": time.time(),
        })

    def _quedo_sin_salir(self, chat_id: str, nombre: str, transmitiendo: bool,
                         generacion: Optional[int] = None) -> None:
        """Registra que el envío a ese chat no salió, para reintentarlo.

        Lo usan también los fallos del modelo (plazo, cuota, respuesta vacía): un recado fallido
        no se pierde en silencio.
        """
        if not transmitiendo:
            # Si llegaron más mensajes, la respuesta que sigue los verá todos y vuelve aquí si
            # falla. Si ya contestó alguien, no queda nada pendiente.
            if generacion is not None and self._generacion.get(chat_id, 0) != generacion:
                return
            if not almacen.sigue_pendiente(chat_id):
                return
            # Anota el mensaje del contacto, no el borrador: el conversacional lee `_pendientes`
            # tal cual. Un recado (`transmitiendo`) no se anota.
            self._recordar_pendiente(
                chat_id, nombre,
                almacen.chats().get(chat_id, {}).get("ultimo_texto", ""),
                describir_demora(self._cuanto_lleva_esperando(chat_id)))
        # Se reintenta dentro de esta sesión. El router gestiona el tope, la espera y
        # el reloj, uno por chat (ver `router.reintentar_la_entrega`).
        router = getattr(self, "router", None)
        programado = False
        if hasattr(router, "reintentar_la_entrega"):
            # Un reloj vivo puede ser de una respuesta normal y no arma otro.
            # `reintentar_la_entrega` no devuelve nada: mira `_reintentos_de_la_entrega`.
            antes = (getattr(router, "_reintentos_de_la_entrega", None) or {}).get(chat_id, 0)
            router.reintentar_la_entrega(chat_id, nombre, transmitiendo)
            despues = (getattr(router, "_reintentos_de_la_entrega", None) or {}).get(chat_id, 0)
            programado = despues > antes
        if transmitiendo:
            if programado:
                self._recado_en_reintento.add(chat_id)
            else:
                self._recado_en_reintento.discard(chat_id)
        # Un recado sin reintentos se avisa al usuario. Si `_transmitir` lo lleva, lo avisa él,
        # que sabe qué más se pidió (un bloqueo).
        if transmitiendo and chat_id not in self._recados_en_mano and not programado:
            self._lanzar(self._avisar_que_el_recado_no_salio(chat_id, nombre))

    async def _avisar_que_el_recado_no_salio(self, chat_id: str, nombre: str,
                                             recado: str = "") -> None:
        """Avisa al usuario de que el recado para esa persona no salió y ya no se reintentará solo.

        Deja el recado anotado en la conversación, para que una confirmación lo reenvíe (ver
        `CanalAdmin.avisar`).
        """
        usuario = nombre_del_usuario()
        recado = (recado or _ultimo_recado(chat_id)).strip()
        # El usuario decide. Si pide reintentarlo, el encargo nuevo empieza con sus
        # intentos completos, no con los gastados en este.
        router = getattr(self, "router", None)
        if hasattr(router, "olvidar_la_entrega_fallida"):
            router.olvidar_la_entrega_fallida(chat_id)
        print(f"[WhatsApp/Agente] El recado para {nombre} no salió y ya no se reintenta solo; "
              f"se le cuenta a {usuario}.")
        await self.canal_admin.avisar(
            f"{usuario} te pidió hacerle llegar un recado a {nombre} por WhatsApp y NO salió "
            f"(no se llegó a redactar o WhatsApp no lo entregó), y ya no se va a reintentar "
            f"solo. Díselo en una frase, sin dar por hecho que le llegó, y pregúntale si lo "
            f"intentas otra vez.",
            respaldo=f"El recado para {nombre} no salió. ¿Lo intento otra vez?",
            sobre=nombre, recado=recado or None)

    def _anotar_para_reportar(self, nombre: str, texto: str, demora: str,
                              es_nota: bool = False,
                              esperan_respuesta: bool = False) -> None:
        """Anota algo que contarle al usuario sin interrumpirlo; cada anotación reinicia la espera.

        `es_nota`: nota sobre un chat atendido.
        `esperan_respuesta`: el usuario debe decidir, dar un dato o un permiso.
        """
        self._por_reportar.append((nombre, texto, demora, es_nota, esperan_respuesta))
        tarea = self._tarea_del_reporte
        if tarea and not tarea.done():
            tarea.cancel()
        self._tarea_del_reporte = self._lanzar(self._reportar())

    async def _reportar(self) -> None:
        try:
            await asyncio.sleep(_SEGUNDOS_PARA_JUNTAR_EL_REPORTE)
        except asyncio.CancelledError:
            return  # llegó otro pendiente: se reagrupa

        pendientes = list(self._por_reportar)
        self._por_reportar.clear()
        self._tarea_del_reporte = None
        if not pendientes:
            return

        # Orden: primero `esperan_respuesta`, luego `es_nota` y por último los viejos.
        # Que Atlas haya contestado el chat no cierra el recado pendiente.
        esperan = [p for p in pendientes if p[4]]
        notas = [p for p in pendientes if p[3] and not p[4]]
        viejos = [p for p in pendientes if not p[3] and not p[4]]

        # Un pendiente por línea. Los rótulos de `partes` son para Atlas y no se copian.
        # Un asterisco, no dos: así marca WhatsApp la negrita.
        partes, sin_modelo = [], []
        if esperan:
            lista = "\n".join(f'- **{n}** — "{t[:160]}"' for n, t, _d, _e, _r in esperan)
            partes.append("**Te están buscando — esperan algo tuyo para seguir:**\n" + lista)
            cuerpo = [t for _n, t, _d, _e, _r in esperan]
            sin_modelo.append("Mira, " + cuerpo[0] if len(cuerpo) == 1
                              else "Mira, hay un par de cosas esperándote:\n"
                                   + "\n".join("· " + c for c in cuerpo))
        if notas:
            lista = "\n".join(f'- **{n}** — "{t[:160]}"' for n, t, _d, _e, _r in notas)
            partes.append("**Notas tuyas de chats que ya atendiste:**\n" + lista)
            cuerpo = [t for _n, t, _d, _e, _r in notas]
            sin_modelo.append(cuerpo[0] if len(cuerpo) == 1
                              else "\n".join("· " + c for c in cuerpo))
        if viejos:
            lista = "\n".join(f'- **{n}** ({d}) — "{t[:120]}"' for n, t, d, _e, _r in viejos)
            partes.append("**Sin responder, demasiado viejos para contestarlos tú:**\n" + lista)
            sin_modelo.append("\n".join(
                f'{n} te escribió {d} y no le contesté, que ya era muy viejo: "{t[:120]}"'
                for n, t, d, _e, _r in viejos))

        # El modelo decide cómo contarlo, no si avisar: el aviso siempre se envía.
        enviado = await self.canal_admin.avisar(
            "\n\n".join(partes) + "\n\n"
            "Cuéntaselo COMO SE LO DIRÍAS HABLANDO: \"mira, Daniel está preguntando por lo "
            "de los reembolsos\". Los rótulos y los guiones de arriba son para que tú te "
            "orientes; NO los copies. Nada de encabezados, nada de listas con viñetas, nada "
            "de comillas alrededor de lo que dijo cada uno: son dos o tres frases seguidas, "
            "como cualquiera le contaría a alguien lo que pasó mientras no estaba.\n\n"
            "Lo que venga bajo «Te están buscando» va delante y con el nombre: ahí hay "
            "alguien parado esperando a que conteste él, díselo claro y pregúntale qué "
            "quiere hacer. Si es un saludo suelto, un \"ok\" o una conversación que ya "
            "murió, despáchalo en UNA línea sin darle importancia -- algo como \"nada "
            "importante, un par de saludos sueltos de X e Y\" -- pero díselo, que él decida "
            "si le interesa.\n\n"
            "Si en algún momento dijiste que le pasarías un recado, ESO va sí o sí: se lo "
            "prometiste a alguien en su nombre.\n\n"
            "Nunca la misma fórmula dos veces, y no le repitas lo que ya resolviste tú.",
            respaldo="\n\n".join(sin_modelo),
            sobre=", ".join(dict.fromkeys(p[0] for p in pendientes if p[0])),
        )
        if enviado:
            self._reintentos_del_reporte = 0
        elif self._reintentos_del_reporte < _REINTENTOS_DEL_REPORTE:
            # Si el aviso no sale, los pendientes vuelven delante de la lista para el
            # siguiente intento. Si ya hay un reporte programado, salen con él.
            self._reintentos_del_reporte += 1
            self._por_reportar[:0] = pendientes
            tarea = self._tarea_del_reporte
            if not (tarea and not tarea.done()):
                self._tarea_del_reporte = self._lanzar(self._reportar())
            print(f"[WhatsApp/Agente] Había {len(pendientes)} cosa(s) que contarle al usuario "
                  f"y el aviso no llegó a salir; se vuelve a intentar "
                  f"({self._reintentos_del_reporte}/{_REINTENTOS_DEL_REPORTE}).")
        else:
            self._reintentos_del_reporte = 0
            print(f"[WhatsApp/Agente] Había {len(pendientes)} cosa(s) que contarle al usuario "
                  f"y el aviso no llegó a salir.")

    # Tareas de fondo

    def _lanzar(self, corutina) -> asyncio.Task:
        """Arranca una tarea de fondo y la sostiene hasta que termine (`self._tareas_vivas`)."""
        tarea = asyncio.create_task(corutina)
        self._tareas_vivas.add(tarea)
        tarea.add_done_callback(self._al_terminar)
        return tarea

    def _al_terminar(self, tarea: asyncio.Task) -> None:
        """Suelta la referencia y registra la excepción si la tarea terminó con error.

        Sin `await`, una excepción de tarea de fondo se pierde: por eso se registra aquí.
        """
        self._tareas_vivas.discard(tarea)
        if tarea.cancelled():
            return
        error = tarea.exception()
        if error:
            import traceback
            print(f"[WhatsApp/Agente] Una tarea de fondo falló: {error!r}")
            traceback.print_exception(type(error), error, error.__traceback__)

    def cediendo_el_paso(self, chat_id: str) -> float:
        """Segundos que Atlas aún se aparta del chat mientras el usuario está en la conversación;
        0.0 si no.

        Mismo criterio que `_esperar_y_responder` y `almacen.esta_pendiente`: el panel y el
        módulo deben coincidir.
        """
        falta = (_SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO
                 - (time.time() - almacen.cuando_hablo_el_usuario(chat_id)))
        return max(0.0, falta)

    async def _esperar_y_responder(self, chat_id: str, nombre: str) -> None:
        try:
            desde = self._inicio_del_grupo.get(chat_id, time.time())
            tope = (_SEGUNDOS_PARA_AGRUPAR_ATRASADOS if chat_id in self._grupos_atrasados
                    else _SEGUNDOS_PARA_AGRUPAR)
            restante = _MAX_SEGUNDOS_ESPERANDO - (time.time() - desde)
            await asyncio.sleep(max(0.0, min(tope, restante)))
        except asyncio.CancelledError:
            return  # llegó otro mensaje: la espera se reinicia desde cero
        self._grupos_atrasados.discard(chat_id)

        # Se aparta del chat hasta cinco minutos sin escribir del usuario.
        # Se recalcula en cada vuelta: volver a escribir reinicia el reloj.
        try:
            while True:
                # Usa el mismo cálculo que `cediendo_el_paso`, para no tener la fórmula escrita
                # en dos sitios.
                falta = self.cediendo_el_paso(chat_id)
                if falta <= 0:
                    break
                if not self._anunciada_la_cortesia.get(chat_id):
                    self._anunciada_la_cortesia[chat_id] = True
                    depuracion.log(f"[WhatsApp/Agente] {nombre} escribió, pero "
                                   f"{nombre_del_usuario()} está en ese chat: se espera "
                                   f"{int(falta)}s por si contesta él.")
                await asyncio.sleep(min(falta, 15.0))
        except asyncio.CancelledError:
            return
        finally:
            self._anunciada_la_cortesia.pop(chat_id, None)

        # `_esperas` se saca antes de responder: un mensaje que llegue mientras se redacta abre
        # grupo nuevo. Las viejas las descarta el contador de generación.
        self._esperas.pop(chat_id, None)
        self._inicio_del_grupo.pop(chat_id, None)
        await self._responder(chat_id, nombre)

    # Llamado al modelo

    def _es_el_chat_propio(self, chat_id: str) -> bool:
        """¿Este chat es el del propio usuario (el canal admin, "Tú")?"""
        estado = getattr(self.gui, "whatsapp_state", None) or {}
        return agenda.es_la_misma_identidad(
            chat_id, estado.get("self_chat") or "", estado.get("phone") or "")

    def _cerrojo_de(self, chat_id: str) -> asyncio.Lock:
        cerrojo = self._cerrojos.get(chat_id)
        if cerrojo is None:
            cerrojo = asyncio.Lock()
            self._cerrojos[chat_id] = cerrojo
        return cerrojo

    async def _responder(self, chat_id: str, nombre: str, transmitiendo: bool = False) -> bool:
        """Contesta (o lleva el recado) a ese chat. Devuelve True si el mensaje salió;
        quien bloquea después debe mirarlo.
        """
        try:
            async with self._cerrojo_de(chat_id):
                return await self._responder_sin_cerrojo(chat_id, nombre, transmitiendo)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Corre como tarea que nadie espera: el fallo se registra aquí, o asyncio solo avisa
            # tarde. El chat no se marca atendido hasta enviar de verdad.
            print(f"[WhatsApp/Agente] No se pudo contestar a {nombre}: "
                  f"{type(e).__name__}: {e}")
            print(f"[WhatsApp/Agente] Ese chat SIGUE PENDIENTE; se reintenta.")
            traceback.print_exc()
            return False

    async def _responder_sin_cerrojo(self, chat_id: str, nombre: str,
                                     transmitiendo: bool) -> bool:
        # Guarda de bloqueo, antes que nada: el visto y los puntitos ya avisan al contacto.
        # Todas las respuestas pasan por aquí.
        if almacen.esta_bloqueado(chat_id):
            print(f"[WhatsApp/Agente] {nombre} está bloqueado; no se le contesta.")
            return False
        # Si mientras se esperaba el cerrojo alguien ya contestó, no hay nada
        # que hacer: el último de este chat ya no es del contacto.
        if not transmitiendo:
            mensajes = almacen.historial(chat_id)
            if mensajes and almacen.autor_normalizado(mensajes[-1].get("quien")) != AUTOR_CONTACTO:
                print(f"[WhatsApp/Agente] A {nombre} ya le contestaron mientras se esperaba; no se responde de nuevo.")
                return False

        agente = getattr(self.gui, "agent", None)
        api = getattr(agente, "api_whatsapp_contacts", None) if agente else None
        if not api:
            print("[WhatsApp/Agente] Sin cliente de API para el rol whatsapp_contacts -- no se puede responder.")
            return False

        # Con qué mensajes se redacta esta respuesta. Si para cuando el modelo
        # conteste ya llegaron otros, la respuesta nació vieja.
        generacion = self._generacion.get(chat_id, 0)

        puente = getattr(self.gui, "whatsapp_bridge", None)
        # Orden de una persona: primero marca como leído lo último del contacto,
        # después muestra los puntitos de escribiendo.
        ultimo_suyo = almacen.ultimo_del_contacto(chat_id)
        if puente:
            if ultimo_suyo:
                await puente.mark_read(chat_id, ultimo_suyo)
            await puente.set_typing(chat_id, True)

        salio = False
        try:
            salio = await self._redactar_y_enviar(chat_id, nombre, transmitiendo, api,
                                                  generacion, puente)
        finally:
            # Los puntitos se apagan siempre. Si el modelo falla o la respuesta se
            # descarta, no deben quedarse encendidos.
            if puente:
                await puente.set_typing(chat_id, False)
        return bool(salio)

    async def _redactar_y_enviar(self, chat_id: str, nombre: str, transmitiendo: bool,
                                 api, generacion: int, puente) -> bool:
        prompt = prompt_de_sistema_del_contacto(nombre)
        turnos = _turnos_del_chat(chat_id, nombre)
        # Si Atlas aún no ha escrito en este chat. Se toma del almacén,
        # no se deduce del historial.
        presentada_en = almacen.cuando_se_presento_atlas(chat_id)
        # Va con nombre propio para que el registro de depuración diga lo mismo
        # que se le pidió al modelo.
        primera_vez = not presentada_en
        # El recado a transmitir, literal: va delante en la instrucción y la
        # respuesta se comprueba contra él. Ver `_lleva_el_recado`.
        recado = _ultimo_recado(chat_id) if transmitiendo else ""
        instruccion = self._instruccion_del_turno(
            transmitiendo,
            primera_vez=primera_vez,
            se_presento_hace=(time.time() - presentada_en) if presentada_en else 0.0,
            lleva_esperando=self._cuanto_lleva_esperando(chat_id),
            # Segundos desde que Atlas escribió en este chat. Decide si retoma la
            # conversación o la reabre con un saludo. Ver `_instruccion_del_turno`.
            hablo_hace=((time.time() - hablo_en) if (hablo_en := almacen.cuando_hablo_atlas(chat_id)) else 0.0),
            recado=recado,
        )
        # Con recado de llamada abierto, se contesta con el recado delante.
        # Si la respuesta lo lleva, queda dado (`router.recado_dado_por_escrito`).
        recado_de_llamada = ""
        router = getattr(self, "router", None)
        if not transmitiendo and callable(getattr(router, "recado_para_el_agente", None)):
            try:
                recado_de_llamada = router.recado_para_el_agente(chat_id) or ""
            except Exception as e:
                print(f"[WhatsApp/Agente] (no pude mirar si {nombre} tiene un recado de llamada: {e})")
        if recado_de_llamada:
            instruccion += "\n\n" + recado_de_llamada
        mensajes = [prompt] + turnos + [
            {"role": "user", "content": instruccion}]

        depuracion.log_llamada_modelo(
            chat_id, nombre, prompt, turnos, instruccion,
            rol_modelo="whatsapp_contacts",
            extra_info={
                "Transmitiendo": transmitiendo,
                "Primera vez": primera_vez,
                "Generación": generacion,
            }
        )

        # Se pide cupo antes de arrancar el reloj: `_TIMEOUT_MODELO` mide al modelo, no la cola.
        # Ver `_CHATS_A_LA_VEZ`.
        async with _cupo():
            t_inicio = time.time()
            try:
                resp = await asyncio.wait_for(
                    api.chat_completion(mensajes, parse_json=True, agent_source="whatsapp_contacts"),
                    timeout=_TIMEOUT_MODELO,
                )
                duracion = time.time() - t_inicio
            except Exception as e:
                duracion = time.time() - t_inicio
                # Sin mensaje (un TimeoutError, por ejemplo), se muestra el tipo y el tiempo,
                # para distinguir plazo agotado de fallo de red.
                porque = str(e) or f"{type(e).__name__} tras {duracion:.0f}s"
                if isinstance(e, asyncio.TimeoutError):
                    porque = (f"se pasó del plazo de {_TIMEOUT_MODELO:.0f}s "
                              f"(tardó {duracion:.0f}s)")
                print(f"[WhatsApp/Agente] Fallo llamando al modelo para {chat_id}: {porque}")
                depuracion.log_error_flujo(chat_id, nombre, "api.chat_completion", e)
                depuracion.log_respuesta_modelo(chat_id, nombre, False, {}, duracion_s=duracion, error=porque)
                self._quedo_sin_salir(chat_id, nombre, transmitiendo, generacion)
                return False

        if not resp or not resp.get("success"):
            detalle = str(resp.get("error")) if resp else "Respuesta vacía o fallida"
            print(f"[WhatsApp/Agente] Respuesta inválida del modelo para {chat_id}: {resp}")
            depuracion.log_respuesta_modelo(chat_id, nombre, False, resp, duracion_s=duracion, error=detalle)
            self._quedo_sin_salir(chat_id, nombre, transmitiendo, generacion)
            return False

        # Si el contacto escribió mientras se redactaba, esta respuesta se descarta
        # antes de enviar: ya hay otra en camino que sí ve los mensajes nuevos.
        if not transmitiendo and self._generacion.get(chat_id, 0) != generacion:
            print(f"[WhatsApp/Agente] Llegaron mensajes nuevos de {nombre} mientras se redactaba; se descarta la respuesta vieja.")
            depuracion.log_accion_ejecutada(
                chat_id, nombre, "Descarte de respuesta",
                "Llegaron nuevos mensajes del contacto mientras el modelo redactaba (contador de generación avanzó)"
            )
            return False

        datos = resp.get("data")
        if not isinstance(datos, dict):
            datos = {"response": str(datos) if datos else ""}

        # Si un recado no aparece en la respuesta, se pide otra vez.
        # Si la segunda tampoco lo lleva, se envía igualmente: callar sería peor.
        if transmitiendo and recado:
            primera = str(datos.get("response") or "")
            if not _lleva_el_recado(primera, recado):
                print(f"[WhatsApp/Agente] La respuesta para {nombre} no llevaba el recado "
                      f"({primera[:80]!r}); se le pide otra vez.")
                depuracion.log_accion_ejecutada(
                    chat_id, nombre, "Recado ausente", "Se reescribe la respuesta", primera)
                otra_vez = mensajes + [
                    {"role": "assistant", "content": primera},
                    {"role": "user", "content": (
                        f"Eso no le dice a {nombre} lo que {nombre_del_usuario()} te pidió que "
                        f"le hicieras llegar: «{recado}». Reescribe tu `response` para que se "
                        f"lo diga, con tus palabras. Mismo formato JSON.")},
                ]
                try:
                    async with _cupo():
                        resp2 = await asyncio.wait_for(
                            api.chat_completion(otra_vez, parse_json=True,
                                                agent_source="whatsapp_contacts"),
                            timeout=_TIMEOUT_MODELO)
                    datos2 = (resp2 or {}).get("data") if (resp2 or {}).get("success") else None
                    if isinstance(datos2, dict) and str(datos2.get("response") or "").strip():
                        datos = datos2
                except Exception as e:
                    print(f"[WhatsApp/Agente] El segundo intento para {nombre} falló ({e!r}); "
                          f"va la primera respuesta.")

        # La respuesta puede venir envuelta. Se limpia antes de enviar y de guardar en el historial
        # (`limpiar_texto_para_whatsapp`), que el modelo lee después.
        texto = _recortar(limpiar_texto_para_whatsapp(str(datos.get("response") or "")))
        urgente = bool(datos.get("urgente"))
        # `necesita_tu_respuesta` no es una urgencia menor que `urgente`: dice de quién es el
        # siguiente paso. Sigue sin estar resuelto.
        esperan_respuesta = bool(datos.get("necesita_tu_respuesta"))
        nota = (datos.get("para_el_usuario") or datos.get("para_sharith") or "").strip()
        # Bloquea tras enviar `response`; solo cuenta el booleano `true`.
        # El destinatario sale de `chat_id`, nunca de un nombre del modelo.
        bloquear = datos.get("bloquear") is True
        # Si la respuesta va como nota de voz lo decide la `etiqueta` del JSON
        # («voz» o «whatsapp»). Sin etiqueta, va escrita, sin mirar el largo del texto.
        pedido_voz = notas_de_voz.etiqueta_de(datos)
        # Si ya se puede cortar: la última frase salió o no había frase.
        puede_cortar = False
        salio = False
        # Vuelve a pedir un bloqueo que WhatsApp no confirmó hace poco.
        # Ver `_SEGUNDOS_TRAS_UN_BLOQUEO_FALLIDO`.
        fallo_reciente = (bloquear and not transmitiendo
                          and time.time() - self._bloqueo_fallido.get(chat_id, 0.0)
                          < _SEGUNDOS_TRAS_UN_BLOQUEO_FALLIDO)

        depuracion.log_respuesta_modelo(
            chat_id, nombre, True, resp,
            datos_parseados={"response": texto, "urgente": urgente,
                             "necesita_tu_respuesta": esperan_respuesta,
                             "para_el_usuario": nota, "bloquear": bloquear},
            duracion_s=duracion
        )

        if fallo_reciente:
            # Si ya se despidió y el bloqueo no se confirmó hace poco, no se vuelve a escribir:
            # el chat queda atendido y la nota va al usuario.
            print(f"[WhatsApp/Agente] {nombre} sigue escribiendo tras un bloqueo que no se "
                  f"confirmó; no se le contesta.")
            depuracion.log_accion_ejecutada(
                chat_id, nombre, "Envío a WhatsApp", "OMITIDO",
                "Ya se despidió al decidir el bloqueo, y el bloqueo falló hace poco")
            almacen.marcar_atendido(chat_id)
            puede_cortar = True
        elif texto and puente:
            # Antes de escribir se revisa que siga haciendo falta: el usuario pudo contestar desde
            # el teléfono. No aplica a `transmitiendo`.
            if not transmitiendo and not almacen.sigue_pendiente(chat_id):
                print(f"[WhatsApp/Agente] {nombre} ya tenía respuesta cuando Atlas "
                      f"terminó de redactar; no se le escribe encima.")
                depuracion.log_accion_ejecutada(
                    chat_id, nombre, "Envío a WhatsApp", "OMITIDO",
                    "El chat se resolvió mientras se redactaba la respuesta")
            elif self._apagado_a_proposito():
                # Si el usuario desconectó WhatsApp mientras se redactaba, el chat no se
                # marca como atendido: `router._retomar_pendientes()` lo revisa al reconectar.
                print(f"[WhatsApp/Agente] WhatsApp está desconectado a propósito; "
                      f"la respuesta para {nombre} queda pendiente para cuando se reconecte.")
                depuracion.log_accion_ejecutada(
                    chat_id, nombre, "Envío a WhatsApp", "OMITIDO",
                    "WhatsApp desconectado a propósito por el usuario")
            elif almacen.esta_bloqueado(chat_id):
                # Si el contacto se bloquea mientras el modelo redacta, no se le envía nada,
                # ni siquiera un recado.
                print(f"[WhatsApp/Agente] {nombre} quedó bloqueado mientras se redactaba; "
                      f"no se le escribe.")
                depuracion.log_accion_ejecutada(
                    chat_id, nombre, "Envío a WhatsApp", "OMITIDO",
                    "El contacto quedó bloqueado mientras se redactaba la respuesta")
            elif await self._enviar_con_reintentos(puente, chat_id, nombre, texto,
                                                   pedido_voz=pedido_voz):
                puede_cortar = salio = True
                almacen.anotar_mensaje(chat_id, AUTOR_ATLAS, texto)
                # Borra el fallo anotado del chat, o el prompt seguiría diciendo que alguien
                # espera. La nota se pasa después (`_pasarle_la_nota`).
                self.resolver_pendiente(chat_id)
                router = getattr(self, "router", None)
                if hasattr(router, "olvidar_la_entrega_fallida"):
                    router.olvidar_la_entrega_fallida(chat_id)
                if recado_de_llamada and hasattr(router, "recado_dado_por_escrito"):
                    try:
                        router.recado_dado_por_escrito(chat_id, texto)
                    except Exception as e:
                        print(f"[WhatsApp/Agente] (no pude cerrar el recado de llamada de {nombre}: {e})")
                depuracion.log_accion_ejecutada(chat_id, nombre, "Envío a WhatsApp", "ÉXITO", f"Texto: {texto!r}")
            else:
                # Si la respuesta no se entregó, no se anota nada: el chat debe quedar
                # pendiente para que se vuelva a intentar.
                print(f"[WhatsApp/Agente] La respuesta para {nombre} no se pudo entregar; el "
                      f"chat sigue pendiente.")
                depuracion.log_accion_ejecutada(
                    chat_id, nombre, "Envío a WhatsApp", "FALLO TRAS REINTENTOS",
                    f"No se pudo entregar a {chat_id}. Chat sigue pendiente."
                )
                # Atlas debe enterarse y reintentar, igual que cuando falla el modelo.
                # Ver `_quedo_sin_salir`.
                self._quedo_sin_salir(chat_id, nombre, transmitiendo, generacion)
        elif transmitiendo:
            print(f"[WhatsApp/Agente] Había un recado para {nombre} pero el modelo no generó respuesta.")
            depuracion.log_accion_ejecutada(
                chat_id, nombre, "Transmisión de recado", "SIN RESPUESTA GENERADA",
                "El modelo devolvió campo response vacío"
            )
            self._quedo_sin_salir(chat_id, nombre, transmitiendo, generacion)
        elif not texto:
            # El prompt exige respuesta siempre; un texto vacío es anómalo y se avisa en consola.
            print(f"[WhatsApp/Agente] El modelo no generó respuesta para {nombre} y su mensaje "
                  f"queda sin contestar. Revisa prompts/whatsapp/whatsapp.md si se repite.")
            depuracion.log_accion_ejecutada(
                chat_id, nombre, "Respuesta vacía del modelo", "Marcado como atendido para evitar bucle"
            )
            # Se marca como atendido para no reintentarlo en cada arranque. Un mensaje
            # nuevo del contacto reabre el chat.
            almacen.marcar_atendido(chat_id)
            # Sin frase no hay nada que esperar antes de bloquear.
            puede_cortar = True

        # El bloqueo va después del envío y solo si la última frase salió.
        # Nunca se bloquea desde un recado (`transmitiendo`) ni al chat propio.
        if (bloquear and puede_cortar and not transmitiendo
                and self._se_puede_bloquear(chat_id)):
            fallo = self._bloqueo_fallido.get(chat_id)
            if fallo is not None and time.time() - fallo < _SEGUNDOS_TRAS_UN_BLOQUEO_FALLIDO:
                # Un bloqueo que ya falló no se repite; la nota dice que sigue sin bloquear.
                print(f"[WhatsApp/Agente] El bloqueo de {nombre} ya falló hace poco; "
                      f"no se repite, se le pasa la nota al dueño.")
                await self._pasarle_la_nota(
                    chat_id, nombre,
                    (f"{nota} " if nota else "Sigue escribiendo. ")
                    + f"(Intentaste bloquearle {describir_demora(time.time() - fallo)} y "
                      f"WhatsApp no lo confirmó: sigue SIN bloquear.)",
                    urgente, esperan_respuesta=True)
                return salio
            # La nota va como motivo del bloqueo, no por `_pasarle_la_nota`,
            # que añadiría el chat a `_pendientes` como si esperara respuesta.
            if await self.bloquear_contacto(chat_id, nombre, motivo=nota, por="atlas") is not True:
                self._bloqueo_fallido[chat_id] = time.time()
            return salio

        if nota:
            await self._pasarle_la_nota(chat_id, nombre, nota, urgente,
                                        esperan_respuesta)
        return salio

    async def _enviar_con_reintentos(self, puente, chat_id: str, nombre: str,
                                     texto: str, pedido_voz=None) -> bool:
        """Envía la respuesta y la reintenta si no sale.

        Los reintentos van espaciados: los fallos suelen ser pasajeros (el puente reconectando).
        Corre con el cerrojo del chat tomado.
        """
        # Nota de voz si `voz` lo pide en el JSON (`pedido_voz`) y `notas_de_voz_contactos` está
        # activo. Cualquier fallo cae al envío escrito: la voz es adorno.
        if configuracion.notas_de_voz_contactos():
            hablarlo, motivo = notas_de_voz.decidir(texto, pedido_voz)
            if hablarlo:
                print(f"[WhatsApp/Voz] La respuesta para {nombre} sale hablada: {motivo}.")
                try:
                    if await notas_de_voz.mandar(puente, chat_id, texto):
                        depuracion.log_accion_ejecutada(
                            chat_id, nombre, "Envío a WhatsApp", "ÉXITO (notas de voz)", motivo)
                        return True
                except Exception as e:
                    print(f"[WhatsApp/Voz] No se pudo mandar hablado a {nombre} "
                          f"({notas_de_voz.por_que_no(e)}); va escrito.")
                    depuracion.log_error_flujo(chat_id, nombre, "Notas de voz", e)

        # Solo se reintenta lo que no salió. Un `None` de `puente_go._con_acuse` es «salió sin
        # confirmar»:
        # reintentarlo duplicaría el mensaje.
        for intento, espera in enumerate(_ESPERAS_ENTRE_REINTENTOS, start=1):
            try:
                salio = await puente.send_text(chat_id, texto)
                if salio:
                    return True
                if salio is None:
                    print(f"[WhatsApp/Agente] La respuesta para {nombre} salió "
                          f"sin confirmar; NO se reintenta.")
                    return True
            except Exception as e:
                print(f"[WhatsApp/Agente] Fallo mandando a {nombre}: {e}")
                depuracion.log_error_flujo(chat_id, nombre, f"Envío intento {intento}", e)
            if self._apagado_a_proposito():
                # Con WhatsApp desconectado a propósito no se reintenta: el motor no vuelve a
                # conectar solo hasta `/reconectar`. El mensaje queda pendiente.
                print(f"[WhatsApp/Agente] WhatsApp se desconectó a propósito; "
                      f"se deja de reintentar para {nombre}.")
                return False
            if espera:
                print(f"[WhatsApp/Agente] La respuesta para {nombre} no salió "
                      f"(intento {intento}); reintento en {espera:.0f}s.")
                depuracion.log_accion_ejecutada(
                    chat_id, nombre, f"Reintento de envío {intento}",
                    f"Fallo temporal; esperando {espera:.0f}s para siguiente intento"
                )
                try:
                    await asyncio.sleep(espera)
                except asyncio.CancelledError:
                    return False
        return False

    def _apagado_a_proposito(self) -> bool:
        """Indica si el usuario desconectó WhatsApp a propósito en este momento.

        La guarda `router.desconectar()`. Mirarla también al enviar y entre reintentos: el
        usuario puede desconectar mientras se redacta.
        """
        return bool(getattr(self, "router", None) and getattr(self.router, "_apagado_a_proposito", False))

    def _cuanto_lleva_esperando(self, chat_id: str) -> float:
        """Segundos desde el último mensaje del contacto, medidos al llamar.

        No es la marca `demora` del historial: esa se calcula al entrar el mensaje y puede estar
        desfasada.
        """
        for m in reversed(almacen.historial(chat_id)):
            if almacen.autor_normalizado(m.get("quien")) == AUTOR_CONTACTO:
                ts = float(m.get("ts") or 0.0)
                return max(0.0, time.time() - ts) if ts else 0.0
        return 0.0

    def _instruccion_del_turno(self, transmitiendo: bool, primera_vez: bool = False,
                               se_presento_hace: float = 0.0,
                               lleva_esperando: float = 0.0,
                               hablo_hace: float = 0.0,
                               recado: str = "") -> str:
        """Construye la instrucción del turno: contestar al contacto o transmitirle un recado.

        `primera_vez` (Atlas nunca escribió en el chat) se pasa como dato, no como norma: el
        historial no basta para deducirlo.
        """
        if primera_vez:
            presentarse = (
                "\n\nEs la PRIMERA vez que escribes en este chat: esta persona no sabe "
                "todavía que le está contestando la asistente y no el propio "
                f"{nombre_del_usuario()}. Antes que nada, dile quién eres, con tus palabras "
                "y en una frase corta -- y sigue desde ahí sin solemnidad."
            )
        else:
            # Se le indica como hecho que ya se presentó: una norma genérica del prompt de
            # sistema no evita que repita la presentación.
            cuando = describir_demora(se_presento_hace) if se_presento_hace else ""
            ya = (f"\n\nYA TE PRESENTASTE en este chat{f' ({cuando})' if cuando else ''}. "
                  "Esa persona ya sabe perfectamente quién eres, así que NO vuelvas a "
                  "presentarte: repetir «hola, soy Atlas, la asistente de...» es lo que "
                  "delata a una máquina. ")

            # Conversación viva: el modelo la retoma sin saludar.
            # El tiempo desde la última conversación va como dato, no como consejo de estilo.
            if not hablo_hace or hablo_hace < _SEGUNDOS_MISMA_CONVERSACION:
                presentarse = ya + (
                    "La conversación sigue viva: retómala desde donde iba, sin saludar "
                    "otra vez, como seguiría cualquiera que lleva un rato hablando."
                )
            elif hablo_hace < _SEGUNDOS_PARA_RECORDAR_QUIEN_ERES:
                presentarse = ya + (
                    f"Pero la última vez que le escribiste fue "
                    f"{describir_demora(hablo_hace)}: esto no es seguir una charla, es "
                    "volver a un chat parado. Ábrelo como lo abriría cualquiera, con tus "
                    "palabras, y sigue con lo suyo."
                )
            else:
                presentarse = ya + (
                    f"Pero {describir_demora(hablo_hace)} que no le escribes, y puede "
                    "que ya no tenga presente con quién habla. Recuérdaselo de pasada, en la "
                    "misma frase y en tono ligero, NUNCA con la presentación formal de la "
                    "primera vez. Y sigue con lo suyo."
                )

        tardanza = ""
        if lleva_esperando >= _SEGUNDOS_PARA_LLAMARLO_ATRASADO:
            tardanza = (
                f"\n\nLleva {describir_demora(lleva_esperando)} esperando respuesta. "
                "Reconócelo al pasar, con tus palabras y sin ceremonia, y sigue con lo suyo."
            )

        if not transmitiendo:
            return ("Responde según las instrucciones, en el JSON pedido."
                    + presentarse + tardanza)
        usuario = nombre_del_usuario()
        # Si hay recado, va primero y literal en lo que se le pide al modelo. La
        # presentación, si toca, va dentro del mismo mensaje.
        if recado:
            que_decir = (f"{usuario} te pide que le hagas llegar esto a esta persona: "
                         f"«{recado}».\n\nTu `response` es el mensaje que le escribes AL "
                         f"CONTACTO ahora mismo, y TIENE QUE decirle eso, con tus propias "
                         f"palabras y en tu tono: es a lo que vienes.")
        else:
            que_decir = (f"{usuario} acaba de darte una instrucción para este contacto: es el "
                         f"último mensaje del historial, el marcado como ADMIN — instrucción "
                         f"para ti.\n\nTu `response` es el mensaje que le escribes AL CONTACTO "
                         f"ahora mismo, transmitiéndole eso con tus propias palabras y en tu tono.")
        if primera_vez:
            presentarse = ("\n\nComo es la PRIMERA vez que escribes en este chat, preséntate en "
                           "media frase DENTRO de ese mismo mensaje y ve directo a lo que te "
                           f"pidió {usuario}. Una presentación sola, o un «¿en qué puedo "
                           "ayudarte?», no le dice nada de lo que tenías que decirle.")
        return que_decir + presentarse + (
            f"\n\nLe hablas A ÉL, no a {usuario}: nada de \"ya le dije\", \"le paso el recado\" "
            f"ni \"le aviso a {usuario}\" -- esas son frases para {usuario}, no para el "
            f"contacto. Y no le cuentes nada de {usuario} que no venga en el recado (dónde "
            f"está, si anda ocupado).\n\n"
            f"`response` NO puede ir vacío en este turno: siempre hay algo que decirle."
        )

    async def _pasarle_la_nota(self, chat_id: str, nombre: str, nota: str,
                               urgente: bool,
                               esperan_respuesta: bool = False) -> None:
        """Anota algo para el usuario. Toda nota le llega; `urgente` decide cuándo, no si.

        `esperan_respuesta` marca un asunto que no se cierra hasta que el usuario conteste.
        """
        ahora = time.time()
        self._pendientes[chat_id] = {"nombre": nombre, "nota": nota, "ts": ahora}

        depuracion.log_accion_ejecutada(
            chat_id, nombre, "Nota generada para el usuario",
            "Urgente (inmediata)" if urgente else "Normal (agrupada en reporte)",
            nota
        )

        # `es_nota=True` indica que la nota es sobre un chat ya atendido, no sobre
        # alguien sin respuesta. Así el resumen no la agrupa como pendiente.
        if not urgente:
            self._anotar_para_reportar(nombre, nota, "hace un momento", es_nota=True,
                                       esperan_respuesta=esperan_respuesta)
            return

        # Un chat silenciado no despierta a nadie. La nota baja al resumen agrupado
        # y no se pierde.
        if almacen.esta_silenciado(chat_id):
            print(f"[WhatsApp/Agente] {nombre} tiene el chat silenciado; el aviso urgente "
                  f"baja al resumen en vez de interrumpir.")
            # Baja de canal, no de categoría: sigue siendo urgente y se agrupa con los
            # avisos que reclaman algo del usuario.
            self._anotar_para_reportar(nombre, nota, "hace un momento", es_nota=True,
                                       esperan_respuesta=True)
            return

        anterior = self._ultimo_aviso.get(chat_id)
        if anterior and (ahora - anterior) < _MIN_SEGUNDOS_ENTRE_AVISOS:
            # Si el chat avisa demasiado seguido, la nota baja al resumen; sigue siendo urgente.
            self._anotar_para_reportar(nombre, nota, "hace un momento", es_nota=True,
                                       esperan_respuesta=True)
            return
        self._ultimo_aviso[chat_id] = ahora

        await self.canal_admin.avisar(
            f"Un contacto llamado {nombre} te escribió algo urgente por WhatsApp: {nota}. "
            f"Cuéntaselo en UNA o dos frases cortas: quién es y qué necesita, y pregúntale "
            f"si quiere que tú le contestes o prefiere hablarle directo.",
            respaldo=f"{nombre} te escribió y parece urgente: {nota} "
                     f"¿Le contesto yo o prefieres hablarle tú?",
            sobre=nombre,
        )
