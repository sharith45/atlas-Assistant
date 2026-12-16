"""Motor de búsqueda web de Atlas: plugins, recuperación adaptativa y resumen."""

import asyncio
import os
import sys
import logging
import json
import re
import math
import random
import hashlib
import time
import threading
import urllib.parse
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Tuple, Union
from dataclasses import dataclass, field, asdict
from enum import Enum
from collections import OrderedDict
import tempfile

try:
    import trafilatura
    _TRAFILATURA_OK = True
except ImportError:
    _TRAFILATURA_OK = False

try:
    import requests as _requests_lib
    _REQUESTS_OK = True
except ImportError:
    _REQUESTS_OK = False

# Añade la raíz a sys.path para importar core.api_client. core.paths.app_root() no sirve:
# necesita core en sys.path. Como paquete no hace falta.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(_ROOT_DIR)

from core.api_client import NvidiaAPI
from browser.search.source_cortex import SearchCortex
# FastMCP solo lo usa el modo servidor, en el bloque `if __name__ == "__main__"`.
# Importarlo al cargar falla si la versión de mcp no casa.
from playwright.async_api import (
    async_playwright, BrowserContext, Page,
    TimeoutError as PlaywrightTimeout,
)
from playwright_stealth import Stealth
from rich.console import Console
from rich.table import Table

try:
    import aiohttp
    HAS_AIOHTTP = True
except ImportError:
    HAS_AIOHTTP = False
    # Usar `_requests_lib` importado arriba: un import dentro de `except` deja el nombre sin
    # definir.
    logging.warning("aiohttp no instalado, se usará requests (síncrono) para Brave")

from bs4 import BeautifulSoup

try:
    from youtube_transcript_api import YouTubeTranscriptApi
    youtube_transcript_available = True
except ImportError:
    youtube_transcript_available = False

# Cargar reglas de adblock local
ADBLOCK_DOMAINS = set()
try:
    adblock_path = os.path.join(_ROOT_DIR, "adblock_list.txt")
    if os.path.exists(adblock_path):
        with open(adblock_path, "r", encoding="utf-8") as f:
            for line in f:
                d = line.strip().lower()
                if d and not d.startswith("#"):
                    ADBLOCK_DOMAINS.add(d)
        logging.info(f"[Adblock] Cargadas {len(ADBLOCK_DOMAINS)} reglas de bloqueo local.")
except Exception as e:
    logging.warning(f"[Aviso Adblock] No se pudo inicializar: {e}")

# El logging global lo configura atlas.py; hacerlo al importar depende del orden de imports.
# La de este fichero está en `if __name__ == "__main__"`.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)
logging.getLogger("openai._base_client").setLevel(logging.WARNING)
logger = logging.getLogger("atlas_nexus_v5")
console = Console(stderr=True)

class _PlaywrightNoiseFilter:
    """Thread-safe stderr filter para suprimir excepciones internas de Playwright."""
    _NOISE = (
        'Future exception was never retrieved',
        'TargetClosedError',
        'asyncio.exceptions.CancelledError',
        'playwright._impl._errors',
        'CancelledError',
        'Exception in callback',
        'handler_finished_future',
        '_done_callback',
        '_race_with_page_close',
        'asyncio.wait',
        '_inner_continue',
        'task.add_done_callback',
    )
    def __init__(self, real):
        self._real = real
        self._buf = ''
        self._lock = threading.Lock()
    def write(self, text):
        with self._lock:
            self._buf += text
            while '\n' in self._buf:
                line, self._buf = self._buf.split('\n', 1)
                if not any(p in line for p in self._NOISE):
                    self._real.write(line + '\n')
    def flush(self):
        with self._lock:
            if self._buf:
                if not any(p in self._buf for p in self._NOISE):
                    self._real.write(self._buf)
                self._buf = ''
            self._real.flush()
    def __getattr__(self, name):
        return getattr(self._real, name)

if not isinstance(sys.stderr, _PlaywrightNoiseFilter):
    sys.stderr = _PlaywrightNoiseFilter(sys.stderr)

# Utilidades de limpieza de contenido

EASY_BLOCK_DOMAINS = {
    "google-analytics.com", "googletagmanager.com", "googlesyndication.com",
    "googleadservices.com", "doubleclick.net", "facebook.net", "facebook.com",
    "connect.facebook.net", "adnxs.com", "amazon-adsystem.com", "adroll.com",
    "criteo.com", "optimizely.com", "hotjar.com", "mixpanel.com", "segment.io",
    "analytics.google.com", "scorecardresearch.com", "pubmatic.com", "rubiconproject.com",
    "openx.net", "taboola.com", "outbrain.com", "ads-twitter.com",
    "adsystem.com", "quantserve.com", "disqus.com", "gravatar.com", "wp.com",
    "googletagservices.com", "adservice.google.com", "adservice.google.co.m",
    # Diccionarios y traductores (ruido en búsquedas de precios/noticias)
    "rae.es", "dle.rae.es", "wordreference.com", "linguee.com", "linguee.es",
    "thesaurus.com", "merriam-webster.com", "oxforddictionaries.com",
    "translate.google.com", "translate.google.es", "glosbe.com", "tr-ex.me"
}

def should_block_url(request_url: str) -> bool:
    """Decide si una URL se bloquea: lista adblock y extensiones estáticas."""
    try:
        parsed = urllib.parse.urlparse(request_url)
        netloc = parsed.netloc.lower()
        
        if any(domain in netloc for domain in EASY_BLOCK_DOMAINS):
            return True
            
        parts = netloc.split(".")
        for i in range(len(parts)):
            parent = ".".join(parts[i:])
            if parent in ADBLOCK_DOMAINS:
                return True
        path = parsed.path.lower()
        if any(path.endswith(ext) for ext in [".png", ".jpg", ".jpeg", ".gif", ".svg", ".css", ".woff", ".woff2", ".ttf", ".eot"]):
            return True
    except Exception:
        pass
    return False

# PDF, Word y Excel se leen en `core/documentos.py`, también para la búsqueda web.
class _ProblemaDeDocumento(str):
    """Texto que devuelve `_leer_documento` cuando no puede leer el archivo, con el motivo
    (escaneado, con contraseña...). Se reconoce por su tipo, no por el texto.
    """


def _leer_documento(datos: bytes, extension: str) -> str:
    """Convierte los bytes de un documento a texto. Los errores también salen como texto,
    que es lo que espera el servidor.
    """
    from core.documentos import de_bytes
    # El tipo lo dicen los bytes: un .docx es un zip ("PK") aunque llegue como msword.
    # Un .doc antiguo (OLE, D0 CF 11 E0) no se lee.
    if extension == ".doc" and (datos or b"")[:2] == b"PK":
        extension = ".docx"
    texto, problema = de_bytes(datos, extension)
    return texto if not problema else _ProblemaDeDocumento(f"[{problema}]")


# El servidor no los llama: lo hace `_leer_documento`.
# Se mantienen porque `modulos/whatsapp/pruebas/documentos.py` busca `def parse_pptx(`.
def parse_pdf(content_bytes: bytes) -> str:
    return _leer_documento(content_bytes, ".pdf")


def parse_docx(content_bytes: bytes) -> str:
    return _leer_documento(content_bytes, ".docx")


def parse_xlsx(content_bytes: bytes) -> str:
    return _leer_documento(content_bytes, ".xlsx")


def parse_pptx(content_bytes: bytes) -> str:
    """Lee una presentación .pptx a texto."""
    return _leer_documento(content_bytes, ".pptx")


def extract_youtube_video_id(url: str) -> Optional[str]:
    """Extrae el ID del video de una URL de YouTube."""
    try:
        parsed = urllib.parse.urlparse(url)
        if "youtube.com" in parsed.netloc:
            query = urllib.parse.parse_qs(parsed.query)
            if "v" in query:
                return query["v"][0]
            parts = parsed.path.split('/')
            if len(parts) >= 3 and parts[1] in ('live', 'shorts', 'embed'):
                return parts[2]
        elif "youtu.be" in parsed.netloc:
            parts = parsed.path.split('/')
            if len(parts) >= 2:
                return parts[1]
    except Exception:
        pass
    return None

def get_youtube_transcript(video_id: str) -> Optional[str]:
    """Obtiene la transcripción automática de un video de YouTube."""
    if not youtube_transcript_available:
        return None
    
    mobile_user_agents = [
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.5 Mobile/15E148 Safari/604.1",
        "Mozilla/5.0 (iPad; CPU OS 16_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.5 Mobile/15E148 Safari/604.1",
        "Mozilla/5.0 (Linux; Android 13; SM-S901B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.0.0 Mobile Safari/537.36",
    ]
    
    random.shuffle(mobile_user_agents)
    for ua in mobile_user_agents:
        try:
            session = _requests_lib.Session()
            session.headers.update({
                "User-Agent": ua,
                "Accept-Language": "es-ES,es;q=0.9,en;q=0.8,en-US;q=0.7"
            })
            api = YouTubeTranscriptApi(http_client=session)
            data = api.fetch(video_id, languages=['es', 'en'])
            text_list = [snippet['text'] if isinstance(snippet, dict) else snippet.text for snippet in data]
            return "\n".join(text_list)
        except Exception:
            # Reintentar listado usando la misma sesión
            try:
                api = YouTubeTranscriptApi(http_client=session)
                transcript_list = api.list(video_id)
                try:
                    transcript = transcript_list.find_transcript(['es', 'en'])
                except Exception:
                    transcript = next(iter(transcript_list))
                data = transcript.fetch()
                text_list = [snippet['text'] if isinstance(snippet, dict) else snippet.text for snippet in data]
                return "\n".join(text_list)
            except Exception:
                continue

    # Último intento con la configuración por defecto de YouTubeTranscriptApi.
    try:
        api = YouTubeTranscriptApi()
        data = api.fetch(video_id, languages=['es', 'en'])
        text_list = [snippet['text'] if isinstance(snippet, dict) else snippet.text for snippet in data]
        return "\n".join(text_list)
    except Exception:
        try:
            api = YouTubeTranscriptApi()
            transcript_list = api.list(video_id)
            transcript = next(iter(transcript_list))
            data = transcript.fetch()
            text_list = [snippet['text'] if isinstance(snippet, dict) else snippet.text for snippet in data]
            return "\n".join(text_list)
        except Exception as e:
            logger.debug(f"[YouTube Transcript] Falló la extracción final: {e}")
            return None

def replace_markdown_images(markdown_content: str) -> str:
    """Limpia o reemplaza las imágenes incrustadas en formato Markdown."""
    if not markdown_content:
        return markdown_content
    pattern = r"!\[(.*?)\]\((.*?)\)"
    def replacer(match):
        alt = match.group(1).strip() or "Sin descripción"
        url = match.group(2).strip()
        if url.startswith('data:image/'):
            return f"[Imagen: {alt} - URL: (Codificada en Base64)]"
        return f"[Imagen: {alt} - URL: {url}]"
    return re.sub(pattern, replacer, markdown_content)

def remove_base64_images(markdown_content: str) -> str:
    return replace_markdown_images(markdown_content)

# El texto de una página sale de trafilatura o del extractor JS.

_BOT_SIGNATURES = [
    'challengehelp@humansecurity.com',
    'cf-challenge', 'cf_chl_opt',
    'distil_r_captcha',
    'recaptcha/api.js',
    '__cf_bm',
    'Please enable JavaScript',
    'Please verify you are a human',
    'Access denied',
    'Enable JavaScript and cookies',
    'checking your browser',
    'verificando que no eres un bot',
]

# Frases de pantallas de reto en castellano.
# Solo se buscan en `texto_visible`: en el HTML entero salen también en páginas normales.
_BOT_FRASES_VISIBLES = [
    'verificación de seguridad',
    'un momento por favor',
]


def _is_bot_wall(html: str, texto_visible: Optional[str] = None) -> bool:
    """Detecta si la página es una pantalla anti-bot. Las frases de `_BOT_FRASES_VISIBLES`
    se buscan en `texto_visible` (lo que se lee), no en el HTML entero.
    """
    if html:
        html_lower = html.lower()
        if any(sig.lower() in html_lower for sig in _BOT_SIGNATURES):
            return True
    if texto_visible:
        visible = texto_visible.lower()
        return any(sig.lower() in visible for sig in _BOT_SIGNATURES + _BOT_FRASES_VISIBLES)
    return False


# Los avisos de fallo empiezan siempre por una de `_MARCAS_DE_FALLO`:
# se reconocen por el inicio del texto, no buscándolos en todo él.
_MARCAS_DE_FALLO = ("[Error", "[Bot-Wall", "[Aviso:")


def _es_aviso_de_fallo(texto) -> bool:
    """Si `texto` no es el contenido de una página sino el aviso de que no se pudo leer."""
    return isinstance(texto, str) and texto.lstrip().startswith(_MARCAS_DE_FALLO)


def _contenido_sirve(texto) -> bool:
    """Si lo extraído cuenta como fuente leída: texto, con cuerpo, y no un aviso de fallo."""
    return (isinstance(texto, str) and len(texto) > 150 and not _es_aviso_de_fallo(texto)
            and not isinstance(texto, _ProblemaDeDocumento))

def _clean_markdown(markdown_content: str) -> str:
    """Limpia caracteres no-imprimibles y arte ASCII de cualquier página web."""
    if not markdown_content:
        return markdown_content
    clean_lines = []
    in_code_block = False
    for line in markdown_content.splitlines():
        s = line.strip()
        if s.startswith('```') or s.startswith('~~~'):
            in_code_block = not in_code_block
            continue
        cleaned = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', '', line)
        stripped = cleaned.strip()
        if not stripped:
            if not in_code_block:
                clean_lines.append('')
            continue
        total = len(stripped)
        alnum = sum(1 for c in stripped if c.isalnum())
        ratio = alnum / total if total > 0 else 0
        if ratio < 0.25 and total > 4:
            continue
        spaces = cleaned.count(' ')
        space_ratio = spaces / len(cleaned) if len(cleaned) > 0 else 0
        if space_ratio > 0.50 and ratio < 0.45 and total > 8:
            continue
        clean_lines.append(cleaned)
    result = re.sub(r'\n{3,}', '\n\n', '\n'.join(clean_lines))
    
    lines = result.splitlines()
    
    def is_language_line(line: str) -> bool:
        line_clean = line.strip().lower()
        if not line_clean:
            return False
        if not (line_clean.startswith("-") or line_clean.startswith("*") or line_clean.startswith("[")):
            return False
        
        text = re.sub(r'^[-*#\s\[\]\(\)]+', '', line_clean).strip()
        if not text:
            return False
            
        if len(text) > 35:
            return False
            
        lang_keywords = {
            "english", "deutsch", "español", "français", "italiano", "nederlands", 
            "português", "polski", "русский", "türkçe", "العربية", "日本語", 
            "한국어", "简体中文", "繁體中文", "bahasa", "tiếng", "hindi", "ελληνικά", 
            "svenska", "suomi", "עברית", "ไทย", "magyar", "română", "slovensky", 
            "čeština", "dansk", "norsk", "català", "ukrainian", "vietnamese", "indonesian",
            "malayu", "hebrew", "swedish", "finnish", "greek", "turkish", "russian", 
            "polish", "portuguese", "dutch", "italian", "french", "spanish", "german"
        }
        
        if any(lang in text for lang in lang_keywords):
            return True
            
        non_latin_patterns = [
            r'[\u0370-\u03ff]', # Griego
            r'[\u0400-\u04ff]', # Cirílico
            r'[\u0590-\u05ff]', # Hebreo
            r'[\u0600-\u06ff]', # Árabe
            r'[\u0900-\u097f]', # Devanagari (Hindi)
            r'[\u0e00-\u0e7f]', # Thai
            r'[\u4e00-\u9fff]', # CJK Unified Ideographs
            r'[\u3040-\u309f]', # Hiragana
            r'[\u30a0-\u30ff]', # Katakana
            r'[\uac00-\ud7af]'  # Hangul Syllables
        ]
        for pattern in non_latin_patterns:
            if re.search(pattern, text):
                return True
        return False

    start_idx = 0
    while start_idx < len(lines):
        if not lines[start_idx].strip():
            start_idx += 1
            continue
        if is_language_line(lines[start_idx]):
            start_idx += 1
        else:
            break
            
    if start_idx > 0:
        lines = lines[start_idx:]
        result = "\n".join(lines).strip()
        
    return result.strip()

def decrypt_bing_redirect(url: str) -> str:
    if "bing.com/ck/a" not in url:
        return url
    try:
        import base64
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        u_val = qs.get("u", [""])[0]
        if u_val:
            if u_val.startswith("a1"):
                base64_str = u_val[2:]
            else:
                base64_str = u_val
            padding = len(base64_str) % 4
            if padding:
                base64_str += "=" * (4 - padding)
            decoded = base64.b64decode(base64_str).decode("utf-8", errors="ignore")
            if decoded.startswith("http"):
                return decoded
    except Exception:
        pass
    return url

def decrypt_google_redirect(url: str) -> str:
    if "google.com/url" not in url:
        return url
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        real_url = qs.get("url") or qs.get("q")
        if real_url:
            return real_url[0]
    except Exception:
        pass
    return url

# Una sola sesión `requests` por proceso. No se usa aiohttp: es.wikipedia.org da 403 a su
# huella TLS y 200 a `requests`.
_SESION_HTTP = None

# Tipos de contenido que son un archivo para descargar y leer aparte, no una página.
# Cada uno indica la extensión con que lo lee `core/documentos.py`.
_TIPOS_DOCUMENTO = {
    "pdf": ".pdf",
    "wordprocessingml": ".docx",
    "msword": ".doc",
    "spreadsheetml": ".xlsx",
    "ms-excel": ".xlsx",
    "presentationml": ".pptx",
}


def _es_documento(content_type: str) -> bool:
    tipo = (content_type or "").lower()
    return any(t in tipo for t in _TIPOS_DOCUMENTO)


def _extension_de_documento(ruta: str, content_type: str = "") -> str:
    """Devuelve la extensión para leer el archivo, o "" si es una página.
    Sale de la ruta si `core/documentos.py` sabe abrirla; si no, del content type.
    La usan la vía de documentos y SCRAPE.
    """
    from core.documentos import CON_LIBRERIA
    extension = os.path.splitext((ruta or "").lower())[1]
    if extension in CON_LIBRERIA:
        return extension
    tipo = (content_type or "").lower()
    return next((ext for t, ext in _TIPOS_DOCUMENTO.items() if t in tipo), "")


def _sesion_http():
    """La sesión compartida, creada la primera vez que hace falta."""
    global _SESION_HTTP
    if _SESION_HTTP is None and _REQUESTS_OK:
        _SESION_HTTP = _requests_lib.Session()
        adaptador = _requests_lib.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=16)
        _SESION_HTTP.mount("https://", adaptador)
        _SESION_HTTP.mount("http://", adaptador)
    return _SESION_HTTP


def _leer_pagina_sin_navegador(url: str, user_agent: str) -> Tuple[Optional[str], str]:
    """Devuelve (texto, tipo de contenido). El texto es None si la página no sirve
    o si es un archivo. Bloqueante: ejecutarla en un hilo, no en el bucle de eventos.
    """
    sesion = _sesion_http()
    if sesion is None or not _TRAFILATURA_OK:
        return None, ""
    with sesion.get(
        url,
        headers={
            'User-Agent': user_agent,
            'Accept-Language': 'es-ES,es;q=0.9,en;q=0.8',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        },
        timeout=3,
        allow_redirects=True,
        stream=True,
    ) as respuesta:
        tipo = respuesta.headers.get("Content-Type", "").lower()
        if respuesta.status_code != 200 or _es_documento(tipo):
            return None, tipo
        html = respuesta.text
    if _is_bot_wall(html):
        return None, tipo
    return _texto_util_de_html(html, url), tipo


def _texto_util_de_html(html: str, url: str) -> Optional[str]:
    """Texto de la página, o None si no hay bastante para responder.
    Bloqueante y costoso en páginas grandes: llamarla desde un hilo.
    """
    extraido = trafilatura.extract(
        html,
        include_links=False,
        include_images=False,
        include_tables=True,
        include_formatting=False,
        no_fallback=False,
        favor_recall=True,
        output_format='markdown',
        url=url,
    )
    if not extraido:
        return None
    limpio = _clean_markdown(extraido)
    return limpio if sum(1 for c in limpio if c.isalpha()) >= 200 else None


# Caché persistente de extracción.
from core.paths import dato, datos_dir
_ATLAS_CACHE_FILE = dato("cache_web.json")
_ATLAS_CACHE_DIR = os.path.join(datos_dir(), "cache_web")

_ATLAS_CACHE_DATA = None


def _archivo_de_la_entrada(entry: dict) -> str:
    """Ruta del .md de una entrada de la caché. Usa solo el nombre del archivo, así las entradas
    antiguas con otra carpeta siguen en `datos/`.
    """
    guardado = entry.get("file_path") or ""
    return os.path.join(_ATLAS_CACHE_DIR, os.path.basename(guardado)) if guardado else ""


def _clean_expired_atlas_cache():
    global _ATLAS_CACHE_DATA
    if not _ATLAS_CACHE_DATA:
        return
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expired_keys = []
    for url, entry in list(_ATLAS_CACHE_DATA.items()):
        ts_str = entry.get("timestamp")
        if not ts_str:
            continue
        try:
            ts = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ")
            if (now - ts).total_seconds() > 900:
                file_path = _archivo_de_la_entrada(entry)
                if file_path:
                    if os.path.isfile(file_path):
                        try:
                            os.remove(file_path)
                        except Exception as e:
                            logger.warning(f"[Atlas Cache] No se pudo borrar archivo físico expirado: {e}")
                expired_keys.append(url)
        except Exception as e:
            logger.debug(f"[Atlas Cache] Error al evaluar expiración de {url}: {e}")
            
    if expired_keys:
        for k in expired_keys:
            del _ATLAS_CACHE_DATA[k]
        try:
            with open(_ATLAS_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(_ATLAS_CACHE_DATA, f, ensure_ascii=False, indent=2, sort_keys=True)
            logger.info(f"[Atlas Cache] Se limpiaron {len(expired_keys)} entradas expiradas de la caché.")
        except Exception as e:
            logger.warning(f"[Atlas Cache] Error al guardar caché tras limpieza: {e}")

def _load_atlas_cache() -> dict:
    global _ATLAS_CACHE_DATA
    if _ATLAS_CACHE_DATA is not None:
        return _ATLAS_CACHE_DATA
    if os.path.exists(_ATLAS_CACHE_FILE):
        try:
            with open(_ATLAS_CACHE_FILE, "r", encoding="utf-8") as f:
                _ATLAS_CACHE_DATA = json.load(f)
                _clean_expired_atlas_cache()
                return _ATLAS_CACHE_DATA
        except Exception as e:
            logger.warning(f"[Atlas Cache] No se pudo cargar el archivo de caché: {e}")
    _ATLAS_CACHE_DATA = {}
    return _ATLAS_CACHE_DATA

def _save_atlas_cache(cache: dict):
    global _ATLAS_CACHE_DATA
    _ATLAS_CACHE_DATA = cache
    try:
        os.makedirs(_ATLAS_CACHE_DIR, exist_ok=True)
        with open(_ATLAS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2, sort_keys=True)
    except Exception as e:
        logger.warning(f"[Atlas Cache] No se pudo guardar el archivo de caché: {e}")

def _get_atlas_cache_filename(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.replace(":", "_").replace("/", "_") or "unknown_host"
    h = hashlib.md5(url.encode('utf-8')).hexdigest()[:8]
    return f"{host}_{h}.md"

def _get_from_atlas_cache(url: str) -> Optional[str]:
    cache = _load_atlas_cache()
    _clean_expired_atlas_cache()
    if url in cache:
        entry = cache[url]
        if entry.get("success"):
            file_path = _archivo_de_la_entrada(entry)
            if file_path and os.path.exists(file_path):
                try:
                    with open(file_path, "r", encoding="utf-8") as f:
                        return f.read()
                except Exception as e:
                    logger.warning(f"[Atlas Cache] Error al leer archivo de caché: {e}")
    return None

def _add_to_atlas_cache(url: str, title: str, markdown: str):
    # No se guardan los fallos: texto vacío, avisos de error y `_ProblemaDeDocumento`.
    # Sin mínimo: un documento corto válido es contenido.
    if (not (markdown or "").strip() or _es_aviso_de_fallo(markdown)
            or isinstance(markdown, _ProblemaDeDocumento)):
        return
    cache = _load_atlas_cache()
    fn = _get_atlas_cache_filename(url)
    full_path = os.path.join(_ATLAS_CACHE_DIR, fn)
    try:
        os.makedirs(_ATLAS_CACHE_DIR, exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(markdown)
        cache[url] = {
            "success": True,
            "title": title or url,
            "url": url,
            "file_path": fn,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        }
    except Exception as e:
        logger.warning(f"[Atlas Cache] No se pudo escribir archivo de caché: {e}")
        # Sin archivo no hay entrada: _get_from_atlas_cache solo lee el contenido de file_path.
        return
    _save_atlas_cache(cache)

# Enums y constantes de configuración

class SearchProvider(Enum):
    """Proveedores de búsqueda soportados"""
    GOOGLE = "google"
    BING = "bing"
    DUCKDUCKGO = "duckduckgo"
    GOOGLE_MAPS = "google_maps"
    WIKIPEDIA = "wikipedia"
    BRAVE = "brave"
    SOURCE_CORTEX = "source_cortex"
    WEATHER_API = "weather_api"

BRAVE_API_KEY = os.environ.get("BRAVE_API_KEY", "")
_BRAVE_ENABLED = bool(BRAVE_API_KEY.strip())

class ContentType(Enum):
    """Tipos de contenido detectables"""
    DIRECT_ANSWER = "direct_answer"
    MAPS_RESULT = "maps_result"
    KNOWLEDGE_GRAPH = "knowledge_graph"
    FEATURED_SNIPPET = "featured_snippet"
    ORGANIC_RESULT = "organic_result"
    VIDEO_RESULT = "video_result"
    IMAGE_RESULT = "image_result"
    PRICE_COMPARISON = "price_comparison"

# Modelos de datos

@dataclass
class ExtractionConfig:
    """Configuración de extracción profesional"""
    max_concurrent_pages: int = 4
    page_timeout: int = 12000
    max_content_length: int = 5000

    user_agents: List[str] = field(default_factory=lambda: [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_2_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Fedora; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 (Fedora)",
        "Mozilla/5.0 (X11; Debian; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (X11; Arch Linux; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (X11; Linux x86_64; rv:121.0) Gecko/20100101 LinuxMint/21 Firefox/121.0",
        "Mozilla/5.0 (X11; RedHat; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/605.1.15",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/120.0.6099.119 Mobile/15E148 Safari/605.1.15",
        "Mozilla/5.0 (iPad; CPU OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/605.1.15",
        "Mozilla/5.0 (Linux; Android 14; SAMSUNG SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/23.0 Chrome/115.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.6099.144 Mobile Safari/537.36",
        "Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; CentOS; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36 Edg/119.0.0.0"
    ])

@dataclass
class SearchResult:
    """Resultado de búsqueda estructurado"""
    title: str
    url: str
    snippet: str
    content_type: ContentType
    provider: SearchProvider
    relevance_score: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)
    extracted_content: Optional[str] = None
    timestamp: datetime = field(default_factory=datetime.now)

@dataclass
class MapsLocation:
    """Datos de ubicación de Google Maps"""
    name: str
    address: Optional[str]
    rating: Optional[float]
    total_ratings: Optional[int]
    coordinates: Optional[Tuple[float, float]]
    place_id: Optional[str]
    phone: Optional[str]
    website: Optional[str]
    opening_hours: Optional[str]
    types: List[str] = field(default_factory=list)

@dataclass
class KnowledgeCard:
    """Tarjeta de conocimiento estructurada"""
    title: str
    description: str
    image_url: Optional[str] = None
    attributes: Dict[str, str] = field(default_factory=dict)
    source_url: Optional[str] = None

class IntelligentCache:
    """Caché de consultas en memoria con TTL y LRU eviction"""
    def __init__(self, max_size: int = 1000, ttl_seconds: int = 3600):
        self.max_size = max_size
        self.ttl = ttl_seconds
        self.cache: OrderedDict[str, Tuple[Any, float]] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def _generate_key(self, data: Union[str, Dict]) -> str:
        if isinstance(data, dict):
            data = json.dumps(data, sort_keys=True)
        return hashlib.md5(data.encode()).hexdigest()

    def get(self, key_data: Union[str, Dict]) -> Optional[Any]:
        key = self._generate_key(key_data)
        if key in self.cache:
            value, timestamp = self.cache[key]
            if time.time() - timestamp < self.ttl:
                self.cache.move_to_end(key)
                self.hits += 1
                logger.debug(f"🎯 Cache HIT: {key[:8]}...")
                return value
            del self.cache[key]
        self.misses += 1
        return None

    def set(self, key_data: Union[str, Dict], value: Any):
        key = self._generate_key(key_data)
        self.cache[key] = (value, time.time())
        self.cache.move_to_end(key)
        if len(self.cache) > self.max_size:
            self.cache.popitem(last=False)
            logger.debug("🧹 Cache eviction ejecutada")

    def get_stats(self) -> Dict:
        total = self.hits + self.misses
        hit_rate = self.hits / total if total > 0 else 0
        return {
            "size": len(self.cache),
            "max_size": self.max_size,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": f"{hit_rate:.2%}"
        }

class RateLimiter:
    """Rate limiter con algoritmo token bucket"""
    def __init__(self, max_requests: int = 10, time_window: int = 1):
        self.max_requests = max_requests
        self.time_window = time_window
        self.tokens = max_requests
        self.last_refill = time.time()
        self._lock = asyncio.Lock()

    async def acquire(self) -> bool:
        async with self._lock:
            now = time.time()
            time_passed = now - self.last_refill
            self.tokens = min(
                self.max_requests,
                self.tokens + time_passed * (self.max_requests / self.time_window)
            )
            self.last_refill = now
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            wait_time = (1 - self.tokens) * (self.time_window / self.max_requests)
            await asyncio.sleep(wait_time)
            self.tokens = max(0, self.tokens - 1)
            return True

def generate_osm_embed_url(lat: float, lon: float, zoom: int = 16) -> str:
    delta = 0.005 / (2 ** (zoom - 16)) if zoom != 16 else 0.005
    bbox = f"{lon-delta},{lat-delta},{lon+delta},{lat+delta}"
    return f"https://www.openstreetmap.org/export/embed.html?bbox={bbox}&layer=mapnik&marker={lat},{lon}"

BROWSER_PROFILES = [
    {"viewport": {"width": 1920, "height": 1080}, "locale": "es-CO", "timezone": "America/Bogota"},
    {"viewport": {"width": 1366, "height": 768}, "locale": "es-MX", "timezone": "America/Mexico_City"},
    {"viewport": {"width": 1440, "height": 900}, "locale": "es-ES", "timezone": "Europe/Madrid"},
    {"viewport": {"width": 1536, "height": 864}, "locale": "en-US", "timezone": "America/New_York"},
    {"viewport": {"width": 1280, "height": 720}, "locale": "es-AR", "timezone": "America/Argentina/Buenos_Aires"}
]

# Códigos WMO del cielo de Open-Meteo, en español.
# Tabla fija de la especificación.
_WMO_WEATHER_CODES = {
    0: "despejado", 1: "mayormente despejado", 2: "parcialmente nublado", 3: "nublado",
    45: "niebla", 48: "niebla con escarcha",
    51: "llovizna ligera", 53: "llovizna moderada", 55: "llovizna intensa",
    56: "llovizna helada ligera", 57: "llovizna helada intensa",
    61: "lluvia ligera", 63: "lluvia moderada", 65: "lluvia intensa",
    66: "lluvia helada ligera", 67: "lluvia helada intensa",
    71: "nevada ligera", 73: "nevada moderada", 75: "nevada intensa", 77: "granizo fino",
    80: "chubascos ligeros", 81: "chubascos moderados", 82: "chubascos violentos",
    85: "chubascos de nieve ligeros", 86: "chubascos de nieve intensos",
    95: "tormenta eléctrica", 96: "tormenta con granizo ligero", 99: "tormenta con granizo intenso",
}

# Coordenadas "lat,lon" con el formato de core/location.py::format_location().
_COORD_PATTERN = re.compile(r'(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)')

# Selectores de las tarjetas que Maps pinta al cargar: lugares y rutas.
# Se espera a que aparezcan en vez de dormir un tiempo fijo.
_MAPS_TARJETAS_LUGAR = '.Nv2PK, .Vkpope, .y7PRA, .hfpxzc'
_MAPS_TARJETAS_RUTA = '[class*="directions-trip"], [class*="section-directions-trip"], .XdKEze, .Fdmnr'

# Maps tarda más que una página normal, así que tiene su propio tope de espera.
_MAPS_ESPERA_MS = 25000

# Máximo de lugares que se reportan.
# Se recorta después de ordenar, nunca antes.
_MAPS_MAX_LUGARES = 5

# El modelo elige el criterio que manda en cada consulta (`_classify_geo_mode`).
# Cada criterio trae su etiqueta de puesto.
_CRITERIOS_LUGAR = {
    "cercania": ("EL MÁS CERCANO", "{n}º más cercano"),
    "calificacion": ("EL MEJOR VALORADO", "{n}º mejor valorado"),
}
# Criterio por defecto: la distancia, porque un lugar puede no tener reseñas
# pero siempre tiene coordenadas.
_CRITERIO_POR_DEFECTO = "cercania"

# Pregunta a System One el modo de la consulta geográfica (`_classify_geo_mode`).
# Preguntar cuál o dónde está el más cercano es LUGAR, no RUTA.
_GEO_PREGUNTA_MODO = (
    "Clasifica que pide la consulta geografica del usuario. Es RUTA solo si pide el "
    "camino, la distancia de viaje o el tiempo de viaje hasta un sitio. Preguntar CUAL "
    "o DONDE esta el sitio mas cercano es LUGAR.")
_GEO_MODOS = {
    "clima": "Pide el estado del tiempo, la temperatura, la lluvia o el pronostico.",
    "ruta": "Pide como llegar, el camino, la distancia de viaje o cuanto se tarda hasta un destino.",
    "lugar": "Busca sitios, comercios, servicios o la direccion de un punto.",
}

# Confianza mínima para aceptar la clasificación sin llamar al chat.
# Umbral alto: rechazar sale barato (se llama al chat); confundir ruta y lugar no.
_GEO_CONF_MINIMA = 0.90

# Solo vías directas (clima, Maps, Wikipedia, córtex), nunca en búsquedas multi-proveedor.
_DIRECT_ANSWER_PROVIDERS = {
    SearchProvider.SOURCE_CORTEX,
    SearchProvider.GOOGLE_MAPS,
    SearchProvider.WIKIPEDIA,
    SearchProvider.WEATHER_API,
}

# Con dato ya estructurado (Maps, clima): el bloque se pasa entero, sin resumirlo.
# Córtex y Wikipedia dan texto crudo y no entran.
_PROVEEDORES_YA_ESTRUCTURADOS = {
    SearchProvider.GOOGLE_MAPS,
    SearchProvider.WEATHER_API,
}

# Intenciones cuyo dato cambia en minutos.
# Las tres cachés las consultan para no servir datos viejos.
_VOLATILE_INTENTS = {"PRICE", "NEWS"}


def _distancia_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distancia en línea recta entre dos puntos, en km (fórmula del semiverseno).
    Se calcula en Python, no con el modelo: es exacta y sin coste.
    """
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))

class AtlasNexusPro:
    """Motor de búsqueda web con recuperación adaptativa y resumen inteligente."""
    def __init__(self, config: Optional[ExtractionConfig] = None):
        self.config = config or ExtractionConfig()
        self.cache = IntelligentCache(max_size=500, ttl_seconds=1800)
        self.rate_limiter = RateLimiter(max_requests=15, time_window=1)

        self.pw = None
        self.browser = None
        self.browser_contexts: List[BrowserContext] = []
        self.session_dir = os.path.join(tempfile.gettempdir(), "atlas_pro_sessions")
        self.current_profile_index = 0

        # Métricas
        self.metrics = {
            "total_searches": 0,
            "total_extractions": 0,
            "errors": 0,
            "avg_response_time": 0
        }

        # Control Brave
        self.brave_disabled = not _BRAVE_ENABLED
        if not _BRAVE_ENABLED:
            # Sin Brave es normal (se cae a scraping), así que solo se avisa con logs técnicos.
            # Ver `core/registro`.
            try:
                from core.registro import logs_tecnicos
                _mostrar = logs_tecnicos()
            except Exception:
                _mostrar = False
            if _mostrar:
                logger.warning("⚠️  Brave API KEY no configurada. Usando solo scraping.")
        else:
            logger.debug(f"✅ Brave API KEY configurada ({len(BRAVE_API_KEY)} chars). Alternancia activa.")

    def _get_next_profile(self):
        """Rotación de perfil para evasión de bloqueos"""
        profile = BROWSER_PROFILES[self.current_profile_index % len(BROWSER_PROFILES)]
        self.current_profile_index += 1
        return profile

    async def initialize_browser_pool(self, size: int = 4, force_new: bool = False):
        """Inicializa un pool de Agentes Universales de forma segura"""
        if not hasattr(self, "_init_lock"):
            self._init_lock = asyncio.Lock()

        async with self._init_lock:
            current_loop = asyncio.get_running_loop()
            if hasattr(self, "_loop") and self._loop != current_loop:
                logger.info("🔄 [Playwright] Detectado cambio de event loop, reiniciando pool...")
                await self.shutdown()
                force_new = True
            
            self._loop = current_loop

            if self.browser_contexts and not force_new:
                return

            if force_new:
                await self._close_all_contexts()

            if not self.pw:
                # Como browser/web_controller.py: si falta el navegador, lo baja aquí en vez de
                # fallar con "Executable doesn't exist" (core/navegador_setup.py).
                from core.navegador_setup import asegurar_navegador
                await asyncio.to_thread(
                    asegurar_navegador,
                    lambda m: logger.info(f"🌐 [Navegador] {m}"),
                )
                try:
                    self.pw = await async_playwright().start()
                except Exception as e:
                    logger.warning(f"⚠️ [Playwright] No se pudo iniciar el driver: {e}. Se usará modo HTTP directo.")
                    self.pw = None
                    self.browser = None
                    self.browser_contexts = []
                    return

            if not hasattr(self, "browser") or not self.browser or force_new:
                try:
                    self.browser = await self.pw.chromium.launch(
                        headless=True,
                        args=[
                            "--disable-blink-features=AutomationControlled",
                            "--no-sandbox",
                            "--disable-dev-shm-usage",
                            "--disable-setuid-sandbox"
                        ]
                    )
                except Exception as e:
                    logger.warning(f"⚠️ [Playwright] Chromium no pudo iniciar ({e}). Degradando a modo HTTP/Requests sin navegador.")
                    self.browser = None
                    self.browser_contexts = []
                    return

            if self.browser:
                for i in range(size):
                    try:
                        profile = self._get_next_profile()
                        user_agent = random.choice(self.config.user_agents)
                        context = await self.browser.new_context(
                            user_agent=user_agent,
                            viewport=profile['viewport'],
                            timezone_id=profile.get('timezone', 'America/Bogota'),
                            locale=profile.get('locale', 'es-CO'),
                            ignore_https_errors=True
                        )
                        self.browser_contexts.append(context)
                        logger.debug(f"Contexto de navegador {i+1} listo (perfil {profile['locale']})")
                    except Exception as e:
                        logger.warning(f"⚠️ No se pudo inicializar el Agente {i+1}: {e}")

    async def _close_all_contexts(self):
        for ctx in self.browser_contexts:
            try:
                await ctx.close()
            except:
                pass
        self.browser_contexts.clear()

    async def _search_brave_api(self, query: str, count: int = 10) -> List[SearchResult]:
        if self.brave_disabled:
            return []
        url = "https://api.search.brave.com/res/v1/web/search"
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "X-Subscription-Token": BRAVE_API_KEY
        }
        params_minimal = {"q": query, "count": min(count, 20)}
        async def _do_request(params):
            if HAS_AIOHTTP:
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, headers=headers, params=params) as resp:
                        st = resp.status
                        try:
                            body = await resp.json(content_type=None)
                        except:
                            body = await resp.text()
                        return st, body
            else:
                r = await asyncio.to_thread(lambda: _requests_lib.get(url, headers=headers, params=params))
                try:
                    body = r.json()
                except:
                    body = r.text
                return r.status_code, body
        try:
            status, body = await _do_request(params_minimal)
            if status == 422:
                logger.error(f"Brave 422 con params minimos. Error: {str(body)[:400]}")
                self.brave_disabled = True
                return []
            elif status in (401, 429):
                logger.warning(f"Brave {status}, deshabilitando temporalmente.")
                self.brave_disabled = True
                return []
            elif status != 200:
                logger.error(f"Brave status {status}")
                return []
            data = body if isinstance(body, dict) else {}
            results = []
            if "web" in data and "results" in data["web"]:
                for item in data["web"]["results"]:
                    results.append(SearchResult(
                        title=item.get("title", ""),
                        url=item.get("url", ""),
                        snippet=item.get("description", ""),
                        content_type=ContentType.ORGANIC_RESULT,
                        provider=SearchProvider.BRAVE,
                        relevance_score=0.9,
                        metadata={"brave_type": item.get("type", "web")}
                     ))
            return results
        except Exception as e:
            logger.error(f"Error Brave API: {e}")
            self.metrics["errors"] += 1
            return []

    async def generate_search_summary(self, query: str, results: List[SearchResult], max_sources: int = 5,
                                      direct_source: bool = False, informe_extenso: bool = False) -> str:
        """Genera con un LLM un resumen de la búsqueda que cita fuentes.
        Devuelve Markdown listo para mostrar.
        """
        if not results:
            return "*No se encontraron resultados relevantes para generar un resumen.*"

        logger.info(f"🧠 [IA] Generando informe ejecutivo para: '{query[:50]}...'")

        context_parts = []
        for i, r in enumerate(results[:max_sources]):
            content_preview = r.extracted_content[:800] if r.extracted_content else r.snippet
            if not content_preview or content_preview.lower() == "sin descripción":
                content_preview = "Contenido no extraíble (protegido o bloqueado)."
            
            context_parts.append(f"### [Fuente {i+1}] {r.title}\n- URL: {r.url}\n- INFO: {content_preview}\n")
        
        context = "\n".join(context_parts)

        # Se reconoce la vía directa por el proveedor de los resultados, no por el parámetro: la
        # función tiene dos llamadores y solo uno pasa la bandera.
        viene_de_fuente_directa = bool(results) and all(
            r.provider in _DIRECT_ANSWER_PROVIDERS for r in results
        )

        # El agente conversacional reescribe el resumen; el informe extenso solo sirve en modo
        # plan. No usar primary_intent: varía entre frases equivalentes.
        quiere_informe = informe_extenso and not (direct_source or viene_de_fuente_directa)

        if not quiere_informe:
            prompt = (
                f"Extrae de las fuentes los datos que responden a: \"{query}\".\n"
                f"Escribe los HECHOS de forma densa y directa: cifras, nombres, fechas y unidades tal "
                f"como aparecen. Sin título, sin secciones, sin tablas, sin recomendaciones ni avisos "
                f"-- esto lo va a reescribir otro agente, no lo lee el usuario final.\n"
                f"Cita la fuente con [Fuente X] al dar un dato concreto. Si las fuentes no traen el "
                f"dato, dilo en UNA frase y no propongas alternativas ni pasos a seguir.\n\n"
                f"FUENTES DISPONIBLES:\n{context}\n\n"
                f"DATOS (en Español):"
            )
            max_tokens_resumen = 700
        else:
            prompt = (
                f"ERES: Un analista de inteligencia de alto nivel (ATLAS NEXUS PRO).\n"
                f"OBJETIVO: Responder a la consulta: \"{query}\" basándote ÚNICAMENTE en las fuentes proporcionadas.\n\n"
                f"REGLAS DE FORMATO:\n"
                f"1. Título ejecutivo impactante en Markdown.\n"
                f"2. Introducción concisa.\n"
                f"3. Secciones detalladas con viñetas analíticas.\n"
                f"4. Cita las fuentes usando [Fuente X] donde X es el número de la fuente.\n"
                f"5. Si los datos son contradictorios, menciónalo.\n"
                f"6. NO inventes datos. Si no hay suficiente info, dilo profesionalmente.\n\n"
                f"FUENTES DISPONIBLES:\n{context}\n\n"
                f"INFORME FINAL (en Español):"
            )
            max_tokens_resumen = 1500

        try:
            api = NvidiaAPI.compartido("fast_search")
            resp = await api.chat_completion(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=max_tokens_resumen,
                parse_json=False,
                disable_thinking=True
            )
            
            if resp.get("success"):
                data = resp.get("data", "")
                summary = ""
                if isinstance(data, str):
                    summary = data
                elif isinstance(data, dict):
                    summary = data.get("message") or data.get("response") or ""
                
                if not summary:
                    summary = resp.get("raw", "")
                
                if "Fuentes consultadas" not in summary:
                    links = "\n".join([f"{i+1}. [{r.title}]({r.url})" for i, r in enumerate(results[:max_sources])])
                    summary += f"\n\n---\n### 📎 Fuentes Consultadas\n{links}"
                
                return summary.strip()
        except Exception as e:
            logger.error(f"Error generando resumen con LLM: {e}")

        fallback = f"## 📊 Resumen de Resultados: {query}\n\n"
        for i, r in enumerate(results[:3]):
            fallback += f"* **{r.title}**: {r.snippet[:150]}... [Ver más]({r.url})\n"
        return fallback

    async def _search_with_provider(self, query: str, provider: Union[SearchProvider, str]) -> Tuple[Union[SearchProvider, str], bool, List[SearchResult], Optional[str]]:
        """Busca en un solo proveedor.
        Devuelve (provider, success, results, error_message).
        """
        if isinstance(provider, SearchProvider):
            prov_key = provider.value
        else:
            prov_key = str(provider).lower()

        if not self.browser_contexts:
            return provider, False, [], "No browser context available"

        context = random.choice(self.browser_contexts)
        page = await context.new_page()
        page.set_default_navigation_timeout(self.config.page_timeout)
        page.set_default_timeout(self.config.page_timeout)
        await Stealth().apply_stealth_async(page)
        await page.set_extra_http_headers({
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
            "Referer": "https://www.google.com/"
        })

        results = []
        error_msg = None
        try:
            if provider == SearchProvider.GOOGLE:
                results = await self._search_google(page, query)
            elif provider == SearchProvider.BING:
                results = await self._search_bing(page, query)
            elif provider == SearchProvider.DUCKDUCKGO:
                results = await self._search_duckduckgo(page, query)
            elif provider == SearchProvider.GOOGLE_MAPS:
                results = await self._search_google_maps(page, query)
            else:
                error_msg = f"Proveedor no soportado: {provider}"

            if not results and not error_msg:
                content = await page.evaluate("() => document.body ? document.body.innerText.substring(0, 500) : ''")
                if content and ("tráfico inusual" in content or "unusual traffic" in content or "robot" in content):
                    error_msg = "🛡️ Bloqueo Anti-Bot"
                elif content and "unexpected error" in content.lower():
                    error_msg = "❌ Error Servidor"
                else:
                    error_msg = "📭 Sin resultados"
        except Exception as e:
            error_msg = str(e)
            logger.error(f"❌ {prov_key.upper()} error: {e}")
            self.metrics["errors"] += 1
        finally:
            await page.close()

        return provider, bool(results), results, error_msg

    def _distribute_results(self, results_by_provider: Dict[Any, List[SearchResult]], recommended: int) -> List[SearchResult]:
        """Reparte los resultados de varios proveedores por turnos (round-robin), para que no domine
        una sola fuente.
        """
        final_results = []
        lists = {prov: list(res_list) for prov, res_list in results_by_provider.items() if res_list}
        if not lists:
            return []
            
        providers = list(lists.keys())
        idx = 0
        while len(final_results) < recommended and lists:
            prov = providers[idx % len(providers)]
            if prov in lists:
                res_list = lists[prov]
                if res_list:
                    item = res_list.pop(0)
                    if not any(r.url == item.url for r in final_results):
                        final_results.append(item)
                else:
                    del lists[prov]
                    providers = list(lists.keys())
                    if not providers:
                       break
            idx += 1
        return final_results

    async def _search_duckduckgo_api_direct(self, query: str) -> List[SearchResult]:
        """Búsqueda directa usando la API de DuckDuckGo (sin Playwright)"""
        try:
            try:
                from ddgs import DDGS
            except ImportError:
                from duckduckgo_search import DDGS

            def _ddg_api_search():
                with DDGS() as ddgs:
                    try:
                        # Backend explícito: con "auto" la librería consulta motores en tandas
                        # y espera hasta 5 s por tanda. "duckduckgo" es un solo motor.
                        return list(ddgs.text(query, max_results=10, backend="duckduckgo"))
                    except Exception:
                        try:
                            # "html" no es un backend válido en ddgs 9.11.3: falla y la librería
                            # cae en silencio a "auto". Por eso se usa "brave".
                            return list(ddgs.text(query, max_results=10, backend="brave"))
                        except Exception:
                            return []

            ddg_results = await asyncio.to_thread(_ddg_api_search)
            
            if not ddg_results:
                q_lower = query.lower()
                if any(w in q_lower for w in ["noticia", "noticias", "novedad", "novedades", "actualidad", "news", "hoy"]):
                    def _ddg_api_news():
                        with DDGS() as ddgs:
                            try:
                                # Backend explícito para no caer en la rotación lenta de "auto".
                                return list(ddgs.news(query, max_results=10, backend="bing"))
                            except Exception:
                                try:
                                    return list(ddgs.news(query, max_results=10, backend="yahoo"))
                                except Exception:
                                    return []
                    ddg_results = await asyncio.to_thread(_ddg_api_news)

            if ddg_results:
                results = []
                for item in ddg_results:
                    url = item.get("href") or item.get("url", "")
                    results.append(SearchResult(
                        title=item.get("title", ""),
                        url=url,
                        snippet=item.get("body", ""),
                        content_type=ContentType.ORGANIC_RESULT,
                        provider=SearchProvider.DUCKDUCKGO,
                        relevance_score=1.0
                    ))
                logger.info(f"✅ [DuckDuckGo API Direct] Búsqueda exitosa para: {query[:50]} ({len(results)} resultados)")
                return results
        except Exception as e:
            logger.debug(f"[DuckDuckGo API Direct] Error: {e}")
        return []

    async def smart_search(self, query: str,
                          providers: List[SearchProvider] = None,
                          extract_content: bool = True,
                          intent: Dict = None) -> List[SearchResult]:
        if not providers:
            providers = [SearchProvider.GOOGLE, SearchProvider.BING, SearchProvider.DUCKDUCKGO]

        start_time = time.time()
        self.metrics["total_searches"] += 1

        if not intent:
            # Si falta `intent`, lo clasifica el córtex (SearchCortex.decidir_ruta), en la misma
            # llamada que decide si la página es conocida.
            intent = await source_cortex.decidir_ruta(query, NvidiaAPI.compartido("fast_search"))

        # Precios y noticias ni se leen ni se guardan aquí: ver `_VOLATILE_INTENTS`.
        volatil = intent.get("primary_intent") in _VOLATILE_INTENTS
        cache_key = {"query": query, "providers": [p.value for p in providers]}
        cached = None if volatil else self.cache.get(cache_key)
        if cached:
            logger.info(f"🎯 Resultados servidos desde caché para: {query}")
            return cached

        await self.rate_limiter.acquire()

        recommended = intent.get("recommended_agents", 5)
        active_providers = list(providers)
        all_results = []
        results_by_provider = {}

        tasks = {}
        for p in active_providers:
            if p == SearchProvider.DUCKDUCKGO:
                tasks[p] = self._search_duckduckgo_api_direct(query)
            elif p in [SearchProvider.GOOGLE, SearchProvider.BING, SearchProvider.GOOGLE_MAPS]:
                if not self.browser_contexts:
                    await self.initialize_browser_pool()
                tasks[p] = self._search_with_provider(query, p)

        # Brave es un proveedor más del reparto equitativo, no un rescate.
        # Se consulta siempre, salvo que esté deshabilitado.
        if not self.brave_disabled and SearchProvider.BRAVE not in tasks:
            tasks[SearchProvider.BRAVE] = self._search_brave_api(query, count=10)

        task_keys = list(tasks.keys())
        task_futures = [tasks[k] for k in task_keys]
        
        logger.info(f"🌐 [SCRAPING RAPIDO] Ejecutando búsquedas en paralelo para: '{query}'")
        done_results = await asyncio.gather(*task_futures, return_exceptions=True)

        status_table_data = []
        for p, res in zip(task_keys, done_results):
            p_name = p.value.upper() if hasattr(p, 'value') else str(p).upper()
            if isinstance(res, Exception):
                status_table_data.append([p_name, "❌ Fallo", "0", str(res)])
                logger.error(f"❌ Error en proveedor {p.value}: {res}")
                continue
            
            if p in (SearchProvider.DUCKDUCKGO, SearchProvider.BRAVE):
                # DuckDuckGo y Brave devuelven una lista de resultados; los proveedores
                # de Playwright devuelven una tupla.
                if res:
                    results_by_provider[p] = res
                    all_results.extend(res)
                    status_table_data.append([p_name, "✅ Éxito", str(len(res)), ""])
                else:
                    status_table_data.append([p_name, "❌ Fallo", "0", "Sin resultados"])
            else:
                _, success, results, error = res
                if success and results:
                    results_by_provider[p] = results
                    all_results.extend(results)
                    status_table_data.append([p_name, "✅ Éxito", str(len(results)), ""])
                else:
                    status_table_data.append([p_name, "❌ Fallo", "0", error or "Sin resultados"])
                    logger.warning(f"⚠️ Proveedor {p.value} falló o fue bloqueado: {error or 'Sin resultados'}")

        status_table = Table(title="📡 Estado de Proveedores - Intento 1", show_header=True, header_style="bold cyan")
        status_table.add_column("Proveedor")
        status_table.add_column("Estado")
        status_table.add_column("Resultados", justify="right")
        status_table.add_column("Detalle")
        for row in status_table_data:
            status_table.add_row(row[0], row[1], row[2], row[3][:60])
        console.print(status_table)

        if SearchProvider.DUCKDUCKGO in active_providers and SearchProvider.DUCKDUCKGO not in results_by_provider:
            if not self.browser_contexts:
                try:
                    await self.initialize_browser_pool()
                except Exception:
                    pass
            if self.browser_contexts:
                logger.info("🔄 [FALLBACK] DDG API falló. Intentando scraping de DDG con Playwright...")
                res_ddg_pw = await self._search_with_provider(query, SearchProvider.DUCKDUCKGO)
                if isinstance(res_ddg_pw, tuple) and len(res_ddg_pw) == 4:
                    _, success, results, error = res_ddg_pw
                    if success and results:
                        results_by_provider[SearchProvider.DUCKDUCKGO] = results
                        all_results.extend(results)

        # No hay segundo intento con Brave: `_search_brave_api` traga sus errores
        # y devuelve [], así que repetiría la misma petición.
        if not all_results:
            return []

        # Decodifica las redirecciones de Google y Bing antes de filtrar, para que
        # los filtros vean el dominio real.
        for p, res_list in results_by_provider.items():
            for r in res_list:
                if "bing.com/ck" in r.url:
                    r.url = decrypt_bing_redirect(r.url)
                elif "google.com/url" in r.url:
                    r.url = decrypt_google_redirect(r.url)

        # Reparto equitativo (round-robin) entre proveedores para dar diversidad.
        final_candidates = self._distribute_results(results_by_provider, recommended)
        
        final_candidates = [r for r in final_candidates if not should_block_url(r.url)]
        all_results = [r for r in all_results if not should_block_url(r.url)]

        if intent and intent.get("primary_intent") == "PRICE":
            _finance_terms = {
                "precio", "cotización", "cotizacion", "tasa", "trm", "dólar", "dolar",
                "bitcoin", "btc", "ethereum", "cripto", "crypto", "usd", "cop", "eur",
                "mercado", "finanzas", "bolsa", "inversión", "moneda", "divisa", "cambio"
            }
            def _is_relevant_for_price(r: SearchResult) -> bool:
                if "wikipedia.org" not in r.url.lower():
                    return True
                # Wikipedia solo pasa si título o snippet tiene término financiero.
                combined = (r.title + " " + (r.snippet or "")).lower()
                return any(term in combined for term in _finance_terms)
            final_candidates = [r for r in final_candidates if _is_relevant_for_price(r)]
            all_results = [r for r in all_results if _is_relevant_for_price(r)]

        if not final_candidates:
            final_candidates = all_results[:recommended]

        final_results = []
        if extract_content and final_candidates:
            if not self.browser_contexts:
                try:
                    await self.initialize_browser_pool()
                except Exception:
                    pass

            target_results = final_candidates[:recommended]
            logger.info(f"🚀 [AGENTES] Extrayendo de {len(target_results)} fuentes (requeridas: {recommended})...")

            num_ctx = len(self.browser_contexts)
            extraction_tasks = []
            for i, result in enumerate(target_results):
                agent_id = ((i % num_ctx) + 1) if num_ctx > 0 else 1
                extraction_tasks.append(self._extract_content_pro(result.url, agent_id, fresco=volatil))

            extracted_contents = await asyncio.gather(*extraction_tasks, return_exceptions=True)

            failed_urls = set()
            for result, content in zip(target_results, extracted_contents):
                if _contenido_sirve(content):
                    result.extracted_content = content
                    final_results.append(result)
                else:
                    failed_urls.add(result.url)

            remaining_candidates = [r for r in all_results if r.url not in failed_urls and not r.extracted_content]
            selected_urls = {r.url for r in final_results}
            remaining_candidates = [r for r in remaining_candidates if r.url not in selected_urls]

            next_idx = 0
            while len(final_results) < recommended and next_idx < len(remaining_candidates):
                needed = recommended - len(final_results)
                chunk = remaining_candidates[next_idx : next_idx + needed]
                next_idx += needed

                logger.info(f"🔄 [REINTENTO EXTRACCIÓN] Extrayendo {len(chunk)} fuentes adicionales debido a fallos previos...")
                extra_tasks = []
                for j, result in enumerate(chunk):
                    agent_id = ((j % num_ctx) + 1) if num_ctx > 0 else 1
                    extra_tasks.append(self._extract_content_pro(result.url, agent_id, fresco=volatil))

                extra_contents = await asyncio.gather(*extra_tasks, return_exceptions=True)
                for result, content in zip(chunk, extra_contents):
                    if _contenido_sirve(content):
                        result.extracted_content = content
                        final_results.append(result)

            if len(final_results) < recommended:
                for r in target_results:
                    if r not in final_results and r.url in failed_urls:
                        r.extracted_content = None
                        final_results.append(r)
                        if len(final_results) == recommended:
                            break
        else:
            final_results = final_candidates

        for r in final_results:
            if not r.snippet or len(r.snippet) < 30:
                if r.extracted_content:
                    r.snippet = r.extracted_content.replace('\n', ' ').strip()[:300] + "..."

        if not volatil:
            self.cache.set(cache_key, final_results)

        elapsed = time.time() - start_time
        logger.info(f"🏁 [FINALIZADO] Búsqueda completada en {elapsed:.2f}s - Seleccionados {len(final_results)} de alta calidad.")

        return final_results

    # Métodos de búsqueda nativos (Google, Bing, DDG, Maps, Wiki).
    async def _search_google(self, page: Page, query: str) -> List[SearchResult]:
        # La consulta va codificada: sin ello, `#`, `&` o `%` cortan la URL y
        # se busca otra cosa.
        search_url = f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}&hl=es&gl=CO"
        await asyncio.sleep(random.uniform(0.1, 0.2))
        await page.goto(search_url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
        await self._handle_cookie_consent(page)
        try:
            await page.mouse.move(random.randint(100, 500), random.randint(100, 500))
            await page.evaluate("window.scrollBy(0, 100)")
        except: pass
        try:
            await page.wait_for_selector('div[data-hveid], div.g, h3', timeout=1500)
        except: pass

        results = []
        direct = await self._extract_direct_answer_v2(page)
        if direct:
            results.append(SearchResult(
                title="Respuesta Directa",
                url="google.com",
                snippet=direct['content'],
                content_type=ContentType.DIRECT_ANSWER,
                provider=SearchProvider.GOOGLE,
                metadata=direct
            ))
        kg = await self._extract_knowledge_graph_v2(page)
        if kg:
            results.append(SearchResult(
                title=kg.title,
                url=kg.source_url or "google.com",
                snippet=kg.description,
                content_type=ContentType.KNOWLEDGE_GRAPH,
                provider=SearchProvider.GOOGLE,
                metadata=kg.attributes
            ))
        organic = await self._extract_organic_results_v2(page)
        for r in organic:
            r['provider'] = SearchProvider.GOOGLE
            results.append(SearchResult(**r))
        maps_data = await self._extract_maps_results_v2(page)
        for md in maps_data:
            map_embed = None
            if md.coordinates:
                map_embed = generate_osm_embed_url(*md.coordinates)
            results.append(SearchResult(
                title=md.name,
                url=md.website or "maps.google.com",
                snippet=f"📍 {md.address} | ⭐ {md.rating}/5 ({md.total_ratings})",
                content_type=ContentType.MAPS_RESULT,
                provider=SearchProvider.GOOGLE,
                metadata={"location": md.__dict__, "map_embed_url": map_embed}
            ))
        return results

    async def _extract_direct_answer_v2(self, page: Page) -> Optional[Dict]:
        return await page.evaluate("""() => {
            const candidates = [
                { sel: '.ULSxyf', type: 'calculator' },
                { sel: '.V3FYCf', type: 'currency' },
                { sel: '.dDoNo', type: 'weather' },
                { sel: '[data-attrid="wa_descr"]', type: 'wiki' },
                { sel: '.gsrt', type: 'translate' },
                { sel: '.DkskWe', type: 'sports' },
                { sel: '.vk_bk', type: 'unit' },
                { sel: '.Z0LcW', type: 'generic' },
                { sel: '.DFlfde', type: 'currency_converter' },
                { sel: '.SwHCTb', type: 'currency_converter' },
                { sel: '.YMlKec', type: 'stock_price' },
                { sel: '.xpdopen .LGOj0', type: 'featured_snippet' }
            ];
            for (const {sel, type} of candidates) {
                const el = document.querySelector(sel);
                if (el && el.textContent.trim().length > 2) {
                    return { type, content: el.textContent.trim(), selector: sel };
                }
            }
            return null;
        }""")

    async def _extract_knowledge_graph_v2(self, page: Page) -> Optional[KnowledgeCard]:
        kg_data = await page.evaluate("""() => {
            const kg = document.querySelector('.hgKElc, .kno-fb, .kp-wholepage');
            if (!kg) return null;
            let title = '', desc = '', img = '';
            let attributes = {};
            const titleEl = kg.querySelector('.PZPZlf, .SPZz6b, [data-attrid="title"]');
            if (titleEl) title = titleEl.textContent.trim();
            const descEl = kg.querySelector('.kno-rdesc span, .NFQFxe');
            if (descEl) desc = descEl.textContent.trim();
            const imgEl = kg.querySelector('img');
            if (imgEl) img = imgEl.src;
            kg.querySelectorAll('.PZPZlf, .xQrYfd').forEach(row => {
                const label = row.querySelector('.w8qArf, .RDApEe')?.textContent;
                const value = row.querySelector('.LrzXr, .bYeNPe')?.textContent;
                if (label && value) attributes[label] = value;
            });
            return { title, description: desc, image_url: img, attributes };
        }""")
        if kg_data and kg_data.get('title'):
            return KnowledgeCard(**kg_data)
        return None

    async def _extract_organic_results_v2(self, page: Page) -> List[Dict]:
        return await page.evaluate("""() => {
            const results = [];
            const blocks = document.querySelectorAll('div[data-hveid], div[data-ved], div.g');
            for (const block of blocks) {
                const titleEl = block.querySelector('h3, .LC20lb, .DKV0Md');
                const linkEl = block.querySelector('a[jsname]') || block.querySelector('a[href^="http"]');
                const snippetEl = block.querySelector('.VwiC3b, .lyLwlc, .lEBKkf, .aCOpRe');
                if (titleEl && linkEl && linkEl.href) {
                    let title = titleEl.textContent.trim();
                    let url = linkEl.href;
                    let snippet = snippetEl ? snippetEl.textContent.trim() : '';
                    if (block.querySelector('[aria-label*="Anuncio"], .uEierd')) continue;
                    if (title.length < 3) continue;
                    results.push({
                        title, url, snippet: snippet || 'Sin descripción',
                        content_type: 'organic_result', relevance_score: 1.0,
                        metadata: { position: results.length + 1 }
                    });
                }
            }
            return results.slice(0, 10);
        }""")

    async def _extract_maps_results_v2(self, page: Page) -> List[MapsLocation]:
        locations = await page.evaluate(r"""() => {
            const places = [];
            const cards = document.querySelectorAll('.Vkpope, .Z5z3gb, .mMZk3b, .rl7ilb');
            for (const card of cards) {
                const name = card.querySelector('.qBF1Pd, .OSrXXb, .dbg0pd')?.textContent?.trim();
                const ratingEl = card.querySelector('.MWpAe, .ZkP5Je, .UY7F9');
                const rating = ratingEl ? parseFloat(ratingEl.textContent) : null;
                const address = card.querySelector('.W4Efsd, .rllt__details div:last-child, .LrzXr')?.textContent?.trim();
                const link = card.querySelector('a')?.href || card.closest('a')?.href;
                let coords = null;
                if (link) {
                    let match = link.match(/@(-?\d+\.\d+),(-?\d+\.\d+)/);
                    if (match) coords = [parseFloat(match[1]), parseFloat(match[2])];
                    else {
                        match = link.match(/!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)/);
                        if (match) coords = [parseFloat(match[1]), parseFloat(match[2])];
                    }
                }
                if (name) {
                    places.push({
                        name, rating, total_ratings: null,
                        address: address || '', coordinates: coords,
                        place_id: link?.match(/place\/([^/]+)/)?.[1],
                        phone: null, website: link || null,
                        opening_hours: null, types: []
                    });
                }
            }
            return places.slice(0, 5);
        }""")
        return [MapsLocation(**loc) for loc in locations]

    async def _abrir_maps(self, page: Page, url: str, listo_cuando: str) -> bool:
        """Abre una URL de Google Maps y devuelve True si el contenido pedido llegó a aparecer.
        Espera `commit`, no `domcontentloaded`: Maps tarda en terminar de analizar el documento y
        esa espera agota el tiempo.
        """
        await page.goto(url, wait_until="commit", timeout=self.config.page_timeout)
        try:
            await page.wait_for_selector(listo_cuando, timeout=_MAPS_ESPERA_MS)
            return True
        except PlaywrightTimeout:
            return False

    async def _search_google_maps(self, page: Page, query: str, lat: float = None, lon: float = None) -> List[SearchResult]:
        """Busca lugares en Google Maps. Con `lat` y `lon` centra el mapa en esas coordenadas
        (`/@lat,lon,14z`), no en el texto buscado.
        """
        # La consulta se codifica con quote_plus: un `/` o `?` no rompe la ruta de
        # Maps y los espacios salen como `+`.
        termino = urllib.parse.quote_plus(query)
        if lat is not None and lon is not None:
            maps_url = f"https://www.google.com/maps/search/{termino}/@{lat},{lon},14z?hl=es"
        else:
            maps_url = f"https://www.google.com/maps/search/{termino}/?hl=es"
        results = []
        try:
            # La navegación va dentro del try: si Maps falla o tarda, la función devuelve
            # vacío y quien llama usa la búsqueda normal.
            if not await self._abrir_maps(page, maps_url, _MAPS_TARJETAS_LUGAR):
                logger.info(f"🗺️ [MAPS] Sin tarjetas de lugares para '{query}'.")
                return results
            locations = await page.evaluate("""(sel) => {
                const places = [];
                const cards = document.querySelectorAll(sel);
                cards.forEach(card => {
                    const nameEl = card.querySelector('.qBF1Pd, .OSrXXb, .fontHeadlineSmall');
                    // Maps sirve la nota en la localización del usuario y aquí llega con
                    // COMA decimal ("4,6"). `parseFloat("4,6")` devuelve 4: todas las
                    // notas quedaban en su parte entera, salían cinco sitios con "4/5"
                    // y ordenar por valoración no distinguía nada -- acababa siendo el
                    // orden por distancia con otro nombre.
                    const ratingEl = card.querySelector('.MWpAe, .ZkP5Je');
                    const rating = ratingEl
                        ? parseFloat(ratingEl.textContent.trim().replace(',', '.'))
                        : null;
                    // Los detalles del lugar viven en varios `.W4Efsd` anidados: uno es
                    // el bloque de la calificación, otro los agrupa a todos y las HOJAS
                    // son las líneas de verdad ("Supermercado · Cl. 32 #6e-2", "Cerrado ·
                    // Abre a las 7 a.m."). Coger el primero traía la calificación, y por
                    // eso cinco sucursales distintas salían idénticas.
                    //
                    // El bloque de la nota se descarta por CONTENCIÓN en el DOM, no por
                    // cómo se lea su texto: unas veces es "4,6" y otras "4,9(745) · $
                    // 40.000-60.000", y descartarlo por su forma dejaba pasar la segunda
                    // como si fuera la dirección. Si no hay nota, no se descarta nada.
                    // La nota ya se extrajo aparte, así que no se pierde ningún dato.
                    // Se quitan además las repetidas: cuando falta el horario, la línea
                    // de dirección aparece en dos hojas y se imprimía como si lo fuera.
                    const detalles = [...new Set(
                        [...card.querySelectorAll('.W4Efsd')]
                            .filter(e => !(ratingEl && e.contains(ratingEl)))
                            .map(e => e.innerText
                                       .replace(/[\\ue000-\\uf8ff]/g, '')
                                       .replace(/\\s*·\\s*·\\s*/g, ' · ')
                                       .trim())
                            .filter(t => t && !t.includes('\\n'))
                    )];
                    const link = card.querySelector('a')?.href || card.closest('a')?.href;
                    let coords = null;
                    if (link) {
                        const arr = link.match(/@(-?\\d+\\.\\d+),(-?\\d+\\.\\d+)/);
                        if (arr) coords = [parseFloat(arr[1]), parseFloat(arr[2])];
                        else {
                            const placeMatch = link.match(/!3d(-?\\d+\\.\\d+)!4d(-?\\d+\\.\\d+)/);
                            if (placeMatch) coords = [parseFloat(placeMatch[1]), parseFloat(placeMatch[2])];
                        }
                    }
                    if (nameEl) {
                        places.push({
                            name: nameEl.textContent.trim(),
                            rating: Number.isFinite(rating) ? rating : null,
                            detalles: detalles,
                            coordinates: coords,
                            link: link || null
                        });
                    }
                });
                return places.slice(0, 20);
            }""", _MAPS_TARJETAS_LUGAR)
            # Deduplica por coordenadas, no por nombre ni enlace: las sucursales comparten nombre y
            # Maps repite tarjetas.
            por_lugar = {}
            for loc in locations:
                if not (loc.get('name') or "").strip() or not loc.get('coordinates'):
                    continue
                por_lugar.setdefault(tuple(loc['coordinates']), loc)

            # Las tarjetas sin coordenadas solo se añaden si su nombre no aparece ya
            # entre las que sí las tienen: son repeticiones del mismo lugar.
            nombres_ubicados = {(l['name'] or "").strip().lower() for l in por_lugar.values()}
            sueltos = {}
            for loc in locations:
                nombre = (loc.get('name') or "").strip().lower()
                if nombre and not loc.get('coordinates') and nombre not in nombres_ubicados:
                    sueltos.setdefault(nombre, loc)

            for loc in list(por_lugar.values()) + list(sueltos.values()):
                coord_str = f"{loc['coordinates'][0]}, {loc['coordinates'][1]}" if loc.get('coordinates') else "No disponible"
                map_embed = generate_osm_embed_url(*loc['coordinates']) if loc.get('coordinates') else None

                # Descarta las líneas de solo cifras (la calificación). Por posición: categoría y
                # dirección, luego horario. Sin calle, quita el separador colgante.
                detalles = [d.strip(" ·") for d in (loc.get('detalles') or [])
                            if not re.fullmatch(r"[\d.,\s/()]*", d)]
                direccion = detalles[0] if detalles else ""
                horario = detalles[1] if len(detalles) > 1 else ""
                loc = {**loc, "address": direccion, "horario": horario}

                partes = [f"⭐ {loc['rating']}/5" if loc.get('rating') else None,
                          f"📍 {direccion}" if direccion else None,
                          f"🕐 {horario}" if horario else None,
                          f"Coordenadas: {coord_str}"]
                results.append(SearchResult(
                    # Con la calle en el título se distinguen las sucursales que tienen el mismo
                    # nombre.
                    title=f"{loc['name']} — {direccion}" if direccion else loc['name'],
                    # Sin enlace real la URL queda vacía: una URL genérica daría un enlace que no
                    # lleva a ninguna parte.
                    url=loc.get('link') or "",
                    snippet=" | ".join(p for p in partes if p),
                    content_type=ContentType.MAPS_RESULT,
                    provider=SearchProvider.GOOGLE_MAPS,
                    metadata={"location": {**loc, "coordinates": coord_str}, "map_embed_url": map_embed}
                ))
        except Exception as e:
            logger.error(f"Error en búsqueda de maps: {e}")
        return results

    async def _classify_geo_mode(self, query: str, ubicacion_conocida: bool = False) -> dict:
        """Clasifica la consulta geoespacial (CLIMA, LUGAR o RUTA) con una llamada al modelo del rol
        `search_cortex`. Ese modelo extrae origen, destino o término. No usa `primary_intent`.
        """
        # Jev clasifica el modo. El modelo de chat solo se llama si hay que extraer origen, destino
        # o término: el criterio se pide en esa llamada.
        try:
            from core.api_client import decidir_tipado
            estado = {
                "consulta": query,
                # Si la posición del usuario es conocida, «cuánto tardo hasta el hospital más
                # cercano» es una RUTA con origen implícito.
                "posicion_del_usuario": (
                    "El sistema YA conoce la posicion exacta del usuario."
                    if ubicacion_conocida else
                    "El sistema NO conoce la posicion del usuario."),
            }
            res = await decidir_tipado(
                "search_cortex", estado,
                {"modo": {"type": "choice", "instructions": _GEO_PREGUNTA_MODO,
                          "criteria": _GEO_MODOS}},
                timeout=4.0)
            # None (sin rol jev, sin respuesta a tiempo, respuesta dudosa o inutilizable)
            # hace caer al camino de texto habitual.
            if res is not None:
                elegido = res["answers"].get("modo") or {}
                modo_jev = str(elegido.get("choice") or "")
                try:
                    seguro = float(elegido.get("confidence") or 0.0) >= _GEO_CONF_MINIMA
                except (TypeError, ValueError):
                    seguro = False
                # Solo se corta el camino de texto cuando lo que queda no necesita texto.
                if seguro and (modo_jev == "clima"
                               or (modo_jev == "lugar" and not ubicacion_conocida)):
                    logger.info(
                        f"🗺️ [MAPS] jev clasificó la consulta como '{modo_jev}' en "
                        f"{res.get('ms', 0):.0f} ms; ese camino no necesita extraer "
                        f"texto, así que se ahorra la llamada al modelo de chat.")
                    return {"modo": modo_jev, "origen": None, "destino": None,
                            "busqueda": None, "criterio": _CRITERIO_POR_DEFECTO}
        except Exception as e_jev:
            logger.warning(
                f"🗺️ [MAPS] el cortex tipado falló ({e_jev}); clasifica el "
                f"modelo de chat, igual que cuando jev no contesta.")

        # Con la posición resuelta, el modelo no ve un origen implícito. Sin el dato, dependería de
        # que el sub-agente conserve la frase.
        contexto_ubicacion = (
            "IMPORTANTE: el sistema YA conoce la posición exacta del usuario, así que un "
            "origen que no esté escrito no es problema: en una RUTA deja \"origen\" en null "
            "y el sistema pondrá su posición real.\n"
            "Ojo con la frontera: preguntar CUÁL o DÓNDE está el sitio más cercano "
            "(\"¿cuál es el centro comercial más cercano?\", \"farmacias cerca de mí\") es "
            "LUGAR — el sistema ya calcula por su cuenta la distancia a cada sitio. Es RUTA "
            "solo si se pide el CAMINO o el TIEMPO de viaje (\"cómo llego a\", \"cuánto tardo "
            "hasta\", \"trázame la ruta\").\n\n"
            if ubicacion_conocida else ""
        )
        # Con el mapa centrado en el usuario, el término de búsqueda debe ser solo la categoría:
        # si incluye la ciudad, Maps reencuadra a toda la ciudad.
        instruccion_busqueda = (
            "Si es LUGAR, en \"busqueda\" pon SOLO la categoría de lo que se busca, en una "
            "o dos palabras: \"restaurantes\", \"farmacias\", \"comidas rápidas\". El mapa ya "
            "va centrado en la posición exacta del usuario, así que está PROHIBIDO incluir "
            "ciudad, barrio, país o cualquier nombre de lugar — si lo incluyes, el mapa se "
            "reencuadra a esa zona entera y se pierden los sitios realmente cercanos. Ej. de "
            "\"restaurantes cerca de mi ubicación actual en Sincelejo, Sucre\" -> "
            "\"restaurantes\".\n\n"
            if ubicacion_conocida else
            "Si es LUGAR, en \"busqueda\" pon SOLO qué se busca, en pocas palabras y sin "
            "coordenadas ni frases de relleno (ej. de \"mejores restaurantes cerca de la "
            "Plaza Mayor\" -> \"restaurantes cerca de la Plaza Mayor\").\n\n"
        )
        prompt = (
            f'Analiza esta consulta geográfica: "{query}"\n\n'
            f"{contexto_ubicacion}"
            f"Clasifícala en uno de estos tres modos:\n"
            f'- "clima": pide el estado del tiempo, temperatura o pronóstico de un sitio.\n'
            f'- "ruta": pide cómo llegar, la distancia o el tiempo de viaje entre un origen '
            f"y un destino.\n"
            f'- "lugar": busca sitios, comercios, servicios o información de un punto.\n\n'
            f"Si es RUTA, extrae origen y destino tal como se escribirían en el buscador de "
            f"Google Maps. Unas coordenadas \"lat,lon\" son un origen o destino perfectamente "
            f"válido: cópialas tal cual. Un destino relativo como \"el hospital más cercano\" "
            f"también es válido, porque el mapa lo resuelve desde el origen. Solo clasifícala "
            f"como LUGAR si el ORIGEN es algo que el mapa no puede ubicar (ej. \"mi casa\" sin "
            f"coordenadas ni dirección).\n\n"
            f"{instruccion_busqueda}"
            # El modelo elige el criterio, cercanía o calificación, según la consulta. Ambas se
            # miden siempre; el criterio solo elige cuál ordena.
            f'En "criterio" di qué hace mejor a un resultado para ESTA consulta:\n'
            f'- "cercania": lo que importa es cuál queda más cerca (un cajero, un '
            f"supermercado de barrio, una farmacia, una tienda de una cadena).\n"
            f'- "calificacion": además de estar cerca, importa qué tal es (un '
            f"restaurante, un hotel, una peluquería), o se pide explícitamente \"el mejor\".\n"
            f"Ante la duda, \"cercania\".\n\n"
            f'Responde solo JSON: {{"modo": "clima" | "lugar" | "ruta", "origen": "..." o null, '
            f'"destino": "..." o null, "busqueda": "..." o null, '
            f'"criterio": "cercania" | "calificacion"}}'
        )
        try:
            response = await asyncio.wait_for(
                NvidiaAPI.compartido("fast_search").chat_completion(
                    messages=[{"role": "user", "content": prompt}],
                    parse_json=True,
                    temperature=0.0,
                    max_tokens=250,
                    disable_thinking=True
                ),
                timeout=8.0
            )
            if response.get("success") and isinstance(response.get("data"), dict):
                data = response["data"]
                modo = str(data.get("modo", "")).lower()
                busqueda = str(data.get("busqueda") or "").strip() or None
                # Un criterio no previsto cae en el valor por defecto, la distancia, que siempre
                # está medida.
                criterio = str(data.get("criterio") or "").lower()
                if criterio not in _CRITERIOS_LUGAR:
                    criterio = _CRITERIO_POR_DEFECTO
                # Con la posición del usuario ya resuelta, un origen nulo es válido:
                # lo rellena quien llama con las coordenadas reales.
                origen_ok = bool(data.get("origen")) or ubicacion_conocida
                if modo == "ruta" and origen_ok and data.get("destino"):
                    return {
                        "modo": "ruta",
                        "origen": str(data["origen"]) if data.get("origen") else None,
                        "destino": str(data["destino"]),
                        "busqueda": busqueda,
                        "criterio": criterio,
                    }
                if modo == "clima":
                    return {"modo": "clima", "origen": None, "destino": None,
                            "busqueda": busqueda, "criterio": criterio}
                return {"modo": "lugar", "origen": None, "destino": None,
                        "busqueda": busqueda, "criterio": criterio}
        except Exception as e:
            logger.debug(f"Error clasificando modo geoespacial: {e}")
        return {"modo": "lugar", "origen": None, "destino": None,
                "busqueda": None, "criterio": _CRITERIO_POR_DEFECTO}

    async def _search_google_directions(self, page: Page, origen: str, destino: str) -> List[SearchResult]:
        """Obtiene rutas desde la URL directa de Google Maps. Si no aparecen las tarjetas de ruta,
        lee el texto visible del panel; el modelo interpreta el resultado, así que no hace falta
        extraer cada campo con precisión.
        """
        dir_url = f"https://www.google.com/maps/dir/{urllib.parse.quote(origen)}/{urllib.parse.quote(destino)}/?hl=es"
        try:
            # Si no aparecen las tarjetas de ruta, la lectura del panel de abajo sirve de respaldo.
            await self._abrir_maps(page, dir_url, _MAPS_TARJETAS_RUTA)
            data = await page.evaluate("""(sel) => {
                const candidatos = document.querySelectorAll(sel);
                const rutas = [];
                candidatos.forEach(el => {
                    const texto = el.textContent.trim();
                    if (texto && texto.length > 5 && texto.length < 400) rutas.push(texto);
                });
                const panel = document.querySelector('[role="main"]') || document.body;
                return { rutas: rutas.slice(0, 5), texto_general: panel.innerText.slice(0, 2000) };
            }""", _MAPS_TARJETAS_RUTA)
            rutas = data.get("rutas") or []
            texto = "\n".join(rutas) if rutas else data.get("texto_general", "")
            if not texto or len(texto.strip()) < 20:
                return []
            return [SearchResult(
                title=f"🗺️ Ruta: {origen} → {destino}",
                url=dir_url,
                snippet=texto[:500],
                content_type=ContentType.MAPS_RESULT,
                provider=SearchProvider.GOOGLE_MAPS,
                extracted_content=texto,
                metadata={"origen": origen, "destino": destino},
            )]
        except Exception as e:
            logger.error(f"Error obteniendo ruta de Maps: {e}")
            return []

    async def _get_weather_direct(self, lat: float, lon: float) -> Optional[SearchResult]:
        """Clima por coordenadas con Open-Meteo (API gratuita, sin clave ni scraping). No sirve una
        búsqueda de texto: requiere coordenadas exactas, típicamente la ubicación real
        (core/location.py).
        """
        url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,"
            f"weather_code,wind_speed_10m&timezone=auto"
        )
        try:
            if HAS_AIOHTTP:
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        if resp.status != 200:
                            return None
                        data = await resp.json(content_type=None)
            else:
                def _fetch():
                    r = _requests_lib.get(url, timeout=8)
                    return r.json() if r.status_code == 200 else None
                data = await asyncio.to_thread(_fetch)
        except Exception as e:
            logger.debug(f"Error consultando Open-Meteo: {e}")
            return None

        if not data:
            return None
        current = data.get("current")
        if not current:
            return None

        descripcion = _WMO_WEATHER_CODES.get(current.get("weather_code"), "condición no especificada")
        texto = (
            f"Temperatura actual: {current.get('temperature_2m')}°C "
            f"(sensación térmica: {current.get('apparent_temperature')}°C)\n"
            f"Condición del cielo: {descripcion}\n"
            f"Humedad relativa: {current.get('relative_humidity_2m')}%\n"
            f"Precipitación: {current.get('precipitation')} mm\n"
            f"Viento: {current.get('wind_speed_10m')} km/h\n"
            f"Coordenadas: {lat}, {lon}"
        )
        return SearchResult(
            title="Clima actual (datos meteorológicos en vivo)",
            url=f"https://open-meteo.com/en/docs?latitude={lat}&longitude={lon}",
            snippet=texto,
            content_type=ContentType.DIRECT_ANSWER,
            # El origen es Open-Meteo, no el córtex de fuentes: por eso el proveedor es
            # WEATHER_API.
            provider=SearchProvider.WEATHER_API,
            extracted_content=texto,
            relevance_score=5.0,
        )

    async def _search_wikipedia(self, page: Page, query: str) -> Optional[SearchResult]:
        encoded = urllib.parse.quote(query)
        wiki_url = f"https://es.wikipedia.org/wiki/{encoded}"
        try:
            await page.goto(wiki_url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
            await page.wait_for_timeout(1500)
            exists = await page.evaluate("""() => {
                const content = document.querySelector('#mw-content-text .mw-parser-output');
                if (!content) return null;
                const paragraphs = content.querySelectorAll('p:not(.mw-empty-elt)');
                let summary = '';
                for (const p of paragraphs) {
                    const text = p.textContent.trim();
                    if (text.length > 50) { summary = text; break; }
                }
                const infobox = content.querySelector('.infobox, .ficha');
                let infoboxData = null;
                if (infobox) {
                    infoboxData = {};
                    infobox.querySelectorAll('tr').forEach(row => {
                        const th = row.querySelector('th, .cabecera');
                        const td = row.querySelector('td');
                        if (th && td) infoboxData[th.textContent.trim()] = td.textContent.trim().substring(0, 200);
                    });
                }
                return {
                    title: document.querySelector('#firstHeading')?.textContent?.trim() || '',
                    summary, infobox: infoboxData,
                    url: window.location.href
                };
            }""")
            if exists and exists.get('summary'):
                return SearchResult(
                    title=f"📚 Wikipedia: {exists.get('title', query)}",
                    url=exists.get('url', wiki_url),
                    snippet=exists['summary'][:1000],
                    content_type=ContentType.DIRECT_ANSWER,
                    provider=SearchProvider.WIKIPEDIA,
                    metadata={'source': 'wikipedia', 'infobox': exists.get('infobox', {}), 'language': 'es'},
                    relevance_score=5.0
                )
        except Exception as e:
            logger.error(f"Error Wikipedia: {e}")
        return None

    async def _search_bing(self, page: Page, query: str) -> List[SearchResult]:
        search_url = f"https://www.bing.com/search?q={urllib.parse.quote_plus(query)}"
        try:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
            await page.wait_for_timeout(500)
            results = await page.evaluate("""() => {
                const results = [];
                const blocks = document.querySelectorAll('li.b_algo');
                blocks.forEach(block => {
                    if (block.querySelector('.b_ans') || block.querySelector('.b_ad')) return;
                    const titleEl = block.querySelector('h2 a');
                    const snippetEl = block.querySelector('.b_caption p, .b_algo_snippet, .b_linefull');
                    if (titleEl && titleEl.href && !titleEl.href.includes('bing.com/videos') && !titleEl.href.includes('bing.com/images')) {
                        results.push({
                            title: titleEl.textContent.trim(),
                            url: titleEl.href,
                            snippet: snippetEl?.textContent?.trim() || 'Sin descripción',
                            content_type: 'organic_result',
                            relevance_score: 1.0
                        });
                    }
                });
                return results.slice(0,8);
            }""")
            return [SearchResult(provider=SearchProvider.BING, **r) for r in results]
        except Exception as e:
            logger.error(f"Error Bing: {e}")
            return []

    async def _search_duckduckgo(self, page: Page, query: str) -> List[SearchResult]:
        # Solo hace scraping de la página. Se llama desde el respaldo de `smart_search`,
        # cuando la API de DuckDuckGo no devuelve nada.
        encoded = urllib.parse.quote(query)
        search_url = f"https://duckduckgo.com/?q={encoded}&ia=web"
        try:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
            await page.wait_for_timeout(3000)
            results = await page.evaluate("""() => {
                const results = [];
                const articles = document.querySelectorAll('article[data-testid="result"]');
                articles.forEach(article => {
                    const titleEl = article.querySelector('h2 a, a[data-testid="result-title-a"]');
                    const snippetEl = article.querySelector('[data-result="snippet"]');
                    const linkEl = titleEl ? (titleEl.closest('a') || titleEl) : null;
                    if (linkEl && linkEl.href) {
                        results.push({
                            title: titleEl ? titleEl.textContent.trim() : '',
                            url: linkEl.href,
                            snippet: snippetEl ? snippetEl.textContent.trim() : '',
                            content_type: 'organic_result',
                            relevance_score: 1.0
                        });
                    }
                });
                if (results.length === 0) {
                    const allLinks = document.querySelectorAll('a[rel="nofollow"]');
                    allLinks.forEach(a => {
                        const h2 = a.querySelector('h2');
                        if (h2 && a.href && !a.href.includes('duckduckgo.com')) {
                            results.push({title: h2.textContent.trim(), url: a.href, snippet: '', content_type: 'organic_result', relevance_score: 0.5});
                        }
                    });
                }
                return results.slice(0,10);
            }""")
            return [SearchResult(provider=SearchProvider.DUCKDUCKGO, **r) for r in results]
        except Exception as e:
            logger.error(f"Error DuckDuckGo: {e}")
            return []

    async def _extract_content_pro(self, url: str, agent_id: int = 1, fresco: bool = False) -> str:
        """Extrae el contenido de una URL con trafilatura, con respaldo del extractor JS manual. Con
        fresco=True no lee la copia en disco, pero la renueva al terminar; lo usan los intents
        volátiles.
        """
        self.metrics["total_extractions"] += 1

        # Resuelve localmente las URL de redirección de Bing y Google para usar la caché correcta.
        if "bing.com/ck" in url:
            url = decrypt_bing_redirect(url)
        elif "google.com/url" in url:
            url = decrypt_google_redirect(url)

        # La caché se mira primero: evita la red y el navegador.
        cached_content = None if fresco else _get_from_atlas_cache(url)
        if cached_content is not None:
            logger.debug(f"[Caché] Contenido reutilizado para: {url[:60]}")
            return cached_content[:self.config.max_content_length]

        parsed_url = urllib.parse.urlparse(url)
        path_lower = parsed_url.path.lower()
        # Aquí, y solo aquí, se decide el lector: por la ruta, o por el tipo de contenido
        # si la lectura rápida descubre que era un archivo.
        extension_doc = _extension_de_documento(path_lower)
        is_doc = bool(extension_doc)
        content_type = ""

        # Lectura sin navegador, primera vía: indica si la URL es página o documento. Un documento
        # no se descarga aquí.
        if not is_doc and _TRAFILATURA_OK and _REQUESTS_OK:
            try:
                texto, content_type = await asyncio.to_thread(
                    _leer_pagina_sin_navegador, url, random.choice(self.config.user_agents)
                )
                if _es_documento(content_type):
                    is_doc = True
                    extension_doc = _extension_de_documento(path_lower, content_type)
                elif texto:
                    logger.debug(f"[Extracción] OK: {url[:60]}")
                    content_res = texto[:self.config.max_content_length]
                    _add_to_atlas_cache(url, "", content_res)
                    return content_res
            except Exception as e:
                logger.debug(f"[Lectura rápida] Se sigue con el navegador: {e}")


        if is_doc:
            playwright_doc_fallback_needed = False
            playwright_fallback_content = None
            
            if _REQUESTS_OK:
                try:
                    logger.info(f"[Document Scrape] Detectado archivo de documento en {url[:60]}. Descargando...")
                    headers_doc = {
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
                        'Accept': 'application/pdf,application/octet-stream,*/*',
                        'Accept-Language': 'es-ES,es;q=0.9,en;q=0.8',
                        'Referer': f"{urllib.parse.urlparse(url).scheme}://{urllib.parse.urlparse(url).netloc}/",
                    }
                    def download_doc():
                        # Intento 1: Cabeceras por defecto (Chrome)
                        try:
                            resp = _requests_lib.get(url, headers=headers_doc, timeout=15, allow_redirects=True)
                            resp.raise_for_status()
                            return resp.content
                        except Exception as first_err:
                            # Intento 2: cabecera de Firefox (algunos sitios bloquean la de
                            # Chrome).
                            try:
                                logger.info(f"[Document Scrape] Intento 1 falló ({first_err}). Reintentando con User-Agent de Firefox...")
                                headers_firefox = headers_doc.copy()
                                headers_firefox['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0'
                                resp = _requests_lib.get(url, headers=headers_firefox, timeout=15, allow_redirects=True)
                                resp.raise_for_status()
                                return resp.content
                            except Exception as second_err:
                                # Intento 3: Cabecera aleatoria
                                try:
                                    logger.info(f"[Document Scrape] Intento 2 falló ({second_err}). Reintentando con User-Agent rotatorio...")
                                    headers_alt = headers_doc.copy()
                                    headers_alt['User-Agent'] = random.choice(self.config.user_agents)
                                    resp = _requests_lib.get(url, headers=headers_alt, timeout=15, allow_redirects=True)
                                    resp.raise_for_status()
                                    return resp.content
                                except Exception as third_err:
                                    # Intento 4: Sin cabeceras
                                    logger.info(f"[Document Scrape] Intento 3 falló ({third_err}). Reintentando sin cabeceras...")
                                    resp = _requests_lib.get(url, timeout=15, allow_redirects=True)
                                    resp.raise_for_status()
                                    return resp.content
                    content_bytes = await asyncio.to_thread(download_doc)
                    doc_text = _leer_documento(content_bytes, extension_doc)

                    if (doc_text and len(doc_text.strip()) > 10
                            and not isinstance(doc_text, _ProblemaDeDocumento)):
                        _add_to_atlas_cache(url, os.path.basename(path_lower) or url, doc_text)
                        return doc_text
                    elif doc_text:
                        # Contenido parcial (p. ej. un PDF sin texto) o aviso de fallo: se prueba
                        # con el navegador y, si no sirve, se devuelve el aviso sin guardarlo.
                        playwright_fallback_content = doc_text
                        playwright_doc_fallback_needed = True
                except Exception as e:
                    status_code = getattr(getattr(e, 'response', None), 'status_code', 0)
                    logger.warning(f"[Document Scrape] requests falló ({status_code or e}). Intentando con Playwright...")
                    playwright_doc_fallback_needed = True
            else:
                playwright_doc_fallback_needed = True
                
            if playwright_doc_fallback_needed:
                if extension_doc == ".pdf":
                    try:
                        logger.info(f"[Document Scrape] Descargando PDF con Playwright: {url[:60]}")
                        idx = (agent_id - 1) % len(self.browser_contexts)
                        context = self.browser_contexts[idx]
                        pw_pdf_page = await context.new_page()
                        try:
                            pdf_bytes_holder = []
                            async def capture_pdf_response(response):
                                if response.url == url and response.status == 200:
                                    try:
                                        body = await response.body()
                                        pdf_bytes_holder.append(body)
                                    except Exception:
                                        pass
                            pw_pdf_page.on("response", capture_pdf_response)
                            await pw_pdf_page.goto(url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
                            
                            if pdf_bytes_holder:
                                doc_text = _leer_documento(pdf_bytes_holder[0], extension_doc)
                                if isinstance(doc_text, _ProblemaDeDocumento):
                                    # Si el navegador recibió HTML en vez del PDF, ese contenido
                                    # solo sirve de reserva si la descarga no dio texto.
                                    playwright_fallback_content = playwright_fallback_content or doc_text
                                elif doc_text and len(doc_text.strip()) > 10:
                                    _add_to_atlas_cache(url, os.path.basename(path_lower) or url, doc_text)
                                    return doc_text
                            
                            pw_rendered_text = await pw_pdf_page.evaluate(
                                "document.body ? document.body.innerText : ''"
                            )
                            if pw_rendered_text and len(pw_rendered_text.strip()) > 20:
                                doc_result = f"## Contenido Extraído (PDF via Playwright)\n\n{pw_rendered_text[:8000]}"
                                _add_to_atlas_cache(url, os.path.basename(path_lower) or url, doc_result)
                                return doc_result
                        finally:
                            await pw_pdf_page.close()
                    except Exception as e:
                        logger.error(f"[Error Document Scrape] Falló el procesamiento del documento: {e}")
                else:
                    # Archivos docx o xlsx
                    try:
                        logger.info(f"[Document Scrape] Intentando descargar archivo docx/xlsx con Playwright: {url[:60]}")
                        idx = (agent_id - 1) % len(self.browser_contexts)
                        context = self.browser_contexts[idx]
                        pw_doc_page = await context.new_page()
                        try:
                            async with pw_doc_page.expect_download(timeout=8000) as download_info:
                                try:
                                    await pw_doc_page.goto(url, wait_until="commit", timeout=12000)
                                except Exception as goto_err:
                                    # ERR_ABORTED es normal cuando la navegación pasa a ser una
                                    # descarga.
                                    if "ERR_ABORTED" not in str(goto_err) and "download" not in str(goto_err).lower():
                                        logger.debug(f"[Document Scrape] goto arrojó error no relacionado con descarga: {goto_err}")
                            download = await download_info.value
                            temp_dir = tempfile.gettempdir()
                            temp_filename = f"pw_download_{int(time.time())}_{random.randint(1000,9999)}{os.path.splitext(path_lower)[1]}"
                            temp_filepath = os.path.join(temp_dir, temp_filename)
                            await download.save_as(temp_filepath)
                            
                            with open(temp_filepath, "rb") as f:
                                file_bytes = f.read()
                            
                            try:
                                os.remove(temp_filepath)
                            except:
                                pass
                                
                            doc_text = _leer_documento(file_bytes, extension_doc)

                            if doc_text and len(doc_text.strip()) > 10:
                                _add_to_atlas_cache(url, os.path.basename(path_lower) or url, doc_text)
                                return doc_text
                        except Exception as dl_err:
                            logger.warning(f"[Document Scrape] La descarga directa falló o expiró ({dl_err}). Verificando si cargó HTML...")
                            try:
                                html_content = await pw_doc_page.content()
                                # Detecta el muro con _is_bot_wall; buscar palabras sueltas como
                                # "cloudflare" o "blocked" da falsos positivos.
                                if _is_bot_wall(html_content):
                                    playwright_fallback_content = f"[Bot-Wall: página bloqueada por anti-bot en {url}]"
                                    logger.warning(f"🛡️ [Bot-Wall] Bloqueado por anti-bot en descarga: {url}")
                                else:
                                    text_val = await pw_doc_page.evaluate("document.body ? document.body.innerText : ''")
                                    if text_val and len(text_val.strip()) > 10:
                                        playwright_fallback_content = text_val
                            except Exception as page_err:
                                logger.debug(f"No se pudo leer el contenido de la página: {page_err}")
                            raise dl_err
                        finally:
                            await pw_doc_page.close()
                    except Exception as e:
                        logger.error(f"[Error Document Scrape] Falló la descarga de docx/xlsx con Playwright: {e}")
                        
            if playwright_fallback_content:
                _add_to_atlas_cache(url, os.path.basename(path_lower) or url, playwright_fallback_content)
                return playwright_fallback_content
                
        # Transcripción de vídeos de YouTube.
        if "youtube.com" in url or "youtu.be" in url:
            video_id = extract_youtube_video_id(url)
            if video_id:
                logger.info(f"[YouTube Scrape] Detectado video de YouTube. ID: {video_id}")
                title = "YouTube Video"
                author = "Canal"
                try:
                    def get_oembed():
                        oembed_url = f"https://www.youtube.com/oembed?url={urllib.parse.quote(url)}&format=json"
                        resp = _requests_lib.get(oembed_url, timeout=5)
                        if resp.status_code == 200:
                            return resp.json()
                        return None
                    oembed_data = await asyncio.to_thread(get_oembed)
                    if oembed_data:
                        title = oembed_data.get("title", "Sin Título")
                        author = oembed_data.get("author_name", "Canal Desconocido")
                except Exception:
                    pass
                
                transcript = await asyncio.to_thread(get_youtube_transcript, video_id)
                markdown_sections = [
                    f"# {title}\n",
                    f"**Canal:** {author}",
                    f"**URL del Video:** {url}\n"
                ]
                if transcript:
                    markdown_sections.append("## Transcripción\n")
                    markdown_sections.append(transcript)
                else:
                    markdown_sections.append("*[Nota: No se pudo extraer la transcripción automática del video]*")
                
                full_text = "\n".join(markdown_sections)
                _add_to_atlas_cache(url, title, full_text)
                return full_text

        # Con navegador: solo si la lectura rápida no resolvió la página.
        if not self.browser_contexts:
            return f"[Aviso: contenido no legible en modo HTTP sin navegador para {url}]"
        idx = (agent_id - 1) % len(self.browser_contexts)
        context = self.browser_contexts[idx]
        page = await context.new_page()
        page.set_default_navigation_timeout(self.config.page_timeout)
        page.set_default_timeout(self.config.page_timeout)
        async def block_resources(route):
            req_url = route.request.url
            if route.request.resource_type in ["image", "media", "font"] or should_block_url(req_url):
                await route.abort()
            else:
                await route.continue_()
        await page.route("**/*", block_resources)

        _JS_EXTRACT = (
            "(function() {"
            "  try {"
            "    var killSels = ['nav','footer','header','script','style','iframe','.ads','.advertisement','.popup','aside','form','.cookie-banner','.social-share','.comments','.sidebar','.menu','.modal','.ad-container'];"
            "    for (var ki=0; ki<killSels.length; ki++) {"
            "      var nodes = document.querySelectorAll(killSels[ki]);"
            "      for (var ni=0; ni<nodes.length; ni++) { nodes[ni].remove(); }"
            "    }"
            "    var candidates = ['article', 'main', '.content', '.post-body', '.article-body', '#content-main', 'section'];"
            "    var main = null;"
            "    for (var ci=0; ci<candidates.length; ci++) {"
            "       var el = document.querySelector(candidates[ci]);"
            "       if (el && el.innerText.length > 500) { main = el; break; }"
            "    }"
            "    if (!main) main = document.body;"
            "    var out = [];"
            "    if (main) {"
            "      var elems = main.querySelectorAll('h1,h2,h3,h4,p,li,blockquote,table');"
            "      for (var ei=0; ei<elems.length; ei++) {"
            "        var el = elems[ei];"
            "        var txt = el.textContent ? el.textContent.trim() : '';"
            "        if (!txt || txt.length < 20) continue;"
            "        var tag = el.tagName.toLowerCase();"
            "        if (tag==='h1'||tag==='h2'||tag==='h3'||tag==='h4') {"
            "          var lvl = parseInt(tag[1]);"
            "          var hashes = '';"
            "          for (var hi=0; hi<lvl; hi++) hashes += '#';"
            "          out.push(hashes + ' ' + txt);"
            "        } else if (tag==='blockquote') {"
            "          out.push('> ' + txt);"
            "        } else if (tag==='table') {"
            "          out.push('[TABLA: ' + txt.substring(0,200) + '...]');"
            "        } else {"
            "          out.push(txt);"
            "        }"
            "        if (out.length >= 50) break;"
            "      }"
            "    }"
            "    return out.join('\\n\\n');"
            "  } catch(e) { return '[Error JS: ' + e.message + ']'; }"
            "})()"
        )

        try:
            if "bing.com/ck" in url or "google.com/url" in url:
                resolved = await self._resolve_url(url, page)
                if resolved != url:
                    url = resolved

            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
            except Exception as goto_err:
                logger.warning(f"⚠️ Carga incompleta o timeout en {url[:60]}: {goto_err}. Intentando procesar contenido parcial...")

            # Si page.content() falla durante una re-navegación, espera 1 s.
            try:
                html_content = await page.content()
            except Exception as content_err:
                logger.debug(f"Aviso page.content falló: {content_err}. Esperando a que termine la navegación...")
                await asyncio.sleep(1)
                try:
                    html_content = await page.content()
                except Exception as second_content_err:
                    html_content = f"<html><body>Error de navegación: {second_content_err}</body></html>"
            if _is_bot_wall(html_content):
                logger.warning(f"🛡️ [Bot-Wall] Bloqueado por anti-bot: {url[:60]}")
                err_msg = f"[Bot-Wall: página bloqueada por anti-bot en {url[:80]}]"
                return err_msg

            # Trafilatura corre en un hilo aparte para no bloquear el bucle con páginas grandes.
            if _TRAFILATURA_OK:
                try:
                    cleaned = await asyncio.to_thread(_texto_util_de_html, html_content, url)
                    if cleaned:
                        logger.info(f"✅ [Trafilatura+PW] Extracción exitosa: {url[:60]}")
                        content_res = cleaned[:self.config.max_content_length]
                        title = ""
                        try:
                            title = await page.title()
                        except: pass
                        _add_to_atlas_cache(url, title, content_res)
                        return content_res
                except Exception as e:
                    logger.debug(f"[Trafilatura+PW] Error, usando JS extractor: {e}")

            # Fallback: extractor JS manual (para SPAs y contenido muy dinámico)
            for _ in range(3):
                content = await page.evaluate(_JS_EXTRACT)
                # Mira el texto visible con _is_bot_wall; buscar "cloudflare" a secas da falsos
                # positivos.
                is_challenge = _is_bot_wall(None, texto_visible=content)
                if is_challenge:
                    logger.info(f"⏳ [SEGURIDAD] Reto detectado en {url}. Esperando...")
                    await page.wait_for_timeout(5000)
                    continue
                else:
                    break

            content_res = _clean_markdown(content or "")[:self.config.max_content_length]
            title = ""
            try:
                title = await page.title()
            except: pass
            # Si el reto sigue tras los reintentos, no se cachea. Una página con cuerpo sí se
            # cachea aunque nombre a Cloudflare.
            if _contenido_sirve(content_res) or not is_challenge:
                _add_to_atlas_cache(url, title, content_res)
            return content_res
        except Exception as e:
            logger.error(f"Error extrayendo {url}: {e}")
            err_msg = f"[Error de extraccion: {str(e)[:200]}]"
            return err_msg
        finally:
            await page.close()

    async def _resolve_url(self, url: str, page: Page) -> str:
        if "bing.com/ck" in url:
            decrypted = decrypt_bing_redirect(url)
            if decrypted != url:
                return decrypted
        if "google.com/url" in url:
            decrypted = decrypt_google_redirect(url)
            if decrypted != url:
                return decrypted

        try:
            import requests as _req
            ua = random.choice(self.config.user_agents)
            def _do_resolve():
                try:
                    resp = _req.head(
                        url,
                        headers={'User-Agent': ua},
                        timeout=2.0,
                        allow_redirects=True
                    )
                    return resp.url
                except Exception:
                    try:
                        resp = _req.get(
                            url,
                            headers={'User-Agent': ua},
                            timeout=2.0,
                            allow_redirects=True
                        )
                        return resp.url
                    except Exception:
                        return url
            resolved = await asyncio.to_thread(_do_resolve)
            if resolved and resolved != url:
                if "bing.com/ck" in resolved:
                    resolved = decrypt_bing_redirect(resolved)
                elif "google.com/url" in resolved:
                    resolved = decrypt_google_redirect(resolved)
                return resolved
        except Exception as e:
            logger.debug(f"Error resolving URL: {e}")
        return url

    async def local_map(self, url: str, limit: int = 15, search: Optional[str] = None) -> List[str]:
        """Descubre URLs del mismo dominio principal y aplica los filtros."""
        logger.info(f"[Modo Local - Map] Descubriendo URLs en: {url} (Búsqueda: {search})...")

        # Dict y no set: el orden del DOM importa, y un set de cadenas cambia en cada arranque
        # (PYTHONHASHSEED). CRAWL solo sigue las primeras `limit` URLs.
        def _quick_map():
            found = {}
            try:
                ua = random.choice(self.config.user_agents)
                # Usa la sesión compartida _sesion_http; sin sesión devuelve [].
                sesion = _sesion_http()
                if sesion is None:
                    return []
                resp = sesion.get(url, headers={'User-Agent': ua}, timeout=5)
                if resp.status_code == 200:
                    soup = BeautifulSoup(resp.text, 'html.parser')
                    parsed_base = urllib.parse.urlparse(url)
                    base_domain = parsed_base.netloc.lower()
                    for a in soup.find_all('a', href=True):
                        href = a['href']
                        abs_url = urllib.parse.urljoin(url, href)
                        parsed_abs = urllib.parse.urlparse(abs_url)
                        if parsed_abs.netloc.lower() == base_domain:
                            clean_url = f"{parsed_abs.scheme}://{parsed_abs.netloc}{parsed_abs.path}"
                            if not search or search.lower() in clean_url.lower():
                                found[clean_url] = None
                                if len(found) >= limit:
                                    break
            except Exception as e_mapa:
                # Los errores de la vía rápida van a debug; nunca con pass.
                logger.debug(f"[local_map] La vía rápida no pudo leer {url[:60]}: {e_mapa}")
            return list(found.keys())

        quick_urls = await asyncio.to_thread(_quick_map)
        if quick_urls:
            return quick_urls

        # Sin enlaces (p. ej. en una SPA), usa una página del pool de navegadores.
        if self.browser_contexts:
            context = random.choice(self.browser_contexts)
            page = await context.new_page()
            urls = {}  # dict y no set: conserva el orden del DOM entre arranques
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=self.config.page_timeout)
                hrefs = await page.evaluate("() => Array.from(document.querySelectorAll('a')).map(a => a.href)")
                parsed_base = urllib.parse.urlparse(url)
                base_domain = parsed_base.netloc.lower()
                for href in hrefs:
                    if href:
                        abs_url = urllib.parse.urljoin(url, href)
                        parsed_abs = urllib.parse.urlparse(abs_url)
                        if parsed_abs.netloc.lower() == base_domain:
                            clean_url = f"{parsed_abs.scheme}://{parsed_abs.netloc}{parsed_abs.path}"
                            if not search or search.lower() in clean_url.lower():
                                urls[clean_url] = None
                                if len(urls) >= limit:
                                    break
            except Exception as e:
                logger.debug(f"[local_map Playwright] Error: {e}")
            finally:
                await page.close()

            return list(urls.keys())

        return []

    async def _handle_cookie_consent(self, page: Page):
        selectors = [
            'button:has-text("Aceptar todo")', 'button:has-text("Aceptar")',
            'button:has-text("Accept all")', 'button:has-text("I agree")',
            '[aria-label="Aceptar todo"]', '#L2AGLb', '.fc-cta-consent'
        ]
        for sel in selectors:
            try:
                btn = await page.query_selector(sel)
                if btn:
                    await btn.click()
                    await page.wait_for_timeout(500)
                    logger.debug(f"Cookie consent: {sel}")
                    return
            except: continue

    # Métricas y apagado
    async def get_analytics(self) -> Dict:
        return {
            "metrics": self.metrics,
            "cache": self.cache.get_stats(),
            "browser_pool": {
                "active_contexts": len(self.browser_contexts),
                "session_dir": self.session_dir
            },
            "config": {
                "max_concurrent": self.config.max_concurrent_pages,
                "timeout_ms": self.config.page_timeout,
                "cache_ttl_hours": self.cache.ttl / 3600
            }
        }

    async def shutdown(self):
        logger.info("🛑 Iniciando shutdown ordenado...")
        await self._close_all_contexts()
        if hasattr(self, "browser") and self.browser:
            try:
                await self.browser.close()
            except:
                pass
            self.browser = None
        if self.pw:
            try:
                await self.pw.stop()
            except:
                pass
            self.pw = None
        # Cierra también el pool de conexiones HTTP; si no, quedan abiertas tras el apagado.
        global _SESION_HTTP
        if _SESION_HTTP is not None:
            try:
                _SESION_HTTP.close()
            except Exception:
                pass
            _SESION_HTTP = None
        logger.info("✅ Atlas Nexus Pro detenido correctamente")

class ReportFormatter:
    @staticmethod
    def format_markdown(results: List[SearchResult], query: str) -> str:
        report = [
            f"# 🛰️ ATLAS NEXUS PRO - REPORTE DE INTELIGENCIA",
            f"*Generado: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*",
            f"\n**🔍 Consulta:** {query}",
            f"\n**📊 Resultados:** {len(results)} elementos\n",
            "=" * 80
        ]
        icons = {
            ContentType.DIRECT_ANSWER: "⚡", ContentType.KNOWLEDGE_GRAPH: "🧠",
            ContentType.MAPS_RESULT: "📍", ContentType.ORGANIC_RESULT: "🔗",
            ContentType.PRICE_COMPARISON: "💰"
        }
        for i, result in enumerate(results, 1):
            c_type_val = result.content_type.value if hasattr(result.content_type, 'value') else str(result.content_type)
            
            icon = "📄"
            for k, v in icons.items():
                if k == result.content_type or k.value == c_type_val:
                    icon = v
                    break
                    
            report.append(f"\n### {icon} [{i}] {result.title}")
            report.append(f"**URL:** {result.url}")
            report.append(f"**Tipo:** {c_type_val} | **Relevancia:** {result.relevance_score:.2f}")
            if result.snippet:
                report.append(f"\n> {result.snippet}")
            if result.extracted_content:
                report.append(f"\n**📄 Contenido Extraído:**\n{result.extracted_content[:1000]}...")
            if result.metadata:
                cleaned = {k:v for k,v in result.metadata.items() if k != 'map_embed_url'}
                if cleaned:
                    report.append(f"\n**ℹ️ Metadatos:** ```json\n{json.dumps(cleaned, indent=2, ensure_ascii=False)}\n```")
            report.append("\n" + "-" * 60)
        return "\n".join(report)

    @staticmethod
    def format_json(results: List[SearchResult]) -> str:
        """Serializa los enums por su `.value` (p. ej. "maps_result"), no por su `repr`: quien
        reconstruye necesita ese valor.
        """
        def _serializar(r: SearchResult) -> dict:
            d = asdict(r)
            d["content_type"] = getattr(r.content_type, "value", str(r.content_type))
            d["provider"] = getattr(r.provider, "value", str(r.provider))
            return d
        return json.dumps([_serializar(r) for r in results], indent=2, default=str, ensure_ascii=False)

engine = AtlasNexusPro()
source_cortex = SearchCortex()


async def _resolver_geoespacial(query: str, user_lat: float = None, user_lon: float = None, etapa=None):
    """Resuelve una consulta geográfica por vía directa. Devuelve (resultados, origen), o ([], None)
    sin resultados. El tipo lo clasifica el modelo. Las coordenadas van en parámetros de API o de
    URL, nunca en texto.
    """
    def avisar(texto: str) -> None:
        if etapa:
            etapa(texto)

    hay_coords = user_lat is not None
    geo = await engine._classify_geo_mode(query, ubicacion_conocida=hay_coords)

    if geo["modo"] == "clima" and hay_coords:
        avisar("consultando datos meteorológicos en vivo")
        clima = await engine._get_weather_direct(user_lat, user_lon)
        return ([clima], "weather_api") if clima else ([], None)

    if not engine.browser_contexts:
        try:
            await engine.initialize_browser_pool()
        except Exception:
            pass
    if not engine.browser_contexts:
        return ([], None)
    map_page = await random.choice(engine.browser_contexts).new_page()
    try:
        if geo["modo"] == "ruta":
            avisar("trazando la ruta en Google Maps")
            origen, destino = geo["origen"], geo["destino"]
            if hay_coords:
                # El origen es la posición real del usuario, no el texto que escribió el sub-agente
                # de búsqueda.
                origen = f"{user_lat},{user_lon}"
                # Maps no traza rutas a un destino genérico: primero busca el lugar concreto cerca
                # de la posición real y traza la ruta a él.
                lugares = await engine._search_google_maps(map_page, destino, lat=user_lat, lon=user_lon)
                if lugares:
                    coords_destino = (lugares[0].metadata or {}).get("location", {}).get("coordinates")
                    if coords_destino and coords_destino != "No disponible":
                        destino = coords_destino.replace(" ", "")
                    elif lugares[0].title:
                        destino = lugares[0].title
                    logger.info(f"🗺️ [MAPS] Destino '{geo['destino']}' resuelto a: {destino}")
            rutas = await engine._search_google_directions(map_page, origen, destino)
            return (rutas, "maps_ruta") if rutas else ([], None)

        if hay_coords:
            # Busca solo el término limpio ("comidas rapidas"), nunca la frase completa.
            termino = geo.get("busqueda") or _COORD_PATTERN.sub("", query).strip()
            criterio = geo.get("criterio") or _CRITERIO_POR_DEFECTO
            avisar(f"buscando '{termino}' en Google Maps desde tu ubicación")
            lugares = await _buscar_lugares_medidos(map_page, termino, user_lat, user_lon, criterio)

            # Google sirve a veces una página sin el enlace de cada lugar, sin coordenadas ni
            # distancias. Se reintenta una vez en otro contexto.
            if lugares and not any(
                (r.metadata or {}).get("distancia_km") is not None for r in lugares
            ):
                logger.info("🗺️ [MAPS] La página vino sin los enlaces de los lugares "
                            "(sin coordenadas, no hay distancias); se reintenta una vez.")
                otra_pagina = await random.choice(engine.browser_contexts).new_page()
                try:
                    reintento = await _buscar_lugares_medidos(
                        otra_pagina, termino, user_lat, user_lon, criterio)
                finally:
                    await otra_pagina.close()
                if any((r.metadata or {}).get("distancia_km") is not None for r in reintento):
                    lugares = reintento
                else:
                    logger.info("🗺️ [MAPS] El reintento tampoco trajo coordenadas: "
                                "se responde con los lugares, pero sin distancias.")
        else:
            # Sin posición del usuario no hay distancias: se respeta el orden de Maps
            # y se recorta igual.
            lugares = (await engine._search_google_maps(map_page, query))[:_MAPS_MAX_LUGARES]
        return (lugares, "maps_lugar") if lugares else ([], None)
    finally:
        await map_page.close()


async def _buscar_lugares_medidos(page: Page, termino: str, user_lat: float, user_lon: float,
                                  criterio: str) -> List[SearchResult]:
    """Busca lugares centrados en la posición del usuario, ya medidos y ordenados."""
    lugares = await engine._search_google_maps(page, termino, lat=user_lat, lon=user_lon)
    return _ordenar_lugares(lugares, user_lat, user_lon, criterio)


def _ordenar_lugares(lugares: List[SearchResult], user_lat: float, user_lon: float,
                     criterio: str = _CRITERIO_POR_DEFECTO) -> List[SearchResult]:
    """Mide cada lugar (distancia y calificación), lo ordena según `criterio` y marca el primero
    como ganador. Cada lugar lleva su puesto escrito, para que quien redacte no lo deduzca.
    """
    medidos = []
    for r in lugares:
        datos = (r.metadata or {}).get("location", {})
        try:
            plat, plon = [float(c) for c in str(datos.get("coordinates")).split(",")]
        except (ValueError, AttributeError):
            continue
        medidos.append((_distancia_km(user_lat, user_lon, plat, plon),
                        datos.get("rating") or 0.0, r))

    if not medidos:
        return lugares[:_MAPS_MAX_LUGARES]

    # Con criterio "calificacion", la distancia solo desempata entre lugares con la
    # misma calificacion.
    if criterio == "calificacion":
        medidos.sort(key=lambda m: (-m[1], m[0]))
    else:
        medidos.sort(key=lambda m: m[0])

    titulo_ganador, plantilla_puesto = _CRITERIOS_LUGAR[criterio]
    for puesto, (km, _rating, r) in enumerate(medidos[:_MAPS_MAX_LUGARES], 1):
        r.metadata["distancia_km"] = round(km, 2)
        r.metadata["puesto"] = puesto
        r.metadata["criterio"] = criterio
        r.metadata["es_el_mejor"] = puesto == 1
        sello = f"⭐ {titulo_ganador}" if puesto == 1 else plantilla_puesto.format(n=puesto)
        r.snippet = f"{r.snippet} | A {km:.2f} km en línea recta de tu ubicación ({sello})"

    sin_medir = [r for r in lugares if "distancia_km" not in (r.metadata or {})]
    return ([m[2] for m in medidos] + sin_medir)[:_MAPS_MAX_LUGARES]

async def web_search(query: str, format: str = "markdown", summary: bool = True, user_location: dict = None,
                     on_stage=None) -> str:
    """Búsqueda web multi-fuente; devuelve resumen por IA y enlaces. user_location {"lat", "lon"}
    activa las vías geoespaciales y va como dato, nunca en la consulta. on_stage(texto) recibe
    los hitos en vivo.
    """
    def etapa(texto: str) -> None:
        """Anuncia un hito a quien llama. Un fallo de la interfaz no debe tumbar la busqueda."""
        if on_stage:
            try:
                on_stage(texto)
            except Exception:
                pass
    # Clave de caché: consulta, formato, resumen y ubicación a 3 decimales (unos 110 m).
    # Un resultado vacío no se cachea: suele ser bloqueo transitorio.
    _donde = None
    if user_location and user_location.get("lat") is not None and user_location.get("lon") is not None:
        _donde = [round(float(user_location["lat"]), 3), round(float(user_location["lon"]), 3)]
    tool_cache_key = {"tool": "web_search", "query": query, "format": format, "summary": summary,
                      "ubicacion": _donde}
    guardado = engine.cache.get(tool_cache_key)
    if guardado is not None:
        cached_output, via_guardada, intencion_guardada = guardado
        logger.info(f"🎯 [CACHE] Respuesta servida sin rebuscar para: '{query[:50]}...'")
        # Un acierto de caché también fija el estado de la búsqueda; si no, leería el de la
        # anterior. El cortex no aprende de él (id None).
        engine.ultima_via = via_guardada
        engine.ultima_intencion = intencion_guardada
        engine.ultimo_cortex_id = None
        engine.ultimos_candidatos = []
        return cached_output

    etapa("analizando la consulta")
    api = NvidiaAPI.compartido("fast_search")

    # Una sola llamada decide la ruta: tipo, número de fuentes y página conocida del cortex. La
    # página se aplica tras las vías exactas.
    ruta = await source_cortex.decidir_ruta(query, api)
    primary_intent = ruta["primary_intent"]
    intent = {k: ruta[k] for k in
              ("primary_intent", "recommended_agents", "is_data_intensive", "needs_wikipedia", "needs_maps")}
    cortex_hit = ruta["source"]

    results_web: List[SearchResult] = []
    used_source = None

    # Orden: vías exactas (clima, Maps, Wikipedia), después cortex y al final la búsqueda completa.
    # Lo aprendido no pisa lo que se sabe con certeza.

    # Coordenadas por `user_location`, no en el texto: el sub-agente reformula la consulta y una
    # coma pasa a espacio. El regex es solo respaldo.
    user_lat = user_lon = None
    if user_location and user_location.get("lat") is not None and user_location.get("lon") is not None:
        user_lat, user_lon = float(user_location["lat"]), float(user_location["lon"])
    else:
        _m = _COORD_PATTERN.search(query)
        if _m:
            user_lat, user_lon = float(_m.group(1)), float(_m.group(2))
    hay_coords = user_lat is not None

    if hay_coords or primary_intent == "MAPS":
        try:
            results_web, used_source = await _resolver_geoespacial(query, user_lat, user_lon, etapa)
            if not results_web:
                # Si el atajo geoespacial no devuelve lugares, se sigue con la búsqueda completa,
                # sin distancias. Debe avisarse: no se degrada en silencio.
                logger.info(
                    "🗺️ [MAPS] El atajo geoespacial no devolvió lugares; se sigue "
                    "con la búsqueda completa (sin distancias desde tu ubicación)."
                )
        except Exception as e_geo:
            # Si el atajo falla, se usa la busqueda completa: un error del atajo nunca
            # tumba la consulta.
            logger.warning(f"⚠️ Atajo geoespacial falló ({e_geo}); se usa la búsqueda completa.")
            results_web, used_source = [], None

    # Intención `WIKI`: Wikipedia directo, sin scraping de 3 proveedores.
    if not results_web and primary_intent == "WIKI":
        etapa("consultando Wikipedia")
        if not engine.browser_contexts:
            try:
                await engine.initialize_browser_pool()
            except Exception:
                pass
        if engine.browser_contexts:
            wiki_page = await random.choice(engine.browser_contexts).new_page()
            try:
                wiki_direct = await engine._search_wikipedia(wiki_page, query)
            finally:
                await wiki_page.close()
            if wiki_direct and len(wiki_direct.snippet) > 80:
                results_web = [wiki_direct]
                used_source = "wikipedia"

    # Solo se reutiliza la página del cortex, no el dato: se raspa en vivo (`fresco=True`). Se
    # aplica si ninguna vía exacta respondió.
    if results_web:
        cortex_hit = None
    if cortex_hit:
        if not engine.browser_contexts:
            try:
                await engine.initialize_browser_pool()
            except Exception:
                pass

        domain = cortex_hit.get("domain") or urllib.parse.urlparse(cortex_hit["url"]).netloc
        etapa(f"usando una fuente que ya conocía: {domain}")

        async def _contenido_util(url: str):
            """El contenido de esa página, o None si no sirve para responder."""
            # Siempre con `fresco=True`: no debe servir la copia en disco. No depende de la
            # etiqueta de intención, que cambia entre frases parecidas.
            texto = await engine._extract_content_pro(url, fresco=True)
            return texto if _contenido_sirve(texto) else None

        target_url = cortex_hit["url"]
        cortex_content = await _contenido_util(target_url)

        # Si la página conocida no responde, se busca otra del mismo dominio. Adivinar el patrón de
        # las URL es frágil: solo se busca cuando hace falta.
        if cortex_content is None:
            try:
                scoped = await engine._search_duckduckgo_api_direct(f"site:{domain} {query}")
                otra_url = next((r.url for r in scoped if domain in r.url and r.url != target_url), None)
            except Exception as e:
                logger.debug(f"Error resolviendo URL dentro del dominio del córtex: {e}")
                otra_url = None
            if otra_url:
                # El motor lee la página; el córtex solo la señala.
                logger.info(f"⚙️ [BÚSQUEDA] La página que señaló el córtex no respondió; probando otra de {domain}.")
                target_url = otra_url
                cortex_content = await _contenido_util(target_url)

        if cortex_content:
            # Título: encabezado de la página o dominio.
            # La descripción del córtex no sirve: sonaría a nota interna.
            _primera = (cortex_content.lstrip().splitlines() or [""])[0].strip()
            titulo_pagina = _primera.lstrip("# ").strip() if _primera.startswith("#") else domain

            results_web = [SearchResult(
                title=titulo_pagina[:120] or domain,
                url=target_url,
                snippet=cortex_content[:300],
                content_type=ContentType.ORGANIC_RESULT,
                provider=SearchProvider.SOURCE_CORTEX,
                extracted_content=cortex_content,
                relevance_score=3.0,
            )]
            used_source = "cortex"
            source_cortex.record_hit(cortex_hit["id"])
            logger.info(f"⚙️ [BÚSQUEDA] Leyendo la página que señaló el córtex: {target_url}")
        else:
            source_cortex.record_failure(cortex_hit["id"])

    if not results_web:
        etapa("buscando en varios proveedores y extrayendo contenido")
        results_web = await engine.smart_search(query, extract_content=True, intent=intent)
        used_source = "full"

    # El cierre legible lo emite browser/search/search_module.py, que conoce el tiempo total. Aquí
    # solo queda la traza para depurar.
    logger.debug(f"[FUENTE] '{query[:40]}...' resuelta vía: {used_source}")

    engine.ultima_via = used_source

    # Fija siempre los tres campos, también vacíos: si no, una búsqueda de mapas heredaría los
    # candidatos de la anterior.
    engine.ultima_intencion = primary_intent
    # El id de la ficha se guarda solo si la respuesta salió de ella.
    # Si no, queda en None: el cliente registra la página que sí respondió.
    engine.ultimo_cortex_id = cortex_hit["id"] if used_source == "cortex" else None
    engine.ultimos_candidatos = [
        (r.url, r.extracted_content) for r in results_web[:3]
        if r.extracted_content and len(r.extracted_content) > 300
    ] if used_source == "full" else []

    if format == "json":
        output = ReportFormatter.format_json(results_web)
    elif summary:
        direct_source = used_source in ("cortex", "wikipedia", "maps_lugar", "maps_ruta", "weather_api")
        output = await engine.generate_search_summary(query, results_web, direct_source=direct_source)
    else:
        output = ReportFormatter.format_markdown(results_web, query)

    # Las intenciones volátiles no se cachean. La lista está en `_VOLATILE_INTENTS`: `smart_search`
    # y la lectura del disco deben usar la misma.
    if results_web and primary_intent not in _VOLATILE_INTENTS:
        # La fuente va en la caché: un acierto no debe heredar la de la búsqueda anterior.
        engine.cache.set(tool_cache_key, (output, used_source, primary_intent))
    return output

# La extracción usa siempre el modo lector; no se acepta `only_main_content`.
async def web_scrape(url: str, remove_base_64: bool = True) -> str:
    """Extrae a Markdown una página web, PDF, Word, Excel o video de YouTube."""
    if not engine.browser_contexts:
        try:
            await engine.initialize_browser_pool()
        except Exception:
            pass
    content = await engine._extract_content_pro(url)
    # Solo se cortó si el texto mide exactamente `max_content_length`. Los documentos salen
    # enteros: por eso se compara con == y no con >=.
    recortado = isinstance(content, str) and len(content) == engine.config.max_content_length
    if remove_base_64:
        content = remove_base64_images(content)
    content = content.strip()
    if recortado:
        content += "\n\n*[Contenido truncado]*"

    # Anexa las otras páginas del sitio (el modo lector descarta los menús). `local_map` tiene tope
    # propio de 6 s para no retrasar la extracción.
    try:
        parsed = urllib.parse.urlparse(url)
        # Documentos: no se anexan enlaces. Extensiones como en la vía de documentos.
        if not _extension_de_documento(parsed.path):
            enlaces = await asyncio.wait_for(engine.local_map(url, limit=40), timeout=6.0)
            propia = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
            enlaces = [u for u in enlaces if u.rstrip("/") != propia]
            if len(enlaces) >= 3:
                content += (
                    "\n\n---\n📎 Otras páginas de este mismo sitio (no incluidas arriba; "
                    "si la misión pide el catálogo o el detalle COMPLETO del sitio y no solo "
                    "esta página, sigue las que hagan falta con SCRAPE o BATCH_SCRAPE):\n"
                    + "\n".join(f"- {u}" for u in enlaces)
                )
    except Exception:
        pass  # Extra: un fallo aquí no tira la extracción principal.

    return content

async def web_crawl(url: str, limit: int = 5) -> str:
    """Lee las primeras `limit` subpáginas enlazadas desde una URL y lista el resto sin leerlas. No
    es recursivo.
    """
    if not engine.browser_contexts:
        try:
            await engine.initialize_browser_pool()
        except Exception:
            pass

    # `local_map` devuelve los enlaces en orden de HTML, no por relevancia. Descubre hasta 40; los
    # que no se rastrean se anexan para BATCH_SCRAPE.
    descubrimiento = max(limit, 40)
    todas_las_encontradas = await engine.local_map(url, limit=descubrimiento)
    mapped_urls = todas_las_encontradas[:limit]
    sin_rastrear = todas_las_encontradas[limit:]

    output = [
        f"# Rastreo Local de Nexus Pro (Crawl)",
        f"URL Base: {url}",
        f"Límite de páginas: {limit}",
        f"Páginas descubiertas y rastreadas: {len(mapped_urls)}",
        "\n" + "="*80 + "\n"
    ]

    scrape_tasks = []
    for sub_url in mapped_urls:
        scrape_tasks.append(engine._extract_content_pro(sub_url))

    scrape_results = await asyncio.gather(*scrape_tasks, return_exceptions=True)

    for idx, (sub_url, content) in enumerate(zip(mapped_urls, scrape_results), 1):
        output.append(f"## [{idx}] URL: {sub_url}\n")
        if isinstance(content, Exception):
            output.append(f"*Error al extraer: {content}*")
        # Los avisos de fallo (`[Error`, `[Bot-Wall: ...`, `[Aviso: ...`) cuentan como error,
        # no como contenido.
        elif content and not _es_aviso_de_fallo(content):
            output.append(content[:3000] + ("\n\n*[Contenido truncado]*" if len(content) > 3000 else ""))
        else:
            output.append(f"*Error al extraer o contenido insuficiente*")
        output.append("\n" + "="*80 + "\n")

    if sin_rastrear:
        output.append(
            "📎 Otras páginas de este mismo sitio, encontradas pero NO rastreadas arriba "
            "(si la misión pide el catálogo o el detalle COMPLETO y esto no basta, "
            "pide las que hagan falta con BATCH_SCRAPE):\n"
            + "\n".join(f"- {u}" for u in sin_rastrear)
        )

    return "\n".join(output)

async def web_map(url: str, search: Optional[str] = None) -> str:
    """Lista los enlaces del mismo dominio que aparecen en la página, sin recorrer el sitio. Con
    `search`, filtra por texto en la URL.
    """
    if not engine.browser_contexts:
        try:
            await engine.initialize_browser_pool()
        except Exception:
            pass
    limit = 1000 if search else 100
    mapped = await engine.local_map(url, limit=limit, search=search)
    if search:
        mapped = [u for u in mapped if search.lower() in u.lower()]
        
    output = [
        f"# Mapa de Sitio Local (Nexus Pro Map)",
        f"URL Base: {url}",
        f"Búsqueda/Filtro: {search if search else 'N/A'}",
        f"URLs descubiertas en el dominio principal:",
        "\n" + "\n".join(f"- {u}" for u in mapped)
    ]
    return "\n".join(output)

async def web_batch_scrape(urls: str) -> str:
    """
    Realiza la extracción paralela de un lote de URLs separadas por comas.
    """
    urls_list = [u.strip() for u in urls.split(",") if u.strip()]
    if not urls_list:
        return "❌ Error: No se proporcionaron URLs válidas."
        
    if not engine.browser_contexts:
        try:
            await engine.initialize_browser_pool()
        except Exception:
            pass

    output = [
        f"# Raspado por Lotes Local (Nexus Pro)",
        f"URLs en cola: {len(urls_list)}",
        "\n" + "="*80 + "\n"
    ]
    
    scrape_tasks = [engine._extract_content_pro(u) for u in urls_list]
    scrape_results = await asyncio.gather(*scrape_tasks, return_exceptions=True)
    
    for idx, (url, content) in enumerate(zip(urls_list, scrape_results), 1):
        output.append(f"## [{idx}/{len(urls_list)}] URL: {url}\n")
        if isinstance(content, Exception):
            output.append(f"*Error: {content}*")
        elif content and not _es_aviso_de_fallo(content):  # Un aviso de fallo no cuenta como contenido.
            output.append(content[:2000] + ("\n\n*[Contenido truncado]*" if len(content) > 2000 else ""))
        else:
            output.append(f"*Error al extraer o contenido insuficiente*")
        output.append("\n" + "="*80 + "\n" + "\n")
        
    return "\n".join(output)

async def get_analytics() -> Dict:
    """Obtiene estadísticas y métricas del sistema"""
    return await engine.get_analytics()

# Sin argumentos arranca el servidor MCP (`mcp.run()`).
# Búsqueda por consola: `python browser/search/search_module.py <consulta>`.

__all__ = ["web_search", "get_analytics", "AtlasNexusPro", "web_scrape", "web_crawl", "web_map", "web_batch_scrape"]

if __name__ == "__main__":
    # Logging del servidor MCP: solo si es el punto de entrada, no al importar.
    _stream_handler = logging.StreamHandler(sys.stderr)
    if sys.platform == 'win32':
        _stream_handler.encoding = 'utf-8'
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=[_stream_handler]
    )
    # El servidor MCP se crea solo en este modo, no al importar el módulo.
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP("Atlas Nexus Pro v5.2")
    for _herramienta in (web_search, web_scrape, web_crawl, web_map, web_batch_scrape, get_analytics):
        mcp.tool()(_herramienta)
    try:
        console.print("[bold cyan]🚀 Atlas Nexus Pro v5.2 - Enterprise Web Intelligence[/bold cyan]")
        console.print("[dim]Inicializando motor de búsqueda profesional...[/dim]")
        asyncio.get_event_loop().run_until_complete(engine.initialize_browser_pool())
        console.print("[bold green]✅ Sistema listo para operaciones (modo servidor MCP)[/bold green]")
        mcp.run()
    except KeyboardInterrupt:
        console.print("\n[yellow]⚠️ Interrupción detectada, cerrando sistema...[/yellow]")
    except Exception as e:
        console.print(f"[bold red]❌ Error crítico: {e}[/bold red]")
        logger.exception("Error fatal en Atlas Nexus Pro")
    finally:
        try:
            asyncio.get_event_loop().run_until_complete(engine.shutdown())
        except Exception:
            pass
        console.print("[bold green]👋 Atlas Nexus Pro finalizado[/bold green]")
