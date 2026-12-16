"""Muestra una ruta de Google Maps solo como mapa, sin la interfaz de la aplicación."""
import logging
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import quote

logger = logging.getLogger('AtlasMapView')

from core.paths import app_root
_ARCHIVO_VISTA = os.path.join(app_root(), "atlas_cache", "ruta.html")

# Solo rutas con coordenadas en origen y destino: con texto libre el mapa podría apuntar a otro
# sitio. Ver SearchModule._url_ruta_hasta.
_RUTA_DE_MAPS = re.compile(
    r"^https?://(?:www\.)?(?:maps\.)?google\.[^/]+/maps/dir/"
    r"(-?\d+\.\d+,-?\d+\.\d+)/(-?\d+\.\d+,-?\d+\.\d+)",
    re.IGNORECASE,
)

_PAGINA = """<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ruta</title>
<style>
  html, body {{ margin: 0; height: 100%; overflow: hidden; background: #e8eaed; }}
  iframe {{ border: 0; width: 100%; height: 100%; display: block; }}
</style>
</head><body>
<iframe src="{embed}" allowfullscreen loading="eager"
        referrerpolicy="no-referrer-when-downgrade"></iframe>
</body></html>
"""


def url_de_vista_limpia(url: str) -> Optional[str]:
    """Convierte una ruta de Google Maps con coordenadas en una vista local de solo mapa.

    Devuelve None si no es una ruta con coordenadas o falla la escritura; quien llama abre la URL
    original.
    """
    coincidencia = _RUTA_DE_MAPS.match((url or "").strip())
    if not coincidencia:
        return None

    origen, destino = coincidencia.group(1), coincidencia.group(2)
    embed = (f"https://maps.google.com/maps?saddr={quote(origen)}&daddr={quote(destino)}"
             f"&dirflg=w&hl=es&output=embed")
    try:
        os.makedirs(os.path.dirname(_ARCHIVO_VISTA), exist_ok=True)
        with open(_ARCHIVO_VISTA, "w", encoding="utf-8") as f:
            f.write(_PAGINA.format(embed=embed))
    except OSError as e:
        logger.debug(f"No se pudo escribir la vista de ruta ({e}); se abrirá Maps normal.")
        return None
    # Usa as_uri(): concatenar 'file:///' con la ruta falla en Linux, donde la ruta ya
    # empieza por barra, y no codifica los espacios.
    return Path(_ARCHIVO_VISTA).as_uri()
