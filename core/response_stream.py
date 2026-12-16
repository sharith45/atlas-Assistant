"""Extracción en vivo del campo `response` del JSON conversacional.

Decodifica sus escapes según llegan; si el turno delega, no entrega nada.
"""

from __future__ import annotations

import html
import itertools
import re
from typing import Optional


_BUSCANDO_CLAVE = "buscando_clave"
_BUSCANDO_DOS_PUNTOS = "buscando_dos_puntos"
_BUSCANDO_COMILLAS = "buscando_comillas"
_EN_CADENA = "en_cadena"
_TERMINADO = "terminado"

_ESCAPES_SIMPLES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}

# Lo que se puede copiar tal cual dentro de una cadena: todo menos la barra
# que abre un escape y la comilla que la cierra.
_TRAMO_LLANO = re.compile(r'[^"\\]+')


class CadenaJsonEnVivo:
    """Decodifica a medida que se puede el cuerpo de una cadena JSON que llega a trozos.

    Nunca entrega lo que el trozo siguiente podría cambiar. Una mitad de par
    sustituto sin pareja sale como U+FFFD.
    """

    def __init__(self) -> None:
        self._escapando = False
        # None si no hay un \\uXXXX en curso. No se usa "" porque la cadena vacía es falsa
        # y el primer dígito se colaría como texto.
        self._unicode: Optional[str] = None
        # La primera mitad de un par sustituto, esperando la segunda.
        self._alto: Optional[str] = None

    def consumir(self, texto: str, desde: int = 0) -> tuple:
        """Decodifica `texto[desde:]` hasta la comilla de cierre sin escapar.

        Devuelve (texto decodificado, posición de la comilla), con -1 como posición si la
        cadena sigue abierta al acabar el trozo.
        """
        salida = []
        i, total = desde, len(texto)
        while i < total:
            ch = texto[i]
            if self._unicode is not None:
                self._unicode += ch
                i += 1
                if len(self._unicode) == 4:
                    digitos, self._unicode = self._unicode, None
                    salida.append(self._de_unicode(digitos))
                continue
            if self._escapando:
                self._escapando = False
                i += 1
                if ch == "u":
                    self._unicode = ""
                else:
                    # Un escape desconocido se conserva literal en vez de perderlo.
                    salida.append(self._suelta_el_alto() + _ESCAPES_SIMPLES.get(ch, ch))
                continue
            if ch == "\\":
                self._escapando = True
                i += 1
                continue
            if ch == '"':
                salida.append(self._suelta_el_alto())
                return "".join(salida), i
            # Tramo llano: se copia de una vez, no carácter a carácter.
            fin = _TRAMO_LLANO.match(texto, i).end()
            salida.append(self._suelta_el_alto() + texto[i:fin])
            i = fin
        return "".join(salida), -1

    def _de_unicode(self, digitos: str) -> str:
        try:
            codigo = int(digitos, 16)
            caracter = chr(codigo)
        except ValueError:
            return self._suelta_el_alto() + digitos
        if 0xD800 <= codigo <= 0xDBFF:
            previo = self._suelta_el_alto()
            self._alto = caracter
            return previo
        if 0xDC00 <= codigo <= 0xDFFF:
            if self._alto is None:
                return "\ufffd"
            alto, self._alto = self._alto, None
            return chr(0x10000 + ((ord(alto) - 0xD800) << 10) + (codigo - 0xDC00))
        return self._suelta_el_alto() + caracter

    def _suelta_el_alto(self) -> str:
        """La primera mitad de un par que se quedó sin la segunda: el carácter de reemplazo."""
        if self._alto is None:
            return ""
        self._alto = None
        return "\ufffd"


class JsonStringFieldStreamer:
    """Localiza el campo `"<clave>"` de un JSON que llega por fragmentos.

    Devuelve el texto decodificado según se confirma; nunca un escape a medias.
    """

    def __init__(self, clave: str):
        self._objetivo = f'"{clave}"'
        self._buffer_busqueda = ""
        self._estado = _BUSCANDO_CLAVE
        self._cadena = CadenaJsonEnVivo()
        # Hasta el primer carácter real no se sabe si el modelo responde en JSON o en prosa.
        self._modo = None
        self._preludio = ""

    def feed(self, chunk: str) -> str:
        """Entrega el texto ya mostrable de este fragmento.

        Mira el primer carácter no blanco: `{` o un bloque de código buscan la clave; si no,
        el texto pasa tal cual.
        """
        if self._estado == _TERMINADO or not chunk:
            return ""

        if self._modo is None:
            self._preludio += chunk
            limpio = self._preludio.lstrip()
            if not limpio:
                return ""          # todavía solo espacios: no se decide nada
            if limpio[0] in "{[`":
                self._modo = "json"
            else:
                self._modo = "texto"
                texto, self._preludio = self._preludio, ""
                return texto
            chunk, self._preludio = self._preludio, ""

        if self._modo == "texto":
            return chunk

        salida = []
        i = 0
        while i < len(chunk):
            if self._estado == _EN_CADENA:
                texto, cierre = self._cadena.consumir(chunk, i)
                salida.append(texto)
                if cierre >= 0:
                    self._estado = _TERMINADO
                break
            char = chunk[i]
            i += 1
            if self._estado == _BUSCANDO_CLAVE:
                self._buffer_busqueda += char
                if len(self._buffer_busqueda) > len(self._objetivo) + 8:
                    self._buffer_busqueda = self._buffer_busqueda[-(len(self._objetivo) + 8):]
                if self._buffer_busqueda.endswith(self._objetivo):
                    self._estado = _BUSCANDO_DOS_PUNTOS
                    self._buffer_busqueda = ""

            elif self._estado == _BUSCANDO_DOS_PUNTOS:
                if char == ":":
                    self._estado = _BUSCANDO_COMILLAS
                elif not char.isspace():
                    # Si la clave no era la buscada (p. ej. aparece dentro de otro valor de texto),
                    # vuelve a buscarla desde el principio.
                    self._estado = _BUSCANDO_CLAVE

            elif self._estado == _BUSCANDO_COMILLAS:
                if char == '"':
                    self._estado = _EN_CADENA
                elif not char.isspace():
                    self._estado = _BUSCANDO_CLAVE

        return "".join(salida)

    @property
    def terminado(self) -> bool:
        return self._estado == _TERMINADO


# Emisión a la GUI. No lanza excepciones y no hace nada si no hay gui.

_id_counter = itertools.count(1)


def emit_response_start(gui) -> Optional[str]:
    """Crea una burbuja de Atlas vacía para llenarla después. Devuelve su block_id, o
    None si no hay gui.

    Se llama al llegar el primer fragmento de texto, para no dejar burbujas vacías.
    """
    if not gui:
        return None
    try:
        import json as _json
        block_id = f"aresp{next(_id_counter)}"
        gui.run_js_signal.emit(f"startAtlasResponseBubble({_json.dumps(block_id)});")
        return block_id
    except Exception:
        return None


def emit_response_reset(gui, block_id: str) -> None:
    """Vacía una burbuja en vivo para volver a llenarla.

    Se usa cuando el cliente de la API reinicia el stream: el texto ya pintado es de
    un intento descartado.
    """
    if not gui or not block_id:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(f"resetAtlasResponseBubble({_json.dumps(block_id)});")
    except Exception:
        pass


def emit_response_chunk(gui, block_id: str, chunk: str) -> None:
    if not gui or not chunk:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(
            f"appendAtlasResponseChunk({_json.dumps(block_id)}, {_json.dumps(chunk)});"
        )
    except Exception:
        pass


def emit_response_finish(gui, block_id: str, final_text: str) -> None:
    """Reemplaza el contenido en vivo por el texto final en Markdown completo, corrigiendo
    los fragmentos a medio formatear.
    """
    if not gui:
        return
    try:
        import json as _json
        try:
            from core import web_server
            if hasattr(web_server, "_chat_history") and final_text and final_text.strip():
                if not web_server._chat_history or web_server._chat_history[-1] != ("atlas", final_text):
                    # Anota la respuesta en el historial del chat del servidor, que se guarda en
                    # disco.
                    web_server._anotar_en_el_chat("atlas", final_text)
        except Exception:
            pass

        gui.run_js_signal.emit(
            f"finishAtlasResponseBubble({_json.dumps(block_id)}, {_json.dumps(final_text or '')});"
        )
    except Exception:
        pass
