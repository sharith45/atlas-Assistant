"""Vista previa en vivo del campo `content` de un JSON de argumentos en streaming.

La escritura usa json.loads sobre el JSON completo.
"""

from __future__ import annotations

from typing import Optional

from core.response_stream import CadenaJsonEnVivo


class ContentFieldStreamer:
    """Extrae el valor de `"<clave>": "..."` según llegan fragmentos.

    Soporta varias ocurrencias seguidas, como en `write_file(files=[...])`: tras cerrar un valor
    busca la siguiente.
    """

    def __init__(self, clave: str = "content"):
        self._clave = f'"{clave}"'
        self._crudo = ""
        self._dentro = False
        # El valor en curso: uno nuevo por cada aparición de la clave.
        self._cadena: Optional[CadenaJsonEnVivo] = None

    def feed(self, fragmento: str) -> str:
        """Procesa un fragmento y devuelve el texto desescapado ya extraíble del valor en curso;
        cadena vacía si aún no hay nada nuevo (p. ej., busca la clave).
        """
        if not fragmento:
            return ""

        salida = []
        self._crudo += fragmento
        while self._crudo:
            if not self._dentro:
                idx = self._crudo.find(self._clave)
                if idx == -1:
                    # Conserva solo la cola que podría ser el principio de la
                    # clave partida entre fragmentos (ej. '...,"cont').
                    cola = len(self._clave) - 1
                    if len(self._crudo) > cola:
                        self._crudo = self._crudo[-cola:]
                    break

                resto = self._crudo[idx + len(self._clave):]
                i = 0
                while i < len(resto) and resto[i] in ": \t\n\r":
                    i += 1
                if i >= len(resto):
                    # La clave apareció, pero aún no llegó la comilla de apertura del valor.
                    # Se reintenta en el siguiente fragmento sin contarla como no encontrada.
                    self._crudo = self._clave + resto
                    break
                if resto[i] != '"':
                    # Si la clave no abre una cadena (valor de otra clave o `null`), se sigue
                    # buscando detrás.
                    self._crudo = resto[i:]
                    continue

                self._dentro = True
                self._cadena = CadenaJsonEnVivo()
                self._crudo = resto[i + 1:]

            texto, cierre = self._cadena.consumir(self._crudo)
            salida.append(texto)
            if cierre < 0:
                self._crudo = ""
                break
            # Lo que sigue a la comilla de cierre vuelve a buscar la clave: así no se pierde el
            # valor siguiente de un lote.
            self._dentro = False
            self._crudo = self._crudo[cierre + 1:]

        return "".join(salida)

    @property
    def activo(self) -> bool:
        """¿Está actualmente dentro de un valor, a la espera de más texto?"""
        return self._dentro


def extraer_targets_y_contenido(args_json_crudo: str) -> list:
    """Devuelve los `target` en orden, aun con JSON incompleto, para anunciar el archivo antes de su
    `content`.

    Best-effort: la escritura usa json.loads sobre el JSON completo.
    """
    import re
    pares = []
    for m in re.finditer(r'"target"\s*:\s*"((?:[^"\\]|\\.)*)"', args_json_crudo):
        # Usa el mismo decodificador que el contenido: `unicode_escape` lee los bytes UTF-8 como
        # latin-1 y corrompe los caracteres acentuados.
        pares.append(CadenaJsonEnVivo().consumir(m.group(1) + '"')[0])
    return pares
