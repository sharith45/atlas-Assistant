# -*- coding: utf-8 -*-
"""Guardar la URL del motor de WhatsApp escribe en el .env sin romperlo.

Usa un .env temporal y el método real `WebGUIAdapter.guardar_url_del_motor`.
"""
import ast
import io
import os
import re
import sys
import tempfile

# La raíz se deduce de la ubicación de este fichero, sin rutas fijas: el banco
# funciona en cualquier equipo.
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

# La ventana normaliza la URL y delega en el escritor del .env, así que la ruta se
# comprueba allí.
FUENTE = os.path.join(RAIZ, "modulos", "whatsapp", "rutas.py")

d = tempfile.mkdtemp()
ruta = os.path.join(d, ".env")

# Se cambia `env_path` antes del escritor: `guardar_en_env` la pide en cada llamada
# y escribe en una carpeta temporal, no en el .env real.
import core.paths as _paths
_paths.env_path = lambda: ruta

from core.web_server import WebGUIAdapter

# Sin `__init__`: el método no usa `self`, y montar el servidor abriría puertos y ficheros.
_gui = object.__new__(WebGUIAdapter)


def escribir(url):
    """Guarda la URL del motor igual que lo hace la pestaña de WhatsApp."""
    _gui.guardar_url_del_motor(url)


ORIGINAL = """# El .env de Atlas
nvidia=nv-abc123

# La voz
VOZ_ATLAS=clave-de-voz
ATLAS_VOZ_DEBUG=0
"""

pruebas = []

# Clave nueva: se añade sin tocar el resto del fichero.
io.open(ruta, "w", encoding="utf-8", newline="\n").write(ORIGINAL)
escribir("http://127.0.0.1:8790")
tras = io.open(ruta, encoding="utf-8").read()
conserva = all(x in tras for x in ("# El .env de Atlas", "nvidia=nv-abc123",
                                   "# La voz", "VOZ_ATLAS=clave-de-voz"))
anadida = "ATLAS_WHATSAPP_URL=http://127.0.0.1:8790" in tras
pruebas.append(("anade la clave sin perder comentarios ni claves",
                conserva and anadida, f"conserva={conserva} anadida={anadida}"))

# Clave existente: se sustituye en su sitio, sin duplicarla.
escribir("http://127.0.0.1:9999")
tras2 = io.open(ruta, encoding="utf-8").read()
cuantas = len(re.findall(r"^ATLAS_WHATSAPP_URL=", tras2, re.M))
pruebas.append(("no duplica la clave al cambiarla", cuantas == 1,
                f"{cuantas} linea(s)"))
pruebas.append(("y se queda con el valor nuevo",
                "ATLAS_WHATSAPP_URL=http://127.0.0.1:9999" in tras2, "9999"))

# Valor vacío: la clave queda sin valor.
escribir("")
tras3 = io.open(ruta, encoding="utf-8").read()
pruebas.append(("vaciarla deja la clave sin valor",
                "ATLAS_WHATSAPP_URL=" in tras3
                and "ATLAS_WHATSAPP_URL=http" not in tras3, "vacia"))

# Se quita la barra final: si no, /salud saldría con doble barra.
escribir("http://127.0.0.1:8790/")
tras4 = io.open(ruta, encoding="utf-8").read()
pruebas.append(("quita la barra final", "ATLAS_WHATSAPP_URL=http://127.0.0.1:8790\n" in tras4
                or tras4.rstrip().endswith("ATLAS_WHATSAPP_URL=http://127.0.0.1:8790"),
                "sin barra"))

# Se mira solo dentro de `guardar_en_env`, por el árbol de sintaxis: `env_path` se
# importa en dos funciones. El .env sale de `core.paths`, no del cwd.
fuente = io.open(FUENTE, encoding="utf-8").read()
_escritor = next((n for n in ast.walk(ast.parse(fuente))
                  if isinstance(n, ast.FunctionDef) and n.name == "guardar_en_env"), None)
_pide_la_ruta = bool(_escritor) and any(
    isinstance(n, ast.ImportFrom) and n.module == "core.paths"
    and any(a.name == "env_path" for a in n.names)
    for n in ast.walk(_escritor))
pruebas.append(("el escritor del .env pide la ruta a core.paths", _pide_la_ruta,
                "modulos/whatsapp/rutas.py: guardar_en_env()"))

print("=" * 62)
mal = 0
for que, ok, det in pruebas:
    mal += (not ok)
    print(f"  {'OK ' if ok else 'MAL'}  {que}\n         {det}")
print("=" * 62)
print(f"  {len(pruebas)-mal}/{len(pruebas)} bien")
raise SystemExit(1 if mal else 0)
