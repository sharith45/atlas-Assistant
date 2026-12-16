# -*- coding: utf-8 -*-
"""Libreta local de WhatsApp: contactos, chats y mensajes.

Todo acceso a disco pasa por este módulo, que mantiene coherentes sus tres ficheros.
"""
import atexit
import json
import os
import re
import threading
import time
from typing import Optional

from modulos.whatsapp import rutas

# Tope de mensajes por chat, bajo a propósito: basta para dar contexto.
TOPE_HISTORIAL = 15

# Autor de cada mensaje. Estos valores se guardan en disco: renombrarlos rompe
# los historiales ya escritos (ver `_ETIQUETAS_ANTIGUAS`).
AUTOR_CONTACTO = "contacto"
AUTOR_ATLAS = "atlas"
AUTOR_USUARIO_DIRECTO = "usuario_directo"          # el usuario, desde su teléfono
AUTOR_USUARIO_INSTRUCCION = "usuario_instruccion"  # el usuario, hablándole a Atlas

# Nombres de autor anteriores. Se siguen leyendo para no perder los historiales
# ya guardados.
_ETIQUETAS_ANTIGUAS = {
    "sharith_directo": AUTOR_USUARIO_DIRECTO,
    "sharith_instruccion": AUTOR_USUARIO_INSTRUCCION,
}


def autor_normalizado(quien: str) -> str:
    return _ETIQUETAS_ANTIGUAS.get(quien, quien or "")


# `quien` (contacto, usuario o Atlas) decide si el chat espera respuesta y cómo se presenta.
# `de` guarda el nombre y el número reales.

_usuario = {"nombre": "", "telefono": "", "chat_propio": ""}


def definir_usuario(nombre: str = "", telefono: str = "", chat_propio: str = "",
                    chat_propio_jid: str = "", chat_propio_lid: str = "") -> None:
    """Fija la cuenta propia de WhatsApp en la libreta: nombre, teléfono y chat propio.

    Lo llama el router al conectar, con los datos de `sock.user.name`.
    """
    if nombre:
        _usuario["nombre"] = nombre.strip()
    if telefono:
        _usuario["telefono"] = str(telefono).strip()
    if chat_propio:
        _usuario["chat_propio"] = str(chat_propio).strip()
    if chat_propio_jid:
        _usuario["chat_propio_jid"] = str(chat_propio_jid).strip()
    if chat_propio_lid:
        _usuario["chat_propio_lid"] = str(chat_propio_lid).strip()
    if chat_propio and str(chat_propio).endswith("@lid"):
        _usuario["chat_propio_lid"] = str(chat_propio).strip()
    elif chat_propio and str(chat_propio).endswith("@s.whatsapp.net"):
        _usuario["chat_propio_jid"] = str(chat_propio).strip()


def _sirve_como_nombre(texto: str) -> bool:
    """Indica si un texto sirve como nombre de persona: tiene letras o números, y más de uno."""
    limpio = (texto or "").strip()
    return len(limpio) >= 2 and any(c.isalnum() for c in limpio)


# Textos genéricos que `como_llamar_al_chat` devuelve cuando no sabe quién es.
# Sirven para nombrar a alguien en una frase, no son nombres.
_APANO_DE_NOMBRE = re.compile(r"(?:este contacto|un contacto|contacto \(\d+\)|\+\d+)", re.IGNORECASE)


def _es_nombre_de_persona(texto: str) -> bool:
    """Indica si el texto se puede guardar como nombre de alguien.

    No se guarda «Contacto (número)» ni un pushName hecho solo de un punto.
    """
    limpio = (texto or "").strip()
    return _sirve_como_nombre(limpio) and not _APANO_DE_NOMBRE.fullmatch(limpio)


def nombre_del_usuario() -> str:
    """Nombre de la cuenta propia: el de WhatsApp, el de Atlas o el número, el primero que exista.
    """
    for candidato in (_usuario["nombre"], os.getenv("USER_NAME", "")):
        if _sirve_como_nombre(candidato):
            return candidato.strip()
    return f"+{_usuario['telefono']}" if _usuario["telefono"] else "el usuario"


def _numero_de(chat_id: str) -> str:
    """Devuelve el teléfono del chat si el identificador es un número.

    Un LID (`...@lid`) no es un teléfono y nunca se devuelve como tal.
    """
    if not (chat_id or "").endswith("@s.whatsapp.net"):
        return ""
    digitos = "".join(c for c in chat_id.split("@", 1)[0].split(":", 1)[0] if c.isdigit())
    return f"+{digitos}" if digitos else ""


def como_llamar_al_chat(chat_id: str) -> str:
    """Devuelve cómo nombrar a la persona: nombre de la agenda, pushName, número o una forma
    legible.

    Nunca devuelve un identificador técnico, como un `@lid`.
    """
    # El chat propio del usuario no se trata como un contacto.
    if chat_id and (
        chat_id == _usuario.get("chat_propio")
        or chat_id == _usuario.get("chat_propio_lid")
        or chat_id == _usuario.get("chat_propio_jid")
    ):
        return f"Tú ({nombre_del_usuario()})"
    nombre = nombre_de(chat_id)
    if nombre:
        return nombre
    entrada = contactos().get(chat_id) or {}
    if entrada.get("nombre") and str(entrada["nombre"]).strip() and str(entrada["nombre"]).strip().lower() not in ("este contacto", "un contacto"):
        return str(entrada["nombre"]).strip()
    if entrada.get("pushname") and str(entrada["pushname"]).strip() and str(entrada["pushname"]).strip().lower() not in ("este contacto", "un contacto"):
        return str(entrada["pushname"]).strip()
    c = chats().get(chat_id) or {}
    if c.get("nombre") and str(c["nombre"]).strip() and str(c["nombre"]).strip().lower() not in ("este contacto", "un contacto"):
        return str(c["nombre"]).strip()
    if c.get("pushname") and str(c["pushname"]).strip() and str(c["pushname"]).strip().lower() not in ("este contacto", "un contacto"):
        return str(c["pushname"]).strip()
    numero = _numero_de(chat_id)
    if numero:
        return numero
    numero_alt = _numero_de(entrada.get("jid") or "")
    if numero_alt:
        return numero_alt
    digitos = "".join(c for c in (chat_id or "").split("@", 1)[0] if c.isdigit())
    if digitos:
        return f"Contacto ({digitos})"
    return "este contacto"


def anotar_pushname(chat_id: str, pushname: str) -> bool:
    """Registra el pushName: el nombre que la persona se puso en WhatsApp.

    Nunca pisa un nombre de la agenda (ver `registrar_contacto`). Devuelve si el nombre es nuevo,
    para renombrar el archivo del chat.
    """
    if not chat_id or not pushname:
        return False
    p = str(pushname).strip()
    if not _es_nombre_de_persona(p):
        return False
    antes = (contactos().get(chat_id) or {}).get("pushname")
    if antes == p:
        return False
    registrar_contacto(chat_id, pushname=p)
    return True


def _quien_fue(quien: str, chat_id: str) -> str:
    """El nombre real de quien escribió, para que el archivo se entienda."""
    if quien == AUTOR_CONTACTO:
        return como_llamar_al_chat(chat_id)
    if quien == AUTOR_ATLAS:
        return "Atlas"
    return nombre_del_usuario()


# Escritura en disco

# Un solo cerrojo para toda la libreta. Evita que dos chats guarden a la vez y se
# pisen en la tabla compartida (`chats.json`).
_cerrojo = threading.RLock()


class _Escribano(threading.Thread):
    """Baja la libreta a disco en un hilo aparte, sin bloquear el event loop.

    Solo escribe la última versión pedida de cada fichero; las anteriores se descartan.
    """

    def __init__(self):
        super().__init__(name="whatsapp-escribano", daemon=True)
        self._condicion = threading.Condition()
        self._pendientes = {}
        self.escritas = 0
        self._parar = False

    def pedir(self, ruta: str, texto: str) -> None:
        """Deja el texto en la bandeja; no espera a que se escriba."""
        with self._condicion:
            self._pendientes[ruta] = texto
            self._condicion.notify()

    def esperar(self, plazo: float = 5.0) -> bool:
        """Espera a que no quede nada por escribir, como máximo `plazo` segundos. Devuelve False si
        se agota el plazo.
        """
        fin = time.monotonic() + plazo
        with self._condicion:
            while self._pendientes and time.monotonic() < fin:
                self._condicion.wait(0.05)
            return not self._pendientes

    def cerrar(self, plazo: float = 5.0) -> bool:
        ok = self.esperar(plazo)
        with self._condicion:
            self._parar = True
            self._condicion.notify()
        return ok

    def run(self) -> None:
        while True:
            with self._condicion:
                while not self._pendientes and not self._parar:
                    self._condicion.wait(0.5)
                if self._parar and not self._pendientes:
                    return
                ruta = next(iter(self._pendientes))
                texto = self._pendientes[ruta]
            _escribir_ahora(ruta, texto)
            with self._condicion:
                # Solo se quita de la bandeja si no llegó una versión nueva mientras se escribía.
                # Si llegó, el bucle la escribe de nuevo.
                if self._pendientes.get(ruta) == texto:
                    self._pendientes.pop(ruta, None)
                self.escritas += 1
                self._condicion.notify_all()


_el_escribano = None


def _escribano() -> "_Escribano":
    global _el_escribano
    if _el_escribano is None:
        _el_escribano = _Escribano()
        _el_escribano.start()
        atexit.register(_cerrar_el_escribano)
    return _el_escribano


def _cerrar_el_escribano() -> None:
    """Espera a que el escribano vacíe la bandeja antes de salir."""
    if _el_escribano is None:
        return
    if not _el_escribano.cerrar(5.0):
        print("[WhatsApp/Almacen] se acabo el plazo de cierre con escrituras "
              "pendientes: puede haberse perdido lo ultimo.")


def _escribir_ahora(ruta: str, texto: str) -> None:
    """Escribe en disco. Corre en el hilo del escribano, nunca en el bucle."""
    temporal = ruta + ".tmp"
    try:
        with open(temporal, "w", encoding="utf-8") as f:
            f.write(texto)
    except Exception as e:
        print("[WhatsApp/Almacen] No se pudo escribir '%s': %s"
              % (os.path.basename(ruta), e))
        _borrar_si_esta(temporal)
        return

    # En Windows, `os.replace` da acceso denegado si el .tmp está abierto: se reintenta.
    # Reintentar bloquea hasta 300 ms; por eso va en un hilo.
    for intento in range(4):
        try:
            os.replace(temporal, ruta)
            return
        except OSError as e:
            if intento == 3:
                print("[WhatsApp/Almacen] No se pudo guardar '%s': %s"
                      % (os.path.basename(ruta), e))
                _borrar_si_esta(temporal)
                return
            time.sleep(0.05 * (intento + 1))


def _escribir_json(ruta: str, datos, legible: bool = True) -> None:
    """Serializa el JSON y lo encola para el escribano.

    `legible=False` omite las sangrías: más pequeño y rápido. Usarlo solo en ficheros que no lee
    una persona.
    """
    try:
        if legible:
            texto = json.dumps(datos, ensure_ascii=False, indent=2)
        else:
            texto = json.dumps(datos, ensure_ascii=False, separators=(",", ":"))
    except Exception as e:
        print("[WhatsApp/Almacen] No se pudo serializar '%s': %s"
              % (os.path.basename(ruta), e))
        return
    _escribano().pedir(ruta, texto)


def _borrar_si_esta(ruta: str) -> None:
    try:
        os.remove(ruta)
    except OSError:
        pass


def bajar_a_disco(plazo: float = 5.0) -> bool:
    """Espera a que el escribano vacíe la bandeja. False si se agota el plazo.

    Solo hace falta para tocar ficheros por fuera (recorrer, borrar, mover, copiar).
    """
    if _el_escribano is None:
        return True
    return _el_escribano.esperar(plazo)


def _antes_de_leer_el_disco() -> None:
    """Baja lo pendiente antes de recorrer la carpeta.

    Sin esto, las lecturas directas del disco verían la versión anterior o no verían el fichero.
    """
    bajar_a_disco(5.0)


def _leer_json(ruta: str, por_defecto):
    _antes_de_leer_el_disco()
    if not os.path.isfile(ruta):
        return por_defecto
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            datos = json.load(f)
        return datos if isinstance(datos, type(por_defecto)) else por_defecto
    except Exception as e:
        print(f"[WhatsApp/Almacén] '{os.path.basename(ruta)}' ilegible ({e}); se empieza de cero.")
        return por_defecto


# Cada persona tiene dos claves: número (`...@s.whatsapp.net`) y LID (`...@lid`).
# Los chats llegan por LID y la agenda por número.

_contactos_cache: Optional[dict] = None
_chats_cache: Optional[dict] = None


def _archivo_contactos() -> str:
    return os.path.join(rutas.almacen_dir(), "contactos.json")


def _archivo_chats() -> str:
    return os.path.join(rutas.almacen_dir(), "chats.json")


def contactos() -> dict:
    """Devuelve toda la tabla de contactos. Se lee del disco una vez por sesión:
    `registrar_contacto` la llama por cada mensaje.
    """
    global _contactos_cache
    with _cerrojo:
        if _contactos_cache is None:
            _migrar_formato_viejo()
            _contactos_cache = _leer_json(_archivo_contactos(), {})
        return _contactos_cache


def _guardar_contactos() -> None:
    if _contactos_cache is not None:
        # Sin sangrías: nadie abre este fichero a mano. Ver `_escribir_json`.
        _escribir_json(_archivo_contactos(), _contactos_cache, legible=False)


def chats() -> dict:
    """Devuelve el índice de chats: la lista de conversaciones, como la de WhatsApp Web."""
    global _chats_cache
    with _cerrojo:
        if _chats_cache is None:
            _migrar_formato_viejo()
            _chats_cache = _leer_json(_archivo_chats(), {})
        return _chats_cache


# El índice se escribe entero, así que las escrituras se agrupan: como mucho una
# por segundo. `sincronizar()` fuerza la última para no perder cambios.
_SEGUNDOS_ENTRE_ESCRITURAS = 1.0
_chats_sucios = False
_ultima_escritura = 0.0


def _guardar_chats(forzar: bool = False) -> None:
    global _chats_sucios, _ultima_escritura
    if _chats_cache is None:
        return
    _chats_sucios = True
    ahora = time.monotonic()
    if not forzar and (ahora - _ultima_escritura) < _SEGUNDOS_ENTRE_ESCRITURAS:
        return
    # Sin sangrías: es el fichero más grande y el que más se guarda.
    _escribir_json(_archivo_chats(), _chats_cache, legible=False)
    _ultima_escritura = ahora
    _chats_sucios = False


def sincronizar(esperar: bool = False) -> None:
    """Encola en disco lo pendiente del índice; no bloquea, y el orden de escritura queda fijado al
    encolar.

    `esperar=True` espera a que quede escrito: solo al cerrar.
    """
    with _cerrojo:
        if _chats_sucios:
            _guardar_chats(forzar=True)
    if esperar:
        _escribano().esperar(5.0)


def guardar_agenda(lista: list) -> int:
    """Guarda la agenda de WhatsApp. Cada entrada es `{jid, lid, nombre}`; el nombre de agenda gana
    al pushName.

    Devuelve cuántos nombres cambiaron, no cuántos llegaron.
    """
    if not lista:
        return 0
    with _cerrojo:
        tabla = contactos()
        cambios = 0
        for c in lista:
            nombre = (c.get("nombre") or "").strip()
            if not nombre:
                continue
            jid, lid = c.get("jid"), c.get("lid")
            for clave in (jid, lid):
                if not clave:
                    continue
                entrada = tabla.get(clave) or {}
                if entrada.get("nombre") != nombre:
                    cambios += 1
                entrada["nombre"] = nombre
                entrada["de_la_agenda"] = True
                if jid:
                    entrada["jid"] = jid
                if lid:
                    entrada["lid"] = lid
                tabla[clave] = entrada
        if cambios:
            _guardar_contactos()
            migrar_nombres_de_historiales()
        return cambios


def registrar_contacto(chat_id: str, pushname: Optional[str] = None) -> None:
    """Guarda lo que se sabe de quien está en el chat; el pushname va aparte del nombre de la
    agenda.

    `pushname=None` conserva lo guardado: los mensajes del propio usuario no lo traen.
    """
    if not chat_id:
        return
    with _cerrojo:
        tabla = contactos()
        entrada = tabla.get(chat_id) or {}
        cambio = False
        if pushname and _es_nombre_de_persona(pushname):
            if entrada.get("pushname") != pushname:
                entrada["pushname"] = pushname.strip()
                cambio = True
            if not entrada.get("de_la_agenda") and entrada.get("nombre") != pushname:
                entrada["nombre"] = pushname.strip()
                cambio = True
        if "nombre" not in entrada:
            entrada["nombre"] = "un contacto"
            cambio = True
        entrada["ultimo_visto"] = time.time()
        tabla[chat_id] = entrada
        if cambio:
            _guardar_contactos()


def emparejar_identidades(pares: list, renombrar: bool = True) -> int:
    """Une teléfono (`...@s.whatsapp.net`) y LID (`...@lid`) de una persona. Devuelve cuántos pares
    nuevos se aprendieron.

    Con `renombrar=False` no repasa `chats/`: lo hace `agente.revisar_al_conectar`.
    """
    if not pares:
        return 0
    nuevos = 0
    with _cerrojo:
        tabla = contactos()
        for par in pares:
            jid = (par.get("jid") or "").strip()
            lid = (par.get("lid") or "").strip()
            if not jid.endswith("@s.whatsapp.net") or not lid.endswith("@lid"):
                continue
            nombre = (par.get("nombre") or "").strip()
            # Cuenta el par, no sus dos claves: cada persona se guarda bajo dos.
            if any((tabla.get(k) or {}).get("jid") != jid
                   or (tabla.get(k) or {}).get("lid") != lid for k in (jid, lid)):
                nuevos += 1
            for clave in (jid, lid):
                entrada = tabla.get(clave) or {}
                entrada["jid"] = jid
                entrada["lid"] = lid
                # Pone el nombre solo si falta o es un placeholder; nunca pisa el de la agenda.
                if nombre and nombre != "un contacto" and not entrada.get("de_la_agenda"):
                    if not (entrada.get("nombre") or "").strip() or entrada.get("nombre") == "un contacto":
                        entrada["nombre"] = nombre
                if "nombre" not in entrada:
                    entrada["nombre"] = "un contacto"
                tabla[clave] = entrada
        if nuevos:
            _guardar_contactos()
            if renombrar:
                migrar_nombres_de_historiales()
    return nuevos


def _archivo_actual_de_chat(chat_id: str) -> str:
    """Devuelve dónde está hoy el archivo del chat, aunque tenga otro nombre.

    Prueba nombres previsibles; solo si ninguno existe lee la cabecera de cada archivo.
    """
    _antes_de_leer_el_disco()
    carpeta = rutas.mensajes_dir()
    seguro_id = re.sub(r"[^a-zA-Z0-9_.@-]", "_", chat_id or "desconocido")
    digitos = "".join(c for c in (chat_id or "").split("@", 1)[0] if c.isdigit())
    candidatos = [_archivo_de_chat(chat_id), os.path.join(carpeta, f"{seguro_id}.json")]
    if digitos:
        candidatos.append(os.path.join(carpeta, f"Contacto ({digitos}).json"))
    for ruta in candidatos:
        if os.path.isfile(ruta):
            return ruta
    try:
        for archivo in os.listdir(carpeta):
            if not archivo.endswith(".json"):
                continue
            ruta = os.path.join(carpeta, archivo)
            # La cabecera va primero: no hace falta parsear los mensajes.
            # Vale también el archivo del otro identificador de la persona (`_es_el_mismo_chat`).
            if _es_el_mismo_chat(_dueno_del_archivo(ruta), chat_id):
                return ruta
    except OSError:
        pass
    return ""


def corregir_etiquetas_de_voz() -> int:
    """Corrige las notas de voz con la etiqueta `(nota de voz)` y sin texto.

    Las que llevan texto ya son correctas. Las nuevas llegan etiquetadas desde el puente
    (`etiquetaDeMedio`).
    """
    _antes_de_leer_el_disco()
    carpeta = rutas.mensajes_dir()
    if not os.path.isdir(carpeta):
        return 0
    corregidos = 0
    with _cerrojo:
        for archivo in sorted(os.listdir(carpeta)):
            if not archivo.endswith(".json"):
                continue
            ruta = os.path.join(carpeta, archivo)
            datos = _leer_json(ruta, {})
            if not isinstance(datos, dict):
                continue
            tocado = False
            for m in datos.get("mensajes", []):
                if isinstance(m, dict) and (m.get("texto") or "").strip() == "(nota de voz)":
                    m["texto"] = "(una nota de voz)"
                    tocado = True
                    corregidos += 1
            if tocado:
                _escribir_json(ruta, datos)
                _historiales_cache.pop(datos.get("chat") or "", None)
                _fichero_tocado(ruta)
    return corregidos


def _dueno_del_archivo(ruta: str) -> str:
    """Devuelve de qué chat es el archivo, leyendo solo su cabecera (unos 300 bytes).

    Queda vacía si no se puede leer o no dice de quién es. Quien llama debe tratarla como
    desconocida, no como ajena.
    """
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            cabecera = f.read(300)
    except OSError:
        return ""
    marca = '"chat": "'
    inicio = cabecera.find(marca)
    if inicio < 0:
        return ""
    inicio += len(marca)
    fin = cabecera.find('"', inicio)
    return cabecera[inicio:fin] if fin > inicio else ""


def _es_el_mismo_chat(uno: str, otro: str) -> bool:
    """Indica si dos identificadores son la misma conversación; no compara cadenas.

    Una persona llega por LID o por teléfono. Una cadena vacía la decide quien llama.
    """
    if not uno or not otro:
        return False
    if uno == otro:
        return True
    tabla = contactos()
    de_uno, de_otro = tabla.get(uno) or {}, tabla.get(otro) or {}
    suyas = {uno} | {v for v in (de_uno.get("jid"), de_uno.get("lid")) if v}
    ajenas = {otro} | {v for v in (de_otro.get("jid"), de_otro.get("lid")) if v}
    return not suyas.isdisjoint(ajenas)


def chats_sin_identificar() -> list:
    """Devuelve los chats sin nombre ni número: los archivos `Contacto (...)`.

    Recorre `chats/`, no el índice, porque el índice tiene chats sin archivo.
    """
    _antes_de_leer_el_disco()
    carpeta = rutas.mensajes_dir()
    if not os.path.isdir(carpeta):
        return []
    sueltos = []
    for archivo in sorted(os.listdir(carpeta)):
        if not archivo.startswith("Contacto (") or not archivo.endswith(".json"):
            continue
        dueno = _dueno_del_archivo(os.path.join(carpeta, archivo))
        if dueno:
            sueltos.append(dueno)
    return sueltos


def renombrar_historial(chat_id: str) -> bool:
    """Pone al archivo de un chat el nombre que le corresponde ahora. Devuelve si cambió.

    Solo toca este chat; `migrar_nombres_de_historiales` revisa todos.
    """
    if not chat_id:
        return False
    with _cerrojo:
        carpeta = rutas.mensajes_dir()
        actual = _archivo_actual_de_chat(chat_id)
        if not actual:
            return False
        nombre = como_llamar_al_chat(chat_id)
        if not nombre or nombre == "este contacto":
            return False
        destino = os.path.join(carpeta, f"{_nombre_archivo_seguro(nombre)}.json")
        if destino == actual or os.path.isfile(destino):
            return False
        datos = _leer_json(actual, {})
        if not isinstance(datos, dict):
            return False
        anterior = datos.get("nombre")
        datos["nombre"] = nombre
        for m in datos.get("mensajes", []):
            if isinstance(m, dict) and m.get("de") in ("este contacto", "un contacto", anterior):
                m["de"] = nombre
        _escribir_json(destino, datos)
        _borrar_si_esta(actual)
        _historiales_cache.pop(chat_id, None)
        # Marca ambos ficheros como tocados: la otra identidad pudo leer el nuevo antes de existir.
        _fichero_tocado(actual)
        _fichero_tocado(destino)
        return True


def telefono_de(chat_id: str) -> str:
    """El teléfono de ese chat en formato `+57...`, o "" si no se sabe."""
    directo = _numero_de(chat_id)
    if directo:
        return directo
    return _numero_de((contactos().get(chat_id) or {}).get("jid") or "")


def nombre_de(chat_id: str) -> str:
    """El nombre de quien está en ese chat, o "" si no se sabe."""
    if not chat_id:
        return ""
    entrada = contactos().get(chat_id) or {}
    nombre = (entrada.get("nombre") or "").strip()
    return "" if nombre in ("", "un contacto") else nombre


# Índice de chats

def _entrada_de_chat(chat_id: str, crear: bool = True):
    global _chats_sucios
    tabla = chats()
    entrada = tabla.get(chat_id)
    if entrada is None and crear:
        entrada = {"id": chat_id, "ultimo_ts": 0.0, "atendido_ts": 0.0}
        tabla[chat_id] = entrada
        _chats_sucios = True
    return entrada


def anotar_chat(chat_id: str, crear: bool = True, **campos) -> None:
    """Actualiza el índice de un chat con lo que se sepa de él."""
    if not chat_id:
        return
    with _cerrojo:
        nuevo = chat_id not in chats()
        entrada = _entrada_de_chat(chat_id, crear=crear)
        if entrada is None:
            return
        cambio = nuevo
        for clave, valor in campos.items():
            if valor is None:
                continue
            if clave == "ultimo_ts":
                nuevo_ts = float(valor or 0)
                if nuevo_ts > float(entrada.get("ultimo_ts") or 0):
                    entrada["ultimo_ts"] = nuevo_ts
                    cambio = True
                continue
            if entrada.get(clave) != valor:
                entrada[clave] = valor
                cambio = True
        if cambio:
            _guardar_chats()


def marcar_atendido(chat_id: str, crear: bool = True) -> None:
    """Marca el chat como atendido: alguien contestó, Atlas o el usuario desde su teléfono.

    Leer no cuenta. Guarda la hora, no un booleano: un mensaje nuevo vuelve a dejarlo pendiente.
    """
    if not chat_id:
        return
    with _cerrojo:
        entrada = _entrada_de_chat(chat_id, crear=crear)
        if entrada is None:
            return
        # Usa el máximo entre la hora local y el último mensaje: WhatsApp puede ir por delante del
        # reloj, y un atendido_ts menor dejaría el chat pendiente.
        entrada["atendido_ts"] = max(time.time(), float(entrada.get("ultimo_ts") or 0))
        entrada["sin_leer"] = 0
        _guardar_chats(forzar=True)


def esta_silenciado(chat_id: str) -> bool:
    """Indica si el usuario silenció el chat y el silencio sigue vigente.

    Silenciado significa no avisar al usuario, no dejar de contestar al contacto.
    """
    if not chat_id:
        return False
    hasta = (chats().get(chat_id) or {}).get("silenciado_hasta")
    try:
        hasta = float(hasta or 0)
    except (TypeError, ValueError):
        return False   # lo que no se entiende no silencia nada
    if hasta == 0:
        return False
    # Silencio para siempre: llega como número negativo o como fecha muy lejana (año
    # 9999). Ambos significan lo mismo.
    if hasta < 0:
        return True

    # Hora de WhatsApp en segundos o milisegundos, por magnitud: >= 1e12 son ms;
    # entre 1e11 y 1e12 es un «para siempre» en segundos.
    if hasta >= 1e12:
        hasta /= 1000.0
    return hasta > time.time()


# Marca en `contactos.json` y en las dos identidades, no en `chats.json`.
# WhatsApp es la fuente de verdad: `sincronizar_bloqueados` repone la lista.

def _sin_dispositivo(chat_id: str) -> str:
    """Quita el dispositivo de un identificador: `1234:31@lid` -> `1234@lid`. Un número suelto se
    lee como teléfono.

    La libreta guarda las claves sin dispositivo, y las comparaciones también.
    """
    texto = (chat_id or "").strip()
    if "@" not in texto:
        return f"{texto}@s.whatsapp.net" if texto.isdigit() else texto
    usuario, dominio = texto.split("@", 1)
    return f"{usuario.split(':', 1)[0]}@{dominio}"


def _claves_de_la_persona(chat_id: str, tabla: dict) -> set:
    """Todas las claves con las que la libreta guarda a esa persona."""
    propia = _sin_dispositivo(chat_id)
    if not propia:
        return set()
    claves = {propia}
    entrada = tabla.get(propia) or {}
    for otra in (entrada.get("jid"), entrada.get("lid")):
        if otra:
            claves.add(otra)
    return claves


def _marcar_bloqueo_en(tabla: dict, chat_id: str, bloqueado: bool,
                       por: str = "", alt: str = "") -> int:
    """Marca o desmarca el bloqueo en todas las claves de la persona; devuelve cuántas.

    Si `alt` (teléfono o LID) forma par con `chat_id`, el par se guarda en ambas entradas.
    """
    claves = _claves_de_la_persona(chat_id, tabla)
    if alt:
        claves |= _claves_de_la_persona(alt, tabla)
    par = sorted(c for c in {_sin_dispositivo(chat_id), _sin_dispositivo(alt)} if c)
    jid = next((c for c in par if c.endswith("@s.whatsapp.net")), "")
    lid = next((c for c in par if c.endswith("@lid")), "")
    cambios = 0
    for clave in claves:
        entrada = tabla.get(clave)
        if entrada is None:
            if not bloqueado:
                continue  # Quien no está en la libreta no deja rastro.
            entrada = {"nombre": "un contacto"}
        antes = dict(entrada)
        if jid and lid and clave in (jid, lid):
            entrada.setdefault("jid", jid)
            entrada.setdefault("lid", lid)
        if bloqueado and not entrada.get("bloqueado"):
            # Si ya lo estaba no se toca: quién y cuándo no se pisan.
            entrada["bloqueado"] = True
            entrada["bloqueado_ts"] = time.time()
            if por:
                entrada["bloqueado_por"] = por
        elif not bloqueado:
            for campo in ("bloqueado", "bloqueado_ts", "bloqueado_por"):
                entrada.pop(campo, None)
        if entrada != antes or clave not in tabla:
            tabla[clave] = entrada
            cambios += 1
    return cambios


def marcar_bloqueado(chat_id: str, bloqueado: bool = True, por: str = "") -> bool:
    """Marca o desmarca el bloqueo en las dos identidades de la persona.

    Solo se llama tras el acuse de `puente_go.bloquear`. `por` indica quién lo decidió:
    "atlas", "usuario" o "whatsapp" (desde el teléfono).
    """
    if not chat_id:
        return False
    with _cerrojo:
        tabla = contactos()
        cambios = _marcar_bloqueo_en(tabla, chat_id, bool(bloqueado), por)
        if cambios:
            _guardar_contactos()
        return bool(cambios)


def esta_bloqueado(chat_id: str) -> bool:
    """Indica si esa persona está bloqueada, por LID o por teléfono."""
    if not chat_id:
        return False
    tabla = contactos()
    return any((tabla.get(c) or {}).get("bloqueado")
               for c in _claves_de_la_persona(chat_id, tabla))


def sincronizar_bloqueados(lista: list, completa: bool) -> int:
    """Aplica la lista de bloqueados de WhatsApp (evento `blocklist`). Devuelve cuántas
    marcas cambiaron.

    Con `completa=True` la lista es entera: quien esté marcado y no venga en ella se
    desmarca.
    """
    def _del_evento(item) -> tuple:
        if isinstance(item, str):
            return _sin_dispositivo(item), ""
        if not isinstance(item, dict):
            return "", ""
        return (_sin_dispositivo(str(item.get("jid") or "")),
                _sin_dispositivo(str(item.get("alt") or "")))

    cambios = 0
    with _cerrojo:
        tabla = contactos()
        if completa:
            quedan = set()
            personas = []
            for item in lista or []:
                jid, alt = _del_evento(item)
                if not jid:
                    continue
                personas.append((jid, alt))
                quedan |= _claves_de_la_persona(jid, tabla)
                if alt:
                    quedan |= _claves_de_la_persona(alt, tabla)
            for clave, entrada in list(tabla.items()):
                if isinstance(entrada, dict) and entrada.get("bloqueado") and clave not in quedan:
                    for campo in ("bloqueado", "bloqueado_ts", "bloqueado_por"):
                        entrada.pop(campo, None)
                    cambios += 1
            for jid, alt in personas:
                cambios += _marcar_bloqueo_en(tabla, jid, True, "whatsapp", alt)
        else:
            for item in lista or []:
                jid, alt = _del_evento(item)
                accion = str((item or {}).get("action") or "").lower() if isinstance(item, dict) else ""
                if not jid or accion not in ("block", "unblock"):
                    continue
                cambios += _marcar_bloqueo_en(tabla, jid, accion == "block", "whatsapp", alt)
        if cambios:
            _guardar_contactos()
    return cambios


# `como_lo_llama` apunta a una sola persona: un nombre usado para otra se quita de la
# anterior. Se guarda en las dos identidades y no caduca.

# Máximo de nombres guardados por persona; se conservan los últimos.
_TOPE_DE_COMO_LO_LLAMA = 6


def anotar_encargo(chat_id: str, como_lo_llama=()) -> None:
    """Apunta un encargo a la persona y los nombres ya planos con que se pidió.

    Escribe en todas las claves de `_claves_de_la_persona`; sin las de teléfono o LID, el
    nombre se quitaría de su otra mitad.
    """
    if not chat_id:
        return
    nuevos = [n for n in dict.fromkeys(str(n or "").strip() for n in como_lo_llama) if n]
    with _cerrojo:
        tabla = contactos()
        suyas = _claves_de_la_persona(chat_id, tabla)
        suyas |= {clave for clave, entrada in tabla.items() if isinstance(entrada, dict)
                  and ({entrada.get("jid"), entrada.get("lid")} & suyas)}
        for clave, entrada in tabla.items():
            if clave in suyas or not isinstance(entrada, dict):
                continue
            dichos = entrada.get("como_lo_llama")
            if dichos and any(n in dichos for n in nuevos):
                quedan = [d for d in dichos if d not in nuevos]
                if quedan:
                    entrada["como_lo_llama"] = quedan
                else:
                    entrada.pop("como_lo_llama", None)
        ahora = time.time()
        for clave in suyas:
            entrada = tabla.get(clave)
            if not isinstance(entrada, dict):
                entrada = {"nombre": "un contacto"}
            dichos = [d for d in (entrada.get("como_lo_llama") or []) if d not in nuevos] + nuevos
            if dichos:
                entrada["como_lo_llama"] = dichos[-_TOPE_DE_COMO_LO_LLAMA:]
            entrada["encargo_ts"] = ahora
            tabla[clave] = entrada
        _guardar_contactos()


def encargos_recientes(cuantos: int) -> list:
    """Devuelve `[(chat_id, nombre, ts, como_lo_llama)]`, la más reciente primero. Sale solo
    quien tiene nombre.
    """
    filas = []
    with _cerrojo:
        tabla = contactos()
        con_encargo = sorted(((clave, entrada) for clave, entrada in tabla.items()
                              if isinstance(entrada, dict) and entrada.get("encargo_ts")),
                             key=lambda par: -float(par[1]["encargo_ts"]))
        vistas: set = set()
        for clave, entrada in con_encargo:
            suyas = _claves_de_la_persona(clave, tabla)
            if suyas & vistas:
                continue
            vistas |= suyas
            nombre = next((str(entrada.get(campo) or "").strip() for campo in ("nombre", "pushname")
                           if str(entrada.get(campo) or "").strip() not in ("", "un contacto")), "")
            if not nombre:
                continue
            filas.append((clave, nombre, float(entrada["encargo_ts"]),
                          list(entrada.get("como_lo_llama") or [])))
            if len(filas) >= cuantos:
                break
    return filas


# Autores que cuentan como respuesta nuestra.
_NUESTROS = (AUTOR_ATLAS, AUTOR_USUARIO_DIRECTO, AUTOR_USUARIO_INSTRUCCION)


def _curar_con_el_historial(entrada: dict, chat_id: str, desde_ts: float) -> bool:
    """Si el historial ya tiene la respuesta, pone el índice al día.

    Solo vale una respuesta igual o más nueva que `desde_ts`: una antigua taparía un
    mensaje recibido con Atlas apagada.
    """
    mensajes = historial(chat_id) if chat_id else []
    if not mensajes:
        return False
    ultimo = mensajes[-1]
    quien = autor_normalizado(ultimo.get("quien") or "")
    cuando = float(ultimo.get("ts") or 0)
    if quien not in _NUESTROS or cuando < desde_ts:
        return False
    with _cerrojo:
        entrada["ultimo_autor"] = quien
        entrada["ultimo_de"] = ultimo.get("de") or _quien_fue(quien, chat_id)
        entrada["ultimo_ts"] = max(float(entrada.get("ultimo_ts") or 0), cuando)
        if ultimo.get("texto"):
            entrada["ultimo_texto"] = ultimo["texto"][:200]
        entrada["atendido_ts"] = max(float(entrada.get("atendido_ts") or 0), cuando)
        entrada["sin_leer"] = 0
        _guardar_chats()
    return True


def anotar_ultimo_segun_whatsapp(chat_id: str, from_me: bool, ts: float,
                                 texto: str = "", message_id: str = "") -> bool:
    """Anota quién habló último según el estado de WhatsApp al reconectar.
    Devuelve True si el chat quedó pendiente.

    Solo toca el índice: el mensaje puede venir sin texto descifrable.
    """
    if not chat_id or not ts:
        return False
    with _cerrojo:
        entrada = _entrada_de_chat(chat_id, crear=True)
        if message_id:
            entrada["ultimo_message_id"] = message_id
        actual_ts = float(entrada.get("ultimo_ts") or 0)
        if actual_ts > float(ts):
            return False
        # Que WhatsApp diga que el último es del contacto no basta: puede que
        # la respuesta ya esté en el historial. Ver `_curar_con_el_historial`.
        if not from_me and _curar_con_el_historial(entrada, chat_id, float(ts)):
            return False
        quien = AUTOR_USUARIO_DIRECTO if from_me else AUTOR_CONTACTO
        entrada["ultimo_autor"] = quien
        entrada["ultimo_de"] = _quien_fue(quien, chat_id)
        entrada["ultimo_ts"] = float(ts)
        if texto:
            entrada["ultimo_texto"] = texto[:200]
        if from_me:
            # Contestó el usuario desde su teléfono: el chat queda resuelto hasta la fecha del mensaje.
            entrada["atendido_ts"] = float(ts)
            entrada["sin_leer"] = 0
            pendiente = False
        else:
            # Habló el contacto y nadie escribió después: está esperando.
            entrada["atendido_ts"] = 0.0
            entrada["sin_leer"] = max(1, int(entrada.get("sin_leer") or 0))
            pendiente = True
        _guardar_chats()
        return pendiente


def esta_pendiente(entrada: dict, chat_id: str = "") -> bool:
    """Indica si el chat tiene algo sin contestar; el panel de `router.py` usa lo mismo.

    Si el último mensaje es nuestro, está atendido aunque WhatsApp marque sin leer.
    Un bloqueado nunca está pendiente.
    """
    if not isinstance(entrada, dict):
        return False
    if esta_bloqueado(chat_id or entrada.get("id") or ""):
        return False
    autor = autor_normalizado(entrada.get("ultimo_autor") or "")
    sin_leer = int(entrada.get("sin_leer") or 0)
    atendido = float(entrada.get("atendido_ts") or 0)
    ultimo_ts = float(entrada.get("ultimo_ts") or 0)

    sin_atender = (atendido <= 0 or ultimo_ts > atendido)
    if not sin_atender:
        return False
    # Sin autor conocido, el contador de no leídos es la única pista de que el chat espera.
    if not (autor == AUTOR_CONTACTO or (sin_leer > 0 and autor not in _NUESTROS)):
        return False
    # Antes de decir que sí, mirar el historial: el índice puede estar atrasado.
    return not _curar_con_el_historial(entrada, chat_id or entrada.get("id") or "",
                                       ultimo_ts)


def sigue_pendiente(chat_id: str) -> bool:
    """Igual que `esta_pendiente`, pero relee el índice en este momento.

    Para comprobar justo antes de escribir: el barrido del arranque tarda minutos y el chat
    puede resolverse entretanto.
    """
    if not chat_id:
        return False
    with _cerrojo:
        entrada = _entrada_de_chat(chat_id, crear=False)
        if entrada is None:
            return False
        return esta_pendiente(entrada, chat_id=chat_id)


def chats_sin_responder(edad_maxima_horas: float = 0.0) -> list:
    """Lista los chats pendientes, más viejos primero: `[(chat_id, nombre, texto,
    antigüedad_en_segundos)]`.

    `edad_maxima_horas` acota la búsqueda (0 = sin límite).
    Los archivados, solo con entrantes recientes.
    """
    ahora = time.time()
    tope = edad_maxima_horas * 3600 if edad_maxima_horas else None
    pendientes = []
    with _cerrojo:
        lista_chats = list(chats().items())
    for chat_id, entrada in lista_chats:
        if not chat_id or chat_id.startswith("0@") or chat_id == "status@broadcast" or chat_id.endswith("@newsletter") or chat_id.endswith("@broadcast"):
            continue

        if not esta_pendiente(entrada, chat_id=chat_id):
            continue
        ultimo_ts = float(entrada.get("ultimo_ts") or 0)

        edad = max(0.0, ahora - ultimo_ts) if ultimo_ts else 0.0
        if tope is not None and edad > tope:
            continue

        pendientes.append((
            chat_id,
            como_llamar_al_chat(chat_id),
            entrada.get("ultimo_texto") or "",
            edad,
        ))
    pendientes.sort(key=lambda p: p[3], reverse=True)
    return pendientes


def _nombre_archivo_seguro(texto: str) -> str:
    """Limpia un nombre para que sea un nombre de archivo válido en Windows y Linux."""
    limpio = re.sub(r'[\\/:*?"<>|]', '_', (texto or "").strip())
    limpio = limpio.strip(". ")
    return limpio or "desconocido"


def _archivo_de_chat(chat_id: str) -> str:
    """Ruta del JSON de un chat: su nombre es el de la persona, su pushName (@usuario) o su
    teléfono.
    """
    _antes_de_leer_el_disco()
    carpeta = rutas.mensajes_dir()
    nombre = como_llamar_al_chat(chat_id)
    seguro_nombre = _nombre_archivo_seguro(nombre) if nombre and nombre != "este contacto" else ""
    seguro_id = re.sub(r"[^a-zA-Z0-9_.@-]", "_", chat_id or "desconocido")
    digitos = "".join(c for c in (chat_id or "").split("@", 1)[0] if c.isdigit())

    if seguro_nombre:
        nombre_final = seguro_nombre
    else:
        nombre_final = f"Contacto ({digitos})" if digitos else seguro_id

    ruta_deseada = os.path.join(carpeta, f"{nombre_final}.json")
    ruta_legada = os.path.join(carpeta, f"{seguro_id}.json")
    # Si el nombre ya lo usa otro chat, el archivo se llama nombre más identificador,
    # que no puede chocar con nadie.
    ruta_propia = os.path.join(carpeta, f"{nombre_final} - {seguro_id}.json")

    if ruta_deseada != ruta_legada and os.path.isfile(ruta_legada) and not os.path.isfile(ruta_deseada):
        try:
            os.replace(ruta_legada, ruta_deseada)
        except OSError:
            pass

    if os.path.isfile(ruta_deseada):
        # Dos personas pueden llamarse igual: se comprueba el dueño del archivo.
        # Una cabecera ilegible se acepta, para no perder historial.
        dueno = _dueno_del_archivo(ruta_deseada)
        if not dueno or _es_el_mismo_chat(dueno, chat_id):
            return ruta_deseada
        # Es de otra persona: el propio, si existe, está bajo otro de los nombres posibles
        # (con identificador, identificador técnico o `Contacto (...)`).
        propios = [ruta_propia, ruta_legada]
        if digitos:
            propios.append(os.path.join(carpeta, f"Contacto ({digitos}).json"))
        for candidato in propios:
            if not os.path.isfile(candidato):
                continue
            otro = _dueno_del_archivo(candidato)
            if not otro or _es_el_mismo_chat(otro, chat_id):
                return candidato
        return ruta_propia

    if os.path.isfile(ruta_propia):
        # Si ya existe un archivo propio, se usa aunque el otro haya cambiado o desaparecido.
        return ruta_propia
    if os.path.isfile(ruta_legada):
        return ruta_legada

    return ruta_deseada


# Historiales ya leídos, por chat, para no releer el disco.
#
# Las escrituras pasan por `_guardar_historial`, que mantiene la copia al día.
_historiales_cache: dict = {}

# El caché va por identificador; el fichero, por persona: LID y teléfono dan el mismo
# archivo. Cada copia guarda su versión y se relee si cambia.
_origen_del_historial: dict = {}
_version_del_fichero: dict = {}


def _fichero_tocado(ruta: str) -> int:
    """Marca que un fichero de historial cambió, para que sus copias se relean.

    Devuelve la versión nueva. Lo llaman `_guardar_historial` y quien mueva un historial.
    """
    with _cerrojo:
        _version_del_fichero[ruta] = _version_del_fichero.get(ruta, 0) + 1
        return _version_del_fichero[ruta]


def _leer_historial(chat_id: str, ruta: str = "") -> list:
    """Devuelve los mensajes del archivo de un chat, sea cual sea su formato.

    `ruta` evita recalcularla si quien llama ya la tiene (p. ej. `historial`).
    """
    _antes_de_leer_el_disco()
    ruta = ruta or _archivo_de_chat(chat_id)
    if not os.path.isfile(ruta):
        seguro_id = re.sub(r"[^a-zA-Z0-9_.@-]", "_", chat_id or "desconocido")
        ruta_id = os.path.join(rutas.mensajes_dir(), f"{seguro_id}.json")
        if os.path.isfile(ruta_id):
            ruta = ruta_id
        else:
            return []
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            datos = json.load(f)
    except Exception as e:
        print(f"[WhatsApp/Almacén] '{os.path.basename(ruta)}' ilegible ({e}); se empieza de cero.")
        return []
    tu = ""
    if isinstance(datos, dict):
        tu = str(datos.get("tu") or "")
        datos = datos.get("mensajes")
    if not isinstance(datos, list):
        return []
    # El campo `quien` se reconstruye al leer, a partir del nombre: en el archivo solo se guarda el
    # nombre.
    for m in datos:
        if isinstance(m, dict) and not m.get("quien"):
            m["quien"] = _rol_desde_el_nombre(m, tu)
    return datos


def _rol_desde_el_nombre(mensaje: dict, tu: str) -> str:
    """Deduce el papel del mensaje (contacto, usuario o Atlas) según el nombre guardado en el
    archivo.

    Se compara con `tu` de la cabecera, no con el nombre actual de la cuenta.
    """
    de = str(mensaje.get("de") or "").strip()
    if de == "Atlas":
        return AUTOR_ATLAS
    if de and de == tu:
        # Una instrucción del usuario a Atlas para transmitir a otra persona no es mensaje del
        # chat:
        # se marca con `para_atlas`, el nombre no basta.
        return AUTOR_USUARIO_INSTRUCCION if mensaje.get("para_atlas") else AUTOR_USUARIO_DIRECTO
    return AUTOR_CONTACTO


def historial(chat_id: str) -> list:
    if not chat_id:
        return []
    with _cerrojo:
        origen = _origen_del_historial.get(chat_id)
        if (chat_id not in _historiales_cache or origen is None
                or _version_del_fichero.get(origen[0], 0) != origen[1]):
            ruta = _archivo_de_chat(chat_id)
            _historiales_cache[chat_id] = _leer_historial(chat_id, ruta)
            _origen_del_historial[chat_id] = (ruta, _version_del_fichero.get(ruta, 0))
        # Devuelve una copia: quien llama puede modificarla (ver `editar_mensaje`) sin tocar el
        # caché, que solo cambia por `_guardar_historial`.
        return list(_historiales_cache[chat_id])


def _guardar_historial(chat_id: str, mensajes: list) -> None:
    """Escribe el historial de un chat en JSON legible, con `chat`, `nombre` y `mensajes`.

    `quien` (contacto, el usuario o Atlas) decide el comportamiento; `de` es el nombre,
    solo para leer.
    """
    recortado = mensajes[-TOPE_HISTORIAL:]
    for m in recortado:
        ts = float(m.get("ts") or 0)
        if ts and not m.get("cuando"):
            m["cuando"] = _fecha_legible(ts)

    yo = nombre_del_usuario()
    nombre_contacto = como_llamar_al_chat(chat_id)
    # Quita `quien` de la copia del archivo; se reconstruye al leer. Copia cada mensaje: los
    # del caché son los que ya tiene quien los pidió.
    para_el_archivo = []
    for m in recortado:
        limpio = {k: v for k, v in m.items() if k != "quien"}
        rol = autor_normalizado(m.get("quien") or "")
        if rol == AUTOR_CONTACTO:
            limpio["de"] = nombre_contacto
        elif rol == AUTOR_ATLAS:
            limpio["de"] = "Atlas"
        elif rol in (AUTOR_USUARIO_DIRECTO, AUTOR_USUARIO_INSTRUCCION):
            limpio["de"] = yo
        else:
            limpio["de"] = m.get("de") or nombre_contacto

        if rol == AUTOR_USUARIO_INSTRUCCION:
            limpio["para_atlas"] = True
        # Orden fijo para leer el archivo: `de`, `cuando` y `texto` primero, y el resto después.
        para_el_archivo.append({
            **{k: limpio[k] for k in ("de", "cuando", "texto") if k in limpio},
            **{k: v for k, v in limpio.items() if k not in ("de", "cuando", "texto")},
        })

    with _cerrojo:
        ruta = _archivo_de_chat(chat_id)
        _historiales_cache[chat_id] = list(recortado)
        _origen_del_historial[chat_id] = (ruta, _fichero_tocado(ruta))
        _escribir_json(ruta, {
            "chat": chat_id,
            "nombre": nombre_contacto,
            "tu": yo,
            "mensajes": para_el_archivo,
        })


def _fecha_legible(ts: float) -> str:
    """Convierte una marca de tiempo en texto legible.

    La hora es la del usuario, no la del servidor: el reloj lo pone `core/entorno.py`.
    """
    import datetime
    try:
        from core.entorno import en_hora_del_usuario
        return en_hora_del_usuario(ts).strftime("%d/%m/%Y %H:%M")
    except Exception:
        pass
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%d/%m/%Y %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def anotar_mensaje(chat_id: str, quien: str, texto: str, citado: str = "",
                   message_id: str = "", demora: str = "", ts: float = 0.0) -> None:
    """Añade un mensaje a la conversación y actualiza el índice del chat.

    `message_id` reconoce un mensaje ya procesado tras un reinicio. `demora` solo se pone si
    la lectura fue muy tardía.
    """
    if not chat_id or not texto:
        return
    quien = autor_normalizado(quien)
    cuando = ts or time.time()
    if quien == AUTOR_ATLAS:
        _anotar_que_atlas_ya_hablo(chat_id, cuando)
    elif quien in (AUTOR_USUARIO_DIRECTO, AUTOR_USUARIO_INSTRUCCION):
        _anotar_que_el_usuario_hablo(chat_id, cuando)
    with _cerrojo:
        mensajes = historial(chat_id)
        # `mensaje` y `entrada_del_indice` son variables distintas: no reutilizar un
        # mismo nombre, o el índice podría construirse con datos de otro mensaje.
        mensaje = {"quien": quien, "de": _quien_fue(quien, chat_id),
                   "texto": texto, "ts": cuando}
        if citado:
            mensaje["citado"] = citado
        if message_id:
            mensaje["message_id"] = message_id
        if demora:
            mensaje["demora"] = demora
        mensajes.append(mensaje)
        _guardar_historial(chat_id, mensajes)

        campos = {"ultimo_autor": quien, "ultimo_de": mensaje["de"],
                  "ultimo_texto": texto[:200], "ultimo_ts": cuando}
        if quien == AUTOR_CONTACTO:
            # Si escribe el contacto, se borra `atendido_ts` en vez de comparar horas: `cuando`
            # puede ser anterior a la última atención (mensajes atrasados).
            entrada_del_indice = _entrada_de_chat(chat_id)
            entrada_del_indice["atendido_ts"] = 0.0
        else:
            # Responder, también desde el teléfono del usuario, deja el chat atendido: `max` con
            # `cuando`, como en `marcar_atendido`. `sin_leer` a 0.
            campos["atendido_ts"] = max(time.time(), cuando)
            campos["sin_leer"] = 0
        anotar_chat(chat_id, **campos)


# Ids ya procesados, en disco. WhatsApp reentrega al reconectar, también los salientes del
# usuario; el filtro del puente es solo de memoria.

# Cuántos identificadores se guardan. WhatsApp reentrega solo lo reciente:
# con unos cientos basta, y el archivo se mantiene pequeño.
_TOPE_VISTOS = 400

_vistos_cache = None


def _archivo_vistos() -> str:
    return os.path.join(rutas.almacen_dir(), "vistos.json")


def ya_visto(message_id: str) -> bool:
    """Indica si este mensaje ya se repartió. Solo consulta.

    Marcar con `marcar_visto()` al llegar a destino. Marcarlo antes deja sin procesar para
    siempre un mensaje cuyo reparto falle.
    """
    if not message_id:
        return False
    with _cerrojo:
        return message_id in _cargar_vistos()


def marcar_visto(message_id: str) -> None:
    """Este mensaje ya está repartido: si WhatsApp lo reentrega, se ignora."""
    global _vistos_cache
    if not message_id:
        return
    with _cerrojo:
        vistos = _cargar_vistos()
        if message_id in vistos:
            return
        vistos.append(message_id)
        if len(vistos) > _TOPE_VISTOS:
            vistos = vistos[-_TOPE_VISTOS:]
        _vistos_cache = vistos
        _escribir_json(_archivo_vistos(), vistos)


def _cargar_vistos() -> list:
    global _vistos_cache
    if _vistos_cache is None:
        _vistos_cache = _leer_json(_archivo_vistos(), [])
    return _vistos_cache


def borrar_mensaje(chat_id: str, message_id: str) -> bool:
    """Borra el mensaje también de la libreta: si quedara, Atlas podría contestar a algo que el
    contacto ya borró.
    """
    if not chat_id or not message_id:
        return False
    with _cerrojo:
        mensajes = historial(chat_id)
        quedan = [m for m in mensajes if m.get("message_id") != message_id]
        if len(quedan) == len(mensajes):
            return False
        _guardar_historial(chat_id, quedan)
        _refrescar_indice(chat_id, quedan)
        return True


def editar_mensaje(chat_id: str, message_id: str, texto: str) -> bool:
    """Reemplaza el texto guardado del mensaje por la versión corregida."""
    if not chat_id or not message_id or not texto:
        return False
    with _cerrojo:
        mensajes = historial(chat_id)
        tocado = False
        for m in mensajes:
            if m.get("message_id") == message_id:
                m["texto"] = texto
                m["editado"] = True
                tocado = True
        if not tocado:
            return False
        _guardar_historial(chat_id, mensajes)
        _refrescar_indice(chat_id, mensajes)
        return True


def _refrescar_indice(chat_id: str, mensajes: list) -> None:
    """Recalcula el resumen del chat a partir de sus mensajes.

    Llamarla tras borrados o ediciones: el índice guarda el último mensaje y, si ese se
    borró, apuntaría a algo inexistente.
    """
    tabla = chats()
    if not mensajes:
        tabla.pop(chat_id, None)
        _guardar_chats(forzar=True)
        return
    ultimo = mensajes[-1]
    quien = autor_normalizado(ultimo.get("quien") or "")
    entrada = _entrada_de_chat(chat_id)
    entrada["ultimo_autor"] = quien
    entrada["ultimo_de"] = ultimo.get("de") or _quien_fue(quien, chat_id)
    entrada["ultimo_texto"] = (ultimo.get("texto") or "")[:200]
    entrada["ultimo_ts"] = float(ultimo.get("ts") or 0)
    _guardar_chats(forzar=True)


def ya_procesado(chat_id: str, message_id: str) -> bool:
    """Indica si el mensaje ya se procesó en una sesión anterior.

    Sin este registro, al reentregarlo WhatsApp el mensaje se contestaría dos veces.
    """
    if not message_id:
        return False
    return any(m.get("message_id") == message_id for m in historial(chat_id))


def sembrar_historial(chat_id: str, mensajes: list, nombre_contacto: str = "") -> int:
    """Agrega al historial los mensajes previos a Atlas que no estén guardados, por
    `message_id`. Devuelve cuántos añadió.

    Llamarla de más no duplica nada; sin lo anterior, un "Sí" suelto no se entiende.
    """
    if not chat_id or not mensajes:
        return 0
    with _cerrojo:
        actuales = historial(chat_id)
        conocidos = {m.get("message_id") for m in actuales if m.get("message_id")}

        nuevos = []
        for m in mensajes:
            mid = m.get("message_id")
            texto = (m.get("text") or "").strip()
            if not texto or (mid and mid in conocidos):
                continue
            quien = AUTOR_USUARIO_DIRECTO if m.get("from_me") else AUTOR_CONTACTO
            nuevos.append({
                "quien": quien,
                "de": _quien_fue(quien, chat_id),
                "texto": texto,
                "ts": float(m.get("timestamp") or 0) or time.time(),
                "message_id": mid or "",
            })
        if not nuevos:
            return 0

        # Se ordena por `ts` (hora de WhatsApp), no por orden de llegada: lo sembrado
        # puede ser más antiguo sin llegar antes.
        completo = sorted(actuales + nuevos, key=lambda m: m.get("ts") or 0)
        _guardar_historial(chat_id, completo)

        if nombre_contacto:
            registrar_contacto(chat_id, nombre_contacto)
        ultimo = completo[-1]
        campos = {
            "ultimo_autor": ultimo.get("quien"),
            "ultimo_de": ultimo.get("de") or _quien_fue(ultimo.get("quien") or "", chat_id),
            "ultimo_texto": (ultimo.get("texto") or "")[:200],
            "ultimo_ts": ultimo.get("ts") or 0.0,
        }
        # Si el último mensaje es del contacto y más nuevo que la última atención, el chat queda
        # pendiente. Sin ello, `chats_sin_responder()` lo vería resuelto.
        entrada = _entrada_de_chat(chat_id)
        atendido = float(entrada.get("atendido_ts") or 0)
        if (autor_normalizado(ultimo.get("quien") or "") == AUTOR_CONTACTO
                and float(ultimo.get("ts") or 0) > atendido):
            campos["atendido_ts"] = 0.0
        anotar_chat(chat_id, **campos)
        return len(nuevos)


def ultimo_del_contacto(chat_id: str) -> str:
    """Id del último mensaje del contacto en ese chat.

    WhatsApp marca como leído todo hasta ese punto, así que basta con el último.
    """
    for m in reversed(historial(chat_id)):
        if autor_normalizado(m.get("quien")) == AUTOR_CONTACTO and m.get("message_id"):
            return m["message_id"]
    return ""


def _marcas_de_la_persona(chat_id: str, campo: str) -> list:
    """Devuelve los valores de `campo` (sin los ceros) bajo cada identidad de la persona.

    El índice no une identidades: la marca puede estar bajo el número o el LID. Se sigue el
    par de la libreta.
    """
    indice = chats()
    claves = {chat_id} | _claves_de_la_persona(chat_id, contactos())
    marcas = (float((indice.get(c) or {}).get(campo) or 0.0) for c in claves)
    return [m for m in marcas if m]


def cuando_hablo_el_usuario(chat_id: str) -> float:
    """Devuelve cuándo escribió el usuario desde su teléfono en este chat, o 0.0 si nunca.
    Las respuestas de Atlas no cuentan.

    Va en el índice: el historial se recorta a `TOPE_HISTORIAL` y podría perder ese mensaje.
    """
    marca = max(_marcas_de_la_persona(chat_id, "usuario_hablo_ts"), default=0.0)
    if marca:
        return marca
    for m in reversed(historial(chat_id)):
        if autor_normalizado(m.get("quien")) in (AUTOR_USUARIO_DIRECTO,
                                                 AUTOR_USUARIO_INSTRUCCION):
            return float(m.get("ts") or 0.0)
    return 0.0


def _anotar_que_atlas_ya_hablo(chat_id: str, cuando: float) -> None:
    """Registra la primera vez que Atlas escribió en este chat.

    Va en el índice: el historial se recorta a `TOPE_HISTORIAL`, y sin ese dato Atlas volvería a
    presentarse.
    """
    if not chat_id:
        return
    with _cerrojo:
        entrada = _entrada_de_chat(chat_id)
        if entrada is None:
            return
        cambio = False
        if not entrada.get("presentada_ts"):
            entrada["presentada_ts"] = float(cuando or time.time())
            cambio = True
        # Última vez que Atlas escribió. A diferencia de `presentada_ts`, se sobrescribe.
        # No usa `atendido_ts`, que se borra al escribir el contacto.
        ahora = float(cuando or time.time())
        if ahora > float(entrada.get("atlas_hablo_ts") or 0.0):
            entrada["atlas_hablo_ts"] = ahora
            cambio = True
        if cambio:
            _guardar_chats()


def cuando_hablo_atlas(chat_id: str) -> float:
    """Devuelve cuándo escribió Atlas por última vez en este chat, o 0.0 si nunca.

    A diferencia de `cuando_se_presento_atlas`, sirve para ver si la conversación sigue viva.
    """
    return max(_marcas_de_la_persona(chat_id, "atlas_hablo_ts"), default=0.0)


def _anotar_que_el_usuario_hablo(chat_id: str, cuando: float) -> None:
    """Guarda cuándo escribió el usuario por última vez en este chat.

    Se sobrescribe en cada mensaje, a diferencia de la presentación: la ventana de cortesía
    arranca desde ahí.
    """
    if not chat_id:
        return
    with _cerrojo:
        entrada = _entrada_de_chat(chat_id)
        if entrada is not None:
            anterior = float(entrada.get("usuario_hablo_ts") or 0.0)
            ahora = float(cuando or time.time())
            if ahora > anterior:
                entrada["usuario_hablo_ts"] = ahora
                _guardar_chats()


def cuando_se_presento_atlas(chat_id: str) -> float:
    """Devuelve cuándo escribió Atlas por primera vez en este chat, o 0.0 si nunca.

    No se deja al modelo: leyendo el historial, que se recorta, Atlas podría presentarse
    otra vez.
    """
    # Toma la primera marca, sea cual sea la identidad bajo la que se apuntó: por
    # eso `min`.
    marca = min(_marcas_de_la_persona(chat_id, "presentada_ts"), default=0.0)
    if marca:
        return marca
    # Sin marca: si el historial que queda tiene algún mensaje de Atlas, ya se presentó.
    # Es cota inferior, pues el historial pudo recortarse.
    for m in historial(chat_id):
        if autor_normalizado(m.get("quien")) == AUTOR_ATLAS:
            return float(m.get("ts") or 0.0)
    return 0.0


def ancla_para_historial(chat_id: str) -> Optional[dict]:
    """Devuelve el ancla del mensaje más reciente conocido para pedir historial hacia atrás;
    si no hay, la última referencia del chat.

    La usa la orden `fetch_history` (`servidor/atlas/wa_historial.go`).
    """
    for m in reversed(historial(chat_id)):
        if m.get("message_id"):
            return {
                "message_id": m["message_id"],
                "from_me": autor_normalizado(m.get("quien")) in (
                    AUTOR_ATLAS, AUTOR_USUARIO_DIRECTO, AUTOR_USUARIO_INSTRUCCION),
                "timestamp": float(m.get("ts") or 0),
            }
    c = chats().get(chat_id) or {}
    if c.get("ultimo_message_id"):
        return {
            "message_id": c["ultimo_message_id"],
            "from_me": autor_normalizado(c.get("ultimo_autor") or "") != AUTOR_CONTACTO,
            "timestamp": float(c.get("ultimo_ts") or 0),
        }
    return None


def migrar_nombres_de_historiales() -> int:
    """Renombra los archivos de chats/ con el nombre real y corrige cabeceras y remitentes."""
    _antes_de_leer_el_disco()
    carpeta = rutas.mensajes_dir()
    if not os.path.isdir(carpeta):
        return 0
    actualizados = 0
    with _cerrojo:
        for archivo in list(os.listdir(carpeta)):
            if not archivo.endswith(".json"):
                continue
            ruta_antigua = os.path.join(carpeta, archivo)
            datos = _leer_json(ruta_antigua, {})
            if not isinstance(datos, dict):
                continue
            chat_id = datos.get("chat") or (archivo[:-5] if "@" in archivo else "")
            if not chat_id:
                continue
            nombre_real = como_llamar_al_chat(chat_id)
            # «este contacto» no es un nombre: como fichero dejaría el chat inalcanzable
            # para `_archivo_de_chat`. `renombrar_historial` aplica lo mismo.
            if not nombre_real or nombre_real == "este contacto":
                continue

            nombre_actual = datos.get("nombre")
            cambio_contenido = False
            if nombre_actual != nombre_real:
                datos["nombre"] = nombre_real
                for m in datos.get("mensajes", []):
                    if isinstance(m, dict) and m.get("de") in ("este contacto", "un contacto", nombre_actual):
                        m["de"] = nombre_real
                cambio_contenido = True

            seguro_nombre = _nombre_archivo_seguro(nombre_real)
            nuevo_archivo = f"{seguro_nombre}.json"
            ruta_nueva = os.path.join(carpeta, nuevo_archivo)

            ch = chats()
            if chat_id not in ch:
                mensajes = datos.get("mensajes", [])
                ultimo = mensajes[-1] if mensajes else {}
                autor = autor_normalizado(ultimo.get("quien") or "")
                cuando = float(ultimo.get("ts") or 0)
                ch[chat_id] = {
                    "id": chat_id,
                    "ultimo_autor": autor,
                    "ultimo_ts": cuando,
                    "ultimo_de": ultimo.get("de") or nombre_real,
                    "ultimo_texto": (ultimo.get("texto") or "")[:200],
                    "atendido_ts": cuando if autor != AUTOR_CONTACTO else 0.0,
                }
                _guardar_chats()

            if ruta_nueva != ruta_antigua and not os.path.isfile(ruta_nueva):
                _escribir_json(ruta_nueva, datos)
                _borrar_si_esta(ruta_antigua)
                _historiales_cache.pop(chat_id, None)
                _fichero_tocado(ruta_antigua)
                _fichero_tocado(ruta_nueva)
                actualizados += 1
            elif cambio_contenido:
                _escribir_json(ruta_antigua, datos)
                _historiales_cache.pop(chat_id, None)
                _fichero_tocado(ruta_antigua)
                actualizados += 1

        _guardar_chats(forzar=True)
    return actualizados


# Compatibilidad con el formato anterior

def _migrar_formato_viejo() -> None:
    """Migra el formato anterior (`directorio.json` más un JSON suelto por chat) al actual.

    Solo corre si aún no existe `contactos.json`. Los JSON sueltos son la única
    memoria de esos chats.
    """
    _antes_de_leer_el_disco()
    carpeta = rutas.almacen_dir()
    if os.path.isfile(_archivo_contactos()):
        return
    viejo_directorio = os.path.join(carpeta, "directorio.json")
    if not os.path.isfile(viejo_directorio):
        return

    tabla = _leer_json(viejo_directorio, {})
    if tabla:
        _escribir_json(_archivo_contactos(), tabla, legible=False)

    indice = {}
    destino = rutas.mensajes_dir()
    for archivo in sorted(os.listdir(carpeta)):
        if not archivo.endswith(".json") or archivo in ("directorio.json", "contactos.json", "chats.json"):
            continue
        origen = os.path.join(carpeta, archivo)
        if not os.path.isfile(origen):
            continue
        mensajes = _leer_json(origen, [])
        try:
            os.replace(origen, os.path.join(destino, archivo))
        except OSError as e:
            print(f"[WhatsApp/Almacén] No se pudo mudar '{archivo}': {e}")
            continue
        if not mensajes:
            continue
        chat_id = archivo[:-5]
        ultimo = mensajes[-1]
        autor = autor_normalizado(ultimo.get("quien") or "")
        cuando = float(ultimo.get("ts") or 0)
        indice[chat_id] = {
            "id": chat_id,
            "ultimo_autor": autor,
            "ultimo_texto": (ultimo.get("texto") or "")[:200],
            "ultimo_ts": cuando,
            # Si el último en hablar no fue el contacto, el chat ya está atendido: `atendido_ts`
            # va con `cuando`. Con 0 se vería sin atender para siempre.
            "atendido_ts": 0.0 if autor == AUTOR_CONTACTO else cuando,
        }
    if indice:
        _escribir_json(_archivo_chats(), indice, legible=False)
    try:
        os.remove(viejo_directorio)
    except OSError:
        pass
    print(f"[WhatsApp] Libreta migrada al almacén nuevo: {len(tabla)} contacto(s), {len(indice)} chat(s).")


def revisar_nombres_guardados() -> int:
    """Corrige el `de` de los mensajes guardados si no coincide con el nombre actual.
    Devuelve cuántos historiales tocó.

    Se calcula al guardar: sin nombre conocido puede ser un identificador de WhatsApp.
    """
    _antes_de_leer_el_disco()
    tocados = 0
    carpeta = rutas.mensajes_dir()
    with _cerrojo:
        for archivo in sorted(os.listdir(carpeta)):
            if not archivo.endswith(".json"):
                continue
            # El nombre del fichero es el de la persona: el chat_id sale de la cabecera.
            # Parsearlo aquí lo leería dos veces, `historial()` lo vuelve a abrir.
            chat_id = _dueno_del_archivo(os.path.join(carpeta, archivo))
            if "@" not in chat_id:
                continue
            mensajes = historial(chat_id)
            if not mensajes:
                continue
            cambio = False
            for m in mensajes:
                correcto = _quien_fue(autor_normalizado(m.get("quien") or ""), chat_id)
                if m.get("de") != correcto:
                    m["de"] = correcto
                    cambio = True
            if cambio:
                _guardar_historial(chat_id, mensajes)
                _refrescar_indice(chat_id, mensajes)
                tocados += 1
    return tocados


def _el_indice_apunta_a(chat_id: str, mensajes: list) -> bool:
    """Indica si la ficha de `chats.json` corresponde a estos mensajes.

    Desempata si número y LID de una persona caen bajo el mismo nombre: la huella del
    índice solo la tiene el identificador que habló.
    """
    ficha = chats().get(chat_id) or {}
    if not ficha:
        return False
    ultimo_id = ficha.get("ultimo_message_id")
    if ultimo_id and any(m.get("message_id") == ultimo_id for m in mensajes):
        return True
    texto = (ficha.get("ultimo_texto") or "").strip()
    cuando = float(ficha.get("ultimo_ts") or 0)
    if not texto or not cuando:
        return False
    for m in mensajes:
        # El índice guarda el texto recortado a 200 (ver `_refrescar_indice`).
        if (m.get("texto") or "").strip()[:200] == texto and abs(float(m.get("ts") or 0) - cuando) < 2:
            return True
    return False


def _fundir_mensajes(unos: list, otros: list) -> list:
    """Une dos listas de mensajes del mismo chat sin repetir, ordenadas por `ts`.

    Un mensaje se identifica por `message_id`; sin él, por el par (fecha, texto).
    """
    juntos, vistos = [], set()
    for m in list(unos) + list(otros):
        if not isinstance(m, dict):
            continue
        huella = m.get("message_id") or (round(float(m.get("ts") or 0), 3), m.get("texto") or "")
        if huella in vistos:
            continue
        vistos.add(huella)
        juntos.append(m)
    juntos.sort(key=lambda m: float(m.get("ts") or 0))
    return juntos


def reparar_historiales_sin_identificador() -> int:
    """Devuelve el identificador de WhatsApp a los historiales que lo perdieron.
    Toca ficheros por fuera: con Atlas parado y respaldo de `datos/almacen`.
    Sin candidato único deja el fichero; es idempotente.
    """
    _antes_de_leer_el_disco()
    carpeta = rutas.mensajes_dir()
    if not os.path.isdir(carpeta):
        return 0

    reparados = 0
    with _cerrojo:
        # Calcula el identificador de cada fichero antes de tocar nada, sobre todos los
        # identificadores que la libreta conoce.
        conocidos = set(contactos()) | set(chats())
        for archivo in sorted(os.listdir(carpeta)):
            if archivo.endswith(".json"):
                conocidos.add(_dueno_del_archivo(os.path.join(carpeta, archivo)))
        por_nombre: dict = {}
        for cid in conocidos:
            if "@" in cid:
                por_nombre.setdefault(_nombre_archivo_seguro(como_llamar_al_chat(cid)), []).append(cid)

        for archivo in sorted(os.listdir(carpeta)):
            if not archivo.endswith(".json"):
                continue
            ruta = os.path.join(carpeta, archivo)
            # No se usa `_leer_json(ruta, {})`: da {} también si el fichero es ilegible o está
            # en formato antiguo, y escribir encima tapa el historial.
            try:
                with open(ruta, "r", encoding="utf-8") as f:
                    datos = json.load(f)
            except Exception as e:
                print(f"[WhatsApp/Almacén] '{archivo}': ilegible ({e}); se deja como está.")
                continue
            if not isinstance(datos, dict):
                print(f"[WhatsApp/Almacén] '{archivo}': formato antiguo, una lista sin cabecera; "
                      "no hay identificador que devolverle. Se deja como está.")
                continue
            roto = str(datos.get("chat") or "")
            if "@" in roto:
                continue                    # sano: su identificador sigue donde debe

            # El nombre de la persona puede haber quedado solo en la cabecera (`"chat"`) o,
            # si el fichero se renombró a genérico, solo en el nombre del fichero.
            nombre_roto = roto if roto.lower() not in ("", "este contacto", "un contacto") else archivo[:-5]
            if nombre_roto.lower() in ("", "este contacto", "un contacto"):
                print(f"[WhatsApp/Almacén] '{archivo}': no queda ni rastro del nombre de la "
                      "persona, ni en la cabecera ni en el nombre del fichero. Se deja como está.")
                continue

            mensajes = datos.get("mensajes") or []
            candidatos = por_nombre.get(_nombre_archivo_seguro(nombre_roto), [])
            if len(candidatos) > 1:
                confirmados = [c for c in candidatos if _el_indice_apunta_a(c, mensajes)]
                if len(confirmados) == 1:
                    candidatos = confirmados
            if len(candidatos) != 1:
                print(f"[WhatsApp/Almacén] '{archivo}': se deja como está. El nombre "
                      f"'{nombre_roto}' cuadra con {len(candidatos)} identificador(es) conocido(s) "
                      "y el índice no desempata; sin exactamente uno no se adivina de quién es.")
                continue

            chat_id = candidatos[0]
            nombre_real = como_llamar_al_chat(chat_id)
            datos["chat"] = chat_id
            datos["nombre"] = nombre_real
            # Solo se corrige el remitente genérico de los mensajes entrantes; los de Atlas y
            # los del usuario no se tocan (ver `_quien_fue`).
            for m in mensajes:
                if isinstance(m, dict) and str(m.get("de") or "").lower() in ("este contacto", "un contacto"):
                    m["de"] = nombre_real
            # La cabecera se escribe antes de mover el fichero: `_archivo_de_chat` ya lo
            # reconoce, y si se corta el proceso, la pasada siguiente sigue ahí.
            _escribir_json(ruta, datos)
            _historiales_cache.pop(chat_id, None)
            # Lo mismo para la otra identidad, si ya tenía el fichero leído (ver
            # `_fichero_tocado`).
            _fichero_tocado(ruta)
            reparados += 1

            # Con la cabecera ya corregida, `_archivo_de_chat` decide el destino; si el nombre
            # lo tiene otro chat, le asigna uno propio.
            destino = _archivo_de_chat(chat_id)
            if os.path.abspath(destino) == os.path.abspath(ruta):
                print(f"[WhatsApp/Almacén] '{archivo}': recuperado su identificador ({chat_id}) y "
                      f"su nombre ('{nombre_real}'); el fichero ya estaba donde le toca.")
                continue

            if os.path.isfile(destino):
                otros = _leer_json(destino, {})
                if not isinstance(otros, dict) or otros.get("chat") != chat_id:
                    print(f"[WhatsApp/Almacén] '{archivo}': ya lleva su identificador ({chat_id}), "
                          f"pero '{os.path.basename(destino)}' no es suyo; no se mueve nada.")
                    continue
                antes, suyos = len(otros.get("mensajes") or []), len(mensajes)
                datos["mensajes"] = _fundir_mensajes(otros.get("mensajes") or [], mensajes)
                print(f"[WhatsApp/Almacén] '{archivo}': su identificador ({chat_id}) ya tenía "
                      f"historial en '{os.path.basename(destino)}'; se funden por fecha "
                      f"({antes} + {suyos} -> {len(datos['mensajes'])} mensajes, sin repetir).")
            else:
                print(f"[WhatsApp/Almacén] '{archivo}': recuperado su identificador ({chat_id}); "
                      f"vuelve a llamarse '{os.path.basename(destino)}'.")
            # El destino se escribe antes de borrar el origen. La libreta escribe en diferido:
            # sin `bajar_a_disco`, un corte perdería el historial.
            _escribir_json(destino, datos)
            bajar_a_disco(5.0)
            if not os.path.isfile(destino):
                print(f"[WhatsApp/Almacén] '{archivo}': no se pudo escribir "
                      f"'{os.path.basename(destino)}'; el original se queda donde está.")
                continue
            _borrar_si_esta(ruta)
            _historiales_cache.pop(chat_id, None)
            _fichero_tocado(ruta)
            _fichero_tocado(destino)

        # Quita del índice las claves sin '@': un identificador de WhatsApp (JID, LID,
        # grupo o difusión) siempre lo lleva, así que no es una conversación.
        ch = chats()
        for clave in [k for k in ch if "@" not in k]:
            ch.pop(clave, None)
            print(f"[WhatsApp/Almacén] chats.json: fuera la entrada fantasma '{clave}' "
                  "(no lleva '@': no es un identificador de WhatsApp).")
        _guardar_chats(forzar=True)

    print(f"[WhatsApp/Almacén] Reparación terminada: {reparados} historial(es) con identificador "
          "recuperado.")
    return reparados


def recargar() -> None:
    """Suelta el caché: la próxima lectura vuelve a disco. Lo usan las pruebas, que
    escriben la libreta por fuera.
    """
    _antes_de_leer_el_disco()
    global _contactos_cache, _chats_cache, _vistos_cache, _chats_sucios
    with _cerrojo:
        if _chats_sucios:
            _guardar_chats(forzar=True)
        _contactos_cache = None
        _chats_cache = None
        _vistos_cache = None
        _historiales_cache.clear()
        _origen_del_historial.clear()
