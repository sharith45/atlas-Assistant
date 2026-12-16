# -*- coding: utf-8 -*-
"""Preferencias del módulo de WhatsApp, guardadas en `modulos/whatsapp/datos/` (ver `rutas.py`).
- `modo`: `"completo"` (por defecto) atiende a los contactos; `"personal"` deja de atenderlos. El
  canal admin ("Tú") sigue igual.
- `quedarse_desconectado`: si el usuario desconectó, no se reconecta ni al arrancar Atlas.
- `notas_de_voz_contactos`: `True` por defecto; las respuestas largas pueden salir como nota de
  voz.
- `avisar_llamadas`: avisa por el chat "Tú" de las llamadas que Atlas deja sonar, también en modo
  personal.
La voz (`voz_de_ahora`) está en el `.env`, no aquí.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, Optional

from modulos.whatsapp.rutas import datos_dir

_ARCHIVO = "configuracion.json"

_DEFAULTS: Dict[str, Any] = {
    "modo": "completo",
    "quedarse_desconectado": False,
    "notas_de_voz_contactos": True,
    # La forma de responder (voz o texto) no se guarda: Atlas la decide en cada respuesta
    # con su `etiqueta`.
    "avisar_llamadas": True,
}

def _ruta() -> str:
    return os.path.join(datos_dir(), _ARCHIVO)


# Caché de la última lectura como `(huella, datos)`; la huella son ruta, fecha y tamaño. Si el
# fichero cambia por fuera, se relee.
_en_memoria: Optional[tuple] = None


def _huella(ruta: str) -> tuple:
    try:
        st = os.stat(ruta)
    except OSError:
        return (ruta, None, None)
    return (ruta, st.st_mtime_ns, st.st_size)


def _cargar() -> Dict[str, Any]:
    global _en_memoria
    ruta = _ruta()
    huella = _huella(ruta)
    if _en_memoria is not None and _en_memoria[0] == huella:
        return dict(_en_memoria[1])
    datos = dict(_DEFAULTS)
    if huella[1] is not None:
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                leido = json.load(f)
        except Exception:
            return dict(_DEFAULTS)
        if isinstance(leido, dict):
            datos.update(leido)
    _en_memoria = (huella, datos)
    return dict(datos)


def _guardar(datos: Dict[str, Any]) -> None:
    # Escribe a un temporal y hace `os.replace`: un corte a mitad no deja el fichero truncado. Si
    # está ilegible, se leería con valores por defecto.
    global _en_memoria
    ruta = _ruta()
    temporal = ruta + ".tmp"
    try:
        with open(temporal, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
        os.replace(temporal, ruta)
    except Exception as e:
        # Si falla, el fichero anterior sigue entero y es el que vale; el error solo se imprime.
        print(f"[WhatsApp/Configuración] No se pudo guardar '{_ARCHIVO}': {e}")
        try:
            os.remove(temporal)
        except OSError:
            pass
        return
    _en_memoria = (_huella(ruta), dict(datos))


def modo() -> str:
    """`"completo"` o `"personal"`."""
    return _cargar().get("modo", "completo")


def poner_modo(valor: str) -> None:
    if valor not in ("completo", "personal"):
        return
    datos = _cargar()
    datos["modo"] = valor
    _guardar(datos)


def quedarse_desconectado() -> bool:
    return bool(_cargar().get("quedarse_desconectado", False))


def poner_quedarse_desconectado(valor: bool) -> None:
    datos = _cargar()
    datos["quedarse_desconectado"] = bool(valor)
    _guardar(datos)


def notas_de_voz_contactos() -> bool:
    """True si las respuestas largas a los contactos pueden salir como nota de voz.
    Por defecto True.

    Se apaga con `poner_notas_de_voz_contactos` o en el fichero; el panel no tiene
    interruptor.
    """
    return bool(_cargar().get("notas_de_voz_contactos", _DEFAULTS["notas_de_voz_contactos"]))


def poner_notas_de_voz_contactos(valor: bool) -> None:
    datos = _cargar()
    datos["notas_de_voz_contactos"] = bool(valor)
    _guardar(datos)


def avisar_llamadas() -> bool:
    """True si una llamada que Atlas deja sonar se avisa por el chat «Tú», también en modo
    personal.

    Se apaga con `poner_avisar_llamadas` o con false en el fichero.
    """
    return bool(_cargar().get("avisar_llamadas", _DEFAULTS["avisar_llamadas"]))


def poner_avisar_llamadas(valor: bool) -> None:
    """Cambia `avisar_llamadas` desde el chat."""
    datos = _cargar()
    datos["avisar_llamadas"] = bool(valor)
    _guardar(datos)


# Voz de las llamadas: manda MIWA_* si está puesto; si no, la de Atlas (ATLAS_VOZ_*). Igual en las
# dos vías, salvo que se fije otra.
def _de_la_voz(clave_llamada: str, clave_atlas: str, por_defecto: str) -> str:
    return (os.getenv(clave_llamada) or os.getenv(clave_atlas) or por_defecto)


# Voz colombiana por defecto. El acento lo dan las palabras, no el timbre, así que va en el prompt.
VOZ_DE_FABRICA = "es-CO-SalomeNeural"

# Tono por defecto, algo más alto para que la entonación no quede plana.
# Si Atlas tiene tono configurado, ese manda.
_TONO_DE_FABRICA = "+8Hz"

# Velocidad por defecto de la voz. ATLAS_VOZ_VELOCIDAD en el .env tiene prioridad.
_VELOCIDAD_DE_FABRICA = "+18%"


def voz_de_ahora() -> tuple:
    """Devuelve (voz, velocidad, tono) del momento de la llamada, no del import.

    Se lee en cada llamada: `ATLAS_VOZ_*` llega del .env y del entorno, también si el
    .env se cargó tras el import.
    """
    return (_de_la_voz("MIWA_VOZ", "ATLAS_VOZ_NOMBRE", VOZ_DE_FABRICA),
            _de_la_voz("MIWA_VELOCIDAD", "ATLAS_VOZ_VELOCIDAD", _VELOCIDAD_DE_FABRICA),
            _de_la_voz("MIWA_TONO", "ATLAS_VOZ_TONO", _TONO_DE_FABRICA))


# País de cada voz en español del catálogo. Lo usa el panel (`core/web_server.py`)
# para agrupar el selector.
PAISES_DE_VOZ = {
    "es-AR": "Argentina", "es-BO": "Bolivia", "es-CL": "Chile",
    "es-CO": "Colombia", "es-CR": "Costa Rica", "es-CU": "Cuba",
    "es-DO": "República Dominicana", "es-EC": "Ecuador", "es-ES": "España",
    "es-GQ": "Guinea Ecuatorial", "es-GT": "Guatemala", "es-HN": "Honduras",
    "es-MX": "México", "es-NI": "Nicaragua", "es-PA": "Panamá",
    "es-PE": "Perú", "es-PR": "Puerto Rico", "es-PY": "Paraguay",
    "es-SV": "El Salvador", "es-US": "Estados Unidos", "es-UY": "Uruguay",
    "es-VE": "Venezuela",
}

# Los nombres del catálogo van sin tilde y la voz los lee tal cual («Salome» no suena
# «Salomé»). Mapa de los nombres con tilde del español.
_CON_TILDE = {"Alvaro": "Álvaro", "Andres": "Andrés", "Maria": "María", "Salome": "Salomé",
              "Sebastian": "Sebastián", "Sofia": "Sofía", "Tomas": "Tomás", "Victor": "Víctor"}

# Formatos del nombre de voz que acepta edge-tts: «es-CO-SalomeNeural» o
# «Microsoft Server Speech Text to Speech Voice (es-CO, SalomeNeural)».
_VOZ_DEL_CATALOGO = re.compile(r"([a-z]{2,3}-[A-Z]{2})(?:-|, )([A-Za-z]+?)(?:Multilingual)?Neural")


# Países del catálogo que usan peso. En los demás, «$» es dólar o no se usa; la voz lo dice.
_CON_PESOS = ("es-AR", "es-CL", "es-CO", "es-CU", "es-DO", "es-MX", "es-UY")


def cuenta_en_pesos() -> bool:
    """True si la voz actual es de un país donde «$50.000» son pesos. Edge lee «$» siempre
    como dólares, también con voz colombiana (ver `core.voice.como_se_dice`).
    """
    m = _VOZ_DEL_CATALOGO.search(voz_de_ahora()[0])
    return bool(m) and m.group(1) in _CON_PESOS


def nombre_y_acento(voz: str = "") -> tuple:
    """Devuelve (nombre, acento) de una voz, en palabras: («Salomé», «en español de Colombia»).

    No incluye el género: el catálogo llega tarde o no, y el prompt debe ser estable
    para la caché.
    """
    voz = (voz or voz_de_ahora()[0]).strip()
    m = _VOZ_DEL_CATALOGO.search(voz)
    if not m:
        return voz, "en español"
    idioma, nombre = m.group(1), _CON_TILDE.get(m.group(2), m.group(2))
    if idioma in PAISES_DE_VOZ:
        return nombre, f"en español de {PAISES_DE_VOZ[idioma]}"
    return nombre, "en español" if idioma.startswith("es-") else f"con acento {idioma}"
