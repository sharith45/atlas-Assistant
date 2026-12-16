"""Proyectos de varios ficheros a partir de una especificación JSON.

Codificación y fin de línea van por fichero: los .tmdl exigen UTF-8 sin BOM.
"""
from __future__ import annotations

import base64
import hashlib
import json
import posixpath
import re
import uuid
from typing import Any

TOPE_FICHEROS = 800
TOPE_BYTES = 60 * 1024 * 1024

_CODIFICACIONES = {
    "utf-8": ("utf-8", b""), "utf8": ("utf-8", b""),
    "utf-8-sig": ("utf-8", b"\xef\xbb\xbf"), "utf-8-bom": ("utf-8", b"\xef\xbb\xbf"),
    "utf8-bom": ("utf-8", b"\xef\xbb\xbf"),
    "utf-16": ("utf-16-le", b"\xff\xfe"), "utf-16-le": ("utf-16-le", b"\xff\xfe"),
    "ascii": ("ascii", b""), "latin-1": ("latin-1", b""), "cp1252": ("cp1252", b""),
}
_FUENTES = ("contenido", "lineas", "json", "base64")
# Extensiones de ficheros JSON sin `.json` (de Power BI): se validan igual.
_EXT_JSON = (".json", ".pbip", ".pbir", ".pbism", ".platform")
_MARCADOR = re.compile(r"\{\{\s*(uuid|id|var)\s*:\s*([^{}\s]+)\s*\}\}")
_RESERVADOS_WIN = {"con", "prn", "aux", "nul", "conin$", "conout$",
                   *(f"com{i}" for i in (*range(1, 10), "¹", "²", "³")),
                   *(f"lpt{i}" for i in (*range(1, 10), "¹", "²", "³"))}
# No se borran sobrantes por el manifiesto: cualquiera puede escribirlo con write_file y saltaría
# las puertas de `delete_file`.
MANIFIESTO = ".atlas_proyecto.json"


# Última línea de todo error: indica cómo seguir.
CIERRE = ("👉 Corrige la especificación con write_file (o edit_file_patch) y vuelve a llamar a "
          "comando(nombre=\"compile_json_to_project\", ...). No la generes con un script: escríbela directamente.")


class EspecificacionInvalida(ValueError):
    """La especificación no se puede materializar: el mensaje dice qué fichero y cómo arreglarlo."""


def _sin_padres(carpeta: str) -> str:
    """Una carpeta con `..` no cuenta como dentro del workspace aunque empiece igual:
    `workspace/../` escribiría fuera. Fuera del trabajo la juzga el perímetro.
    """
    if any(p == ".." for p in re.split(r"[\\/]+", carpeta)):
        raise EspecificacionInvalida(f"La carpeta `{carpeta}` lleva `..`: escríbela entera, sin subir niveles.")
    return carpeta


def carpeta_destino(destino: str, spec: Any, json_path: str) -> str:
    """Carpeta del proyecto: `destino` si se da; si no, la `carpeta` de la especificación (relativa
    al JSON); y si tampoco, una con el nombre del JSON.
    """
    d = str(destino or "").strip()
    if d:
        return _sin_padres(d)
    base = posixpath.dirname(str(json_path or "").replace("\\", "/"))
    c = str((spec or {}).get("carpeta") or "").strip() if isinstance(spec, dict) else ""
    if c:
        if c.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", c):
            return _sin_padres(c)
        return _sin_padres(posixpath.join(base, c) if base else c)
    nombre = posixpath.splitext(posixpath.basename(str(json_path or "proyecto").replace("\\", "/")))[0] or "proyecto"
    return posixpath.join(base, nombre) if base else nombre


class _Marcadores:
    """Resuelve `{{uuid:x}}`, `{{id:x}}` y `{{var:X}}`; un mismo nombre da siempre el mismo valor.

    uuid e id salen de la semilla y del nombre: recompilar da los mismos identificadores.
    """

    def __init__(self, variables: dict, semilla: str):
        self.variables = {str(k): v for k, v in (variables or {}).items()}
        self.semilla = semilla
        self.faltan: set[str] = set()
        self.expandido = 0  # bytes añadidos por las sustituciones (con tope)

    def _uno(self, m: re.Match) -> str:
        tipo, nombre = m.group(1), m.group(2)
        if tipo == "var":
            if nombre not in self.variables:
                self.faltan.add(nombre)
                return m.group(0)
            return str(self.variables[nombre])
        h = hashlib.sha1(f"{self.semilla}|{tipo}|{nombre}".encode("utf-8", "surrogatepass")).hexdigest()
        return str(uuid.UUID(h[:32])) if tipo == "uuid" else h[:20]

    def texto(self, s: str) -> str:
        if "{{" not in s:
            return s
        # El tamaño se calcula antes de sustituir: si no, un `{{var:X}}` repetido con una variable
        # grande construiría el resultado entero en memoria.
        crece = sum(len(str(self.variables.get(m.group(2), ""))) for m in _MARCADOR.finditer(s) if m.group(1) == "var")
        self.expandido += crece
        if len(s) + crece > TOPE_BYTES or self.expandido > TOPE_BYTES:
            raise EspecificacionInvalida(
                f"Las variables multiplican el proyecto por encima de {TOPE_BYTES // (1024 * 1024)} MB.")
        return _MARCADOR.sub(self._uno, s)

    def objeto(self, o: Any) -> Any:
        """Sustituye dentro de las cadenas del objeto, claves incluidas. Va antes de serializar: así
        una ruta de Windows sale escapada y no rompe el JSON.
        """
        if isinstance(o, str):
            return self.texto(o)
        if isinstance(o, list):
            return [self.objeto(x) for x in o]
        if isinstance(o, dict):
            return {self.texto(str(k)): self.objeto(v) for k, v in o.items()}
        return o


def _ruta_limpia(ruta: Any, n: int) -> str:
    if not isinstance(ruta, str) or not ruta.strip():
        raise EspecificacionInvalida(f"archivos[{n}]: falta `ruta` (relativa a la carpeta del proyecto).")
    r = ruta.strip().replace("\\", "/")
    if r.startswith("/") or re.match(r"^[A-Za-z]:", r) or r.startswith("~"):
        raise EspecificacionInvalida(f"archivos[{n}] `{ruta}`: la ruta va RELATIVA a la carpeta del proyecto; "
                                     f"el destino se elige con `destino` o `carpeta`.")
    partes = [p for p in r.split("/") if p not in ("", ".")]
    if any(p == ".." for p in partes):
        raise EspecificacionInvalida(f"archivos[{n}] `{ruta}`: `..` no se admite, todo queda dentro del proyecto.")
    for p in partes:
        if re.search(r'[<>:"|?*\x00-\x1f]', p) or p.split(".")[0].lower() in _RESERVADOS_WIN or p.endswith((" ", ".")):
            raise EspecificacionInvalida(f"archivos[{n}] `{ruta}`: «{p}» no es un nombre válido en Windows.")
    if not partes:
        raise EspecificacionInvalida(f"archivos[{n}]: la ruta `{ruta}` no nombra ningún fichero.")
    limpia = posixpath.join(*partes)
    try:
        limpia.encode("utf-8")
    except UnicodeEncodeError as e:  # un surrogate suelto ('\ud800') falla al escribir el fichero
        raise EspecificacionInvalida(f"archivos[{n}]: la ruta `{ruta!r}` tiene caracteres inválidos.") from e
    if limpia.lower() in (MANIFIESTO, ".atlas_proyecto.zip"):
        raise EspecificacionInvalida(f"archivos[{n}]: `{limpia}` es un nombre reservado del compilador.")
    return limpia


def _bytes_de(entrada: dict, n: int, ruta: str, marcas: _Marcadores) -> bytes:
    fuentes = [k for k in _FUENTES if k in entrada]
    if len(fuentes) != 1:
        raise EspecificacionInvalida(
            f"`{ruta}`: cada fichero lleva UNA de {', '.join(_FUENTES)} (tiene {', '.join(fuentes) or 'ninguna'}).")
    fuente = fuentes[0]
    if fuente == "base64":
        try:
            return base64.b64decode(re.sub(r"\s+", "", str(entrada["base64"])), validate=True)
        except Exception as e:
            raise EspecificacionInvalida(f"`{ruta}`: `base64` no es base64 válido ({e}).") from e

    cod = str(entrada.get("codificacion") or "utf-8").lower().strip()
    if cod not in _CODIFICACIONES:
        raise EspecificacionInvalida(f"`{ruta}`: codificación «{cod}» desconocida; usa una de "
                                     f"{', '.join(sorted(_CODIFICACIONES))}.")
    fin = str(entrada.get("fin_de_linea") or "lf").lower().strip()
    if fin not in ("lf", "crlf"):
        raise EspecificacionInvalida(f"`{ruta}`: `fin_de_linea` es «lf» o «crlf».")

    if fuente == "json":
        sangria = entrada.get("sangria", 2)
        if not isinstance(sangria, int) or isinstance(sangria, bool) or not 0 <= sangria <= 8:
            raise EspecificacionInvalida(f"`{ruta}`: `sangria` es un entero de 0 a 8.")
        texto = json.dumps(marcas.objeto(entrada["json"]), ensure_ascii=False, indent=sangria)
        texto += "\n"
    elif fuente == "lineas":
        lineas = entrada["lineas"]
        if not isinstance(lineas, list) or not all(isinstance(x, str) for x in lineas):
            raise EspecificacionInvalida(f"`{ruta}`: `lineas` es una lista de cadenas.")
        texto = marcas.texto("\n".join(lineas) + "\n")
    else:
        if not isinstance(entrada["contenido"], str):
            raise EspecificacionInvalida(f"`{ruta}`: `contenido` es una cadena (para un objeto usa `json`).")
        texto = marcas.texto(entrada["contenido"])

    if texto.startswith("\ufeff"):
        texto = texto[1:]  # el BOM lo pone `codificacion`, no el texto (saldría doble)
    if ruta.lower().endswith(_EXT_JSON) and fuente != "json":
        try:
            json.loads(texto)
        except Exception as e:
            raise EspecificacionInvalida(
                f"`{ruta}` no es JSON válido ({e}). Escríbelo con la clave `json` (un objeto) y no como texto.") from e

    texto = texto.replace("\r\n", "\n")
    if fin == "crlf":
        texto = texto.replace("\n", "\r\n")
    nombre_cod, bom = _CODIFICACIONES[cod]
    try:
        return bom + texto.encode(nombre_cod)
    except UnicodeEncodeError as e:
        raise EspecificacionInvalida(f"`{ruta}`: hay caracteres que «{cod}» no puede guardar ({e}).") from e


def rutas_declaradas(spec: Any) -> list[str]:
    """Devuelve las `ruta` tal cual, sin validar ni resolver marcadores: el permiso revisa cada
    nombre antes de escribir, no solo la carpeta.
    """
    archivos = spec.get("archivos") if isinstance(spec, dict) else None
    if not isinstance(archivos, list):  # si no es lista, la puerta de permisos da TypeError
        return []
    return [str(a.get("ruta")).replace("\\", "/") for a in archivos
            if isinstance(a, dict) and isinstance(a.get("ruta"), str) and a.get("ruta").strip()]


def materializar(spec: Any, semilla: str = "") -> list[tuple[str, bytes]]:
    """Devuelve [(ruta_relativa, bytes)] del proyecto, validado entero antes de escribir.

    `semilla` da la base de los uuid/id si la especificación no trae `semilla` ni `carpeta`.
    """
    if not isinstance(spec, dict) or not isinstance(spec.get("archivos"), list) or not spec["archivos"]:
        raise EspecificacionInvalida(
            'La especificación es {"archivos": [{"ruta": "...", "contenido"|"lineas"|"json"|"base64": ...}, ...]} '
            "con al menos un fichero (y opcionales `carpeta` y `variables`).")
    if len(spec["archivos"]) > TOPE_FICHEROS:
        raise EspecificacionInvalida(f"{len(spec['archivos'])} ficheros: el tope es {TOPE_FICHEROS}.")
    variables = spec.get("variables") or {}
    if not isinstance(variables, dict):
        raise EspecificacionInvalida("`variables` es un objeto {\"NOMBRE\": \"valor\"}.")
    semilla = str(spec.get("semilla") or semilla or spec.get("carpeta") or "proyecto")
    marcas = _Marcadores(variables, semilla)

    vistos: dict[str, str] = {}
    ejecutables: set[str] = set()
    salida: list[tuple[str, bytes]] = []
    total = 0
    for n, entrada in enumerate(spec["archivos"]):
        if not isinstance(entrada, dict):
            raise EspecificacionInvalida(f"archivos[{n}] es un objeto con `ruta` y su contenido.")
        ruta = _ruta_limpia(marcas.texto(str(entrada.get("ruta") or "")), n)
        clave = ruta.lower()        # Windows no distingue mayúsculas: dos así se pisarían
        if clave in vistos:
            raise EspecificacionInvalida(f"`{ruta}` aparece dos veces (también como `{vistos[clave]}`).")
        vistos[clave] = ruta
        try:
            datos = _bytes_de(entrada, n, ruta, marcas)
        except RecursionError as e:
            raise EspecificacionInvalida(f"`{ruta}`: el `json` está anidado demasiado hondo.") from e
        except UnicodeError as e:
            raise EspecificacionInvalida(f"`{ruta}`: tiene caracteres inválidos ({e}).") from e
        if entrada.get("ejecutable"):
            ejecutables.add(ruta)
        total += len(datos)
        if total > TOPE_BYTES:
            raise EspecificacionInvalida(f"El proyecto pasa de {TOPE_BYTES // (1024 * 1024)} MB.")
        salida.append((ruta, datos))

    if marcas.faltan:
        raise EspecificacionInvalida(
            f"Faltan en `variables`: {', '.join(sorted(marcas.faltan))} (se usan como {{{{var:NOMBRE}}}}).")
    # Un fichero que además es carpeta de otro (`a` y `a/b.txt`) no se puede crear.
    carpetas = {posixpath.dirname(r).lower() for r, _ in salida}
    for r, _ in salida:
        anc = r.lower()
        if any(c == anc or c.startswith(anc + "/") for c in carpetas):
            raise EspecificacionInvalida(f"`{r}` es a la vez fichero y carpeta de otros ficheros.")
    return [_Fichero(r, d, r in ejecutables) for r, d in salida]


class _Fichero(tuple):
    """Par (ruta, bytes) que guarda además si el fichero es `ejecutable` (gradlew, .sh)."""

    def __new__(cls, ruta: str, datos: bytes, ejecutable: bool = False):
        obj = super().__new__(cls, (ruta, datos))
        obj.ejecutable = ejecutable
        return obj


def sensibles(ficheros, perimetro) -> list[str]:
    """Devuelve las rutas que el perímetro marca como sensibles (.env, claves…). No se escriben
    aquí: van por `write_file`, con permiso por fichero.
    """
    if perimetro is None or not hasattr(perimetro, "is_sensitive_name"):
        return []
    return [r for r, _ in ficheros if perimetro.is_sensitive_name(r)]


def con_manifiesto(ficheros: list) -> list:
    """Devuelve los ficheros más el manifiesto de la compilación (lista de lo que se escribe)."""
    rutas = sorted(r for r, _ in ficheros)
    return list(ficheros) + [_Fichero(MANIFIESTO, (json.dumps(rutas, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))]


def sobrantes(manifiesto_viejo: Any, ficheros: list) -> list[str]:
    """Devuelve las rutas que escribió la compilación anterior y esta ya no trae. No borra nada; las
    rutas no limpias se omiten.
    """
    nuevas = {r.lower() for r, _ in ficheros}
    out = []
    for n, r in enumerate(manifiesto_viejo if isinstance(manifiesto_viejo, list) else []):
        try:
            limpia = _ruta_limpia(r, n)
        except EspecificacionInvalida:
            continue
        if limpia.lower() not in nuevas:
            out.append(limpia)
    return out


def aviso_de_sobrantes(rutas: list[str], carpeta: str) -> str:
    """Devuelve la línea de resultado que indica qué quedó de la compilación anterior."""
    if not rutas:
        return ""
    lista = ", ".join(rutas[:12]) + (f" y {len(rutas) - 12} más" if len(rutas) > 12 else "")
    return (f"\n⚠️ Quedan en '{carpeta}' {len(rutas)} fichero(s) de la compilación anterior que esta ya no trae "
            f"({lista}). Si sobran (un visual o una página renombrados se cargarían duplicados), bórralos con "
            f"delete_file.")


def resumen(ficheros: list[tuple[str, bytes]], tope: int = 40) -> str:
    """Devuelve un resumen en árbol de lo escrito (`tope` limita las entradas)."""
    lineas = [f"  {r}  ({len(d):,} B)".replace(",", ".") for r, d in ficheros[:tope]]
    if len(ficheros) > tope:
        lineas.append(f"  … y {len(ficheros) - tope} más")
    return "\n".join(lineas)


def empaquetar_zip(ficheros: list[tuple[str, bytes]]) -> bytes:
    """Empaqueta el proyecto en un zip en memoria."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ficheros:
            ruta, datos = f
            info = zipfile.ZipInfo(ruta, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if getattr(f, "ejecutable", False) else 0o100644) << 16
            z.writestr(info, datos)
    return buf.getvalue()
