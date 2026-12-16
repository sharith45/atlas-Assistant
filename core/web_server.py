"""Servidor web FastAPI con WebSocket: las secciones de Atlas en el navegador, sin PyQt6."""

import os
import sys
import re
import json
import time
import asyncio
import base64
import hashlib
import threading
import tempfile
import webbrowser
import urllib.parse
import secrets
import uuid
from datetime import datetime
from typing import Set, Optional, Dict, List

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Form, Request, HTTPException, status, Depends
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
import uvicorn
from dotenv import load_dotenv

from core.paths import env_path as _env_file, vault_dir, app_root, CARPETA_DE_AGENTES
from core.config import (
    nombre_del_usuario,
    get_nvidia_max_context,
    get_reasoning_effort_for_model,
    get_api_key_for_provider,
    get_model_for_role,
    get_provider_for_model,
)
from core.models import MODEL_REGISTRY, PROVIDERS

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WEB_DIR = os.path.join(BASE_DIR, "web")
PANEL_HTML_PATH = os.path.join(WEB_DIR, "panel.html")
LOGIN_HTML_PATH = os.path.join(WEB_DIR, "login.html")
ASSETS_DIR = os.path.join(BASE_DIR, "assets")

# Micrófono mientras Atlas contesta. Se ajusta aquí; lo usan `_esperar_a_que_atlas_termine` y el
# bucle de escucha.

# Espera entre que se envía la frase y que Atlas empieza a pensarla.
# Sin ella, el micrófono se reabriría en ese hueco y oiría su propio eco.
_ARRANQUE_DEL_TURNO = 2.0

# Segundos de voz restante con los que se reabre el micrófono: así no se pierde
# la frase del usuario. El eco del final lo descarta `parece_eco`.
_MARGEN_PARA_REABRIR = float(os.getenv("ATLAS_MICRO_ANTES_DE_CALLAR") or 2.0)

# Tope de 240 s: si un turno no vuelve a 'idle' (fallo o tarea colgada),
# el micrófono no queda cerrado para siempre.
_TOPE_DE_LA_PAUSA = 240.0

# Intervalo en segundos para comprobar si Atlas dejó de hablar. La espera se redondea a este salto:
# quien mida la pausa debe descontarlo.
_MUESTREO_DE_LA_PAUSA = 0.15

# Margen tras la última sílaba: el reproductor da el audio por terminado antes de que el altavoz
# calle; esa cola se colaría por el micrófono.
_COLA_TRAS_HABLAR = 0.4

# Lo dicho mientras Atlas contesta se guarda 90 s (`ATLAS_SEGUNDOS_GUARDA_LO_DICHO`)
# y se envía al quedar libre. Solo se guarda la última frase.
_CADUCA_LO_GUARDADO = float(os.getenv("ATLAS_SEGUNDOS_GUARDA_LO_DICHO") or 90.0)

app = FastAPI(title="ATLAS Cloud Server", version="2.0")

@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response

# Huella del .env (ruta, fecha y tamaño) de la última lectura.
_huella_env: Optional[tuple] = None


def _releer_env_si_cambio() -> None:
    """Recarga el .env con `load_dotenv` solo si ha cambiado (fecha y tamaño).

    Sin `override`, releer un fichero sin cambios solo aporta claves nuevas.
    """
    global _huella_env
    ruta = _env_file()
    try:
        st = os.stat(ruta)
        huella = (ruta, st.st_mtime_ns, st.st_size)
    except OSError:
        huella = (ruta, None, None)
    if huella != _huella_env:
        load_dotenv(ruta)
        _huella_env = huella


def _origenes_cors_permitidos() -> List[str]:
    """Orígenes CORS permitidos; vacío = solo mismo origen.

    Lista separada por comas en ATLAS_CORS_ORIGINS; si falta, ATLAS_PUBLIC_URL. Nunca `*`:
    con allow_credentials=True, una web ajena usaría la cookie de sesión.
    """
    _releer_env_si_cambio()
    crudo = os.getenv("ATLAS_CORS_ORIGINS", "").strip() or os.getenv("ATLAS_PUBLIC_URL", "").strip()
    origenes: List[str] = []
    for item in crudo.split(","):
        item = item.strip().rstrip("/")
        if item and item != "*" and (item.startswith("http://") or item.startswith("https://")):
            origenes.append(item)
    return origenes


app.add_middleware(
    CORSMiddleware,
    allow_origins=_origenes_cors_permitidos(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)

if os.path.exists(ASSETS_DIR):
    app.mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets")

_clientes_ws: Set[WebSocket] = set()
_loop_servidor: Optional[asyncio.AbstractEventLoop] = None
# Puerto real en el que quedó escuchando uvicorn (puede diferir del pedido si estaba ocupado).
_puerto_activo: Optional[int] = None
_inicio_servidor: float = time.time()
_gui_ref = None
_agent_ref = None

# Seguridad: rate limiting y control de acceso.
_sesiones_activas: Dict[str, dict] = {}
_intentos_fallidos: Dict[str, List[float]] = {}
_EXPIRACION_SESION_SEG = 3 * 86400
_MAX_INTENTOS_FALLIDOS = 5
_VENTANA_BLOQUEO_SEG = 900

# Sesiones en disco: solo la huella sha256 del token.
# Firmadas con PBKDF2 de la contraseña: al cambiarla caducan; sin ella no se guarda nada.
_sesiones_guardadas: Dict[str, dict] = {}
_sesiones_cargadas = False
_cerrojo_sesiones = threading.Lock()
_sal_sesiones = ""
_firmas_calculadas: Dict[tuple, str] = {}
# Iteraciones de PBKDF2-SHA256 para firmar la clave (600.000, según OWASP).
# Se calcula una vez por arranque.
_VUELTAS_PBKDF2 = 600_000


def _archivo_sesiones() -> str:
    from core.paths import dato
    return dato("sesiones_panel.json")


def _huella_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _firma_clave() -> str:
    """Firma PBKDF2 con sal de la contraseña actual; cadena vacía si no hay contraseña.

    Lenta a propósito: leer el fichero de sesiones no permite una fuerza bruta barata.
    """
    global _sal_sesiones
    _, clave = _obtener_credenciales_servidor()
    if not clave:
        return ""
    if not _sal_sesiones:
        _sal_sesiones = secrets.token_hex(16)
    clave_cache = (_sal_sesiones, clave)
    if clave_cache not in _firmas_calculadas:
        _firmas_calculadas.clear()
        _firmas_calculadas[clave_cache] = hashlib.pbkdf2_hmac(
            "sha256", ("atlas-panel:" + clave).encode("utf-8"), bytes.fromhex(_sal_sesiones), _VUELTAS_PBKDF2).hex()
    return _firmas_calculadas[clave_cache]


def _sesion_vigente(sesion: dict, firma: str) -> bool:
    try:
        return (bool(firma) and sesion.get("firma") == firma
                and time.time() - float(sesion.get("creado", 0) or 0) <= _EXPIRACION_SESION_SEG)
    except (TypeError, ValueError, AttributeError):
        return False


def _cargar_sesiones_guardadas() -> None:
    """Carga, una vez por arranque, las sesiones del disco vigentes y de la contraseña actual.

    Un fichero roto se ignora entero; nunca tumba una petición.
    """
    global _sesiones_cargadas, _sal_sesiones
    with _cerrojo_sesiones:
        if _sesiones_cargadas:
            return
        _sesiones_cargadas = True
        try:
            with open(_archivo_sesiones(), encoding="utf-8") as f:
                datos = json.load(f)
            if not isinstance(datos, dict):
                return
            sal = datos.get("sal")
            if isinstance(sal, str) and len(sal) == 32 and all(c in "0123456789abcdef" for c in sal):
                _sal_sesiones = sal
            sesiones = datos.get("sesiones")
            if not isinstance(sesiones, dict):
                return
        except Exception:
            return
    firma = _firma_clave()  # Fuera del cerrojo: PBKDF2 es lento.
    with _cerrojo_sesiones:
        for huella, sesion in sesiones.items():
            if isinstance(huella, str) and isinstance(sesion, dict) and _sesion_vigente(sesion, firma):
                _sesiones_guardadas[huella] = {"user": str(sesion.get("user", "")), "creado": float(sesion.get("creado", 0)),
                                               "ip": str(sesion.get("ip", "")), "firma": firma}


def _guardar_sesiones() -> None:
    """Escribe el registro entero (o no lo toca), solo con las sesiones vigentes
    de la contraseña actual. Nunca tumba un login ni un logout.
    """
    try:
        from core.paths import escribir_entero
        firma = _firma_clave()
        with _cerrojo_sesiones:
            vivas = {h: s_ for h, s_ in _sesiones_guardadas.items() if _sesion_vigente(s_, firma)}
            _sesiones_guardadas.clear()
            _sesiones_guardadas.update(vivas)
            texto = json.dumps({"sal": _sal_sesiones, "sesiones": vivas}, ensure_ascii=False, indent=1)
        ruta = _archivo_sesiones()
        escribir_entero(ruta, texto)
        if os.name != "nt":
            try:
                os.chmod(ruta, 0o600)
            except OSError:
                pass
    except Exception as e:
        try:
            _server_log(f"[Atlas Seguridad] No pude guardar las sesiones del panel: {e}")
        except Exception:
            pass


def _recordar_sesion(token: str, sesion: dict) -> None:
    """La sesión, con la firma de la contraseña con la que se abrió. Sin contraseña no se guarda nada."""
    if not _requiere_autenticacion():
        return
    _cargar_sesiones_guardadas()
    firma = _firma_clave()
    with _cerrojo_sesiones:
        _sesiones_guardadas[_huella_token(token)] = {"user": sesion.get("user", ""), "creado": sesion.get("creado", time.time()),
                                                     "ip": sesion.get("ip", ""), "firma": firma}
    _guardar_sesiones()


def _olvidar_sesion(token: str) -> None:
    _cargar_sesiones_guardadas()
    with _cerrojo_sesiones:
        quitada = _sesiones_guardadas.pop(_huella_token(token), None)
    if quitada is not None:
        _guardar_sesiones()


def _obtener_credenciales_servidor() -> tuple[str, str]:
    """Obtiene el usuario y contraseña configurados en el .env."""
    _releer_env_si_cambio()
    usuario = (os.getenv("ATLAS_WEB_USER") or os.getenv("USER_NAME") or "admin").strip()
    clave = os.getenv("ATLAS_WEB_PASSWORD", "").strip()
    return usuario, clave


def _requiere_autenticacion() -> bool:
    """True si se configuró una contraseña en el entorno."""
    _, clave = _obtener_credenciales_servidor()
    return bool(clave)


def _ip_del_cliente(request: Request) -> str:
    """IP real del cliente detrás de proxies inversos (Cloudflare, Nginx).

    X-Forwarded-For / CF-Connecting-IP solo se leen si el peer directo está en
    ATLAS_TRUSTED_PROXIES (por defecto, localhost).
    """
    from core.node_manager import ip_real_del_cliente
    peer = request.client.host if request.client and request.client.host else "127.0.0.1"
    return ip_real_del_cliente(peer, request.headers)


def _verificar_tasa_bloqueo(ip: str) -> Optional[int]:
    """Devuelve los segundos restantes de bloqueo si la IP excedió intentos; None si está limpia."""
    ahora = time.time()
    fallos = [t for t in _intentos_fallidos.get(ip, []) if ahora - t < _VENTANA_BLOQUEO_SEG]
    _intentos_fallidos[ip] = fallos
    if len(fallos) >= _MAX_INTENTOS_FALLIDOS:
        tiempo_restante = int(_VENTANA_BLOQUEO_SEG - (ahora - fallos[0]))
        return max(1, tiempo_restante)
    return None


def _registrar_fallo_ip(ip: str):
    ahora = time.time()
    _intentos_fallidos.setdefault(ip, []).append(ahora)


def _limpiar_fallos_ip(ip: str):
    _intentos_fallidos.pop(ip, None)


def _es_token_valido(token: Optional[str]) -> bool:
    """Comprueba si el token de sesión existe y no ha expirado."""
    if not _requiere_autenticacion():
        return True
    if not token:
        return False
    sesion = _sesiones_activas.get(token)
    if not sesion:
        # Si la sesión no está en memoria, se busca en el registro guardado por su huella.
        _cargar_sesiones_guardadas()
        guardada = _sesiones_guardadas.get(_huella_token(token))
        if not guardada or not _sesion_vigente(guardada, _firma_clave()):
            return False                    # otra contraseña o caducada: no vuelve
        sesion = _sesiones_activas[token] = {k: v for k, v in guardada.items() if k != "firma"}
    if time.time() - sesion.get("creado", 0) > _EXPIRACION_SESION_SEG:
        _sesiones_activas.pop(token, None)
        _olvidar_sesion(token)
        return False
    return True


def _obtener_token_de_request(request: Request) -> Optional[str]:
    """Token del header Authorization o de la cookie de sesión.

    Nunca por query string: acabaría en logs de proxy, historial y cabeceras Referer.
    """
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get("atlas_session")


def _exigir_acceso(request: Request) -> None:
    """Control de acceso fail-closed para los endpoints sensibles de la API.

    Con ATLAS_WEB_PASSWORD: exige sesión válida (401 si no).
    Sin ella: solo IP local o privada; lo remoto recibe 503 hasta configurarla.
    """
    if _requiere_autenticacion():
        token = _obtener_token_de_request(request)
        if not _es_token_valido(token):
            raise HTTPException(status_code=401, detail="No autorizado: sesión requerida")
        return

    from core.node_manager import _es_ip_local
    ip = _ip_del_cliente(request)
    if not _es_ip_local(ip):
        raise HTTPException(
            status_code=503,
            detail="Acceso remoto deshabilitado: configura ATLAS_WEB_PASSWORD para exponer esta API fuera de la red local",
        )


async def _dependencia_acceso(request: Request) -> None:
    """Dependencia de ruta que aplica `_exigir_acceso`.

    Se evalúa antes de validar el cuerpo: sin acceso, 401/503 y no un 422
    que revele el endpoint. Las rutas no repiten `_exigir_acceso`.
    """
    _exigir_acceso(request)


def _acceso_permitido(request: Request) -> bool:
    """Versión booleana de `_exigir_acceso` para rutas que responden HTML o WebSocket."""
    try:
        _exigir_acceso(request)
        return True
    except HTTPException:
        return False


def _ip_local_sin_contrasena_ws(websocket: WebSocket) -> bool:
    """Para /ws: sin contraseña configurada, solo se admite tráfico local."""
    from core.node_manager import _es_ip_local, ip_real_del_cliente
    peer = websocket.client.host if websocket.client and websocket.client.host else ""
    return _es_ip_local(ip_real_del_cliente(peer, websocket.headers))


_RAICES_PROHIBIDAS_SUBIDA = ("core", "os_agent", "browser", "prompts", "web", "modulos", "utils", "herramientas", "datos", ".git", ".github", "sentinel_src")
_ARCHIVOS_PROHIBIDOS_SUBIDA = (".env", "atlas.py", "dev_agent.py", "setup_atlas.py", "requirements.txt")


def _es_destino_subida_permitido(ruta: str) -> bool:
    """Solo se sube a `workspace/`, `agentes/` y `archivos/` (salvo `sentinels/`).

    No se pisa el código de Atlas, sus datos, los binarios Sentinel ni el .env.
    """
    try:
        raiz = os.path.abspath(app_root())
        abs_ruta = os.path.abspath(ruta)
        if os.path.commonpath([abs_ruta, raiz]) != raiz:
            return False
        rel = os.path.relpath(abs_ruta, raiz).replace("\\", "/")
        partes = rel.split("/")
        if partes[0] in _RAICES_PROHIBIDAS_SUBIDA:
            return False
        if os.path.basename(abs_ruta) in _ARCHIVOS_PROHIBIDOS_SUBIDA:
            return False
        if rel == "archivos/sentinels" or rel.startswith("archivos/sentinels/"):
            return False
        return partes[0] in ("workspace", CARPETA_DE_AGENTES, "archivos")
    except Exception:
        return False


def _cookie_segura() -> bool:
    """True si el panel se sirve por HTTPS (la cookie de sesión solo viajará cifrada)."""
    _releer_env_si_cambio()
    return (os.getenv("ATLAS_PUBLIC_URL", "") or "").strip().lower().startswith("https://")


# Tickets de descarga de Sentinels: de un solo uso y de vida corta.
# Permiten bajar desde un enlace sin cookie, sin abrir los binarios al público.
_tickets_descarga: Dict[str, dict] = {}
_TTL_TICKET_DESCARGA_SEG = 30 * 60


def _purgar_tickets_descarga() -> None:
    ahora = time.time()
    for tk in [k for k, v in _tickets_descarga.items() if ahora > v.get("expira", 0)]:
        _tickets_descarga.pop(tk, None)


def _crear_ticket_descarga(filename: str) -> str:
    """Emite un ticket de un solo uso ligado a `filename`, válido ~30 minutos."""
    _purgar_tickets_descarga()
    ticket = secrets.token_urlsafe(32)
    _tickets_descarga[ticket] = {
        "filename": os.path.basename(filename),
        "expira": time.time() + _TTL_TICKET_DESCARGA_SEG,
    }
    return ticket


def _ticket_valido(tk: Optional[str], filename: str) -> bool:
    """Comprueba y consume el ticket. Solo vale para el fichero al que se emitió."""
    if not tk:
        return False
    _purgar_tickets_descarga()
    datos = _tickets_descarga.get(tk)
    if not datos:
        return False
    if not secrets.compare_digest(datos.get("filename", ""), os.path.basename(filename)):
        return False
    _tickets_descarga.pop(tk, None)
    return True


def _es_ruta_segura(ruta: str) -> bool:
    """Protección contra Path Traversal: confina la ruta al directorio raíz del proyecto."""
    try:
        ruta_abs = os.path.abspath(ruta)
        raiz_permitida = os.path.abspath(app_root())
        return os.path.commonpath([ruta_abs, raiz_permitida]) == raiz_permitida
    except Exception:
        return False


def set_referencias(gui=None, agent=None):
    global _gui_ref, _agent_ref
    if gui is not None:
        _gui_ref = gui
    if agent is not None:
        _agent_ref = agent
    if _gui_ref is not None and _agent_ref is not None and getattr(_gui_ref, "agent", None) is None:
        _gui_ref.agent = _agent_ref


def _server_log(msg: str):
    """Escribe en la consola real de la máquina (`sys.__stdout__`).
    No pasa por el stream de la GUI ni por la terminal web.
    """
    try:
        sys.__stdout__.write(f"{msg}\n")
        sys.__stdout__.flush()
    except Exception:
        pass


# Endpoints de autenticación.

@app.get("/api/auth/status")
async def auth_status(request: Request):
    """Informa si la sesión actual es válida o si se requiere login."""
    requiere = _requiere_autenticacion()
    if not requiere:
        return {
            "ok": True,
            "requiere_auth": False,
            "auth_required": False,
            "autenticado": True,
            "authenticated": True,
            "username": "admin"
        }
    token = _obtener_token_de_request(request)
    valido = _es_token_valido(token)
    username = _sesiones_activas.get(token, {}).get("user", "") if valido else ""
    return {
        "ok": True,
        "requiere_auth": requiere,
        "auth_required": requiere,
        "autenticado": valido,
        "authenticated": valido,
        "username": username,
    }


@app.post("/api/auth/login")
async def auth_login(request: Request):
    """Autentica usuario y contraseña con protección anti-fuerza bruta y timing-safe."""
    ip = _ip_del_cliente(request)
    bloqueado = _verificar_tasa_bloqueo(ip)
    if bloqueado:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Demasiados intentos fallidos. Bloqueado temporalmente. Intenta en {bloqueado} segundos."
        )

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Formato JSON inválido")

    usuario_recibido = str(body.get("username") or "").strip()
    clave_recibida = str(body.get("password") or "").strip()

    usuario_valido, clave_valida = _obtener_credenciales_servidor()

    # Comparación en tiempo constante para mitigar ataques de temporización
    user_ok = secrets.compare_digest(usuario_recibido.lower(), usuario_valido.lower())
    pass_ok = secrets.compare_digest(clave_recibida, clave_valida)

    if not (user_ok and pass_ok):
        _registrar_fallo_ip(ip)
        intentos_restantes = _MAX_INTENTOS_FALLIDOS - len(_intentos_fallidos.get(ip, []))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales incorrectas" if intentos_restantes <= 0 else f"Credenciales incorrectas. Te quedan {max(1, intentos_restantes)} intento(s)."
        )

    _limpiar_fallos_ip(ip)

    # Con la contraseña maestra correcta se expulsan de inmediato
    # cualquier sesión o pestaña previa.
    if _clientes_ws:
        for ws in list(_clientes_ws):
            try:
                asyncio.create_task(ws.close(code=1008, reason="ERR_SUPERSEDED_BY_MASTER"))
            except Exception:
                pass
        _clientes_ws.clear()
        _server_log("[Atlas Seguridad] 🔑 Dueño autenticado con clave maestra: sesiones previas expulsadas. Control exclusivo otorgado.")

    token = secrets.token_urlsafe(32)
    _sesiones_activas[token] = {
        "user": usuario_valido,
        "creado": time.time(),
        "ip": ip,
    }
    _recordar_sesion(token, _sesiones_activas[token])     # sobrevive a un reinicio de Atlas
    
    session_uuid = str(uuid.uuid4())
    res_data = {
        "ok": True,
        "token": token,
        "username": usuario_valido,
        "redirect_url": f"/chat/{session_uuid}",
    }
    response = JSONResponse(content=res_data)
    response.set_cookie(
        key="atlas_session",
        value=token,
        max_age=_EXPIRACION_SESION_SEG,
        httponly=True,
        samesite="lax",
        secure=_cookie_segura(),
    )
    return response


# Único punto de cierre de sesión; lo usa `atlasCerrarSesion`
# en web/panel.html.
@app.get("/logout")
async def web_logout(request: Request):
    """Cierra la sesión y redirige a /login?from=logout."""
    token = _obtener_token_de_request(request)
    if token and token in _sesiones_activas:
        _sesiones_activas.pop(token, None)
    if token:
        _olvidar_sesion(token)  # Quita la sesión también del disco.
    response = RedirectResponse(url="/login?from=logout", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie("atlas_session")
    return response


def _panel_ya_abierto() -> Response:
    """Respuesta si ya hay un panel abierto en otra pestaña o dispositivo.

    Con contraseña ofrece entrar con la clave (`auth_login`), que desaloja la otra.
    Sin contraseña solo pide cerrar la otra pestaña.
    """
    if _requiere_autenticacion():
        que_hacer = (
            "<p>Atlas ya está abierto en otra pestaña o en otro dispositivo.</p>"
            "<p>Para usarlo aquí, <a href=\"/login?from=logout\">entra con tu clave</a>: "
            "la otra sesión se cerrará. O cierra la otra y recarga esta página.</p>"
        )
    else:
        que_hacer = (
            "<p>Atlas ya está abierto en otra pestaña de este equipo o de tu red.</p>"
            "<p>Ciérrala y recarga esta página.</p>"
        )
    return HTMLResponse(
        content=(
            "<!doctype html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Atlas ya está abierto</title></head><body>"
            + que_hacer
            + "</body></html>"
        ),
        status_code=409,
    )


@app.get("/login", response_class=HTMLResponse)
async def get_login_page(request: Request):
    """Sirve login.html; con sesión válida redirige al panel.

    /login sigue accesible con sesión: la clave maestra desaloja las sesiones previas.
    """
    if _requiere_autenticacion():
        token = _obtener_token_de_request(request)
        if _es_token_valido(token) and request.query_params.get("from") != "logout":
            return RedirectResponse(url=f"/chat/{uuid.uuid4()}", status_code=status.HTTP_303_SEE_OTHER)
    if os.path.exists(LOGIN_HTML_PATH):
        with open(LOGIN_HTML_PATH, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse(content="<h1>Error: No se encontró web/login.html</h1>", status_code=404)


def _verificar_acceso_web(request: Request) -> Optional[Response]:
    """Redirige a /login si la petición no tiene sesión activa.

    Sin contraseña configurada, el panel solo se sirve a IPs locales (fail-closed).
    """
    if _requiere_autenticacion():
        token = _obtener_token_de_request(request)
        if not _es_token_valido(token):
            path_actual = request.url.path
            if path_actual in ("/", "/panel"):
                url_dest = "/login"
            else:
                url_dest = f"/login?redirect={urllib.parse.quote(path_actual)}"
            return RedirectResponse(url=url_dest, status_code=status.HTTP_307_TEMPORARY_REDIRECT)
        return None
    if not _acceso_permitido(request):
        return HTMLResponse(
            content="<h1>503</h1><p>Acceso remoto deshabilitado: configura ATLAS_WEB_PASSWORD en el servidor para usar Atlas fuera de la red local.</p>",
            status_code=503,
        )
    return None


@app.get("/favicon.ico")
async def get_favicon():
    icon_path = os.path.join(ASSETS_DIR, "atlas_icon.png")
    if os.path.exists(icon_path):
        return FileResponse(icon_path)
    return HTMLResponse(status_code=404)


@app.get("/api/health")
@app.get("/health")
async def health_check():
    """Endpoint de comprobación de salud para VPS, Docker, Uptime Kuma o proxies."""
    uptime_seg = int(time.time() - _inicio_servidor)
    return {
        "status": "ok",
        "service": "Atlas Cloud Server",
        "version": "2.0",
        "uptime_seconds": uptime_seg,
        "clients_connected": len(_clientes_ws),
        "timestamp": int(time.time()),
    }



# Carga de archivos.
from core.paths import archivos_dir
ADJUNTOS_TEMP_DIR = archivos_dir("temporales")


@app.post("/api/upload_adjuntos", dependencies=[Depends(_dependencia_acceso)])
async def upload_adjuntos(request: Request, files: list[UploadFile] = File(...)):
    """Encola en Atlas los archivos subidos desde la web, transcribiendo los audios."""
    from core.documentos import AUDIOS
    if not _gui_ref:
        return {"ok": False, "error": "GUI no conectada"}

    rutas_guardadas = []
    transcripciones = []
    for file in files:
        if not file.filename:
            continue
        nombre_original = os.path.basename(file.filename)
        nombre_limpio = re.sub(r'[^\w\-_\. ]', '_', nombre_original)
        timestamp = int(time.time() * 1000) % 1000000
        nombre_final = f"{timestamp}_{nombre_limpio}"
        ruta_archivo = os.path.join(ADJUNTOS_TEMP_DIR, nombre_final)
        if not _es_ruta_segura(ruta_archivo):
            continue
        try:
            contenido = await file.read()
            with open(ruta_archivo, "wb") as f:
                f.write(contenido)

            ext = os.path.splitext(nombre_original)[1].lower()
            if ext in AUDIOS or (file.content_type and file.content_type.startswith("audio/")):
                texto_t = ""
                try:
                    from core import oido
                    ok_oido, _ = oido.disponible()
                    if ok_oido:
                        texto_t = str(await asyncio.to_thread(oido.a_texto, ruta_archivo) or "").strip()
                except Exception as e_stt:
                    _server_log(f"[Atlas WebServer] Aviso transcribiendo audio {nombre_original} con oido: {e_stt}")
                if texto_t:
                    transcripciones.append({"archivo": nombre_original, "texto": texto_t})
                    # Un audio transcrito va a la entrada y se borra; no se encola como adjunto.
                    # Si no se transcribe, queda como adjunto para avisar del fallo.
                    try:
                        os.remove(ruta_archivo)
                    except OSError:
                        pass
                    continue
            rutas_guardadas.append(ruta_archivo)
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error guardando archivo adjunto {nombre_original}: {e}")

    if rutas_guardadas:
        threading.Thread(
            target=_gui_ref._encolar_adjuntos,
            args=(rutas_guardadas,),
            daemon=True
        ).start()

    return {
        "ok": True,
        "count": len(rutas_guardadas),
        "archivos": [os.path.basename(r) for r in rutas_guardadas],
        "transcripciones": transcripciones
    }


@app.post("/api/upload_explorer", dependencies=[Depends(_dependencia_acceso)])
async def upload_explorer(request: Request, files: list[UploadFile] = File(...), target_dir: Optional[str] = Form(None)):
    """Recibe archivos soltados en la pestaña de explorador y los guarda en la carpeta activa."""
    if not _gui_ref:
        return {"ok": False, "error": "GUI no conectada"}

    destino = target_dir if target_dir and os.path.isdir(target_dir) else getattr(_gui_ref, "explorer_path", os.getcwd())
    if not _es_ruta_segura(destino) or not _es_destino_subida_permitido(destino):
        raise HTTPException(status_code=403, detail="Ruta de destino no permitida: solo se puede subir a workspace/ o archivos/")

    guardados = []
    for file in files:
        if not file.filename:
            continue
        nombre = os.path.basename(file.filename)
        ruta_archivo = os.path.join(destino, nombre)
        if not _es_ruta_segura(ruta_archivo) or not _es_destino_subida_permitido(ruta_archivo):
            continue
        try:
            contenido = await file.read()
            with open(ruta_archivo, "wb") as f:
                f.write(contenido)
            guardados.append(nombre)
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error guardando archivo en explorador: {e}")

    if hasattr(_gui_ref, "update_explorer_view"):
        _gui_ref.update_explorer_view(destino)

    # Siempre responde con `ok` y `count`: el panel los usa para su aviso
    # (`subirArchivosAExplorador`).
    if not guardados:
        return {"ok": False, "count": 0, "archivos": [], "error": "No se pudo guardar ningún archivo"}
    return {"ok": True, "count": len(guardados), "archivos": guardados}


# Túnel inverso de nodos PC (Sentinel).
from core.node_manager import node_manager
from core.tunnel_server import handle_sentinel_websocket

@app.websocket("/api/node/tunnel")
async def node_tunnel_endpoint(websocket: WebSocket):
    """Endpoint del túnel inverso para nodos PC locales (Atlas Sentinel)."""
    await handle_sentinel_websocket(websocket)


# Canal de órdenes por el túnel, en JSON; la salida se recorta a 2 MiB.
# Los ficheros grandes van por HTTP en crudo, en una conexión que abre la PC.


def _pc_para_explorador():
    """Devuelve la PC del usuario para Archivos, o el motivo por el que no se llega.

    `obtener_nodo_activo()` devuelve también un equipo apagado: mirar `online`.
    Se devuelve para mostrar su nombre y su carpeta activa.
    """
    try:
        from core.node_manager import node_manager
    except Exception as e:
        return None, False, f"no se pudo consultar los dispositivos: {e}"
    nodo = node_manager.obtener_nodo_activo()
    if nodo is not None:
        return nodo, bool(nodo.online), "" if nodo.online else "está desconectada"
    if not node_manager.listar_nodos():
        return None, False, "no hay ninguna PC vinculada todavía"
    return None, False, "está desconectada"


@app.get("/api/explorador/pc", dependencies=[Depends(_dependencia_acceso)])
async def explorador_pc(sub: str = ""):
    """Lista la carpeta de trabajo de la PC del usuario.

    `sub` es relativa al workspace del Sentinel. Las absolutas y `..` se rechazan;
    el Sentinel aplica la misma restricción.
    """
    from core.node_manager import node_manager

    limpio = (sub or "").strip().replace("\\", "/").strip("/")
    if limpio in (".", "..") or any(t == ".." for t in limpio.split("/")) or ":" in limpio:
        raise HTTPException(status_code=400, detail="Ruta no permitida")

    nodo, conectada, motivo = _pc_para_explorador()
    if not conectada:
        if nodo is not None:
            nombre, activa = nodo.name, nodo.carpeta_activa
        else:
            registrados = node_manager.listar_nodos()
            nombre = registrados[0].get("name", "") if registrados else ""
            activa = registrados[0].get("carpeta_activa", "") if registrados else ""
        return {"conectada": False, "nombre": nombre, "motivo": motivo,
                "ruta": limpio, "carpeta_activa": activa, "items": []}

    res = await node_manager.despachar_llamada_remota(
        "file_op", {"action": "list", "path": limpio or "."}, timeout=20.0, node_id=nodo.node_id)
    if not res.get("ok"):
        return {"conectada": True, "nombre": nodo.name, "motivo": res.get("error") or "la PC no contestó",
                "ruta": limpio, "carpeta_activa": nodo.carpeta_activa, "items": []}

    from core.canal_archivos import es_andamio
    items = []
    for e in (res.get("entries") or []):
        if isinstance(e, dict) and e.get("name") and not es_andamio(e["name"]):
            items.append({"name": e["name"], "is_dir": bool(e.get("is_dir")),
                          "size": int(e.get("size") or 0),
                          "path": (limpio + "/" + e["name"]) if limpio else e["name"]})
    items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    return {"conectada": True, "nombre": nodo.name, "motivo": "", "ruta": limpio,
            "carpeta_activa": nodo.carpeta_activa, "workspace": nodo.workspace_dir, "items": items}


@app.post("/api/explorador/pc/activar", dependencies=[Depends(_dependencia_acceso)])
async def explorador_pc_activar(request: Request):
    """Activa o suelta una carpeta de la PC.

    Activar no copia ni abre nada: la siguiente misión a la PC arranca en esa
    carpeta, no en la raíz del workspace (`_remote_subdir`, `os_agent/orchestrator.py`).
    """
    from core.node_manager import node_manager

    datos = await request.json()
    carpeta = str(datos.get("carpeta") or "")
    nodo, conectada, motivo = _pc_para_explorador()
    if nodo is None or not conectada:
        return {"ok": False, "error": "tu PC %s" % (motivo or "no está conectada")}
    if not node_manager.fijar_carpeta_activa(nodo.node_id, carpeta):
        return {"ok": False, "error": "esa carpeta no vale: tiene que estar dentro del espacio de trabajo de la PC"}

    # Solo hay un directorio activo: activar uno en la PC desactiva el del servidor.
    # Si no hay nada que desactivar, solo se refresca el explorador.
    if _gui_ref is not None:
        try:
            _ws = getattr(_gui_ref, "workspace_dir", "") or ""
            _raiz = getattr(_gui_ref, "workspace_root", "") or ""
            if carpeta and _ws and _raiz and os.path.abspath(_ws) != os.path.abspath(_raiz):
                _gui_ref.activate_directory(_raiz)
            else:
                _gui_ref.update_explorer_view()
                _gui_ref.update_active_memory_widget()
        except Exception as e:
            _server_log(f"[Atlas WebServer] No se pudo refrescar el explorador tras activar en la PC: {e}")

    if carpeta:
        _server_log(f"[Atlas WebServer] Carpeta activada en {nodo.name}: {carpeta}")
    else:
        _server_log(f"[Atlas WebServer] Carpeta desactivada en {nodo.name}")
    return {"ok": True, "carpeta_activa": carpeta}


from core.canal_archivos import registrar_endpoints as _registrar_canal_archivos

_registrar_canal_archivos(app)


# El apodo pasa por el mismo filtro que guarda el registro
# (`_sanear_apodo`, core/node_manager.py).


async def _cuerpo_json(request: Request) -> dict:
    """Devuelve el cuerpo JSON como dict, o {} si no es JSON o no es un objeto."""
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


def _apodo_de_la_peticion(body: dict) -> str:
    """Devuelve el apodo del cuerpo, saneado; cadena vacía si no hay.

    Responde 400 si no es texto, si pasa de 40 caracteres (no se recorta)
    o si el filtro lo vacía. En `rename`, la cadena vacía borra el apodo.
    """
    crudo = body.get("apodo")
    if crudo is None:
        return ""
    if not isinstance(crudo, str):
        raise HTTPException(status_code=400, detail="apodo debe ser texto")
    from core.node_manager import _MAX_APODO, _sanear_apodo
    crudo = crudo.strip()
    if len(crudo) > _MAX_APODO:
        raise HTTPException(status_code=400, detail=f"el apodo puede tener como mucho {_MAX_APODO} caracteres")
    limpio = _sanear_apodo(crudo)
    if crudo and not limpio:
        raise HTTPException(status_code=400, detail="el apodo no tiene ningún carácter válido")
    return limpio


def _tipo_y_ttl_de_la_peticion(body: dict) -> tuple:
    """Valida `tipo` y `ttl_horas` para /api/sentinels/generate.

    El rango `0 < x <= 720` rechaza también NaN e infinito; las comparaciones sueltas
    (`<= 0`, `> 720`) no lo hacen.
    """
    tipo = str(body.get("tipo") or "permanente").strip().lower()
    if tipo not in ("permanente", "temporal"):
        raise HTTPException(status_code=400, detail="tipo debe ser 'permanente' o 'temporal'")
    if tipo != "temporal":
        return tipo, None
    from core.sentinel_builder import TTL_TEMPORAL_DEFECTO_HORAS
    crudo = body.get("ttl_horas")
    if crudo is None or crudo == "":
        crudo = TTL_TEMPORAL_DEFECTO_HORAS
    if isinstance(crudo, bool):  # Un bool no es un número válido: float(True) daría 1 hora.
        raise HTTPException(status_code=400, detail="ttl_horas debe ser un número")
    try:
        ttl_horas = float(crudo)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="ttl_horas debe ser un número")
    if not (0 < ttl_horas <= 24 * 30):
        raise HTTPException(status_code=400, detail="ttl_horas debe estar entre 0 y 720")
    return tipo, ttl_horas


def _nombre_de_la_peticion(body: dict, defecto: str) -> str:
    """Nombre técnico del equipo, filtrado como el saludo del .exe: sin filtro,
    una comilla rompería los `onclick` del panel.
    """
    from core.node_manager import _texto_seguro
    crudo = body.get("name")
    return _texto_seguro(crudo if isinstance(crudo, str) else "", 64) or defecto


def _repintar_dispositivos_en_los_paneles() -> None:
    """Repinta la lista de equipos en todos los paneles abiertos, no solo en el
    que lo pidió. El túnel la usa cuando un equipo entra o sale.
    """
    try:
        broadcast_js("if (typeof updateNodesList === 'function') updateNodesList();")
    except Exception:
        pass


@app.get("/api/nodes")
async def get_nodes(request: Request):
    """Retorna la lista de PCs conectadas y registradas."""
    _exigir_acceso(request)
    return {"ok": True, "nodos": node_manager.listar_nodos()}


@app.post("/api/nodes/set_active")
async def set_active_node(request: Request):
    """Marca un equipo como principal: el que Atlas usa si se le pide algo sin
    indicar dónde.
    """
    _exigir_acceso(request)
    body = await _cuerpo_json(request)
    node_id = body.get("node_id")
    ok = isinstance(node_id, str) and node_manager.fijar_nodo_activo(node_id)
    if ok:
        _repintar_dispositivos_en_los_paneles()
    return {"ok": ok}


@app.post("/api/nodes/rename")
async def rename_node(request: Request):
    """Pone el apodo a un equipo; una cadena vacía lo quita.

    Se persiste con `node_manager.nombrar_nodo`, que lo envía al .exe si está en
    línea. El handshake nunca lo sobrescribe.
    """
    _exigir_acceso(request)
    body = await _cuerpo_json(request)
    from core.node_manager import _FORMA_ID_NODO
    node_id = body.get("node_id")
    if not isinstance(node_id, str) or not _FORMA_ID_NODO.match(node_id):
        raise HTTPException(status_code=400, detail="node_id no válido")
    if "apodo" not in body:
        # La clave `apodo` debe venir siempre: una cadena vacía significa borrar el apodo.
        raise HTTPException(status_code=400, detail="falta apodo (vacío para quitarlo)")
    apodo = _apodo_de_la_peticion(body)
    if not node_manager.nombrar_nodo(node_id, apodo):
        return JSONResponse(status_code=404, content={"ok": False, "error": "Ese equipo ya no está registrado"})
    _repintar_dispositivos_en_los_paneles()
    return {"ok": True, "node_id": node_id, "apodo": apodo}


@app.post("/api/nodes/revoke")
async def revoke_node(request: Request):
    """Revoca el acceso de un nodo y corta su conexión."""
    _exigir_acceso(request)
    body = await _cuerpo_json(request)
    node_id = body.get("node_id")
    if not isinstance(node_id, str) or not node_id:
        raise HTTPException(status_code=400, detail="node_id no válido")
    node_manager.revocar_nodo(node_id)
    _repintar_dispositivos_en_los_paneles()
    return {"ok": True}


_PATRON_NOMBRE_SENTINEL = re.compile(r"^atlas-(sentinel|temporal)-[A-Za-z0-9_]+\.exe$")


def _ruta_sentinel_confinada(filename: str) -> Optional[str]:
    """Ruta absoluta del binario si `filename` es válido y cae dentro del directorio
    de sentinels; None en otro caso (traversal, nombres raros).
    """
    from core.paths import archivos_dir
    if not filename or os.path.basename(filename) != filename:
        return None
    if not _PATRON_NOMBRE_SENTINEL.match(filename):
        return None
    base = os.path.abspath(archivos_dir("sentinels"))
    ruta = os.path.abspath(os.path.join(base, filename))
    try:
        if os.path.commonpath([ruta, base]) != base:
            return None
    except ValueError:
        return None
    return ruta


@app.post("/api/sentinels/generate")
async def generate_sentinel_endpoint(request: Request):
    """Compila un Sentinel (permanente o temporal) y devuelve un enlace de descarga
    con ticket.

    `apodo` se sella en el registro al compilar. `encerrado` solo vale en el
    temporal, que por defecto sale sin encierro.
    """
    _exigir_acceso(request)
    body = await _cuerpo_json(request)

    tipo, ttl_horas = _tipo_y_ttl_de_la_peticion(body)
    name = _nombre_de_la_peticion(body, "PC-Temporal" if tipo == "temporal" else "Mi-PC")
    apodo = _apodo_de_la_peticion(body)

    encerrado = body.get("encerrado")
    if encerrado is None:
        encerrado = False
    if not isinstance(encerrado, bool):
        raise HTTPException(status_code=400, detail="encerrado debe ser true o false")
    if encerrado and tipo != "temporal":
        # El permanente nunca va encerrado: si se pide, se rechaza
        # en vez de ignorarlo en silencio.
        raise HTTPException(status_code=400, detail="solo el ejecutable temporal puede ir encerrado")

    from core.sentinel_builder import compilar_sentinel_permanente, compilar_sentinel_temporal
    loop = asyncio.get_running_loop()
    if tipo == "temporal":
        res = await loop.run_in_executor(None, lambda: compilar_sentinel_temporal(
            name=name, ttl_horas=ttl_horas, apodo=apodo, encerrado=encerrado))
    else:
        res = await loop.run_in_executor(None, lambda: compilar_sentinel_permanente(name=name, apodo=apodo))

    if not res.get("ok"):
        _server_log(f"[Atlas Sentinel] ❌ Error compilando desde el panel: {res.get('error')}")
        return JSONResponse(status_code=500, content={"ok": False, "error": res.get("error", "Error desconocido")})

    filename = res["filename"]
    ticket = _crear_ticket_descarga(filename)
    _server_log(f"[Atlas Sentinel] ✓ Compilado desde el panel: {filename} ({tipo})")
    _repintar_dispositivos_en_los_paneles()
    return {
        "ok": True,
        "filename": filename,
        "node_id": res["node_id"],
        "tipo": tipo,
        "apodo": res.get("apodo", apodo),
        "encerrado": bool(res.get("encerrado", encerrado)),
        "expires_at": res.get("expires_at"),
        "insecure": res.get("insecure", False),
        "download_url": f"/api/sentinels/download/{filename}?ticket={urllib.parse.quote(ticket)}",
    }


def _exigir_sesion_o_ticket(request: Request, filename: str) -> None:
    """Deja pasar con sesión válida (o IP local si no hay contraseña) o con un ticket
    de un solo uso del enlace del chat. Si no, responde 401.

    La comparten las dos descargas: el ejecutable y las entregas.
    """
    autorizado = False
    if _requiere_autenticacion():
        autorizado = _es_token_valido(_obtener_token_de_request(request))
    else:
        from core.node_manager import _es_ip_local
        autorizado = _es_ip_local(_ip_del_cliente(request))
    if not autorizado:
        autorizado = _ticket_valido(request.query_params.get("ticket"), filename)
    if not autorizado:
        raise HTTPException(status_code=401, detail="No autorizado: sesión o ticket de descarga requerido")


@app.get("/api/sentinels/download/{filename}")
async def download_sentinel_endpoint(request: Request, filename: str):
    """Descarga el binario de Sentinel compilado.

    Lleva credenciales selladas, así que exige sesión válida o un ticket de un solo uso.
    """
    ruta = _ruta_sentinel_confinada(filename)
    if not ruta:
        raise HTTPException(status_code=404, detail="Ejecutable no encontrado")
    _exigir_sesion_o_ticket(request, filename)
    if not os.path.isfile(ruta):
        raise HTTPException(status_code=404, detail="Ejecutable no encontrado")
    return FileResponse(ruta, filename=filename, media_type="application/octet-stream")


# Descarga de las entregas de core/entrega.py (en archivos/entregas/), con el
# mismo ticket que el ejecutable.

_PATRON_NOMBRE_ENTREGA = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")


def _ruta_entrega_confinada(nombre: str) -> Optional[str]:
    """Ruta absoluta dentro de `archivos/entregas/`; None si el nombre intenta
    salirse (traversal, barras, caracteres raros).
    """
    from core.entrega import carpeta_de_entregas
    if not nombre or os.path.basename(nombre) != nombre or not _PATRON_NOMBRE_ENTREGA.match(nombre):
        return None
    base = os.path.abspath(carpeta_de_entregas())
    ruta = os.path.abspath(os.path.join(base, nombre))
    try:
        if os.path.commonpath([ruta, base]) != base:
            return None
    except ValueError:
        return None
    return ruta


@app.get("/api/entregas/descargar/{nombre}")
async def descargar_entrega_endpoint(request: Request, nombre: str, vista: Optional[int] = None):
    """Descarga de un fichero entregado (un proyecto comprimido, un documento)."""
    ruta = _ruta_entrega_confinada(nombre)
    if not ruta:
        raise HTTPException(status_code=404, detail="Entrega no encontrada")
    _exigir_sesion_o_ticket(request, nombre)
    if not os.path.isfile(ruta):
        raise HTTPException(status_code=404, detail="Entrega no encontrada")
    # Con `?vista=1` la imagen se sirve en línea, para verla en el chat.
    # Solo mapas de bits: un SVG abierto en una pestaña podría ejecutar script.
    extension = os.path.splitext(nombre)[1].lower()
    if vista and extension in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
        return FileResponse(ruta, media_type=_MEDIA_TYPES_IMAGEN[extension])
    # Se descarga con el nombre original; el prefijo único solo existe en disco.
    from core.entrega import PATRON_PREFIJO_ENTREGA
    return FileResponse(ruta, filename=PATRON_PREFIJO_ENTREGA.sub("", nombre) or nombre,
                        media_type="application/octet-stream")


_MEDIA_TYPES_IMAGEN = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
}


def _dentro_de(ruta: str, raiz: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(ruta), os.path.abspath(raiz)]) == os.path.abspath(raiz)
    except ValueError:
        return False


# Nombre de las fotos de `fotos_de_documento` (core/documentos.py):
# huella del fichero, «m» si lleva marcas, página suelta (_p3) u hoja (_h1-9).
_RE_FOTO_DE_DOCUMENTO = re.compile(r"^fotos_[0-9a-f]{16}m?_(?:p\d{1,4}|h\d{1,4}-\d{1,4})\.jpg$")


# Habilidades generales y de escritorio van en carpetas distintas; el panel las lista juntas, cada
# una con su ámbito.
_AMBITOS_DE_HABILIDAD = {"general": ("prompts", "os_developer", "skills"),
                         "escritorio": ("prompts", "escritorio", "skills")}


def _carpeta_de_habilidades(ambito) -> str:
    """La carpeta de ese ámbito; lo que no sea «escritorio» es general."""
    clave = "escritorio" if str(ambito or "").strip().lower() == "escritorio" else "general"
    return os.path.join(app_root(), *_AMBITOS_DE_HABILIDAD[clave])


def _resolver_ruta_imagen(ruta_o_nombre: str) -> Optional[str]:
    """Resuelve la ruta en disco de una imagen; None si no cae en una carpeta permitida.

    Solo imágenes (por extensión) y solo dentro de `workspace/`, `archivos/medios/`,
    la raíz de `archivos/` o `assets/`.
    """
    if not ruta_o_nombre:
        return None
    from core.paths import archivos_dir, app_root
    import glob

    crudo = str(ruta_o_nombre).strip().replace("\\", "/")
    if not crudo:
        return None
    if any(p == ".." for p in crudo.split("/")):
        return None
    if os.path.splitext(crudo)[1].lower() not in _MEDIA_TYPES_IMAGEN:
        return None

    raiz = os.path.abspath(app_root())
    w_dir = os.path.join(raiz, "workspace")
    medios = os.path.abspath(archivos_dir("medios"))
    archivos = os.path.abspath(archivos_dir())
    assets = os.path.join(raiz, "assets")

    # Acepta rutas absolutas solo si caen dentro de las carpetas permitidas.
    # Fuera de ellas devuelve None.
    es_absoluta = os.path.isabs(crudo) or (len(crudo) > 1 and crudo[1] == ":") or crudo.startswith("/")
    if es_absoluta:
        ruta_abs = os.path.abspath(crudo)
        if not os.path.isfile(ruta_abs):
            return None
        permitida = (
            _dentro_de(ruta_abs, w_dir) or _dentro_de(ruta_abs, medios)
            or _dentro_de(ruta_abs, assets) or os.path.dirname(ruta_abs) == archivos
            # Permite también la carpeta `CARPETA_DE_AGENTES`, donde quedan las imágenes generadas.
            or _dentro_de(ruta_abs, os.path.join(raiz, CARPETA_DE_AGENTES))
            # En `temporales/` solo se permiten las fotos de documento (`_RE_FOTO_DE_DOCUMENTO`,
            # de core/documentos.py); el resto son adjuntos del usuario.
            or (os.path.dirname(ruta_abs) == os.path.abspath(archivos_dir("temporales"))
                and _RE_FOTO_DE_DOCUMENTO.match(os.path.basename(ruta_abs)) is not None)
        )
        return ruta_abs if permitida else None
    safe_name = os.path.basename(crudo)

    candidatos = [
        (os.path.join(w_dir, crudo), w_dir),
        (os.path.join(medios, safe_name), medios),
        (os.path.join(archivos, safe_name), archivos),
        (os.path.join(assets, safe_name), assets),
    ]
    # Rutas relativas a la raíz de Atlas (`workspace/…`, `archivos/medios/…`).
    # Deben quedar dentro de esa raíz.
    candidatos.append((os.path.join(raiz, crudo), raiz))
    for ruta, base in candidatos:
        ruta_abs = os.path.abspath(ruta)
        if not os.path.isfile(ruta_abs) or not _dentro_de(ruta_abs, base):
            continue
        if base == raiz and not (_dentro_de(ruta_abs, w_dir) or _dentro_de(ruta_abs, medios) or _dentro_de(ruta_abs, assets)
                                 or os.path.dirname(ruta_abs) == archivos):
            continue
        return ruta_abs

    # Búsqueda por nombre en subcarpetas de workspace (capturas del navegador)
    coincidencias = glob.glob(os.path.join(w_dir, "**", safe_name), recursive=True)
    for c in coincidencias:
        if os.path.isfile(c) and _dentro_de(c, w_dir):
            return os.path.abspath(c)
    return None


@app.get("/api/media/preview")
@app.get("/api/imagenes/{filename:path}")
@app.get("/archivos/medios/{filename:path}")
async def get_imagen_endpoint(request: Request, filename: Optional[str] = None, path: Optional[str] = None, thumb: Optional[int] = None):
    """Entrega imágenes para el chat o descarga. Requiere sesión (o IP local sin
    contraseña): el panel las carga con su cookie.
    """
    _exigir_acceso(request)
    objetivo = path or filename
    if not objetivo:
        raise HTTPException(status_code=400, detail="Ruta de imagen requerida")

    ruta = _resolver_ruta_imagen(objetivo)
    if not ruta or not os.path.isfile(ruta):
        raise HTTPException(status_code=404, detail="Imagen no encontrada")

    # Vista previa ligera para la tarjeta del chat: `thumb=1` devuelve un JPEG de
    # hasta 960 px. El visor a pantalla completa pide el original.
    if thumb:
        ruta = _miniatura_de_imagen(ruta) or ruta
    ext = os.path.splitext(ruta)[1].lower()
    media_type = _MEDIA_TYPES_IMAGEN.get(ext, "application/octet-stream")
    return FileResponse(ruta, media_type=media_type)


_LADO_MAX_MINIATURA = 960


def _miniatura_de_imagen(ruta: str) -> Optional[str]:
    """Ruta a una miniatura JPEG de `ruta` en archivos/temporales/; None si falla.

    Se regenera si el original es más nuevo. El nombre viene de la ruta original,
    así que dos `captura.png` no se pisan.
    """
    try:
        from PIL import Image
        huella = hashlib.sha1(os.path.abspath(ruta).encode("utf-8")).hexdigest()[:16]
        mini = os.path.join(archivos_dir("temporales"), f"vista_{huella}.jpg")
        if os.path.isfile(mini) and os.path.getmtime(mini) >= os.path.getmtime(ruta):
            return mini
        with Image.open(ruta) as im:
            if max(im.size) <= _LADO_MAX_MINIATURA and os.path.getsize(ruta) < 200 * 1024:
                return None  # ya es pequena: no vale la pena
            im = im.convert("RGB")
            im.thumbnail((_LADO_MAX_MINIATURA, _LADO_MAX_MINIATURA))
            im.save(mini, "JPEG", quality=82, optimize=True)
        return mini
    except Exception:
        return None



# Vistas HTML del panel. Se registran después de las rutas de API.

@app.get("/", response_class=HTMLResponse)
@app.get("/panel", response_class=HTMLResponse)
@app.get("/c/{session_id}", response_class=HTMLResponse)
@app.get("/c/{session_id}/{seccion}", response_class=HTMLResponse)
@app.get("/{seccion}", response_class=HTMLResponse)
@app.get("/{seccion}/{session_id}", response_class=HTMLResponse)
async def get_panel(request: Request, seccion: Optional[str] = None, session_id: Optional[str] = None):
    if seccion in ("login", "logout", "favicon.ico", "api", "static", "assets", "ws", "health") or request.url.path.startswith("/api/"):
        raise HTTPException(status_code=404, detail="Ruta no encontrada")

    # Permitir recarga limpia (F5) de la propia pestaña activa
    reload_flag = request.cookies.get("atlas_reload_flag")
    # La sesión se comprueba antes que la cookie de recarga.
    # Esa cookie la pone el JavaScript del panel: no es HttpOnly ni va firmada y no prueba nada.
    redir = _verificar_acceso_web(request)
    if reload_flag == "1":
        # Es una recarga propia legítima: limpiar sockets residuales
        if _clientes_ws and redir is None:
            for ws in list(_clientes_ws):
                try:
                    asyncio.create_task(ws.close(code=1000, reason="Reload"))
                except Exception:
                    pass
            _clientes_ws.clear()
    elif len(_clientes_ws) > 0:
        # Sin sesión se redirige a /login, sin revelar que el panel está abierto.
        if redir:
            return redir
        return _panel_ya_abierto()

    if redir:
        return redir
    if os.path.exists(PANEL_HTML_PATH):
        with open(PANEL_HTML_PATH, "r", encoding="utf-8") as f:
            resp = HTMLResponse(content=f.read())
            if reload_flag == "1":
                resp.delete_cookie("atlas_reload_flag")
            return resp
    return HTMLResponse(content="<h1>Error: No se encontró web/panel.html</h1>", status_code=404)


# uvicorn no manda pings: tras `_SILENCIO_PANEL_SEG` callado, se sondea el panel
# con JS. Sin respuesta en `_ESPERA_PANEL_SEG`, suelta su sitio.
_SILENCIO_PANEL_SEG = 30.0
_ESPERA_PANEL_SEG = 30.0
_SONDA_PANEL = json.dumps({
    "type": "js",
    "code": "if (window.atlasWs && window.atlasWs.readyState === 1) "
            "window.atlasWs.send(JSON.stringify({type: 'ping'}));",
})

# Repintado al reconectar: `prepararRepintado` vacía el panel y `terminarRepintado`
# completa lo que falta. El `typeof` salva los paneles antiguos.
_PLAZO_REPINTADO_SEG = 60.0
_ORDEN_REPINTADO = json.dumps({
    "type": "js",
    "code": "if (typeof prepararRepintado === 'function') prepararRepintado();",
})
_FIN_REPINTADO = json.dumps({
    "type": "js",
    "code": "if (typeof terminarRepintado === 'function') terminarRepintado();",
})


async def _repintar_panel(websocket: WebSocket, terminal: str, chat: list) -> None:
    await websocket.send_text(_ORDEN_REPINTADO)
    if terminal:
        try:
            await websocket.send_text(json.dumps({
                "type": "js",
                "code": f"appendLog({json.dumps(terminal)});"
            }))
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error enviando historial de terminal: {e}")
    for s_sender, s_text in chat:
        try:
            await websocket.send_text(json.dumps({
                "type": "js",
                "code": f"addChatMessage({json.dumps(s_sender)}, {json.dumps(s_text)});"
            }))
        except Exception:
            break
    await websocket.send_text(_FIN_REPINTADO)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()

    # Sin contraseña configurada, el panel y su WebSocket (que da acceso a todo Atlas)
    # solo se sirven a la red local, igual que la API.
    if not _requiere_autenticacion() and not _ip_local_sin_contrasena_ws(websocket):
        try:
            await websocket.close(code=4003, reason="Acceso remoto deshabilitado: configura ATLAS_WEB_PASSWORD")
        except Exception:
            pass
        return

    if _requiere_autenticacion():
        # Autentica solo con la cookie HttpOnly `atlas_session`. No se acepta el token
        # por query: acabaría en los logs del proxy.
        token = websocket.cookies.get("atlas_session")
        if not _es_token_valido(token):
            try:
                await websocket.send_text(json.dumps({
                    "type": "js",
                    "code": "if (typeof mostrarPantallaBloqueo === 'function') mostrarPantallaBloqueo('Sesión inválida o expirada.');"
                }))
                await websocket.close(code=4003)
            except Exception:
                pass
            return

    # Solo una pestaña del panel conectada a la vez. Un cliente nuevo se cierra con
    # código 1008 y motivo `ERR_CONNECTION_REFUSED`.
    if len(_clientes_ws) > 0:
        try:
            await websocket.close(code=1008, reason="ERR_CONNECTION_REFUSED")
        except Exception:
            pass
        return

    # Sitio y foto del chat para el repintado: `_candado_chat`, el de
    # `_anotar_en_el_chat`. Un mensaje sale en el repintado o en directo, no en los dos.
    with _candado_chat:
        _clientes_ws.add(websocket)
        chat_a_repintar = list(_chat_history)
        terminal_a_repintar = "".join(_terminal_history[-10000:])
    _server_log("[Atlas WebServer] 🟢 Panel web conectado e interactivo (Pestaña activa única).")

    if _gui_ref:
        try:
            from core.config import nombre_del_usuario
            user_name = nombre_del_usuario()
            broadcast_js(f"updateGreetingText({json.dumps(user_name)});")
            if hasattr(_gui_ref, "update_active_memory_widget"):
                _gui_ref.update_active_memory_widget()
            if hasattr(_gui_ref, "update_settings_view"):
                _gui_ref.update_settings_view()
            if hasattr(_gui_ref, "update_explorer_view"):
                _gui_ref.update_explorer_view()
            if hasattr(_gui_ref, "update_mcp_view"):
                _gui_ref.update_mcp_view()
            if hasattr(_gui_ref, "update_whatsapp_view"):
                _gui_ref.update_whatsapp_view()
            if hasattr(_gui_ref, "sync_tasks_ui"):
                _gui_ref.sync_tasks_ui()
            # El resumen del día se calcula en el servidor (contadores de cada cliente de API).
            # El HTML arranca con valores fijos, así que se envía al conectar.
            _api_chat = getattr(_agent_ref, "api", None) if _agent_ref else None
            if _api_chat is not None and hasattr(_api_chat, "resumen_del_dia"):
                _gui_ref.update_day_summary(*_api_chat.resumen_del_dia())
            # Memoria y habilidades no van al conectar (mucho texto): el panel las pide en
            # `changeNav` o `ws.onopen`. Sin misión, el contexto OS va a 0.
            orch = getattr(_agent_ref, "os_orchestrator", None) if _agent_ref else None
            mision_activa = bool(orch and getattr(orch, "_in_mission", False))
            if not mision_activa:
                broadcast_js("if (typeof updateOsContextProgress === 'function') updateOsContextProgress(0);")
            # Al conectar, el chip de permisos muestra el modo real: el HTML arranca en «Manual».
            if orch is not None and getattr(orch, "permissions", None) is not None:
                _gui_ref.update_permission_mode(orch.permissions.mode.value,
                                                bool(getattr(orch, "permission_mode_pinned", False)))
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error enviando estado inicial: {e}")

    sondeo_pendiente = False
    try:
        # Con plazo: un panel que deja de leer a mitad del repintado no debe bloquear la
        # conexión. Va dentro del `try` para que el `finally` libere su sitio.
        try:
            await asyncio.wait_for(
                _repintar_panel(websocket, terminal_a_repintar, chat_a_repintar),
                timeout=_PLAZO_REPINTADO_SEG,
            )
        except asyncio.TimeoutError:
            _server_log("[Atlas WebServer] El panel no terminó de recibir el historial: se libera su conexión.")
            return
        # Tras el repintado, para que lo que Atlas diga llegue en directo.
        _soltar_avisos_en_espera()
        while True:
            espera = _ESPERA_PANEL_SEG if sondeo_pendiente else _SILENCIO_PANEL_SEG
            try:
                raw_data = await asyncio.wait_for(websocket.receive_text(), timeout=espera)
            except asyncio.TimeoutError:
                if sondeo_pendiente:
                    # No se espera un cierre ordenado: quien no contesta al ping tampoco contesta
                    # al cierre. Al salir, uvicorn corta la conexión.
                    _server_log("[Atlas WebServer] El panel no contesta: se libera su conexión.")
                    break
                sondeo_pendiente = True
                try:
                    # El envío de la sonda tiene plazo: con el socket atascado, esperar a que se
                    # vacíe no terminaría nunca.
                    await asyncio.wait_for(websocket.send_text(_SONDA_PANEL), timeout=_ESPERA_PANEL_SEG)
                except Exception:
                    break
                continue
            sondeo_pendiente = False
            try:
                data = json.loads(raw_data)
            except Exception:
                data = {"type": "raw", "message": raw_data}

            msg_type = data.get("type")
            if msg_type == "ping":
                try:
                    await websocket.send_text(json.dumps({"type": "pong"}))
                except Exception:
                    break
                continue
            elif msg_type == "bridge_call":
                mensaje = data.get("message", "")
                if mensaje == "REQUEST_MEMORY":
                    # Se procesa fuera del bucle: `update_memory_view` lee la bóveda entera del
                    # disco, y el bucle atiende también el túnel de los Sentinel.
                    await asyncio.to_thread(_procesar_mensaje_puente, mensaje)
                elif mensaje.startswith(_VAN_A_LA_COLA):
                    _a_la_fila_de_entrada(mensaje)
                else:
                    _procesar_mensaje_puente(mensaje)
    except (WebSocketDisconnect, ConnectionResetError, asyncio.CancelledError):
        pass
    except Exception:
        pass
    finally:
        _clientes_ws.discard(websocket)
        if len(_clientes_ws) == 0:
            _server_log("[Atlas WebServer] ⚪ Panel web desconectado (en espera).")


# Órdenes de WhatsApp fuera del bucle, en hilo y fila propios: un candado solo no
# garantiza el orden. Cada carril (`_Carril`) tiene su fila.
class _Carril:
    """Órdenes del panel en su propio hilo, de una en una y en el orden en que llegaron."""

    def __init__(self, nombre: str):
        self.nombre = nombre
        self._candado = threading.Lock()
        self._ultima: Optional[threading.Thread] = None
        # Lo que ya espera en la fila sin haber empezado, por su clave (ver `meter`).
        self._esperando: Set[str] = set()

    def meter(self, message: str, accion, clave: Optional[str] = None) -> bool:
        """Pone `accion` en la fila; devuelve False sin ponerla si ya espera otra con la
        misma `clave`, que leerá los datos más nuevos.
        """
        with self._candado:
            if clave is not None:
                if clave in self._esperando:
                    return False
                self._esperando.add(clave)
            anterior = self._ultima

            def _correr():
                if anterior is not None:
                    anterior.join()
                if clave is not None:
                    with self._candado:
                        self._esperando.discard(clave)
                try:
                    accion()
                except Exception as e:
                    _server_log(f"[Atlas WebBridge] Error procesando '{message[:40]}': {e}")

            hilo = threading.Thread(target=_correr, name=self.nombre, daemon=True)
            self._ultima = hilo
            hilo.start()
        return True


_CARRIL_WHATSAPP = _Carril("whatsapp-del-panel")
_CARRIL_PROXY = _Carril("proxy-del-panel")


# Mensajes del usuario en un solo hilo, en orden y fuera del bucle del servidor.
# `on_input_submitted` puede esperar adjuntos; el bucle no debe esperar.
_VAN_A_LA_COLA = ("USER_INPUT:", "INSTALL_SKILL:", "INSTALL_MCP:")
_fila_de_entrada = None
_candado_fila_de_entrada = threading.Lock()


def _a_la_fila_de_entrada(message: str) -> None:
    global _fila_de_entrada
    with _candado_fila_de_entrada:
        if _fila_de_entrada is None:
            import queue
            _fila_de_entrada = queue.SimpleQueue()
            # Hilo daemon: un adjunto que no termina de prepararse no puede bloquear el apagado.
            threading.Thread(target=_atender_la_fila_de_entrada, args=(_fila_de_entrada,),
                             name="entrada-del-panel", daemon=True).start()
    _fila_de_entrada.put(message)


# Tras `_AVISO_FILA_SEG` en la fila, avisa en el chat una vez por mensaje. El
# aviso no libera la fila: lo hace `WebGUIAdapter.PLAZO_DE_ADJUNTO_SEG`.
_AVISO_FILA_SEG = 30.0


def _atender_la_fila_de_entrada(fila) -> None:
    while True:
        message = fila.get()
        aviso = threading.Timer(_AVISO_FILA_SEG, _avisar_fila_parada, args=(fila,))
        aviso.daemon = True
        aviso.start()
        try:
            _procesar_mensaje_puente(message)
        except Exception as e:
            _server_log(f"[Atlas WebBridge] Error procesando '{str(message)[:40]}': {e}")
        finally:
            aviso.cancel()


def _avisar_fila_parada(fila) -> None:
    try:
        detras = fila.qsize()
    except Exception:
        detras = 0
    _server_log(f"[Atlas WebBridge] La fila de entrada lleva {_AVISO_FILA_SEG:g} s con el mismo mensaje "
                f"({detras} detrás).")
    texto = ("Sigo con lo que mandaste antes, que aún no ha entrado (un adjunto grande, por ejemplo, tarda en "
             "prepararse): lo que escribas ahora entra en cuanto acabe.")
    if detras:
        texto += f" Hay {detras} mensaje{'s' if detras > 1 else ''} tuyo{'s' if detras > 1 else ''} esperando detrás."
    try:
        broadcast_chat_message("system", texto)
    except Exception:
        pass


def _anotar_llegada(mensaje) -> None:
    """Anota la hora de llegada para la línea [Turno] (`conversational_loop.anotar_llegada`).
    Si falla, el mensaje no se pierde.
    """
    try:
        from core.conversational_loop import anotar_llegada
        anotar_llegada(mensaje)
    except Exception:
        pass


def _en_el_carril_de_whatsapp(message: str, accion) -> None:
    _CARRIL_WHATSAPP.meter(message, accion)


def _en_el_carril_del_proxy(message: str, accion, clave: Optional[str] = None) -> bool:
    """Pone una orden de Ajustes del proxy de Antigravity en su carril, fuera del bucle
    del servidor.
    """
    return _CARRIL_PROXY.meter(message, accion, clave)


def _al_proxy(metodo: str, ruta: str, cuerpo: Optional[dict] = None, plazo: float = 5.0):
    """Petición al proxy de Antigravity: devuelve (estado HTTP, dict), o (0, {"error"})
    si no contesta.

    Las órdenes del panel pasan por aquí, nunca desde el bucle del servidor.
    """
    from core.servicios import al_proxy
    return al_proxy(metodo, ruta, cuerpo, plazo)


# Si la cuota de la cuenta activa tiene más de esta antigüedad, al pintar Ajustes se pide
# otra lectura aparte. El proxy guarda la cuota 90 s.
_CUOTA_DEL_PROXY_VIEJA_SEG = 90.0
# Una sola lectura de cuota a la vez, fuera del carril (puede tardar decenas de
# segundos). `en_marcha` sigue activo hasta pintar el resultado.
_lectura_de_cuota_del_proxy = {"en_marcha": False, "candado": threading.Lock()}


def _procesar_mensaje_puente(message: str):
    """Procesa los mensajes emitidos por el panel web."""
    if not message:
        return

    # Arrastre y ventana: se descartan sin registrar, por si una pestaña vieja los envía.
    if message.startswith("DRAG_") or message.startswith("WINDOW_ACTION:"):
        return

    # Silenciar eventos de polling periódico de la GUI para no inundar la terminal
    _ACCIONES_SILENCIOSAS = (
        "REQUEST_WHATSAPP_STATUS",
        "REQUEST_MEMORY",
        "REQUEST_FILES",
        "REQUEST_SETTINGS",
        "REQUEST_SKILLS",
        "REQUEST_MCP",
        # Ajustes -> Modelos lo pide cada 15 s mientras se mira.
        "REQUEST_PROXY",
    )
    if not (message.startswith(tuple(_ACCIONES_SILENCIOSAS)) or message in _ACCIONES_SILENCIOSAS):
        _server_log(f"[Atlas WebBridge] Acción: {message[:80]}")
    gui = _gui_ref
    if not gui:
        return

    try:
        if message.startswith("USER_INPUT:"):
            val = message[len("USER_INPUT:"):]
            # El mensaje del usuario se anota aquí para el repintado, no en `on_input_submitted`:
            # por allí entran también INSTALL_SKILL e INSTALL_MCP.
            if val:
                _anotar_en_el_chat("user", val)
            gui.on_input_submitted(val)

        # Los enlaces los abre el propio panel (`abrirEnlace` en web/panel.html), no el
        # servidor, que puede no ser la máquina del usuario.

        elif message == "PICK_FILES":
            gui.pedir_archivos()

        elif message.startswith("QUITAR_ADJUNTO:"):
            gui.quitar_adjunto(message[len("QUITAR_ADJUNTO:"):].strip())

        elif message == "TOGGLE_MIC":
            gui.alternar_microfono()

        elif message.startswith("SET_MODE:"):
            gui.set_permission_mode_from_gui(message[len("SET_MODE:"):].strip())

        # Archivos
        elif message == "REQUEST_FILES":
            gui.update_explorer_view()

        elif message.startswith("NAVIGATE_DIR:"):
            val = message[len("NAVIGATE_DIR:"):]
            if val == "..":
                parent_dir = os.path.dirname(getattr(gui, "explorer_path", os.getcwd()))
                gui.update_explorer_view(parent_dir)
            else:
                gui.update_explorer_view(val)

        elif message.startswith("ACTIVATE_DIR:"):
            gui.activate_directory(message[len("ACTIVATE_DIR:"):])

        elif message == "DEACTIVATE_DIR":
            gui.activate_directory(getattr(gui, "workspace_root", os.getcwd()))

        # Ajustes
        elif message == "REQUEST_SETTINGS" or message.startswith("REQUEST_SETTINGS:"):
            gui.update_settings_view()

        elif message.startswith("SAVE_SETTINGS:"):
            gui.save_settings(message[len("SAVE_SETTINGS:"):])

        # Peticiones al proxy por su carril, con plazo. Un REQUEST_PROXY en fila no se repite.
        # La cuenta va con `encodeURIComponent`, entera.
        elif message == "REQUEST_PROXY":
            _en_el_carril_del_proxy(message, gui.update_proxy_view, clave=message)

        elif message.startswith("PROXY_USAR:"):
            cuenta = urllib.parse.unquote(message[len("PROXY_USAR:"):]).strip()
            _en_el_carril_del_proxy(message, lambda: gui.proxy_usar_cuenta(cuenta))

        elif message == "PROXY_ROTAR":
            # Dos órdenes iguales seguidas mientras la primera espera cuentan como un doble clic:
            # solo se ejecuta una.
            _en_el_carril_del_proxy(message, gui.proxy_rotar, clave=message)

        elif message.startswith("PROXY_QUITAR:"):
            datos_quitar = message[len("PROXY_QUITAR:"):]
            _en_el_carril_del_proxy(message, lambda: gui.proxy_quitar(datos_quitar))

        elif message == "PROXY_CUOTA":
            _en_el_carril_del_proxy(message, gui.proxy_refrescar_cuota)

        # Vincular Google: abre la URL en la PC principal, en el carril del proxy; espera
        # 30 s como mucho. Un doble clic no lanza dos.
        elif message == "PROXY_VINCULAR":
            _en_el_carril_del_proxy(message, gui.proxy_vincular, clave=message)

        elif message == "PROXY_VINCULAR_CANCELAR":
            _en_el_carril_del_proxy(message, gui.proxy_cancelar_vinculacion, clave=message)

        # Skills
        elif message == "REQUEST_SKILLS":
            gui.update_skills_view()

        elif message.startswith("SAVE_SKILL:"):
            gui.save_skill(message[len("SAVE_SKILL:"):])

        elif message.startswith("DELETE_SKILL:"):
            gui.delete_skill(message[len("DELETE_SKILL:"):])

        elif message.startswith("INSTALL_SKILL:"):
            gui.on_input_submitted(message[len("INSTALL_SKILL:"):])

        # MCP (Model Context Protocol)
        elif message == "REQUEST_MCP":
            gui.update_mcp_view()

        elif message.startswith("MCP_TOGGLE:"):
            val = message[len("MCP_TOGGLE:"):]
            nombre, _, activo = val.rpartition(":")
            gui.toggle_mcp(nombre, activo == "1")

        elif message.startswith("DELETE_MCP:"):
            gui.delete_mcp(message[len("DELETE_MCP:"):])

        elif message.startswith("INSTALL_MCP:"):
            val = message[len("INSTALL_MCP:"):].strip()
            if val:
                gui.on_input_submitted(f"Instala este servidor MCP: {val}")

        # Memoria (Obsidian Vault)
        elif message == "REQUEST_MEMORY":
            gui.update_memory_view()

        # WhatsApp
        elif message == "REQUEST_WHATSAPP_STATUS":
            gui.update_whatsapp_view()

        elif message == "WHATSAPP_CONNECT":
            _en_el_carril_de_whatsapp(message, gui.start_whatsapp_bridge)

        elif message.startswith("WHATSAPP_MODO:"):
            gui.set_whatsapp_modo(message[len("WHATSAPP_MODO:"):].strip())

        elif message == "WHATSAPP_DISCONNECT":
            _en_el_carril_de_whatsapp(message, gui.stop_whatsapp_bridge)

        elif message == "WHATSAPP_RECONNECT":
            _en_el_carril_de_whatsapp(message, gui.reconnect_whatsapp_bridge)

        elif message == "WHATSAPP_LOGOUT":
            _en_el_carril_de_whatsapp(message, gui.logout_whatsapp_bridge)

        elif message.startswith("WHATSAPP_MOTOR_URL:"):
            gui.guardar_url_del_motor(message[len("WHATSAPP_MOTOR_URL:"):])

        elif message.startswith("GUARDAR_WA_PROMPT:"):
            gui.guardar_prompt_de_whatsapp(message[len("GUARDAR_WA_PROMPT:"):])

        # Voz y Escucha
        elif message.startswith("GUARDAR_VOZ:"):
            gui.guardar_la_voz(message[len("GUARDAR_VOZ:"):])

        elif message.startswith("PROBAR_VOZ:"):
            gui.probar_la_voz(message[len("PROBAR_VOZ:"):])

        elif message.startswith("GUARDAR_ESCUCHA:"):
            gui.guardar_la_escucha(message[len("GUARDAR_ESCUCHA:"):])

        elif message == "GUIA_VISTA":
            gui.marcar_guia_vista()

        elif message.startswith("BARRA_ENCOGIDA:"):
            gui.guardar_la_barra(message[len("BARRA_ENCOGIDA:"):] == "1")

        elif message.startswith("ATLAS_FOCO:"):
            gui.compactar_la_ventana(message[len("ATLAS_FOCO:"):] == "1")

        # Botones de una tarea programada del panel de Tareas. Solo acepta un id exacto
        # (`p12`): un texto parcial podría casar con varias tareas.
        elif message.startswith(("PROGRAMADA_CANCELAR:", "PROGRAMADA_PAUSAR:", "PROGRAMADA_REANUDAR:")):
            accion = {"PROGRAMADA_CANCELAR": "cancelar", "PROGRAMADA_PAUSAR": "pausar",
                      "PROGRAMADA_REANUDAR": "reanudar"}[message.split(":", 1)[0]]
            pid = message.split(":", 1)[1].strip()
            if pid.startswith("programada:"):
                pid = pid[len("programada:"):]
            import core.tareas as _tareas_btn
            plan = getattr(_tareas_btn, "PLANIFICADOR_DEL_PANEL", None)
            if plan is None or not re.fullmatch(r"p[0-9]+", pid):
                gui.run_js("showToast('No pude encontrar esa tarea programada', 'error')")
            else:
                try:
                    r = plan.cambiar(accion, pid)
                except Exception as e:
                    r = {"ok": False, "decir": getattr(e, "para_el_usuario", "") or str(e)}
                hecho = {"cancelar": "eliminada", "pausar": "pausada", "reanudar": "reanudada"}[accion]
                texto = f"Tarea {pid} {hecho}" if r.get("ok") else (r.get("decir") or "No se pudo")
                gui.run_js(f"showToast(escaparHtml({json.dumps(texto)}), {json.dumps('success' if r.get('ok') else 'error')})")
                gui.sync_tasks_ui()
    except Exception as e:
        _server_log(f"[Atlas WebBridge] Error procesando '{message[:40]}': {e}")


def _difundir(payload: str) -> None:
    """Envía un mensaje serializado a los navegadores conectados; vale desde cualquier hilo.

    Los sockets viven en el bucle del servidor: el envío se agenda allí.
    """
    destinos = list(_clientes_ws)

    async def _send():
        desconectados = []
        for ws in destinos:
            try:
                await ws.send_text(payload)
            except Exception:
                desconectados.append(ws)
        for ws in desconectados:
            _clientes_ws.discard(ws)

    global _loop_servidor
    if _loop_servidor and _loop_servidor.is_running():
        asyncio.run_coroutine_threadsafe(_send(), _loop_servidor)
    else:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(_send())
            else:
                loop.run_until_complete(_send())
        except Exception:
            pass


def broadcast_js(js_code: str):
    """Transmite código JavaScript para ejecutar en todos los navegadores conectados."""
    if not _clientes_ws:
        return
    _difundir(json.dumps({"type": "js", "code": js_code}))


def hay_panel_conectado() -> bool:
    """Indica si hay una pestaña del panel conectada ahora."""
    return bool(_clientes_ws)


def _soltar_avisos_en_espera() -> None:
    """Al conectarse el panel, los avisos que esperaban a alguien
    (`ConversationalLoop.soltar_avisos_en_espera`) vuelven a la cola de entrada."""
    conv = getattr(_agent_ref, "loop", None) if _agent_ref else None
    soltar = getattr(conv, "soltar_avisos_en_espera", None)
    if not callable(soltar):
        return
    try:
        soltar()
    except Exception as e:
        _server_log(f"[Atlas WebServer] Los avisos en espera no se pudieron soltar: {e}")


def broadcast_audio(mp3_bytes: bytes):
    """Envía un MP3 en Base64 a los navegadores conectados; el servidor no tiene tarjeta
    de sonido.

    Suena en el navegador, en `reproducirAudioBase64` del panel. La emite
    `VozAtlas._reproducir`.
    """
    if not _clientes_ws or not mp3_bytes:
        return
    _difundir(json.dumps({"type": "audio", "data": base64.b64encode(mp3_bytes).decode("ascii")}))


# Historial del chat en memoria, para repintar al conectarse. Lo tocan varios hilos:
# va con candado. Un reinicio de Atlas lo borra.
_chat_history = []
_candado_chat = threading.Lock()
_TOPE_CHAT = 500


def _anotar_en_el_chat(sender: str, text: str, difundir: bool = False):
    with _candado_chat:
        _chat_history.append((sender, text))
        if len(_chat_history) > _TOPE_CHAT:
            _chat_history.pop(0)
        if difundir:
            # Dentro del candado: un panel que se conecta ahora (`websocket_endpoint`) debe ver
            # este mensaje en su historial o en el envío.
            broadcast_js(f"addChatMessage({json.dumps(sender)}, {json.dumps(text)});")


def _sustituir_bloque_en_el_chat(tipo: str, block_id: str, html_final: str) -> None:
    """Cambia `block_id` en el historial por el bloque cerrado. `tipo` va sin firma; el
    de un agente, `system_thinking@nombre`, se conserva tal cual para que el bloque
    vuelva a su tarjeta.
    """
    if not html_final:
        return
    marca = f'id="{block_id}"'
    with _candado_chat:
        # Busca desde el final: los ids th1..thN y tc1..tcN se repiten en versiones
        # antiguas del historial. Desde el principio pisaría un bloque viejo.
        for idx in range(len(_chat_history) - 1, -1, -1):
            sender, contenido = _chat_history[idx]
            if sender.split("@", 1)[0] == tipo and marca in contenido:
                _chat_history[idx] = (sender, html_final)
                break


def compactar_tarjeta_del_chat(nombre: str, quedan: int = 40) -> int:
    """Quita las entradas de la tarjeta `nombre` salvo las últimas `quedan`; devuelve
    cuántas quitó.

    No toca `system_agente` ni las entradas de Atlas. Lo que se ve en vivo no cambia.
    """
    marca = "@" + str(nombre or "").strip()
    if marca == "@":
        return 0
    with _candado_chat:
        suyas = [i for i, (sender, _texto) in enumerate(_chat_history) if str(sender).endswith(marca)]
        sobran = set(suyas[:-int(quedan)] if int(quedan) > 0 else suyas)
        if not sobran:
            return 0
        _chat_history[:] = [entrada for i, entrada in enumerate(_chat_history) if i not in sobran]
    return len(sobran)


def broadcast_chat_message(sender: str, text: str):
    _anotar_en_el_chat(sender, text, difundir=True)


_terminal_history = []


def broadcast_terminal_text(text: str):
    if not text:
        return
    _terminal_history.append(text)
    if len(_terminal_history) > 10000:
        _terminal_history.pop(0)
    broadcast_js(f"appendLog({json.dumps(text)});")


class SimpleSignal:
    """Emulador de señales de Qt para desacoplar Atlas de PyQt en la nube y la web."""
    def __init__(self, callback=None):
        self._callbacks = [callback] if callback else []

    def connect(self, fn):
        self._callbacks.append(fn)

    def emit(self, *args, **kwargs):
        for fn in self._callbacks:
            try:
                fn(*args, **kwargs)
            except Exception as e:
                # Registra en el log el error de una señal de la GUI sin interrumpir a quien la
                # emite.
                _server_log(f"[Atlas WebServer] Error en una señal de la GUI "
                            f"({getattr(fn, '__qualname__', fn)}): {type(e).__name__}: {e}")


class WebGUIAdapter:
    """Interfaz web y lógica de Atlas Cloud, sin PyQt6: sustituye a AtlasGUI en la web
    y en los VPS.
    """
    _AGENT_ROLES = [
        {"id": "conversational", "name": "Conversacional (Chat Principal)", "attr": "api"},
        {"id": "memory_cortex", "name": "Córtex de Memoria (Inyección de Memoria del Chat)", "attr": None},
        {"id": "os_agent", "name": "Agente OS (Desarrollo)", "attr": "api_os_agent"},
        {"id": "navigate", "name": "Navegación (Agente Web)", "attr": "api_navigate"},
        {"id": "desktop", "name": "Escritorio de la PC (maneja tus programas)", "attr": "api_desktop"},
        {"id": "fast_search", "name": "Búsqueda Rápida (servicio FastAPI)", "attr": None},
        {"id": "search_cortex", "name": "Córtex de Búsqueda (decide la ruta de la consulta)", "attr": None},
        {"id": "desktop_hands", "name": "Manos del escritorio (con jev encuentran el elemento que se nombra; sin "
                                        "jev activo, apagadas y el modelo del escritorio lo elige por número)",
         "attr": None},
        # Revisor de diseño; necesita un modelo con visión. Sin cliente propio (`attr`
        # None) usa `NvidiaAPI.compartido`.
        {"id": "desktop_critic", "name": "Crítico de diseño del escritorio (mira cómo quedó un documento antes de "
                                         "darlo por terminado; necesita un modelo que vea imágenes)", "attr": None},
        {"id": "whatsapp_contacts", "name": "WhatsApp (Contactos)", "attr": "api_whatsapp_contacts"},
    ]

    @staticmethod
    def panel_conectado() -> bool:
        """Indica si hay una pestaña del panel conectada; lo mira el bucle antes de hablar por su cuenta."""
        return hay_panel_conectado()

    MINIMO_HABLANDO_MS = 1400
    LETRAS_DE_DOCUMENTO = 40000
    DOCUMENTOS_A_LA_VEZ = 5
    # Adjuntos que aún se están preparando al enviar. `_incorporar_adjuntos` los espera.
    PLAZO_DE_ADJUNTO_SEG = 120

    def __init__(self, agent=None):
        self.agent = agent
        self.agent_loop = None
        self.input_queue = asyncio.Queue()
        self.workspace_root = os.path.abspath(os.path.join(os.getcwd(), "workspace"))
        # Con ATLAS_WORKSPACE_DIR en el entorno, Atlas arranca con ese proyecto activo; es la
        # variable que fija `activate_directory`.
        env_ws = os.getenv("ATLAS_WORKSPACE_DIR")
        if env_ws and os.path.isdir(env_ws):
            self.workspace_dir = os.path.abspath(env_ws)
        else:
            self.workspace_dir = self.workspace_root
        self.explorer_path = self.workspace_root
        self.project_activation_time = 0
        self.project_history = {}
        self.tasks_registry = {}
        self.current_task_id = None
        self._whatsapp = None
        # Imágenes del chat «Tú» sin consumir por un turno. Es lista: no deben pisarse
        # (`tomar_imagen_de_whatsapp`, core/conversational_loop.py).
        self.whatsapp_imagenes_pendientes = []
        self.adjuntos_en_espera = []
        self._adjunto_seq = 0
        self.imagenes_pendientes = None
        self.page_loaded = True
        self._estado_agente = "idle"
        self._escuchando = False
        self._oido = None
        self._gen_hablando = 0
        self._empezo_a_hablar = 0.0
        self._turno_en_curso = False

        # Señales de comunicación simuladas (compatibles con PyQt Signals)
        self.append_text_signal = SimpleSignal(lambda text: self.append_text(text))
        self.append_chat_signal = SimpleSignal(lambda sender, text: self.append_chat_message(sender, text))
        self.set_state_signal = SimpleSignal(lambda state: self.set_agent_state(state))
        self.set_firing_nodes_signal = SimpleSignal(lambda nodes: self.set_firing_nodes(nodes))
        self.update_status_signal = SimpleSignal(lambda status: self.set_status_text(status))
        self.update_permission_mode_signal = SimpleSignal(lambda mode, manual=False: self.update_permission_mode(mode, manual))
        self.clear_terminal_signal = SimpleSignal(lambda: self.clear_terminal())
        self.exit_signal = SimpleSignal(lambda: None)
        self.run_js_signal = SimpleSignal(lambda code: self.run_js(code))
        self.update_context_signal = SimpleSignal(lambda cur, max_c: self.update_context(cur, max_c))
        self.update_os_context_signal = SimpleSignal(lambda cur, max_c: self.update_os_context(cur, max_c))
        self.update_navigate_context_signal = SimpleSignal(lambda cur, max_c: self.update_navigate_context(cur, max_c))
        self.update_day_summary_signal = SimpleSignal(lambda f, c, s: self.update_day_summary(f, c, s))
        self.update_active_memories_signal = SimpleSignal(lambda m: self.update_active_memories(m))
        self.update_task_signal = SimpleSignal(lambda *args: self.update_task_progress(*args))
        self.update_task_steps_signal = SimpleSignal(lambda steps, task_id="": self.update_task_steps(steps, task_id))

    # Salida hacia JavaScript / WebSocket
    def run_js(self, js_code: str):
        broadcast_js(js_code)

    def append_text(self, text: str):
        if not text:
            return

        # Filtrar mensajes internos de infraestructura para no ensuciar la terminal del usuario
        text_strip = text.strip()
        if (text_strip.startswith("[Atlas WebServer]") or 
            text_strip.startswith("[Atlas WebBridge]") or 
            "modo personal: mensaje de atlas no administrado" in text_strip or
            text_strip.startswith("REQUEST_") or
            text_strip.startswith("DRAG_") or
            text_strip.startswith("WINDOW_ACTION:") or
            text_strip.startswith("USER_INPUT:")):
            return

        import re
        import html

        # Detecta las actualizaciones de spinner Braille (U+2800 a U+28FF).
        is_spinner_update = any('\u2800' <= char <= '\u28ff' for char in text)
        if is_spinner_update:
            clean_spinner = text.replace('\r', '').replace('\n', '').strip()
            escaped = html.escape(clean_spinner)
            spinner_html = re.sub(
                r'([\u2800-\u28ff])',
                r'<span style="color:#22d3ee; font-weight:bold;">\1</span>',
                escaped
            )
            self.run_js(f"updateStatus({json.dumps(spinner_html)});")
            return

        if '\r' in text and not text.replace('\r', '').replace('\n', '').strip():
            self.run_js("updateStatus('Estoy lista para ayudarte');")
            return

        insert_text = text.replace('\r', '')
        if not insert_text:
            return

        broadcast_terminal_text(insert_text)

    def mostrar_en_terminal(self, texto: str):
        self.append_text(texto + "\n")

    def append_chat_message(self, sender: str, text: str):
        broadcast_chat_message(sender, text)

    def actualizar_bloque_pensamiento(self, block_id: str, final_reasoning: str, seconds=None, tokens=None, label="Atlas"):
        """Sustituye en el historial el bloque de razonamiento vacío por el completo; lo
        llama core/thinking_view.py al cerrarlo.
        """
        try:
            from core.thinking_view import render_thinking_html
            html_final = render_thinking_html(final_reasoning, seconds=seconds, tokens=tokens, label=label, live=False)
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error actualizando bloque de pensamiento: {e}")
            return
        _sustituir_bloque_en_el_chat("system_thinking", block_id, html_final)

    def actualizar_bloque_herramienta(self, block_id: str, html_final: str):
        """Actualiza en el historial la ficha de una herramienta con su versión cerrada.
        La llama `emit_tool_call_finish` (core/tool_call_view.py).
        """
        _sustituir_bloque_en_el_chat("system_tool_call", block_id, html_final)

    def actualizar_bloque_agente(self, block_id: str, html_final: str):
        """Actualiza en el historial la tarjeta de un agente o misión de escritorio (`ag-<nombre>`)
        con su versión cerrada.
        """
        _sustituir_bloque_en_el_chat("system_agente", block_id, html_final)

    def compactar_tarjeta_del_chat(self, nombre: str, quedan: int = 40) -> int:
        """Recorta la tarjeta `nombre` a sus últimas `quedan` entradas."""
        return compactar_tarjeta_del_chat(nombre, quedan)

    def mostrar_burbuja(self, quien: str, texto: str):
        self.append_chat_message(quien, texto)

    def set_agent_state(self, state: str):
        if state not in ['idle', 'thinking', 'speaking']:
            return
        anterior = getattr(self, "_estado_agente", None)
        if state == 'thinking':
            self._turno_en_curso = True
        elif state == 'speaking':
            self._turno_en_curso = True
            self._empezo_a_hablar = time.monotonic()
            self._gen_hablando = getattr(self, '_gen_hablando', 0) + 1
        elif state == 'idle':
            desde = getattr(self, '_empezo_a_hablar', 0.0)
            if anterior == 'speaking' and desde:
                falta = (self.MINIMO_HABLANDO_MS / 1000.0) - (time.monotonic() - desde)
                if falta > 0:
                    gen = getattr(self, '_gen_hablando', 0)
                    threading.Timer(falta, lambda: self._reposo_diferido(gen)).start()
                    return
            self._turno_en_curso = False

        self._estado_agente = state
        self.run_js(f"setState({json.dumps(state)});")

    def _reposo_diferido(self, gen: int):
        if getattr(self, '_gen_hablando', 0) != gen:
            return
        self.set_agent_state('idle')

    def set_firing_nodes(self, nodes):
        self.run_js(f"window.firingNodes = {json.dumps([str(n).lower() for n in nodes])};")

    def set_status_text(self, text: str):
        import html as _html
        limpio = (text or "").strip()
        if not limpio:
            return
        if len(limpio) > 70:
            limpio = limpio[:67] + "..."
        # Se escapa como texto: `updateStatus` usa innerHTML y llegan frases del modelo y nombres
        # de ficheros. El girador del arranque va por `run_js`.
        self.run_js(f"updateStatus({json.dumps(_html.escape(limpio))});")

    def clear_terminal(self):
        global _terminal_history
        _terminal_history.clear()
        self.run_js("termClear();")

    def update_permission_mode(self, mode: str, pinned: bool = False):
        safe_mode = str(mode or "manual").strip().lower()
        self.run_js(f"window.actualizarModoPermisos && window.actualizarModoPermisos({json.dumps(safe_mode)}, {str(bool(pinned)).lower()});")

    def set_permission_mode_from_gui(self, mode: str):
        try:
            # Mismo camino que `/mode`: `handle_cmd_mode` valida el modo y lo aplica a las misiones
            # vivas.
            bucle = getattr(self.agent, "loop", None)
            if bucle is not None and (mode or "").strip():
                bucle.handle_cmd_mode(mode)
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error fijando modo de permisos: {e}")

    def update_context(self, current, max_ctx):
        percentage = (current / max_ctx) * 100 if max_ctx > 0 else 0
        self.run_js(f"updateContextProgress({percentage});")

    def update_os_context(self, current, max_ctx):
        if current == 0:
            self.run_js("updateOsContextProgress(0);")
            return
        percentage = (current / max_ctx) * 100 if max_ctx > 0 else 0
        self.run_js(f"updateOsContextProgress({percentage});")

    def update_navigate_context(self, current, max_ctx):
        if current == 0:
            self.run_js("updateNavigateContextProgress(0);")
            return
        percentage = (current / max_ctx) * 100 if max_ctx > 0 else 0
        self.run_js(f"updateNavigateContextProgress({percentage});")

    def update_day_summary(self, files, commands, searches):
        self.run_js(f"updateDaySummary({int(files)}, {int(commands)}, {int(searches)});")

    def start_task(self, task_id, name, mode="ATLAS CHAT"):
        clean_name = re.sub(r'^[🔴🟢🟡]\s*', '', name)
        self.current_task_id = task_id
        previos = self.tasks_registry.get(task_id, {})
        self.tasks_registry[task_id] = {
            "id": task_id,
            "name": clean_name,
            "progress": previos.get("progress", 5),
            "status": "running",
            "mode": mode,
            "timestamp": previos.get("timestamp", time.time()),
            "steps": previos.get("steps", []),
        }
        self.sync_tasks_ui()

    def update_task_progress(self, task_id, progress, status="running", mode=None, ahora=None):
        if task_id not in self.tasks_registry:
            return
        tarea = self.tasks_registry[task_id]
        try:
            progress = int(progress)
        except (TypeError, ValueError):
            progress = 0
        if progress < 0 and status == "running":
            # Progreso −1 significa «no se sabe»: no se toca el porcentaje y el panel muestra
            # una barra sin cifra.
            tarea["indeterminado"] = not tarea.get("steps")
        elif status == "completed" or not tarea.get("steps"):
            tarea["progress"] = min(100, max(0, progress))
            tarea["indeterminado"] = False
        if status != "running":
            tarea["indeterminado"] = False
        tarea["status"] = status
        if mode:
            tarea["mode"] = mode
        # Subtítulo en vivo de la tarjeta («Word · Escribo el título»). Se quita cuando la
        # tarea deja de estar en curso.
        if status != "running":
            tarea.pop("ahora", None)
        elif ahora is not None:
            tarea["ahora"] = " ".join(str(ahora).split())[:160]
        if status == "completed":
            for paso in tarea.get("steps", []):
                paso["status"] = "completed"
        self.sync_tasks_ui()

    def update_task_steps(self, steps, task_id=""):
        task_id = task_id or self.current_task_id
        if not task_id or task_id not in self.tasks_registry:
            return

        normalizados = []
        for s in (steps or []):
            if not isinstance(s, dict):
                continue
            contenido = str(s.get("content", "")).strip()
            if not contenido:
                continue
            normalizados.append({
                "content": contenido,
                "status": s.get("status", "pending"),
                "active_form": str(s.get("active_form", "") or contenido).strip(),
            })

        self.tasks_registry[task_id]["steps"] = normalizados
        if normalizados:
            # Con pasos, el progreso sale de los completados y llega como mucho al 95 %.
            # Ver `update_task_progress`.
            self.tasks_registry[task_id]["indeterminado"] = False
            hechas = sum(1 for s in normalizados if s["status"] == "completed")
            progreso = int((hechas / len(normalizados)) * 95)
            en_curso = any(s["status"] == "in_progress" for s in normalizados)
            if en_curso:
                progreso = max(progreso, 5)
            self.tasks_registry[task_id]["progress"] = min(95, progreso)
        self.sync_tasks_ui()

    def sync_tasks_ui(self):
        tasks_list = sorted(self.tasks_registry.values(), key=lambda x: -x["timestamp"])
        try:
            import core.tareas as _tareas
            plan = getattr(_tareas, "PLANIFICADOR_DEL_PANEL", None)
            if plan is not None:
                tasks_list = tasks_list + plan.tarjetas_para_el_panel()
        except Exception:
            pass
        self.run_js(f"renderTasksList({json.dumps(tasks_list)});")

    def update_active_memories(self, note_names):
        self.run_js(f"renderActiveMemories({json.dumps(note_names)});")

    def get_project_last_activity(self, path: str, is_active: bool = True, activation_time: float = None) -> str:
        from core.canal_archivos import es_andamio

        if not os.path.exists(path) or not os.path.isdir(path):
            return "Desconocida"

        latest_mod_time = 0
        latest_file = ""
        try:
            for root, dirs, files in os.walk(path):
                # Omite dependencias y cachés (`es_andamio`) y los ficheros ocultos. Es el mismo
                # filtro que usan el explorador y el zip de entrega.
                dirs[:] = [d for d in dirs if not es_andamio(d)]
                for file in files:
                    if file.startswith('.'):
                        continue
                    filepath = os.path.join(root, file)
                    try:
                        mtime = os.path.getmtime(filepath)
                        if mtime > latest_mod_time:
                            latest_mod_time = mtime
                            latest_file = file
                    except Exception:
                        pass
        except Exception:
            pass

        def format_time(t_val):
            dt = datetime.fromtimestamp(t_val)
            now = datetime.now()
            time_str = dt.strftime("%I:%M %p")
            if time_str.startswith("0"):
                time_str = time_str[1:]
            if dt.date() == now.date():
                return f"a las {time_str}"
            else:
                date_str = dt.strftime("%d %b")
                return f"el {date_str} a las {time_str}"

        if latest_mod_time > 0:
            time_formatted = format_time(latest_mod_time)
            if is_active:
                elapsed = time.time() - latest_mod_time
                if elapsed < 60:
                    return f"Modificado: Hace un instante ({latest_file})"
                elif elapsed < 300:
                    mins = int(elapsed // 60)
                    return f"Modificado hace {mins} min ({latest_file})"
            return f"Última mod: {time_formatted} ({latest_file})"

        if activation_time is None:
            activation_time = getattr(self, "project_activation_time", 0)
        if not activation_time:
            activation_time = time.time()

        time_formatted = format_time(activation_time)
        if is_active:
            elapsed_act = time.time() - activation_time
            if elapsed_act < 60:
                return "Activado: Justo ahora"
            elif elapsed_act < 300:
                mins = int(elapsed_act // 60)
                return f"Activado hace {mins} min"
            return f"Activado a las {time_formatted}"
        return f"Visto el {time_formatted}"

    def update_active_memory_widget(self):
        active_dir = None
        if self.agent:
            if hasattr(self.agent, "os_orchestrator") and self.agent.os_orchestrator:
                active_dir = getattr(self.agent.os_orchestrator, "workspace_dir", None)
            if not active_dir and hasattr(self.agent, "controller") and self.agent.controller:
                active_dir = getattr(self.agent.controller, "workspace_dir", None)

        if not active_dir:
            active_dir = getattr(self, "workspace_dir", self.workspace_root)

        for p in self.project_history:
            self.project_history[p]["active"] = False

        if active_dir and active_dir != self.workspace_root and os.path.exists(active_dir):
            project_name = os.path.basename(active_dir)
            if active_dir not in self.project_history:
                self.project_history[active_dir] = {
                    "name": project_name,
                    "path": active_dir.replace("\\", "/"),
                    "last_activity": "",
                    "active": True,
                    "timestamp": time.time()
                }
            else:
                self.project_history[active_dir]["active"] = True
                self.project_history[active_dir]["timestamp"] = time.time()
                self.project_history[active_dir]["path"] = active_dir.replace("\\", "/")

        # Sin clientes WebSocket, `broadcast_js` descarta lo de abajo; lo de arriba se hace
        # siempre, aunque el panel esté cerrado.
        if not _clientes_ws:
            return

        for p in list(self.project_history.keys()):
            if not os.path.exists(p):
                continue
            is_active = self.project_history[p]["active"]
            act_time = self.project_history[p]["timestamp"]
            last_act = self.get_project_last_activity(p, is_active=is_active, activation_time=act_time)
            self.project_history[p]["last_activity"] = last_act

        projects_list = []
        for p, info in self.project_history.items():
            if not os.path.exists(p):
                continue
            projects_list.append({
                "name": info["name"],
                "path": info.get("path", p.replace("\\", "/")),
                "last_activity": info["last_activity"],
                "active": info["active"],
                "timestamp": info["timestamp"]
            })
        # Solo hay un directorio activo: si está en la PC del usuario, es el que se muestra aquí.
        # Activar en la PC apaga el del servidor.
        pc_activa = self._carpeta_activa_en_la_pc()
        if pc_activa:
            try:
                from core.node_manager import node_manager
                _n = node_manager.obtener_nodo_activo()
                nombre_pc = (getattr(_n, "name", "") or "tu PC") if _n is not None else "tu PC"
            except Exception:
                nombre_pc = "tu PC"
            projects_list.insert(0, {
                "name": f"{pc_activa.split('/')[-1]} · {nombre_pc}",
                "path": "pc:" + pc_activa,
                "last_activity": "Activo en tu PC",
                "active": True,
                "timestamp": time.time(),
            })
        projects_list.sort(key=lambda x: (not x["active"], -x["timestamp"]))

        js_code = f"renderActiveMemoryHistory({json.dumps(projects_list)});"
        self.run_js(js_code)

    def compactar_la_ventana(self, compactar: bool):
        pass

    def marcar_guia_vista(self):
        from core import primeros_pasos
        primeros_pasos.marcar_guia_vista()

    def guardar_la_barra(self, encogida: bool):
        from core import primeros_pasos
        primeros_pasos.guardar_barra_encogida(encogida)

    def on_input_submitted(self, text: str):
        if not text and not self.adjuntos_en_espera:
            return
        # Sin clave no se encola: el fallo llegaría luego al cliente HTTP con un error poco claro.
        # El aviso sale de `falta_la_clave_para_trabajar`.
        if self.falta_la_clave_para_trabajar():
            return
        texto_final = self._incorporar_adjuntos(text)
        if self.input_queue:
            _anotar_llegada(texto_final)
            try:
                loop = getattr(self, "agent_loop", None)
                if loop and loop.is_running():
                    try:
                        current = asyncio.get_running_loop()
                    except RuntimeError:
                        current = None
                    if current is not loop:
                        loop.call_soon_threadsafe(self.input_queue.put_nowait, texto_final)
                    else:
                        self.input_queue.put_nowait(texto_final)
                else:
                    self.input_queue.put_nowait(texto_final)
            except Exception as e:
                _server_log(f"[Atlas WebServer] Error encolando entrada: {e}")

    # Adjuntos de archivos
    def pedir_archivos(self):
        self.run_js("document.getElementById('atlas-file-input')?.click();")

    def quitar_adjunto(self, id_adjunto):
        try:
            objetivo = int(id_adjunto)
        except (TypeError, ValueError):
            return
        self.adjuntos_en_espera = [a for a in self.adjuntos_en_espera if a["id"] != objetivo]

    def _encolar_adjuntos(self, rutas: list):
        from core.documentos import se_puede_leer, nombre_del_tipo, preparar_para_el_modelo
        legibles = [r for r in rutas if se_puede_leer(r)]
        ignorados = [os.path.basename(r) for r in rutas if r not in legibles]
        if ignorados:
            self.append_chat_message(
                "system", "No sé leer " + ", ".join(ignorados[:4]) +
                ". Sé abrir PDF, Word, Excel, PowerPoint, imágenes y archivos de texto.")

        hueco = self.DOCUMENTOS_A_LA_VEZ - len(self.adjuntos_en_espera)
        if legibles and hueco <= 0:
            self.append_chat_message(
                "system", f"Ya tienes {self.DOCUMENTOS_A_LA_VEZ} adjuntos en la "
                "barra; envíalos o quita alguno antes de añadir más.")
            return
        legibles = legibles[:max(0, hueco)]

        # `listo` se activa cuando `preparado` está o no va a estar.
        # Se recorren los nuevos: un envío puede llevarse `adjuntos_en_espera` a mitad.
        nuevos = []
        try:
            for r in legibles:
                self._adjunto_seq += 1
                item = {
                    "id": self._adjunto_seq,
                    "ruta": r,
                    "nombre": re.sub(r'^\d+_', '', os.path.basename(r)),
                    "tipo": nombre_del_tipo(r),
                    "preparado": None,
                    "listo": threading.Event(),
                }
                self.adjuntos_en_espera.append(item)
                nuevos.append(item)
                self.run_js(f"agregarChipAdjunto({json.dumps(item['nombre'])}, {json.dumps(item['tipo'])}, {item['id']});")

            for item in nuevos:
                try:
                    item["preparado"] = preparar_para_el_modelo(item["ruta"], tope_texto=self.LETRAS_DE_DOCUMENTO)
                except Exception as e:
                    item["preparado"] = {"clase": "error", "nombre": item["nombre"], "problema": str(e)}
                item["listo"].set()
        finally:
            for item in nuevos:
                item["listo"].set()

    def _incorporar_adjuntos(self, texto: str) -> str:
        adjuntos = self.adjuntos_en_espera
        if not adjuntos:
            return texto
        self.adjuntos_en_espera = []
        self.run_js("limpiarChipsAdjuntos();")

        from core.documentos import preparar_para_el_modelo, recibir_documento
        textos, imagenes, problemas = [], [], []
        suyos = []              # (ruta, tipo, nombre) de lo que sube: se apunta al final
        for a in adjuntos:
            r = a.get("preparado")
            if r is None and a.get("listo") is not None:
                # Si `_encolar_adjuntos` ya lo prepara, se espera. Plazo `PLAZO_DE_ADJUNTO_SEG`:
                # pasado, es error sin reintentar, porque un bloqueo se repetiría.
                if a["listo"].wait(self.PLAZO_DE_ADJUNTO_SEG):
                    r = a.get("preparado")
                else:
                    r = {"clase": "error", "nombre": a["nombre"],
                         "problema": f"tardó más de {self.PLAZO_DE_ADJUNTO_SEG:g} s en prepararse; "
                                     "mándalo otra vez o en partes"}
            if r is None:
                try:
                    r = preparar_para_el_modelo(a["ruta"], tope_texto=self.LETRAS_DE_DOCUMENTO)
                except Exception as e:
                    r = {"clase": "error", "nombre": a["nombre"], "problema": str(e)}
            # Se guarda como documento de trabajo y se avisa con `recibir_documento`, como en
            # WhatsApp. Los PDF escaneados se guardan; las fotos no.
            recibido = recibir_documento(a["ruta"], a["nombre"], canal="el panel", preparado=r)
            aviso, guardado = recibido["aviso"], (recibido.get("registro") or {}).get("ruta_original") or ""
            tipo_guardado = "documento" if guardado else "imagen"
            if r.get("clase") == "texto":
                textos.append(r["texto"])
                if aviso:
                    textos.append(aviso)
            elif r.get("clase") == "imagen":
                if aviso:
                    textos.append(aviso)
                from core.paths import archivos_dir
                import shutil
                import datetime
                medios_dir = archivos_dir("medios")
                nombre_base = re.sub(r'[^\w\-_\. ]', '_', a.get("nombre") or "imagen.png")
                ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                # El nombre lleva el id del adjunto: dos ficheros con el mismo nombre en el mismo
                # segundo no se pisan.
                nom_persistente = f"front_{ts}_{a.get('id', 0)}_{nombre_base}"
                ruta_medios = os.path.join(medios_dir, nom_persistente)
                try:
                    if a.get("ruta") and os.path.isfile(a["ruta"]):
                        shutil.copy2(a["ruta"], ruta_medios)
                    else:
                        ruta_medios = a.get("ruta") or ""
                except Exception:
                    ruta_medios = a.get("ruta") or ""

                guardado = guardado or ruta_medios
                nota_im = (
                    f"[IMAGEN ADJUNTA DESDE LA INTERFAZ — {a.get('nombre', 'imagen')}]\n"
                    f"Ruta física del archivo de imagen en caliente: {ruta_medios}\n"
                    f"Analiza detalladamente todo lo que ves en la imagen. Si vas a modificarla, editarla o usarla como base, puedes usar o pasar esta ruta directamente."
                )
                for im in r.get("imagenes", []):
                    imagenes.append({
                        "b64": im["b64"],
                        "mime": im["mime"],
                        "ruta": ruta_medios,
                        "nota": nota_im
                    })
            else:
                problemas.append(f"{r.get('nombre', '?')}: {r.get('problema', 'error')}")

            if guardado:
                suyos.append((guardado, tipo_guardado, a.get("nombre") or ""))

            ruta_temp = a.get("ruta")
            if ruta_temp and os.path.isfile(ruta_temp):
                try:
                    if r.get("clase") != "imagen" or (ruta_medios and os.path.abspath(ruta_temp) != os.path.abspath(ruta_medios)):
                        os.remove(ruta_temp)
                except OSError:
                    pass

        if imagenes:
            self.imagenes_pendientes = (self.imagenes_pendientes or []) + imagenes
        if problemas:
            self.append_chat_message("system", "No pude con: " + "; ".join(problemas))

        partes = []
        if textos:
            partes.append("\n\n".join(textos))
        if texto and texto.strip():
            partes.append(texto.strip())
        if not partes:
            partes.append("Mira lo que te adjunto y dime qué es o qué ves.")
        entero = "\n\n".join(partes)
        # Lo que sube por el panel también se registra en WhatsApp, con el texto exacto.
        # Usa `_whatsapp`: la propiedad crearía el router si no existe.
        agente_wa = getattr(getattr(self, "_whatsapp", None), "agente", None)
        if hasattr(agente_wa, "recordar_lo_que_mando_el_dueno"):
            for ruta, tipo, nombre in suyos:
                agente_wa.recordar_lo_que_mando_el_dueno(ruta, tipo, nombre=nombre, con=entero, canal="panel",
                                                         pie=texto or "")
        return entero

    # Explorador de archivos
    def update_explorer_view(self, target_dir=None):
        if target_dir:
            self.explorer_path = os.path.abspath(target_dir)

        project_root = os.path.abspath(os.getcwd())
        # `agentes/` es la otra raíz navegable, fuera de `workspace/`. Una ruta fuera de las dos
        # raíces vuelve a la raíz del workspace.
        raiz_agentes = os.path.abspath(os.path.join(project_root, CARPETA_DE_AGENTES))
        if not (_dentro_de(self.explorer_path, self.workspace_root)
                or _dentro_de(self.explorer_path, raiz_agentes)):
            self.explorer_path = self.workspace_root

        items = []
        try:
            if os.path.exists(self.explorer_path) and os.path.isdir(self.explorer_path):
                from core.canal_archivos import es_andamio
                for entry in os.scandir(self.explorer_path):
                    if es_andamio(entry.name):
                        continue   # cachés, dependencias, ocultos: no son trabajo
                    try:
                        is_dir = entry.is_dir()
                        size = entry.stat().st_size if not is_dir else 0
                        items.append({
                            "name": entry.name,
                            "path": entry.path,
                            "is_dir": is_dir,
                            "size": size
                        })
                    except Exception:
                        pass
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error listando directorio {self.explorer_path}: {e}")

        # Se entra desde la raíz, como a una carpeta más. Como no cuelga del workspace,
        # es el único punto de acceso desde el panel.
        if os.path.abspath(self.explorer_path) == self.workspace_root and os.path.isdir(raiz_agentes):
            items.append({"name": CARPETA_DE_AGENTES, "path": raiz_agentes, "is_dir": True, "size": 0})

        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))

        # El orquestador vuelve a la raíz del workspace al acabar cada misión, así que
        # solo se marca como activa una carpeta distinta de esa raíz.
        active_path = ""
        orch_dir = getattr(getattr(self.agent, "os_orchestrator", None), "workspace_dir", None)
        if orch_dir and os.path.abspath(orch_dir) != os.path.abspath(self.workspace_root):
            active_path = os.path.abspath(orch_dir)
        elif hasattr(self, "workspace_dir") and self.workspace_dir and os.path.abspath(self.workspace_dir) != os.path.abspath(self.workspace_root):
            active_path = os.path.abspath(self.workspace_dir)
        elif orch_dir:
            active_path = os.path.abspath(orch_dir)
        else:
            active_path = self.workspace_root

        rel_path = os.path.relpath(self.explorer_path, project_root)
        if rel_path == ".":
            rel_path = "workspace/"
        else:
            rel_path = rel_path.replace(os.sep, '/')

        # El chip «Activo» es único y se pinta igual en las dos pestañas, la del servidor
        # y la de la PC.
        self.run_js(f"renderExplorer({json.dumps(self.explorer_path)}, {json.dumps(rel_path)}, {json.dumps(active_path)}, {json.dumps(items)}, {json.dumps(self._carpeta_activa_en_la_pc())});")

    def activate_directory(self, path: str):
        path = os.path.abspath(path)
        self.workspace_dir = path
        os.environ["ATLAS_WORKSPACE_DIR"] = path

        if self.agent:
            if hasattr(self.agent, "os_orchestrator") and self.agent.os_orchestrator:
                self.agent.os_orchestrator.workspace_dir = path
            if hasattr(self.agent, "loop") and self.agent.loop:
                if hasattr(self.agent.loop, "os_orchestrator") and self.agent.loop.os_orchestrator:
                    self.agent.loop.os_orchestrator.workspace_dir = path
            if hasattr(self.agent, "controller") and self.agent.controller:
                self.agent.controller.workspace_dir = path

        rel_path = os.path.relpath(path, os.getcwd())
        rel_path = "workspace" if rel_path == "." else rel_path.replace(os.sep, '/')

        if path == self.workspace_root:
            active_log = f"\n[ATLAS SYSTEM] 📂 Directorio de trabajo desactivado: {rel_path}\n"
            self.project_activation_time = 0
        else:
            active_log = f"\n[ATLAS SYSTEM] 📂 Directorio de trabajo activado: {rel_path}\n"
            self.project_activation_time = time.time()

        if path != self.workspace_root:
            self._soltar_carpeta_de_la_pc()   # un solo directorio activo
        self.append_text(active_log)
        self.update_explorer_view()
        self.update_active_memory_widget()

    # Un solo directorio activo: `workspace_dir` (servidor) o `carpeta_activa` (PC).
    # Activar uno desactiva el otro; desactivar no toca al otro.
    def _carpeta_activa_en_la_pc(self) -> str:
        try:
            from core.node_manager import node_manager
            nodo = node_manager.obtener_nodo_activo()
            return (getattr(nodo, "carpeta_activa", "") or "") if nodo is not None else ""
        except Exception:
            return ""

    def _soltar_carpeta_de_la_pc(self) -> None:
        try:
            from core.node_manager import node_manager
            nodo = node_manager.obtener_nodo_activo()
            if nodo is not None and getattr(nodo, "carpeta_activa", ""):
                node_manager.fijar_carpeta_activa(nodo.node_id, "")
        except Exception:
            pass

    # Ajustes y modelos
    def _api_client_for_role(self, role: str):
        info = next((r for r in self._AGENT_ROLES if r["id"] == role), None)
        attr = info["attr"] if info else "api"
        if not attr:
            return None
        return getattr(self.agent, attr, None) if self.agent else None

    def _role_model_and_provider(self, role: str):
        from core.config import get_model_for_role, get_provider_for_model
        model = get_model_for_role(role)
        api_obj = self._api_client_for_role(role)
        if api_obj and getattr(api_obj, "model", None) != model:
            if hasattr(api_obj, "reconfigure"):
                api_obj.reconfigure(model=model)
            else:
                api_obj.model = model
        if role == "conversational" and self.agent and hasattr(self.agent, "loop") and self.agent.loop:
            if hasattr(self.agent.loop, "api") and getattr(self.agent.loop.api, "model", None) != model:
                if hasattr(self.agent.loop.api, "reconfigure"):
                    self.agent.loop.api.reconfigure(model=model)
                else:
                    self.agent.loop.api.model = model
        return model, get_provider_for_model(model)

    def _role_generation_params(self, role: str, model: str):
        try:
            reasoning = get_reasoning_effort_for_model(model, role=role)
        except Exception:
            reasoning = None
        try:
            context = get_nvidia_max_context(model, role=role)
        except Exception:
            context = None
        return reasoning, context

    @staticmethod
    def _desempaquetar(val_str: str) -> dict:
        try:
            return json.loads(urllib.parse.unquote(val_str)) or {}
        except Exception:
            return {}

    def _voz_viva(self):
        return getattr(self.agent, "voz", None) if self.agent else None

    def _estado_de_la_voz(self) -> dict:
        voces = []
        voz_actual = os.getenv("ATLAS_VOZ_NOMBRE") or ""
        velocidad = os.getenv("ATLAS_VOZ_VELOCIDAD") or ""
        tono = os.getenv("ATLAS_VOZ_TONO") or ""
        try:
            # Los valores por defecto de voz, velocidad y tono salen de `core.voice`; no se
            # escriben aquí a mano.
            from core.voice import catalogo_de_voces, VOZ_POR_DEFECTO, VELOCIDAD, TONO
            from modulos.whatsapp.configuracion import PAISES_DE_VOZ, nombre_y_acento
            voz_actual = voz_actual or VOZ_POR_DEFECTO
            velocidad = velocidad or VELOCIDAD
            tono = tono or TONO
            for v in catalogo_de_voces("es", bloquear=False):
                corto = v.get("ShortName", "")
                if not corto:
                    continue
                locale = v.get("Locale", "")
                voces.append({
                    "id": corto,
                    "nombre": nombre_y_acento(corto)[0],
                    "pais": PAISES_DE_VOZ.get(locale, locale),
                    "genero": "mujer" if v.get("Gender") == "Female" else "hombre",
                })
        except Exception as e:
            _server_log(f"[Atlas WebServer] No se pudo leer catálogo de voces: {e}")

        viva = self._voz_viva()
        if viva is not None:
            voz_actual = getattr(viva, "voz", voz_actual) or voz_actual
            velocidad = getattr(viva, "velocidad", velocidad) or velocidad
            tono = getattr(viva, "tono", tono) or tono

        def voz_encendida() -> bool:
            try:
                from core.voice import voz_encendida as _venc
                return bool(_venc())
            except Exception:
                return os.getenv("ATLAS_VOZ_ENCENDIDA", "1").strip().lower() not in ("0", "false", "no", "")

        # Las ventanas de escucha salen de `core.oido` al importarse;
        # `guardar_la_escucha` las cambia en caliente.
        try:
            import core.oido as _oido
            silencio = str(_oido.MS_SILENCIO_COMO_MUCHO)
            colgada = str(_oido.MS_SILENCIO_SI_COLGADA)
        except Exception:
            silencio = os.getenv("ATLAS_VOZ_SILENCIO") or ""
            colgada = os.getenv("ATLAS_VOZ_SILENCIO_COLGADA") or ""

        # La clave debe ser `voz`: es la que lee `montarAjustesDeVoz` en el panel. Con
        # otro nombre, ninguna voz aparece marcada.
        return {
            "voces": voces,
            "voz": voz_actual,
            "velocidad": velocidad,
            "tono": tono,
            "encendida": voz_encendida(),
            "silencio": silencio,
            "colgada": colgada,
        }

    def guardar_la_voz(self, val_str: str):
        datos = self._desempaquetar(val_str)
        if not datos:
            return
        for clave, campo in (("ATLAS_VOZ_NOMBRE", "voz"),
                             ("ATLAS_VOZ_VELOCIDAD", "velocidad"),
                             ("ATLAS_VOZ_TONO", "tono")):
            valor = datos.get(campo)
            if valor:
                self.update_env_value(clave, valor)

        # Se declara fuera del `if`: `aplicar_ajustes` recibe siempre `encendida`, y `None`
        # significa «no tocar» (core/voice.py).
        encendida = None
        if datos.get("encendida") is not None:
            encendida = str(datos["encendida"]).strip() not in ("0", "no", "false", "")
            self.update_env_value("ATLAS_VOZ_ENCENDIDA", "1" if encendida else "0")
            os.environ["ATLAS_VOZ_ENCENDIDA"] = "1" if encendida else "0"

        viva = self._voz_viva()
        if viva is not None and hasattr(viva, "aplicar_ajustes"):
            try:
                viva.aplicar_ajustes(voz=datos.get("voz"),
                                     velocidad=datos.get("velocidad"),
                                     tono=datos.get("tono"),
                                     encendida=encendida)
            except Exception as e:
                _server_log(f"[Atlas WebServer] No se pudo aplicar voz en caliente: {e}")

    def probar_la_voz(self, val_str: str):
        datos = self._desempaquetar(val_str)
        if not datos:
            return
        def _decirlo():
            try:
                self.set_agent_state("speaking")
                from core.voice import VozAtlas
                prueba = VozAtlas(voz=datos.get("voz") or None)
                prueba.aplicar_ajustes(velocidad=datos.get("velocidad"), tono=datos.get("tono"))
                from core.bucles import correr
                audio = correr(prueba._sintetizar("Hola, soy Atlas. Así es como voy a sonar."))
                if audio:
                    prueba._abrir_mezclador()
                    prueba._reproducir(audio)
            except Exception as e:
                _server_log(f"[Atlas WebServer] Error probando voz: {e}")
            finally:
                self.set_agent_state("idle")
        threading.Thread(target=_decirlo, daemon=True).start()

    def guardar_la_escucha(self, val_str: str):
        datos = self._desempaquetar(val_str)
        if not datos:
            return
        pares = (("ATLAS_VOZ_SILENCIO", "silencio", "MS_SILENCIO_COMO_MUCHO"),
                 ("ATLAS_VOZ_SILENCIO_COLGADA", "colgada", "MS_SILENCIO_SI_COLGADA"))
        try:
            import core.oido as _oido
        except Exception:
            _oido = None
        for clave, campo, constante in pares:
            valor = datos.get(campo)
            if not valor:
                continue
            self.update_env_value(clave, valor)
            if _oido is not None:
                try:
                    setattr(_oido, constante, max(150, int(float(valor))))
                except (TypeError, ValueError):
                    pass

    @staticmethod
    def _system_one_de_la_fila(role: str):
        """Estado de System One para la fila de `role`, con la frase ya escrita; None si el rol no
        tiene un System One. `texto` va vacío cuando decide jev.
        """
        try:
            from core.api_client import estado_system_one
            so = estado_system_one(role)
        except Exception:
            return None
        if not so.get("system_one"):
            return None
        texto = ""
        if not so.get("activo"):
            porque = ("System One no tiene clave" if so.get("motivo") == "sin_clave"
                      else "System One no responde ahora")
            respaldo = so.get("respaldo") or "el modelo de chat"
            if role == "desktop_hands":
                texto = (f"{porque}: mientras tanto las manos quedan apagadas y el elemento lo elige "
                         f"{respaldo}, el modelo del escritorio, por su número.")
            else:
                texto = f"{porque}: mientras tanto decide {respaldo}."
            if so.get("motivo") == "apartado":
                texto += f" Se vuelve a probar en {max(1, round(so.get('vuelve_en_s', 0) / 60))} min."
        return {"activo": bool(so.get("activo")), "motivo": so.get("motivo") or "",
                "respaldo": so.get("respaldo") or "", "texto": texto}

    def update_settings_view(self):
        from core.config import aviso_de_proveedor_del_rol, critico_del_escritorio_encendido, rol_acepta_system_one
        from core.models import modelo_no_ve_imagenes
        active_reasoning = os.getenv("NVIDIA_REASONING_EFFORT") or None
        active_context = os.getenv("NVIDIA_MAX_CONTEXT") or None

        all_models = []
        for model_id, cfg in MODEL_REGISTRY.items():
            all_models.append({
                "id": cfg.id,
                "family": cfg.family,
                "provider": getattr(cfg, "provider", "nvidia"),
                "has_reasoning": cfg.has_reasoning,
                "default_effort": cfg.default_effort,
                "context_window": cfg.context_window,
                "supports_system": cfg.supports_system,
                "supports_json_object": cfg.supports_json_object,
                # `supports_chat`: el modelo recibe mensajes y devuelve texto.
                # Los System One solo responden preguntas tipadas; ver `acepta_system_one`.
                "supports_chat": getattr(cfg, "supports_chat", True),
                # `ve_imagenes` usa la lista de `modelo_no_ve_imagenes`, la misma que el
                # escritorio. Las filas con `necesita_ojos` la comprueban.
                "ve_imagenes": not modelo_no_ve_imagenes(cfg.id),
            })
        all_models.sort(key=lambda x: x["id"].lower())

        def _key_preview(k):
            if not k:
                return None
            return ("•" * 8) + k[-4:] if len(k) > 4 else "•" * len(k)

        providers_list = [
            {
                "id": pid,
                "name": meta["name"],
                "has_key": bool(get_api_key_for_provider(pid)),
                "key_preview": _key_preview(get_api_key_for_provider(pid)),
            }
            for pid, meta in PROVIDERS.items()
        ]

        roles_state = []
        for r in self._AGENT_ROLES:
            model, provider = self._role_model_and_provider(r["id"])
            reasoning, context = self._role_generation_params(r["id"], model)
            roles_state.append({
                "id": r["id"],
                "name": r["name"],
                "model": model,
                "provider": provider,
                "reasoning": reasoning,
                "context": context,
                "reasoning_effort": reasoning,
                "max_context": context,
                # `acepta_system_one` indica si el rol puede hablar con un modelo System One. La
                # lista de roles está en `core/config.py`.
                "acepta_system_one": rol_acepta_system_one(r["id"]),
                # Los roles con `necesita_ojos` (escritorio y su revisor) necesitan un modelo que
                # vea imágenes; con otro, la fila no dice «Configurado».
                "necesita_ojos": r["id"] in ("desktop", "desktop_critic"),
            })
            if r["id"] == "desktop_critic" and not critico_del_escritorio_encendido():
                roles_state[-1]["apagado"] = (f"ATLAS_CRITICO_DEL_ESCRITORIO="
                                              f"{str(os.environ.get('ATLAS_CRITICO_DEL_ESCRITORIO') or '').strip()} "
                                              f"en el .env")
            # Un rol sin fila con proveedor no disponible aquí cae al de conversar
            # (`get_model_for_role`); la fila lo explica con `aviso_de_proveedor_del_rol`.
            try:
                aviso = aviso_de_proveedor_del_rol(r["id"])
            except Exception:
                aviso = ""
            if aviso:
                roles_state[-1]["aviso_proveedor"] = aviso
            so = self._system_one_de_la_fila(r["id"])
            if so:
                roles_state[-1]["system_one"] = so

        user_name = nombre_del_usuario()
        user_details = os.getenv("USER_DETAILS") or ""
        estado_voz = self._estado_de_la_voz()

        js_code = (
            f"renderSettings({json.dumps(active_reasoning)}, {json.dumps(active_context)}, "
            f"{json.dumps(all_models)}, {json.dumps(user_name)}, "
            f"{json.dumps(user_details)}, {json.dumps(providers_list)}, "
            f"{json.dumps(roles_state)}, {json.dumps(estado_voz)}, "
            f"{json.dumps(self._leer_prompt_de_whatsapp())});"
        )
        self.run_js(js_code)

    def save_settings(self, val_str: str):
        parts = val_str.split(";")
        params = {}
        for part in parts:
            if "=" in part:
                k, v = part.split("=", 1)
                params[k.strip()] = v.strip()

        username = params.get("username")
        userdetails = params.get("userdetails")
        role = params.get("role")
        model = params.get("model")
        provider = params.get("provider")
        apikey = params.get("apikey")
        reasoning = params.get("reasoning")
        context = params.get("context")

        if username is not None:
            username_val = urllib.parse.unquote(username)
            self.update_env_value("USER_NAME", username_val)

        if userdetails is not None:
            userdetails_val = urllib.parse.unquote(userdetails)
            self.update_env_value("USER_DETAILS", userdetails_val)

        es_rol = bool(role)
        if es_rol:
            from core.config import save_agent_role_config
            try:
                save_agent_role_config(role, model=model, reasoning=reasoning, context=context)
                api_obj = self._api_client_for_role(role)
                if api_obj and model:
                    if hasattr(api_obj, "reconfigure"):
                        api_obj.reconfigure(model=model)
                    else:
                        api_obj.model = model
                if role == "conversational" and self.agent and hasattr(self.agent, "loop") and self.agent.loop:
                    if hasattr(self.agent.loop, "api") and self.agent.loop.api and model:
                        if hasattr(self.agent.loop.api, "reconfigure"):
                            self.agent.loop.api.reconfigure(model=model)
                        else:
                            self.agent.loop.api.model = model
            except Exception as e:
                _server_log(f"[Atlas WebServer] Error guardando parámetros de rol: {e}")

        if provider and apikey:
            meta = PROVIDERS.get(provider)
            apikey_val = urllib.parse.unquote(apikey).strip()
            if meta and apikey_val:
                self.update_env_value(meta["env_key"], apikey_val)
                os.environ[meta["env_key"]] = apikey_val

        if not es_rol:
            if reasoning is not None:
                self.update_env_value("NVIDIA_REASONING_EFFORT", reasoning)
            if context is not None:
                self.update_env_value("NVIDIA_MAX_CONTEXT", context)

        load_dotenv(dotenv_path=_env_file(), override=True)
        self.update_settings_view()

    def update_env_value(self, key: str, val):
        """Guarda una clave en el `.env` con `modulos.whatsapp.rutas.guardar_en_env`, único escritor
        del fichero.
        """
        from modulos.whatsapp import rutas as _rutas_env
        valor = str(val).replace('\r', '')
        if not _rutas_env.guardar_en_env(key, valor, ruta=_env_file()):
            _server_log(f"[Atlas WebServer] Error escribiendo {key} en .env")
        os.environ[key] = valor

    # Todo se pide al proxy por HTTP (`_al_proxy`).
    # Al panel solo llegan correos, estados, cuotas, horas y motivos, nunca tokens.

    def _estado_del_proxy(self, leer: str = "nada", forzar: bool = False) -> dict:
        """Estado que pinta `renderProxy`. `leer` indica qué cuota se pide a Google.

        La lógica está en `servicios.diagnostico_del_proxy`, que también usa el sistema para
        saber si Atlas puede pensar.
        """
        from core import servicios
        nombres = {r["id"]: r["name"].split(" (")[0] for r in self._AGENT_ROLES}
        estado = servicios.diagnostico_del_proxy(leer, forzar, pedir=_al_proxy, nombres=nombres)
        estado["leyendo_cuota"] = bool(_lectura_de_cuota_del_proxy["en_marcha"])
        if estado["motivo"] in ("sin_cuentas", "deshabilitadas", "sin_cuota", "ninguna_cuenta", "ok"):
            try:
                from core.tunnel_server import estado_de_la_vinculacion
                estado["vincular"] = estado_de_la_vinculacion()
            except Exception as e:
                _server_log(f"[Atlas WebServer] No se pudo mirar si se puede vincular otra cuenta: {e}")
        return estado

    def _pintar_proxy(self, estado: dict) -> None:
        self.run_js(f"if (typeof renderProxy === 'function') renderProxy({json.dumps(estado)});")

    def _aviso_del_proxy(self, texto: str, tipo: str = "info") -> None:
        # `showToast` mete el texto como HTML: lo que viene del proxy, escapado.
        self.run_js(f"showToast(escaparHtml({json.dumps(texto)}), {json.dumps(tipo)})")

    def update_proxy_view(self, tras_orden: bool = False):
        """Atiende `REQUEST_PROXY`: pinta la caché del proxy, sin preguntar a Google.

        `tras_orden` bloquea los botones hasta ese pintado: un doble clic no repite la orden.
        """
        estado = self._estado_del_proxy("nada")
        estado["tras_orden"] = bool(tras_orden)
        activa = next((c for c in estado["cuentas"] if c["activa"]), None)
        vieja = activa is not None and (
            activa["cuota_leida_hace_s"] is None or activa["cuota_leida_hace_s"] > _CUOTA_DEL_PROXY_VIEJA_SEG
            or any(isinstance(f, dict) and f.get("renovada") for f in (activa["cuota"] or {}).values()))
        leer = estado["vivo"] and vieja and not activa["deshabilitada"]
        if leer:
            estado["leyendo_cuota"] = True
        # Se pinta antes de lanzar la lectura, para que su resultado llegue después.
        self._pintar_proxy(estado)
        if leer:
            self._leer_cuota_del_proxy_aparte("activa")

    def _leer_cuota_del_proxy_aparte(self, leer: str, forzar: bool = False, al_acabar: str = "") -> bool:
        """Lanza una lectura de cuota en su hilo; devuelve False si ya hay otra en marcha.

        Solo llena la caché del proxy. `en_marcha` dura hasta que se pinta.
        """
        lectura = _lectura_de_cuota_del_proxy
        with lectura["candado"]:
            if lectura["en_marcha"]:
                return False
            lectura["en_marcha"] = True

        def _leer():
            leido = None
            try:
                leido = self._estado_del_proxy(leer, forzar)
            except Exception as e:
                _server_log(f"[Atlas WebServer] No se pudo leer la cuota del proxy: {e}")

            def _pintar():
                try:
                    estado = self._estado_del_proxy("nada")
                    estado["leyendo_cuota"] = False
                    self._pintar_proxy(estado)
                    if not al_acabar or leido is None:
                        return
                    vivas = [c for c in leido["cuentas"] if not c["deshabilitada"]]
                    # Cuentas que la lectura aparta: estaban vivas al leer y ahora Google las tiene
                    # bloqueadas. Se nombran en el aviso.
                    antes_vivas = {c["id"] for c in vivas}
                    bloqueadas = [c.get("email") or c["id"] for c in estado["cuentas"]
                                  if c["deshabilitada"] and c["id"] in antes_vivas]
                    if bloqueadas:
                        varias = len(bloqueadas) > 1
                        quien = (", ".join(bloqueadas[:-1]) + " y " + bloqueadas[-1]) if varias else bloqueadas[0]
                        self._aviso_del_proxy(
                            f"{al_acabar}. Google tiene {'bloqueadas' if varias else 'bloqueada'} {quien}: no deja "
                            f"generar con {'ellas' if varias else 'ella'} (TOS), así que "
                            f"{'quedan apartadas' if varias else 'queda apartada'} y ya no se "
                            f"{'usan' if varias else 'usa'}.", "error")
                        return
                    ahora_por_verificar = {c["id"] for c in estado["cuentas"] if c.get("por_verificar")}
                    pedidas = [c for c in leido["cuentas"] if c.get("por_verificar")]
                    verificadas = [c.get("email") or c["id"] for c in pedidas if c["id"] not in ahora_por_verificar]
                    siguen = [c.get("email") or c["id"] for c in pedidas if c["id"] in ahora_por_verificar]
                    if verificadas:
                        self._aviso_del_proxy(f"{al_acabar}. Ya genera: {', '.join(verificadas)}. Google dejó de "
                                              f"pedir verificarla y vuelve a usarse.", "success")
                        return
                    if siguen:
                        self._aviso_del_proxy(f"{al_acabar}. Google sigue pidiendo verificar {', '.join(siguen)}: "
                                              f"pulsa «Verificar en Google», termina allí y vuelve a probar.", "error")
                        return
                    if any(c["cuota_leida_hace_s"] is not None for c in vivas):
                        self._aviso_del_proxy(al_acabar, "success")
                    elif vivas:
                        self._aviso_del_proxy(f"No se pudo leer la cuota: {vivas[0]['cuota_motivo']}", "error")
                    elif leido["se_usa"] and leido["vivo"]:
                        self._aviso_del_proxy("No hay ninguna cuenta viva cuya cuota leer.", "info")
                    else:
                        self._aviso_del_proxy(f"No se leyó la cuota ({leido['pildora']['texto'].lower()}).", "info")
                finally:
                    lectura["en_marcha"] = False

            _en_el_carril_del_proxy("PROXY_CUOTA_LEIDA", _pintar)

        threading.Thread(target=_leer, name="cuota-del-proxy", daemon=True).start()
        return True

    def proxy_refrescar_cuota(self):
        """Actualiza la cuota de las cuentas vivas, la activa primero, sin usar la caché del proxy.

        Con `leer=todas` y `forzar`, el proxy también prueba las de reserva.
        """
        if self._leer_cuota_del_proxy_aparte("todas", forzar=True, al_acabar="Cuota actualizada"):
            self._aviso_del_proxy("Leyendo la cuota de cada cuenta en Google…", "info")
        else:
            self._aviso_del_proxy("Ya se está leyendo la cuota: un momento.", "info")

    def _cuenta_del_proxy(self, cuenta_id: str):
        """Devuelve (estado, fila o None, motivo). Solo acepta ids de la lista actual."""
        estado = self._estado_del_proxy("nada")
        if not estado["se_usa"]:
            return estado, None, "Ningún agente usa el proxy de Antigravity."
        if not estado["vivo"]:
            return estado, None, "El proxy de Antigravity no responde."
        fila = next((c for c in estado["cuentas"] if c["id"] == cuenta_id), None)
        if fila is None:
            return estado, None, "Esa cuenta ya no está vinculada."
        return estado, fila, ""

    def proxy_usar_cuenta(self, cuenta_id: str):
        """«Usar esta»: la activa pasa a esa cuenta en caliente, sin reiniciar nada."""
        _, fila, motivo = self._cuenta_del_proxy(cuenta_id)
        if fila is not None and fila["deshabilitada"]:
            motivo = "Google deshabilitó esa cuenta: no se puede usar."
        elif fila is not None and fila.get("por_verificar"):
            # Una cuenta por verificar no se fuerza; al verificarla, «Ya la verifiqué» la devuelve
            # sola.
            motivo = "Google pide verificar esa cuenta: verifícala y pulsa «Ya la verifiqué: probar ahora»."
        elif fila is not None and fila["activa"]:
            self._aviso_del_proxy(f"{fila['email'] or cuenta_id} ya es la activa.", "info")
            self.update_proxy_view(tras_orden=True)
            return
        if motivo:
            self._aviso_del_proxy(motivo, "error")
        else:
            st, r = _al_proxy("POST", "/v1/auth/switch", {"account": cuenta_id, "exacta": True}, plazo=20.0)
            if st == 200 and r.get("success"):
                self._aviso_del_proxy(f"Ahora pide con {fila['email'] or cuenta_id}.", "success")
            else:
                self._aviso_del_proxy(r.get("error") or r.get("message") or f"No se pudo (HTTP {st}).", "error")
        self.update_proxy_view(tras_orden=True)

    def proxy_rotar(self):
        """«Pasar a la siguiente»: la siguiente cuenta viva (el proxy se salta las deshabilitadas)."""
        st, r = _al_proxy("POST", "/v1/auth/rotate", plazo=20.0)
        if st == 200 and r.get("success"):
            self._aviso_del_proxy(f"Ahora pide con {r.get('activa')}.", "success")
        else:
            self._aviso_del_proxy(r.get("message") or r.get("error") or f"No se pudo (HTTP {st}).", "error")
        self.update_proxy_view(tras_orden=True)

    def proxy_quitar(self, val_str: str):
        """Quita la cuenta de `val_str` ({cuenta, ultima}); antes el proxy guarda copia de la
        entrada.
        """
        datos = self._desempaquetar(val_str)
        cuenta_id = str(datos.get("cuenta") or "").strip()
        _, fila, motivo = self._cuenta_del_proxy(cuenta_id)
        if fila is not None and not fila["se_puede_quitar"]:
            motivo = fila["porque_no_se_quita"] or "No se puede quitar."
        elif fila is not None and fila["ultima_viva"] and not datos.get("ultima"):
            motivo = "Es la última cuenta viva: hay que confirmarlo para quitarla."
        if motivo:
            self._aviso_del_proxy(motivo, "error")
        else:
            st, r = _al_proxy("POST", "/v1/auth/quitar",
                              {"account": cuenta_id, "ultima_confirmada": bool(datos.get("ultima"))}, plazo=20.0)
            if st == 200 and r.get("success"):
                self._aviso_del_proxy(f"Quitada {fila['email'] or cuenta_id}. Su copia de seguridad queda en datos/ "
                                      f"(antigravity_cuentas_quitadas).", "success")
            else:
                self._aviso_del_proxy(r.get("error") or f"No se pudo quitar (HTTP {st}).", "error")
        self.update_proxy_view(tras_orden=True)

    def proxy_vincular(self):
        """Vincula una cuenta de Google en la PC principal
        (`tunnel_server.lanzar_vinculacion_google`).

        El resultado vuelve a esta tarjeta. La cuenta queda de reserva, salvo que no haya otra
        activa viva.
        """
        try:
            from core.tunnel_server import lanzar_vinculacion_google
            ok, texto, _ = lanzar_vinculacion_google(None, pedir=_al_proxy)
        except Exception as e:
            ok, texto = False, f"No se pudo abrir la vinculación ({type(e).__name__})."
        self._aviso_del_proxy(texto, "success" if ok else "error")
        self.update_proxy_view(tras_orden=True)

    def proxy_cancelar_vinculacion(self):
        """Cancela la vinculación en curso: el proxy la olvida y el Sentinel cierra su espera."""
        try:
            from core.tunnel_server import cancelar_vinculacion_google
            texto = cancelar_vinculacion_google(pedir=_al_proxy)
        except Exception as e:
            texto = f"No se pudo cancelar ({type(e).__name__})."
        self._aviso_del_proxy(texto, "info")
        self.update_proxy_view(tras_orden=True)

    def falta_la_clave_para_trabajar(self) -> bool:
        try:
            from core import primeros_pasos
            if not primeros_pasos.hace_falta_configurar():
                return False
        except Exception:
            return False
        self._avisar_de_que_falta_la_clave()
        return True

    def _avisar_de_que_falta_la_clave(self):
        from core import primeros_pasos
        self.run_js(f"avisarQueFaltaLaClave({json.dumps(primeros_pasos.lo_que_dice())});")
        if getattr(self, "_ya_avise_de_la_clave", False):
            return
        self._ya_avise_de_la_clave = True
        self.append_chat_message("system", primeros_pasos.lo_que_escribe())
        if self.agent_loop:
            asyncio.run_coroutine_threadsafe(self._decir_que_falta_la_clave(), self.agent_loop)

    async def _decir_que_falta_la_clave(self):
        from core import primeros_pasos
        try:
            voz = getattr(self.agent, "voz", None)
            if not voz or not voz.activa:
                return
            await voz.iniciar_turno()
            await voz.asegurar_dicho(primeros_pasos.lo_que_dice())
            await voz.cerrar_turno()
        except Exception as e:
            _server_log(f"[Atlas WebServer] Aviso de clave por voz: {e}")

    # Skills
    def update_skills_view(self):
        # La cabecera la lee `leer_frontmatter` (os_agent/validator.py), como el prompt y las
        # fichas de agentes. `enabled` llega ya como booleano.
        from os_agent.validator import leer_frontmatter

        skills = []
        for ambito in ("general", "escritorio"):
            skills_dir = _carpeta_de_habilidades(ambito)
            if not os.path.exists(skills_dir):
                continue
            for file in sorted(os.listdir(skills_dir)):
                if file.endswith(".md"):
                    filepath = os.path.join(skills_dir, file)
                    try:
                        meta, body = leer_frontmatter(filepath)
                        skills.append({
                            "filename": file,
                            "name": meta.get("name", file[:-3]),
                            "description": meta.get("description", "Sin descripción."),
                            "enabled": bool(meta.get("enabled", True)),
                            "body": body.strip(),
                            "ambito": ambito,
                        })
                    except Exception as e:
                        _server_log(f"[Atlas WebServer] Error leyendo skill {file}: {e}")

        self.run_js(f"renderSkills({json.dumps(skills)});")

    def save_skill(self, skill_data_str: str):
        from os_agent.validator import leer_frontmatter

        try:
            data = json.loads(skill_data_str)
            filename = data.get("filename")
            name = data.get("name", "Nueva Skill")
            description = data.get("description", "")
            enabled = "true" if data.get("enabled", True) else "false"
            body = data.get("body", "").strip()

            if not filename:
                clean_name = re.sub(r'[^\w\s-]', '', name.lower())
                filename = re.sub(r'[\s]+', '_', clean_name).strip('_') + ".md"
            elif os.path.basename(filename) != filename:
                # Solo nombre de fichero, nunca ruta: un `../` escaparía de la carpeta.
                # Sin subcarpetas: `update_skills_view` solo lista el primer nivel.
                _server_log(f"[Atlas WebServer] Skill no guardada: '{filename[:80]}' no es un nombre de fichero.")
                return
            elif not filename.endswith(".md"):
                filename += ".md"

            skills_dir = _carpeta_de_habilidades(data.get("ambito"))
            os.makedirs(skills_dir, exist_ok=True)
            filepath = os.path.join(skills_dir, filename)

            # Conserva las claves de la cabecera que el panel no envía (por ejemplo `license`).
            # Solo se actualizan name, description y enabled.
            # activar o desactivar pdf_generation.md se llevaba su `license`.
            cabecera = dict(leer_frontmatter(filepath)[0]) if os.path.isfile(filepath) else {}
            cabecera.update({"name": name, "description": description, "enabled": enabled})
            lineas = "".join(f"{clave}: {valor}\n" for clave, valor in cabecera.items())
            content = f"---\n{lineas}---\n\n{body}"
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)

            self.update_skills_view()
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error guardando skill: {e}")

    def delete_skill(self, filename: str):
        try:
            # Solo borra .md de la carpeta de habilidades.
            # Acepta un nombre suelto (ámbito general) o `{filename, ambito}`.
            ambito = "general"
            if str(filename or "").lstrip().startswith("{"):
                try:
                    pedido = json.loads(filename)
                    filename, ambito = str(pedido.get("filename") or ""), pedido.get("ambito")
                except Exception:
                    filename = ""
            if not filename or os.path.basename(filename) != filename or not filename.endswith(".md"):
                _server_log(f"[Atlas WebServer] Skill no eliminada: '{str(filename)[:80]}' no es una habilidad.")
                return
            skills_dir = _carpeta_de_habilidades(ambito)
            filepath = os.path.join(skills_dir, filename)
            if os.path.isfile(filepath):
                os.remove(filepath)
            self.update_skills_view()
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error eliminando skill {filename}: {e}")

    # MCP (Model Context Protocol)
    def update_mcp_view(self):
        try:
            from core.mcp_client import mcp_manager
            registro = mcp_manager.listar_todos()
            lista = [
                {
                    "nombre": nombre,
                    "origen_url": cfg.get("origen_url", ""),
                    "activo": bool(cfg.get("activo", True)),
                }
                for nombre, cfg in sorted(registro.items())
            ]
        except Exception:
            lista = []
        self.run_js(f"renderMCP({json.dumps(lista)});")

    def toggle_mcp(self, nombre: str, activo: bool):
        from core.mcp_client import mcp_manager
        async def _hacer():
            try:
                res = await (mcp_manager.activar(nombre) if activo else mcp_manager.desactivar(nombre))
            except Exception as e:
                res = f"⚠️ Error en MCP '{nombre}': {e}"
            self.mostrar_en_terminal(str(res))
            self.update_mcp_view()

        loop = self.agent_loop or (asyncio.get_event_loop() if asyncio.get_event_loop().is_running() else None)
        if loop:
            asyncio.run_coroutine_threadsafe(_hacer(), loop)
        else:
            threading.Thread(target=lambda: asyncio.run(_hacer()), daemon=True).start()

    def delete_mcp(self, nombre: str):
        try:
            from core.mcp_client import mcp_manager
            mcp_manager.quitar_del_registro(nombre)
            self.update_mcp_view()
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error borrando MCP {nombre}: {e}")

    # Memoria (vault de Obsidian)
    def update_memory_view(self):
        vault_path = vault_dir()
        if not os.path.exists(vault_path):
            self.run_js("renderMemoryGraph([], []);")
            return

        nodes = {}
        edges = []
        wiki_link_pattern = re.compile(r'\[\[([^\]\|]+)(?:\|[^\]]+)?\]\]')

        for root, dirs, files in os.walk(vault_path):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for file in files:
                if file.endswith('.md'):
                    full_path = os.path.join(root, file)
                    rel_path = os.path.relpath(full_path, vault_path)
                    note_name = os.path.splitext(file)[0]
                    size_bytes = os.path.getsize(full_path)
                    try:
                        with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                            content = f.read()
                    except Exception:
                        content = ""

                    nodes[note_name.lower()] = {
                        "id": note_name,
                        "label": note_name,
                        "path": rel_path.replace(os.sep, '/'),
                        "size": size_bytes,
                        "content": content,
                        "connections": 0
                    }

        # Las aristas son no dirigidas: A-B equivale a B-A. Cada clave en minúsculas identifica una
        # sola nota; el par de claves basta para comparar.
        pares = set()
        for note_key, node_data in nodes.items():
            links = wiki_link_pattern.findall(node_data["content"])
            for link in links:
                link_target = link.strip().replace("/", "\\").split("\\")[-1].lower()
                if link_target in nodes and link_target != note_key:
                    par = frozenset((note_key, link_target))
                    if par not in pares:
                        pares.add(par)
                        edges.append({"from": node_data["id"], "to": nodes[link_target]["id"]})
                        node_data["connections"] += 1
                        nodes[link_target]["connections"] += 1

        self.run_js(f"renderMemoryGraph({json.dumps(list(nodes.values()))}, {json.dumps(edges)});")

    # WhatsApp
    @property
    def whatsapp(self):
        if self._whatsapp is None:
            try:
                from modulos.whatsapp import RouterDeWhatsApp
                self._whatsapp = RouterDeWhatsApp(self)
            except Exception as e:
                _server_log(f"[Atlas WebServer] WhatsApp router notice: {e}")
        return self._whatsapp

    @property
    def whatsapp_bridge(self):
        return self.whatsapp.puente if self.whatsapp else None

    @property
    def whatsapp_state(self):
        return self.whatsapp.estado if self.whatsapp else {}

    @property
    def whatsapp_agente(self):
        return self.whatsapp.agente if self.whatsapp else None

    def guardar_url_del_motor(self, url: str):
        from modulos.whatsapp import rutas
        rutas.guardar_en_env("ATLAS_WHATSAPP_URL", (url or "").strip().rstrip("/"))

    def update_whatsapp_view(self):
        if self.whatsapp:
            try:
                self.run_js(f"renderWhatsappState({json.dumps(self.whatsapp.instantanea())});")
            except Exception as e:
                _server_log(f"[Atlas WebServer] Error actualizando vista WhatsApp: {e}")

    def schedule_whatsapp_view_update(self, delay_ms: int = 250):
        threading.Timer(delay_ms / 1000.0, self.update_whatsapp_view).start()

    def _repintar_whatsapp_en_hilo_qt(self, delay_ms: int = 250):
        self.schedule_whatsapp_view_update(delay_ms)

    def set_whatsapp_modo(self, valor: str):
        from modulos.whatsapp import configuracion
        configuracion.poner_modo(valor)
        self.update_whatsapp_view()
        if self.whatsapp:
            self.whatsapp._avisar_modo_al_motor(valor == "personal")

    def start_whatsapp_bridge(self):
        if self.whatsapp:
            self.whatsapp.conectar()

    def stop_whatsapp_bridge(self):
        if self.whatsapp:
            self.whatsapp.desconectar()
            self.update_whatsapp_view()

    def reconnect_whatsapp_bridge(self):
        if self.whatsapp:
            self.whatsapp.reconectar()
            self.update_whatsapp_view()

    def logout_whatsapp_bridge(self):
        if self.whatsapp:
            self.whatsapp.cerrar_sesion()
            self.update_whatsapp_view()

    def apagar_whatsapp(self):
        try:
            from modulos.whatsapp.motor_llamadas import apagar_motor_whatsapp
            apagar_motor_whatsapp()
        except Exception:
            pass
        if self._whatsapp is not None:
            try:
                self._whatsapp.apagar()
            except Exception:
                pass

    @staticmethod
    def _ruta_del_prompt_de_whatsapp():
        return os.path.join(app_root(), "prompts", "whatsapp", "whatsapp.md")

    def _leer_prompt_de_whatsapp(self) -> str:
        try:
            with open(self._ruta_del_prompt_de_whatsapp(), "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            return ""

    def guardar_prompt_de_whatsapp(self, val_str: str):
        try:
            ruta = self._ruta_del_prompt_de_whatsapp()
            texto = urllib.parse.unquote(val_str)
            # No se guarda un prompt vacío: aquí es el último punto de escritura.
            if not texto.strip():
                _server_log("[Atlas WebServer] No guardo el prompt de WhatsApp: llegó vacío.")
                return
            # Copia en .bak antes de sobrescribir: en Ajustes se borra todo con Ctrl+A.
            # Si la copia falla, se registra y se guarda igual.
            try:
                if os.path.exists(ruta):
                    with open(ruta, "r", encoding="utf-8") as f:
                        anterior = f.read()
                    with open(ruta + ".bak", "w", encoding="utf-8", newline="\n") as f:
                        f.write(anterior)
            except Exception as e:
                _server_log(f"[Atlas WebServer] No pude respaldar el prompt de WhatsApp: {e}")
            with open(ruta, "w", encoding="utf-8", newline="\n") as f:
                f.write(texto)
            from core.prompt_manager import PromptManager
            PromptManager._cache.pop("whatsapp/whatsapp.md", None)
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error guardando prompt de WhatsApp: {e}")

    # Los eventos de WhatsApp llegan por `router._del_motor` -> `procesar`, que repinta el panel.

    # Audio y micrófono
    def alternar_microfono(self):
        if getattr(self, "_escuchando", False):
            self._detener_escucha()
            return
        # Misma guarda que al escribir: sin clave, la frase no va al modelo.
        # Solo al encender; apagar no pide clave, para poder apagar siempre.
        if self.falta_la_clave_para_trabajar():
            return
        self._iniciar_escucha()

    def _iniciar_escucha(self):
        self._escuchando = True
        self.run_js("setMicEstado(true);")
        loop = self.agent_loop or (asyncio.get_event_loop() if asyncio.get_event_loop().is_running() else None)
        if loop:
            asyncio.run_coroutine_threadsafe(self._bucle_escucha(), loop)
        else:
            threading.Thread(target=lambda: asyncio.run(self._bucle_escucha()), daemon=True).start()

    def _detener_escucha(self):
        self._escuchando = False
        # Al apagar, descarta la frase guardada a la espera de que Atlas se desocupe,
        # para que no salga después de apagar el micrófono.
        self._guardado = None
        self.run_js("setMicEstado(false); setMicListo(false); setMicPausado(false);")
        if getattr(self, "_oido", None):
            try:
                self._oido.cerrar()
            except Exception:
                pass

    async def _esperar_a_que_atlas_termine(self, voz) -> bool:
        """Espera con el micrófono cerrado mientras Atlas contesta; devuelve False si se apagó la
        escucha.

        Mira el estado del agente y si la voz sigue sonando: 'idle' llega antes de que acabe el
        audio.
        """
        def _por_terminar(v):
            # Si la voz no tiene `por_terminar` (otra implementación o un doble de pruebas),
            # devuelve False en vez de fallar.
            try:
                return bool(v.por_terminar(_MARGEN_PARA_REABRIR))
            except Exception:
                return False

        def _libre():
            if getattr(self, "_estado_agente", "idle") != "idle":
                return False
            if not voz:
                return True
            # Mira `ocupada`, no `hablando`: `hablando` es False mientras se sintetiza.
            # No se espera al silencio total: esperar más llega tarde.
            ocupada = getattr(voz, "ocupada", getattr(voz, "hablando", False))
            return (not ocupada) or _por_terminar(voz)

        # Si acabamos de hablarle, espera el tiempo que tarda en arrancar la respuesta.
        if getattr(self, "_acabo_de_hablarle", False):
            self._acabo_de_hablarle = False
            arranco = time.monotonic()
            while _libre() and time.monotonic() - arranco < _ARRANQUE_DEL_TURNO:
                if not getattr(self, "_escuchando", False):
                    return False
                await asyncio.sleep(0.1)

        desde, pausado = time.monotonic(), False
        while getattr(self, "_escuchando", False) and not _libre():
            if time.monotonic() - desde > _TOPE_DE_LA_PAUSA:
                _server_log(f"[Atlas WebServer] El turno lleva {_TOPE_DE_LA_PAUSA:.0f}s "
                            f"sin cerrarse; se reabre el micrófono igual.")
                break
            if not pausado:
                pausado = True
                self.run_js("setMicPausado(true);")
            await asyncio.sleep(_MUESTREO_DE_LA_PAUSA)

        if pausado:
            await asyncio.sleep(_COLA_TRAS_HABLAR)
            self.run_js("setMicPausado(false);")
        return bool(getattr(self, "_escuchando", False))

    async def _bucle_escucha(self):
        """Escucha, transcribe y entrega lo dicho como un turno."""
        from core import listen
        if getattr(self, "_oido", None) is None:
            self._oido = listen.OidoAtlas()
        if not self._oido.motor:
            self.append_chat_message("system", "Preparando micrófono...")
            motor = await asyncio.to_thread(self._oido.preparar)
            if not motor:
                # Muestra el motivo real si no se puede preparar el micrófono (por ejemplo, falta
                # PyAudio).
                motivo = listen.por_que_no_se_puede_oir()
                self.append_chat_message(
                    "system", f"No se pudo preparar el micrófono: {motivo}." if motivo
                    else "No se pudo preparar el micrófono.")
                self._detener_escucha()
                return

        self.run_js("setMicListo(true);")
        voz = getattr(self.agent, "voz", None) if self.agent else None

        def _ocupada():
            """Indica si Atlas sigue en mitad de un turno: 'idle' se emite justo antes de esperar
            entrada, así que ya respondió.
            """
            return getattr(self, "_estado_agente", "idle") != "idle"

        def al_oir_voz():
            # Se llama antes de transcribir: solo calla si lo que venga se podrá mandar.
            # Cubre sobre todo los avisos de WhatsApp leídos en voz alta.
            if voz and getattr(voz, "hablando", False) and not _ocupada():
                voz.detener()

        def al_parcial(texto):
            # Muestra el dictado parcial también al contestar: callarlo haría creer que no se oye.
            self.run_js(f"mostrarDictado({json.dumps(texto)});")

        def entregar(dicho: str) -> None:
            """Lo dicho pasa a ser un turno, igual que si se hubiera escrito."""
            self.append_chat_message("user", dicho)
            self.set_agent_state("thinking")
            if self.input_queue:
                _anotar_llegada(dicho)
                self.input_queue.put_nowait(dicho)
                # Tras entregar el turno no hay nada más que oír: la vuelta siguiente del bucle
                # espera con el micrófono cerrado.
                self._acabo_de_hablarle = True

        while getattr(self, "_escuchando", False):
            # El micrófono no se abre mientras Atlas habla. Ver `_esperar_a_que_atlas_termine`.
            if not await self._esperar_a_que_atlas_termine(voz):
                break

            # Si la persona habló mientras Atlas contestaba, la frase guardada sale ahora,
            # sin esperar a que vuelva a hablar, salvo que haya caducado.
            guardado = getattr(self, "_guardado", None)
            if guardado:
                self._guardado = None
                dicho, cuando = guardado
                if time.monotonic() - cuando <= _CADUCA_LO_GUARDADO:
                    entregar(dicho)
                    continue
            try:
                texto = await self._oido.escuchar_una_frase_async(al_oir_voz, al_parcial)
            except Exception as e:
                self.append_chat_message("system", f"Error en micrófono: {e}")
                break

            if not getattr(self, "_escuchando", False):
                break
            texto = (texto or "").strip()
            if not texto:
                self.run_js("cerrarDictado();")
                continue
            # Descarta el eco: si lo oído repite lo último que dijo Atlas, viene de los altavoces.
            # Cubre el hueco entre que calla la persona y cierra el turno.
            if voz and voz.parece_eco(texto):
                voz.descartar_interrupcion()
                self.run_js("cerrarDictado();")
                continue

            # Como máximo un mensaje por turno. Lo oído mientras Atlas responde se guarda
            # (solo el último) con su hora, en vez de descartarse.
            if _ocupada():
                self._guardado = (texto, time.monotonic())
                self.run_js("cerrarDictado();")
                continue

            self.run_js("cerrarDictado();")
            entregar(texto)

        self._escuchando = False
        self.run_js("setMicEstado(false);")

    # Compatibilidad con la API de Qt (métodos sin efecto).
    def show(self):
        pass

    def close(self):
        pass

    def windowIcon(self):
        return None

    def closeEvent(self, event=None):
        try:
            self.apagar_whatsapp()
        except Exception:
            pass
        # Apaga PortAudio solo al cerrar (`listen.OidoAtlas.cerrar` no basta).
        # Es único en el proceso: apagarlo durante un `read()` tumba el proceso.
        try:
            from core import listen
            listen.apagar_el_audio()
        except Exception:
            pass


# Alias de compatibilidad para quien importe `AtlasGUI`.
AtlasGUI = WebGUIAdapter


def iniciar_servidor_web_en_hilo(host: str = "0.0.0.0", port: int = 8000, abrir_navegador: bool = False, gui=None, agent=None,
                                 anunciar: bool = True):
    """Lanza el servidor web FastAPI + WebSocket en un hilo daemon.

    Con `anunciar=False` no imprime el recuadro de URLs; atlas.py pinta su banner.
    """
    set_referencias(gui=gui, agent=agent)

    import socket

    def _puerto_disponible(p: int, h: str = "0.0.0.0") -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((h, p))
                return True
            except OSError:
                return False

    puerto_elegido = port
    if not _puerto_disponible(puerto_elegido, host):
        for p_cand in range(port, port + 25):
            if _puerto_disponible(p_cand, host):
                puerto_elegido = p_cand
                break
    global _puerto_activo
    _puerto_activo = puerto_elegido

    def _obtener_ip_lan() -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                return s.getsockname()[0]
        except Exception:
            return "127.0.0.1"

    def _run():
        global _loop_servidor
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _loop_servidor = loop

        # IP real: `node_manager.ip_real_del_cliente`. No leer `X-Forwarded-For` a mano.
        # Solo cuenta si el peer está en `ATLAS_TRUSTED_PROXIES`.
        config = uvicorn.Config(
            app=app,
            host=host,
            port=puerto_elegido,
            log_level="warning",
            loop="asyncio",
            proxy_headers=False,
            # Sin latido de uvicorn: su ping/pong no distingue un enlace ocupado de uno caído.
            # El túnel y el panel vigilan su propio latido.
            ws_ping_interval=None,
            ws_ping_timeout=None,
            # Trama máxima del túnel: margen sobre los 4 MB de `file_op read` y 2 MB de salida del
            # Sentinel. No depende del valor por defecto de uvicorn.
            ws_max_size=32 * 1024 * 1024,
        )
        server = uvicorn.Server(config)
        try:
            loop.run_until_complete(server.serve())
        except (SystemExit, KeyboardInterrupt):
            pass
        except Exception as e:
            _server_log(f"[Atlas WebServer] Error en servidor web: {e}")

    t = threading.Thread(target=_run, daemon=True, name="atlas-server-thread")
    t.start()

    ip_lan = _obtener_ip_lan()
    url_local = f"http://localhost:{puerto_elegido}"
    url_lan = f"http://{ip_lan}:{puerto_elegido}"
    url_remoto = f"http://<tu-ip-o-dominio>:{puerto_elegido}"

    from core.node_manager import node_manager
    resumen_pc = node_manager.obtener_resumen_terminal()

    anuncio = f"""
╔══════════════════════════════════════════════════════════════════════╗
║               🌐 ATLAS CLOUD - PANEL DE CONTROL WEB                  ║
╠══════════════════════════════════════════════════════════════════════╣
║  Servidor activo y listo para usar en tu red local o VPS:            ║
║                                                                      ║
║   👉 Acceso Local (PC):         {url_local:<37}║
║   👉 Acceso Red Local (Móvil):  {url_lan:<37}║
║   👉 Acceso VPS / Remoto:       {url_remoto:<37}║
╠══════════════════════════════════════════════════════════════════════╣
║  💻 Estado PC (Sentinel):       {resumen_pc:<37}║
╚══════════════════════════════════════════════════════════════════════╝
"""
    if anunciar:
        print(anuncio)

    if abrir_navegador:
        try:
            webbrowser.open(url_local)
        except Exception:
            pass

    return url_local



if __name__ == "__main__":
    print("Iniciando Atlas Cloud Server de prueba...")
    adapter = WebGUIAdapter()
    iniciar_servidor_web_en_hilo(host="0.0.0.0", port=8000, abrir_navegador=True, gui=adapter)
    try:
        while True:
            threading.Event().wait(1)
    except KeyboardInterrupt:
        print("\nServidor detenido.")
