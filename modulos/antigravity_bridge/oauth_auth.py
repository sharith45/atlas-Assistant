"""Autenticación OAuth 2.0 de Google Antigravity, con varias cuentas y cambio en caliente."""
import os
import re
import sys
import hmac
import json
import time
import socket
import threading
import base64
import hashlib
import secrets
import argparse
import collections
import webbrowser
import html as _html
from urllib.parse import urlencode, parse_qs, urlparse, unquote
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Optional, List, Dict, Tuple, Any
import requests

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Constantes oficiales de Antigravity. El id y el secreto del cliente OAuth no van en el código:
# se leen del `.env` al usarlos (`credenciales_oauth`).
REDIRECT_URI = "http://localhost:51121/oauth-callback"
PORT = 51121

SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/cclog",
    "https://www.googleapis.com/auth/experimentsandconfigs",
    # Lo pide también la CLI oficial, con el mismo client_id. Solo aplica a los inicios
    # de sesión nuevos; los tokens guardados conservan sus permisos.
    "https://www.googleapis.com/auth/aicode",
]

TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "antigravity_tokens.json")

# Ejecutado suelto (`python oauth_auth.py --login`) no hay raíz en sys.path: por eso el import de
# respaldo.
try:
    from core.paths import escribir_entero, dato
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from core.paths import escribir_entero, dato

# Reentrante: rotar llama a seleccionar. Desde el bucle del proxy, usar `asyncio.to_thread`: el
# candado puede tardar.
_CANDADO_TOKENS = threading.RLock()


class TokensIlegibles(RuntimeError):
    """antigravity_tokens.json existe pero no se puede leer, ni reintentando."""


class SinSesionDeGoogle(RuntimeError):
    """Sin cuenta de Google con la que pedir. Se levanta sin abrir el navegador."""


class SinCredencialesOAuth(RuntimeError):
    """Falta el id o el secreto del cliente OAuth en el `.env`: no se puede vincular ni renovar
    ninguna cuenta. El mensaje es el que llega al panel.
    """


# Variables del `.env` con el cliente OAuth de Antigravity, en el orden (id, secreto).
_NOMBRES_CREDENCIALES = ("ANTIGRAVITY_CLIENT_ID", "ANTIGRAVITY_CLIENT_SECRET")
# Al registro va una sola vez por arranque; el error se devuelve en cada intento.
_avisado_sin_credenciales = False


def credenciales_oauth() -> Tuple[str, str]:
    """(client_id, client_secret), leídos del entorno al usarlos. Si falta alguno, lee el `.env` de
    Atlas (el proxy o la CLI no lo cargan) sin pisar lo definido; si sigue faltando, levanta
    `SinCredencialesOAuth`.
    """
    global _avisado_sin_credenciales

    def leer() -> Tuple[str, str]:
        return tuple((os.getenv(nombre) or "").strip() for nombre in _NOMBRES_CREDENCIALES)

    valores = leer()
    if not all(valores):
        # `load_dotenv` sin override no pisa una variable vacía: una línea `NOMBRE=` ya cargada
        # taparía el valor escrito después en el `.env`.
        for nombre, valor in zip(_NOMBRES_CREDENCIALES, valores):
            if not valor:
                os.environ.pop(nombre, None)
        try:
            from dotenv import load_dotenv
            from core.paths import env_path
            load_dotenv(dotenv_path=env_path(), override=False)
        except Exception:
            pass
        valores = leer()
    faltan = [nombre for nombre, valor in zip(_NOMBRES_CREDENCIALES, valores) if not valor]
    if faltan:
        varias = len(faltan) > 1
        mensaje = (f"{'Faltan' if varias else 'Falta'} {' y '.join(faltan)} en el .env: sin "
                   f"{'ellas' if varias else 'ella'} el proxy de Antigravity no puede vincular ni renovar "
                   f"cuentas de Google.")
        if not _avisado_sin_credenciales:
            _avisado_sin_credenciales = True
            print(f"⚠️ [OAuth] {mensaje}")
        raise SinCredencialesOAuth(mensaje)
    return valores


class CredencialesOAuthNoValidas(ValueError):
    """Lo enviado para el `.env` no vale. El mensaje no lleva ningún valor."""


class CredencialesOAuthYaDefinidas(ValueError):
    """Alguna credencial ya está definida en el entorno o en el `.env`: no se pisa."""


_LARGO_MAX_CREDENCIAL = 512
# Lo que `python-dotenv` interpreta (comillas, comentario, escape, interpolación) o rompe la línea.
_NO_VALEN_EN_EL_ENV = frozenset("=#\"'`$\\")
_CANDADO_DEL_ENV = threading.Lock()


def _valor_en_la_linea_del_env(linea: str, nombre: str) -> Optional[str]:
    """Lo que vale `nombre` en esa línea del `.env`, sin comillas; None si la línea no lo define."""
    hallado = re.match(r"[ \t]*(?:export[ \t]+)?" + re.escape(nombre) + r"[ \t]*=(.*)", linea)
    if not hallado:
        return None
    valor = hallado.group(1).strip()
    if valor.startswith("#"):
        return ""
    if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
        valor = valor[1:-1].strip()
    return valor


def guardar_credenciales_oauth(valores: Dict[str, Any]) -> List[str]:
    """Escribe en el `.env` las credenciales OAuth dadas y las pone en `os.environ`; devuelve sus nombres.

    Si las dos o alguna de las dadas ya está definida levanta `CredencialesOAuthYaDefinidas`; si un
    valor no vale, `CredencialesOAuthNoValidas`. En los dos casos no escribe nada. Rellena en su sitio
    una línea `NOMBRE=` vacía o añade la línea al final; el resto queda byte a byte.
    """
    from core.paths import env_path
    ruta = os.path.realpath(env_path())
    with _CANDADO_DEL_ENV:
        try:
            with open(ruta, "rb") as f:
                texto = f.read().decode("utf-8")
        except FileNotFoundError:
            texto = ""
        except UnicodeDecodeError:
            raise OSError("El .env no está en UTF-8: no se toca.") from None
        partes = texto.split("\n")
        lineas = [p + "\n" for p in partes[:-1]] + ([partes[-1]] if partes[-1] else [])
        definidas = [n for n in _NOMBRES_CREDENCIALES
                     if (os.getenv(n) or "").strip() or any(_valor_en_la_linea_del_env(l, n) for l in lineas)]
        ya = definidas if len(definidas) == len(_NOMBRES_CREDENCIALES) else [n for n in definidas if n in valores]
        if ya:
            raise CredencialesOAuthYaDefinidas(
                f"{' y '.join(ya)} ya {'están definidas' if len(ya) > 1 else 'está definida'}: desde aquí no "
                f"se cambia{'n' if len(ya) > 1 else ''}.")
        limpios: Dict[str, str] = {}
        for nombre in _NOMBRES_CREDENCIALES:
            if nombre not in valores:
                continue
            valor = valores[nombre].strip() if isinstance(valores[nombre], str) else ""
            if not valor:
                raise CredencialesOAuthNoValidas(f"{nombre} está vacío.")
            if len(valor) > _LARGO_MAX_CREDENCIAL:
                raise CredencialesOAuthNoValidas(f"{nombre} pasa de {_LARGO_MAX_CREDENCIAL} caracteres.")
            if any(not ("!" <= c <= "~") or c in _NO_VALEN_EN_EL_ENV for c in valor):
                raise CredencialesOAuthNoValidas(
                    f"{nombre} lleva espacios, saltos de línea u otros caracteres que no caben en el .env "
                    f"(= # \" ' ` $ \\ o fuera del ASCII).")
            limpios[nombre] = valor
        if not limpios:
            raise CredencialesOAuthNoValidas("No llegó ninguna credencial.")
        fin = "\r\n" if "\r\n" in texto else "\n"
        for nombre, valor in limpios.items():
            vacias = [i for i, l in enumerate(lineas) if _valor_en_la_linea_del_env(l, nombre) == ""]
            # Todas las vacías: con dos líneas del mismo nombre, `python-dotenv` se queda la última.
            for i in vacias:
                cuerpo = lineas[i].rstrip("\r\n")
                lineas[i] = cuerpo[:cuerpo.index("=") + 1] + valor + lineas[i][len(cuerpo):]
            if not vacias:
                if lineas and not lineas[-1].endswith("\n"):
                    lineas[-1] += fin
                lineas.append(f"{nombre}={valor}{fin}")
        escribir_entero(ruta, "".join(lineas), reintentos=10, newline="")
        for nombre, valor in limpios.items():
            os.environ[nombre] = valor
    return list(limpios)


def _generar_pkce():
    """Genera verifier y challenge para PKCE (S256)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def decodificar_jwt_payload(id_token: str) -> dict:
    """Decodifica el payload de un JWT sin dependencias externas."""
    try:
        parts = id_token.split(".")
        if len(parts) >= 2:
            payload = parts[1]
            rem = len(payload) % 4
            if rem:
                payload += "=" * (4 - rem)
            data = base64.urlsafe_b64decode(payload)
            return json.loads(data.decode("utf-8"))
    except Exception:
        pass
    return {}


def _extraer_info_de_token(tokens: dict) -> Tuple[str, str]:
    """Extrae el email y nombre del usuario a partir del id_token o API de userinfo."""
    id_tok = tokens.get("id_token")
    if id_tok:
        payload = decodificar_jwt_payload(id_tok)
        email = payload.get("email")
        name = payload.get("name") or payload.get("given_name") or ""
        if email:
            return email, name

    access_tok = tokens.get("access_token")
    if access_tok:
        try:
            r = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_tok}"},
                timeout=5,
            )
            if r.status_code == 200:
                info = r.json()
                return info.get("email", ""), info.get("name", "")
        except Exception:
            pass

    return "cuenta_default", "Usuario Google"


def _guardar_archivo_tokens(data: dict):
    """Escribe el diccionario de tokens de forma atómica (temporal y os.replace), con el candado
    tomado. Los reintentos son para Windows: un lector puede bloquear el cambio un instante.
    """
    data["guardado_en"] = time.time()
    texto = json.dumps(data, indent=2, ensure_ascii=False)
    with _CANDADO_TOKENS:
        escribir_entero(TOKEN_FILE, texto, reintentos=40)


# Lecturas de reintento antes de dar el fichero por ilegible, con 0,05 s
# entre una y otra.
_LECTURAS_DE_TOKENS = 20


def cargar_archivo_tokens() -> dict:
    """Carga los tokens, migrando el formato plano al multi-cuenta; {} solo si no existe. Si no se
    puede leer, reintenta ~1 s y levanta TokensIlegibles sin texto de json: el proxy busca
    códigos en él.
    """
    ultimo = None
    for _ in range(_LECTURAS_DE_TOKENS):
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("no es un objeto JSON")
            break
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            ultimo = e
            time.sleep(0.05)
    else:
        raise TokensIlegibles(
            f"No se puede leer {os.path.basename(TOKEN_FILE)} ({type(ultimo).__name__}, tras "
            f"{_LECTURAS_DE_TOKENS} intentos): ni se toca ni se da por vacío. Revísalo, o bórralo y "
            f"vuelve a vincular las cuentas desde Ajustes → Proxy de Antigravity (o con --login)."
        )

    if "access_token" in raw and "cuentas" not in raw:
        email, name = _extraer_info_de_token(raw)
        acc_id = email or "cuenta_1"
        cuenta_data = dict(raw)
        cuenta_data["email"] = email
        cuenta_data["name"] = name
        migrated = {
            "activa": acc_id,
            "cuentas": {
                acc_id: cuenta_data
            },
            **cuenta_data
        }
        _guardar_archivo_tokens(migrated)
        return migrated

    return raw


def cargar_tokens(cuenta_id: Optional[str] = None) -> dict:
    """Carga los tokens de la cuenta solicitada o de la cuenta activa."""
    raw = cargar_archivo_tokens()
    if not raw:
        return {}

    cuentas = raw.get("cuentas", {})
    if not cuentas and "access_token" in raw:
        return raw

    target_id = cuenta_id or raw.get("activa")
    if target_id and target_id in cuentas:
        return cuentas[target_id]

    if cuentas:
        first_acc = next(iter(cuentas.values()))
        return first_acc

    return raw


def guardar_cuenta(tokens: dict, activar: Optional[bool] = True) -> str:
    """Registra una cuenta de Google; activar=True la hace activa de inmediato. Con activar=None,
    pasa a activa solo si no hay otra activa viva. Cambiar la activa afecta a todos los roles.
    """
    return _guardar_cuenta(tokens, activar)["cuenta"]


def _guardar_cuenta(tokens: dict, activar: Optional[bool], email: Optional[str] = None, name: str = "",
                    viva: Optional[bool] = None) -> Dict[str, Any]:
    """Devuelve un resumen sin tokens: cuenta, activa, nueva, era_deshabilitada, vivas y
    sigue_deshabilitada. viva: True si contestó la prueba de vida, False si no se pudo comprobar,
    None si no hubo prueba.
    """
    if email is None:
        # Se pregunta la identidad fuera del candado: la consulta a Google puede
        # tardar hasta 5 s.
        email, name = _extraer_info_de_token(tokens)
    acc_id = email or f"cuenta_{int(time.time())}"
    tokens["email"] = email
    tokens["name"] = name
    tokens["guardado_en"] = time.time()

    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        if "cuentas" not in raw:
            raw["cuentas"] = {}
        cuentas = raw["cuentas"]
        antes = cuentas.get(acc_id)
        activa = raw.get("activa")

        # Si estaba deshabilitada y la prueba de vida no confirma que funciona, conserva la marca y
        # no se activa.
        sigue_deshabilitada = viva is False and esta_deshabilitada(antes) and not esta_deshabilitada(tokens)
        if sigue_deshabilitada:
            for k in CAMPOS_DE_DESHABILITADA:
                if k in antes:
                    tokens[k] = antes[k]
            activar = False
        cuentas[acc_id] = tokens

        if activar is None:
            # Una cuenta que Google pide verificar tampoco cuenta como viva: no se
            # elige como activa.
            otra_viva = activa in cuentas and activa != acc_id and not esta_apartada(cuentas[activa])
            activar = not otra_viva and not esta_deshabilitada(tokens)
        if activar or not activa or activa == acc_id:
            raw["activa"] = acc_id
            # Copia la cuenta activa en la raíz del fichero, por compatibilidad. Capacidad, cuota y
            # verificación solo viven en la cuenta: no se copian.
            for k, v in tokens.items():
                raw[k] = v
            for k in _SOLO_EN_LA_CUENTA:
                raw.pop(k, None)
            for k in CAMPOS_DE_DESHABILITADA:
                if k not in tokens:
                    raw.pop(k, None)

        _guardar_archivo_tokens(raw)
        vivas = sum(1 for c in cuentas.values() if not esta_deshabilitada(c))
    return {"cuenta": acc_id, "activa": raw.get("activa") == acc_id, "nueva": antes is None,
            "era_deshabilitada": esta_deshabilitada(antes), "vivas": vivas,
            "sigue_deshabilitada": sigue_deshabilitada}


def anotar_en_la_cuenta(cuenta_id: str, **campos: Any) -> bool:
    """Guarda datos junto a una cuenta vinculada; False si no está. usa_gcp_tos (de loadCodeAssist)
    decide el endpoint; las marcas de deshabilitada las pone marcar_cuenta_deshabilitada.
    """
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuenta = (raw.get("cuentas") or {}).get(cuenta_id)
        if cuenta is None:
            return False
        if all(cuenta.get(k) == v for k, v in campos.items()):
            return True
        cuenta.update(campos)
        if raw.get("activa") == cuenta_id:
            raw.update(campos)
        _guardar_archivo_tokens(raw)
    return True


# Deshabilitada por Google (403 TOS_VIOLATION): se marca, no se borra (una apelación puede
# devolverla) y no se elige.
CAMPOS_DE_DESHABILITADA = ("deshabilitada", "motivo_deshabilitada")


def esta_deshabilitada(cuenta: Any) -> bool:
    """Indica si Google deshabilitó la cuenta; vale con una entrada del fichero o una fila de
    listar_cuentas.
    """
    return isinstance(cuenta, dict) and bool(cuenta.get("deshabilitada"))


def marcar_cuenta_deshabilitada(cuenta_id: str, motivo: str) -> Optional[bool]:
    """Marca la cuenta como deshabilitada por Google, con la hora de la primera marca. Devuelve True
    si marca ahora, False si ya estaba y None si no existe. Dentro del candado: no se marca dos
    veces.
    """
    with _CANDADO_TOKENS:
        cuenta = (cargar_archivo_tokens().get("cuentas") or {}).get(cuenta_id)
        if cuenta is None:
            return None
        if esta_deshabilitada(cuenta):
            return False
        if not anotar_en_la_cuenta(cuenta_id, deshabilitada=time.time(),
                                   motivo_deshabilitada=str(motivo or "")[:300]):
            return None
    return True


# Verificación pedida por Google (403 VALIDATION_REQUIRED). url_verificacion lleva un token: solo
# se muestra en el panel y nunca va a la raíz.
CAMPOS_DE_VERIFICACION = ("por_verificar", "motivo_verificacion", "url_verificacion")

# Hasta cuándo no tiene cuota la cuenta, según el 429 de Google. Lo guarda
# client._apuntar_sin_cuota en la cuenta, para que sobreviva a un reinicio.
CAMPO_SIN_CUOTA_HASTA = "sin_cuota_hasta"


def esta_por_verificar(cuenta: Any) -> bool:
    """Indica si Google pide verificar la cuenta; vale con una entrada del fichero o una fila de
    listar_cuentas.
    """
    return isinstance(cuenta, dict) and bool(cuenta.get("por_verificar"))


def esta_apartada(cuenta: Any) -> bool:
    """Indica si la cuenta no se puede usar: deshabilitada por Google o pendiente de verificar."""
    return esta_deshabilitada(cuenta) or esta_por_verificar(cuenta)


def marcar_por_verificar(cuenta_id: str, motivo: str, url: Optional[str] = None) -> Optional[bool]:
    """Marca la cuenta como pendiente de verificar por Google. La url se actualiza siempre,
    porque la de Google cambia de token.

    Devuelve True si la marca ahora, False si ya estaba, None si no hay esa cuenta.
    """
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuenta = (raw.get("cuentas") or {}).get(cuenta_id)
        if not isinstance(cuenta, dict):
            return None
        antes = {k: cuenta.get(k) for k in CAMPOS_DE_VERIFICACION + (CAMPO_SIN_CAPACIDAD,)}
        nueva = not esta_por_verificar(cuenta)
        if nueva:
            cuenta["por_verificar"] = time.time()
        cuenta["motivo_verificacion"] = str(motivo or "")[:300]
        if url:
            cuenta["url_verificacion"] = str(url)[:2000]
        cuenta.pop(CAMPO_SIN_CAPACIDAD, None)
        if {k: cuenta.get(k) for k in antes} != antes:
            _guardar_archivo_tokens(raw)
    return nueva


def quitar_por_verificar(cuenta_id: str) -> bool:
    """Quita la marca de verificación pendiente. True si la cuenta estaba marcada."""
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuenta = (raw.get("cuentas") or {}).get(cuenta_id)
        if not esta_por_verificar(cuenta):
            return False
        for k in CAMPOS_DE_VERIFICACION:
            cuenta.pop(k, None)
        _guardar_archivo_tokens(raw)
    return True


# La cuota es por modelo: la falta va en sin_cuota_por_modelo.
# Un 200 borra la marca de su modelo y la de TODA_LA_CUENTA.
CAMPO_SIN_CUOTA_POR_MODELO = "sin_cuota_por_modelo"
TODA_LA_CUENTA = "*"
# Modelos que Atlas pide con una cuenta, en orden: el elegido y su cadena de relevo.
# Sin ellos solo cuenta la marca de la cuenta entera.
MODELOS_DE_LA_CADENA = None


def sin_cuota_por_modelo_de(cuenta: Any) -> Dict[str, Dict[str, float]]:
    """Devuelve {modelo: {hasta, desde}} de una cuenta, con las marcas vencidas incluidas.
    Acepta la entrada del fichero o una fila de listar_cuentas ([{modelo, hasta, desde}]).
    """
    marcas = cuenta.get(CAMPO_SIN_CUOTA_POR_MODELO) if isinstance(cuenta, dict) else None
    pares = []
    if isinstance(marcas, dict):
        pares = list(marcas.items())
    elif isinstance(marcas, list):
        pares = [(m.get("modelo"), m) for m in marcas if isinstance(m, dict)]
    fuera: Dict[str, Dict[str, float]] = {}
    for modelo, m in pares:
        if not modelo or not isinstance(m, dict):
            continue
        try:
            fuera[str(modelo)] = {"hasta": float(m.get("hasta") or 0.0), "desde": float(m.get("desde") or 0.0)}
        except (TypeError, ValueError):
            continue
    return fuera


def sin_cuota_para(cuenta: Any, modelo: Optional[str], ahora: Optional[float] = None) -> float:
    """Hasta cuándo (epoch) no hay cuota para ese modelo; 0.0 si no se sabe o ya pasó.
    La marca de la cuenta entera vale para todos.
    """
    ahora = time.time() if ahora is None else ahora
    marcas = sin_cuota_por_modelo_de(cuenta)
    hasta = max((marcas.get(str(modelo or TODA_LA_CUENTA)) or {}).get("hasta", 0.0),
                (marcas.get(TODA_LA_CUENTA) or {}).get("hasta", 0.0))
    return hasta if hasta > ahora else 0.0


def sin_cuota_hasta_de(cuenta: Any) -> float:
    """Hasta cuándo (epoch) la cuenta entera no tiene cuota; 0.0 si no se sabe.
    Si no le queda ningún modelo de la cadena, vale la primera de ellos.
    La marca vieja sin_cuota_hasta se ignora.
    """
    ahora = time.time()
    toda = sin_cuota_para(cuenta, TODA_LA_CUENTA, ahora)
    if toda:
        return toda
    try:
        cadena = [str(m) for m in (MODELOS_DE_LA_CADENA() if callable(MODELOS_DE_LA_CADENA) else []) or [] if m]
    except Exception:
        cadena = []
    if not cadena:
        return 0.0
    horas = [sin_cuota_para(cuenta, m, ahora) for m in cadena]
    return min(horas) if all(horas) else 0.0


def anotar_sin_cuota(cuenta_id: str, modelo: Optional[str], hasta: Optional[float]) -> Optional[bool]:
    """Apunta hasta cuándo (epoch) no hay cuota para el modelo (sin modelo, la cuenta); no acorta la
    vigente. None la quita; quitar un modelo quita la de la cuenta. True si cambió; None si no
    existe la cuenta.
    """
    modelo = str(modelo or TODA_LA_CUENTA)
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuenta = (raw.get("cuentas") or {}).get(cuenta_id)
        if not isinstance(cuenta, dict):
            return None
        ahora = time.time()
        marcas = {m: v for m, v in sin_cuota_por_modelo_de(cuenta).items() if v["hasta"] > ahora}
        cambio = cuenta.pop(CAMPO_SIN_CUOTA_HASTA, None) is not None
        cambio = cambio or len(marcas) != len(sin_cuota_por_modelo_de(cuenta))
        if hasta is None:
            for m in {modelo, TODA_LA_CUENTA}:
                cambio = (marcas.pop(m, None) is not None) or cambio
        else:
            vigente = marcas.get(modelo)
            if vigente is None or float(hasta) > vigente["hasta"]:
                marcas[modelo] = {"hasta": float(hasta), "desde": vigente["desde"] if vigente else ahora}
                cambio = True
        if not cambio:
            return False
        if marcas:
            cuenta[CAMPO_SIN_CUOTA_POR_MODELO] = marcas
        else:
            cuenta.pop(CAMPO_SIN_CUOTA_POR_MODELO, None)
        _guardar_archivo_tokens(raw)
    return True


def anotar_sin_cuota_hasta(cuenta_id: str, hasta: Optional[float]) -> Optional[bool]:
    """Marca la cuenta entera sin cuota hasta el epoch dado; None quita la marca.
    Usa TODA_LA_CUENTA.
    """
    return anotar_sin_cuota(cuenta_id, TODA_LA_CUENTA, hasta)


# Cuota que le queda a una cuenta para un modelo (0 a 1), sin ir a la red;
# None si no se conoce. La pone el proxy.
CUOTA_SABIDA = None


def _apuntada_para(cuenta: Any, modelo: Optional[str]) -> bool:
    """Indica si la cuenta está apuntada sin capacidad para ese modelo.
    Acepta la entrada del fichero ({modelo: desde}) o una fila de listar_cuentas.
    """
    if not modelo or not isinstance(cuenta, dict):
        return False
    marcas = cuenta.get(CAMPO_SIN_CAPACIDAD)
    if isinstance(marcas, list):
        return any(isinstance(s, dict) and s.get("modelo") == modelo for s in marcas)
    return modelo in sin_capacidad_de(cuenta)


def ordenar_candidatas(ids: List[str], cuentas: Dict[str, Any], modelo: Optional[str] = None) -> List[str]:
    """Devuelve los ids usables, la mejor primero; quedan fuera las apartadas.

    Con modelo, primero las que tienen cuota y capacidad; las de 0 % van al final.
    Sin modelo, manda el orden de rotación.
    """
    vivas = [str(c) for c in ids if c and not esta_apartada(cuentas.get(c))]
    if not modelo:
        return vivas
    ahora = time.time()

    def cuota(cid: str) -> Optional[float]:
        if CUOTA_SABIDA is None:
            return None
        try:
            f = CUOTA_SABIDA(cid, modelo)
        except Exception:
            return None
        return float(f) if isinstance(f, (int, float)) and not isinstance(f, bool) else None

    def clave(par: Tuple[int, str]):
        i, cid = par
        datos = cuentas.get(cid)
        f = cuota(cid)
        # La cuota es por modelo: una cuenta sin Hydrogen puede tener gemini-3-flash.
        return (sin_cuota_para(datos, modelo, ahora) > 0, _apuntada_para(datos, modelo),
                0 if (f or 0.0) > 0 else (1 if f is None else 2), -(f or 0.0), i)

    return [cid for _, cid in sorted(enumerate(vivas), key=clave)]


def por_que_no_contesta(fila: Any, ahora: Optional[float] = None) -> str:
    """Por qué esa cuenta no puede contestar ahora, en corto (sin el correo); '' si puede."""
    if esta_deshabilitada(fila):
        return "Google la deshabilitó (TOS)"
    if esta_por_verificar(fila):
        return "Google pide verificarla"
    hasta = sin_cuota_hasta_de(fila)
    if hasta > (time.time() if ahora is None else ahora):
        # El día se da en UTC: la zona horaria del usuario la aplica el panel.
        return "sin cuota hasta el " + time.strftime("%d/%m", time.gmtime(hasta))
    return ""


def resumen_de_las_que_no_contestan(filas: List[Dict[str, Any]]) -> str:
    """Devuelve por qué ninguna cuenta puede contestar, cuenta por cuenta y con el correo
    tapado; '' si alguna puede o si no hay ninguna.

    Única fuente del error del proxy y del panel.
    """
    ahora = time.time()
    razones = []
    for fila in filas or []:
        if not isinstance(fila, dict):
            continue
        porque = por_que_no_contesta(fila, ahora)
        if not porque:
            return ""
        razones.append(f"{correo_tapado(fila.get('id') or fila.get('email'))}: {porque}")
    return "; ".join(razones)


# Modelos sin capacidad para la cuenta: {modelo: desde}. Solo vive en su entrada,
# no en la copia de la raíz; el proxy la quita al volver a generar.
CAMPO_SIN_CAPACIDAD = "sin_capacidad"
# Campos que solo viven en la entrada de cada cuenta, nunca en la copia de la raíz.
_SOLO_EN_LA_CUENTA = (CAMPO_SIN_CAPACIDAD, CAMPO_SIN_CUOTA_HASTA, CAMPO_SIN_CUOTA_POR_MODELO) + CAMPOS_DE_VERIFICACION


def sin_capacidad_de(cuenta: Any) -> Dict[str, float]:
    """{modelo de backend: desde cuándo} sin capacidad de una cuenta del fichero; {} si ninguno."""
    marcas = cuenta.get(CAMPO_SIN_CAPACIDAD) if isinstance(cuenta, dict) else None
    fuera: Dict[str, float] = {}
    if isinstance(marcas, dict):
        for modelo, desde in marcas.items():
            try:
                fuera[str(modelo)] = float(desde)
            except (TypeError, ValueError):
                continue
    return fuera


def anotar_sin_capacidad(cuenta_id: str, modelo: str) -> Optional[bool]:
    """Apunta que la cuenta no tiene capacidad para ese modelo; conserva la hora de la
    primera vez.

    Devuelve True si lo apunta ahora, False si ya estaba y None si no existe la cuenta.
    """
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuenta = (raw.get("cuentas") or {}).get(cuenta_id)
        if not isinstance(cuenta, dict) or not modelo:
            return None
        marcas = sin_capacidad_de(cuenta)
        if modelo in marcas:
            return False
        marcas[str(modelo)] = time.time()
        cuenta[CAMPO_SIN_CAPACIDAD] = marcas
        _guardar_archivo_tokens(raw)
    return True


def quitar_sin_capacidad(cuenta_id: str, modelo: str) -> bool:
    """Desapunta ese modelo de esa cuenta (vuelve a generar); True si estaba apuntado."""
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuenta = (raw.get("cuentas") or {}).get(cuenta_id)
        marcas = sin_capacidad_de(cuenta)
        if modelo not in marcas:
            return False
        del marcas[modelo]
        if marcas:
            cuenta[CAMPO_SIN_CAPACIDAD] = marcas
        else:
            cuenta.pop(CAMPO_SIN_CAPACIDAD, None)
        _guardar_archivo_tokens(raw)
    return True


def cuenta_activa_viva(evitar_sin_capacidad_para: Optional[str] = None) -> Optional[str]:
    """Devuelve la cuenta activa. Si Google la deshabilitó o pide verificarla, pasa a
    serlo la siguiente viva; None si no queda ninguna.

    Si otra petición ya la cambió, no se rota otra vez.
    """
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuentas = raw.get("cuentas") or {}
        activa = raw.get("activa")
        if activa in cuentas and not esta_apartada(cuentas[activa]):
            return activa
        return rotar_cuenta_siguiente(evitar_sin_capacidad_para=evitar_sin_capacidad_para)


def listar_cuentas(raw: Optional[dict] = None) -> List[Dict[str, Any]]:
    """Devuelve la lista de cuentas vinculadas con su estado y vigencia.
    `raw` es el fichero ya leído; si es None, se lee del fichero.
    """
    if raw is None:
        raw = cargar_archivo_tokens()
    activa = raw.get("activa")
    cuentas = raw.get("cuentas", {})

    # Compatibilidad: fichero antiguo sin la clave 'cuentas' (un solo access_token).
    if not cuentas and "access_token" in raw:
        email, name = _extraer_info_de_token(raw)
        return [{
            "id": email,
            "email": email,
            "name": name,
            "activa": True,
            "expira_en_segundos": max(0, int((raw.get("guardado_en", 0) + raw.get("expires_in", 3600)) - time.time())),
            "token_vigente": True,
            "deshabilitada": esta_deshabilitada(raw),
            "por_verificar": False,
            "sin_cuota_hasta": None,
            "sin_cuota_por_modelo": [],
            "sin_capacidad": [],
        }]

    resultado = []
    ahora = time.time()
    for acc_id, acc in cuentas.items():
        guardado = acc.get("guardado_en", 0)
        expira_en = acc.get("expires_in", 3600)
        restante = max(0, int((guardado + expira_en) - ahora))
        fila = {
            "id": acc_id,
            "email": acc.get("email", acc_id),
            "name": acc.get("name", "Cuenta Google"),
            "activa": (acc_id == activa),
            "expira_en_segundos": restante,
            "token_vigente": (restante > 60),
            "deshabilitada": esta_deshabilitada(acc),
            # La dirección para verificarla lleva un token: solo la añade `estado_de_las_cuentas`.
            "por_verificar": esta_por_verificar(acc),
            "sin_cuota_hasta": (sin_cuota_hasta_de(acc) if sin_cuota_hasta_de(acc) > ahora else None),
            "sin_cuota_por_modelo": [{"modelo": m, "hasta": v["hasta"], "desde": v["desde"]}
                                     for m, v in sorted(sin_cuota_por_modelo_de(acc).items()) if v["hasta"] > ahora],
            "sin_capacidad": [{"modelo": m, "desde": t}
                              for m, t in sorted(sin_capacidad_de(acc).items(), key=lambda par: par[1])],
        }
        if fila["deshabilitada"]:
            fila["deshabilitada_desde"] = acc.get("deshabilitada")
            fila["motivo_deshabilitada"] = acc.get("motivo_deshabilitada") or ""
        if fila["por_verificar"]:
            fila["por_verificar_desde"] = acc.get("por_verificar")
            fila["motivo_verificacion"] = acc.get("motivo_verificacion") or ""
        resultado.append(fila)
    return resultado


def seleccionar_cuenta_activa(identificador: str, exacta: bool = False,
                              solo_si_activa: Optional[str] = None) -> Optional[str]:
    """Cambia la cuenta activa por email o ID, en caliente.

    Las deshabilitadas por Google devuelven None, sin caer en la búsqueda por subcadena.
    `solo_si_activa` cambia solo si la activa sigue siendo esa.
    """
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuentas = raw.get("cuentas", {})
        if not cuentas:
            return None
        if solo_si_activa is not None and raw.get("activa") != solo_si_activa:
            return None

        ident = identificador.strip().lower()
        coincidencia = None

        # Búsqueda exacta
        for acc_id in cuentas.keys():
            if acc_id.lower() == ident:
                coincidencia = acc_id
                break

        # Búsqueda por subcadena de email si no hubo exacta
        if not coincidencia and not exacta:
            for acc_id in cuentas.keys():
                if ident in acc_id.lower():
                    coincidencia = acc_id
                    break

        # Una cuenta que Google pide verificar no se activa.
        if not coincidencia or esta_apartada(cuentas[coincidencia]):
            return None

        raw["activa"] = coincidencia
        cuenta_seleccionada = cuentas[coincidencia]

        # Replica la cuenta en la raíz para compatibilidad, sin las marcas de capacidad,
        # cuota ni verificación (`_SOLO_EN_LA_CUENTA`).
        for k, v in cuenta_seleccionada.items():
            raw[k] = v
        for k in _SOLO_EN_LA_CUENTA:
            raw.pop(k, None)
        for k in CAMPOS_DE_DESHABILITADA:
            if k not in cuenta_seleccionada:
                raw.pop(k, None)

        _guardar_archivo_tokens(raw)
    # El registro muestra el correo tapado (`correo_tapado`), nunca el entero.
    print(f"✓ [OAuth] Cuenta de Google activa cambiada en caliente a: '{correo_tapado(coincidencia)}'")
    return coincidencia


def rotar_cuenta_siguiente(evitar_sin_capacidad_para: Optional[str] = None) -> Optional[str]:
    """Rota a la siguiente cuenta viva: sirve cuando una llega a su límite (429).
    Devuelve su email, o None si no hay otra.

    Con modelo, decide `ordenar_candidatas`; sin él, la siguiente no apartada.
    """
    # Leer y cambiar la activa van en el mismo candado: la siguiente cuenta se calcula
    # sobre la activa real, no sobre la que había antes de otra rotación.
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        todas = raw.get("cuentas", {})
        cuentas = list(todas.keys())
        if len(cuentas) <= 1:
            return None

        activa_actual = raw.get("activa")
        try:
            idx_actual = cuentas.index(activa_actual)
        except ValueError:
            idx_actual = 0

        en_rotacion = [cuentas[(idx_actual + paso) % len(cuentas)] for paso in range(1, len(cuentas))]
        candidatas = ordenar_candidatas(en_rotacion, todas, evitar_sin_capacidad_para)
        if not candidatas:
            return None
        siguiente_cuenta = candidatas[0]

        seleccionar_cuenta_activa(siguiente_cuenta)
    return siguiente_cuenta


# Quitar no tiene vuelta atrás: antes la entrada se copia a
# `datos/antigravity_cuentas_quitadas/`; si la copia falla, no se quita.

# Carpeta de las copias de las cuentas quitadas; None = `datos/antigravity_cuentas_quitadas`.
CARPETA_DE_COPIAS: Optional[str] = None


def porque_no_se_quita(cuentas: Dict[str, Any], activa: Optional[str], cuenta_id: str) -> Tuple[str, bool]:
    """Devuelve (motivo, si es la última viva); el motivo es '' si la cuenta se puede quitar."""
    if cuenta_id not in (cuentas or {}):
        return "No hay ninguna cuenta vinculada con ese id.", False
    vivas = [c for c, datos in cuentas.items() if not esta_deshabilitada(datos)]
    if cuenta_id == activa:
        if len(cuentas) == 1:
            return "Es la única cuenta vinculada: sin ella el proxy no tiene con qué pedir.", False
        if any(c != cuenta_id for c in vivas):
            return "Es la activa: pasa antes a otra con «Usar esta».", False
        return "Es la activa y no queda otra viva a la que pasar.", False
    return "", vivas == [cuenta_id]


def estado_de_las_cuentas() -> Dict[str, Any]:
    """Cuentas para el panel, de una sola lectura del fichero.

    {"activa", "cuentas"}: filas de `listar_cuentas` sin tokens, cada una con
    `se_puede_quitar`, `porque_no_se_quita` y `ultima_viva`.
    """
    raw = cargar_archivo_tokens()
    cuentas = raw.get("cuentas") or {}
    activa = raw.get("activa")
    filas = listar_cuentas(raw)
    for fila in filas:
        motivo, ultima = porque_no_se_quita(cuentas, activa, fila["id"])
        fila["se_puede_quitar"] = not motivo
        fila["porque_no_se_quita"] = motivo
        fila["ultima_viva"] = ultima
        # Solo aquí se añade la dirección de verificación de Google: la ve solo el panel
        # autenticado.
        if fila.get("por_verificar") and (cuentas.get(fila["id"]) or {}).get("url_verificacion"):
            fila["url_verificacion"] = cuentas[fila["id"]]["url_verificacion"]
    # Si ninguna cuenta puede contestar, por qué, cuenta por cuenta y con el correo tapado;
    # '' si alguna puede.
    return {"activa": activa, "cuentas": filas, "ninguna_puede": resumen_de_las_que_no_contestan(filas)}


def _carpeta_solo_de_su_dueno_en_windows(carpeta: str) -> bool:
    """Deja `carpeta` solo para el usuario que corre Atlas, sin herencia de permisos.
    True si salió.

    Fuera de C:\\Users\\<usuario> la herencia dejaría leer a `Usuarios`.
    En FAT32 o exFAT no se puede.
    """
    import re
    import subprocess
    try:
        quien = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                               errors="replace", timeout=15)
        sid = re.search(r"S-1-[0-9-]+", quien.stdout or "")
        if not sid:
            return False
        r = subprocess.run(["icacls", carpeta, "/inheritance:r", "/grant:r", f"*{sid.group(0)}:(OI)(CI)F"],
                           capture_output=True, text=True, errors="replace", timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _copiar_cuenta_quitada(cuenta_id: str, entrada: Dict[str, Any]) -> str:
    """Escribe la copia de una cuenta antes de quitarla y devuelve su ruta; si falla,
    levanta OSError.

    La copia lleva los tokens, para devolver la cuenta sin volver a vincularla.
    """
    carpeta = CARPETA_DE_COPIAS or dato("antigravity_cuentas_quitadas")
    os.makedirs(carpeta, exist_ok=True)
    if os.name != "nt":
        os.chmod(carpeta, 0o700)
    elif not _carpeta_solo_de_su_dueno_en_windows(carpeta):
        print(f"[OAuth] Aviso: no se pudieron dejar los permisos de {carpeta} solo para este usuario "
              f"(¿disco FAT32/exFAT?): la copia queda con los de la carpeta.")
    seguro = "".join(ch if (ch.isalnum() or ch in "@._-") else "_" for ch in cuenta_id)[:80] or "cuenta"
    ruta = os.path.join(carpeta, f"{time.strftime('%Y%m%d-%H%M%S')}_{seguro}.json")
    texto = json.dumps({
        "cuenta": cuenta_id,
        "quitada_en": time.time(),
        "como_devolverla": ("Copia la `entrada` dentro de \"cuentas\" de antigravity_tokens.json con la clave "
                            "`cuenta`, o vuelve a vincularla desde Ajustes → Proxy de Antigravity → «Vincular cuenta "
                            "de Google», o con: python modulos/antigravity_bridge/oauth_auth.py --login"),
        "entrada": entrada,
    }, indent=2, ensure_ascii=False)
    escribir_entero(ruta, texto, reintentos=10)
    if os.name != "nt":
        os.chmod(ruta, 0o600)
    return ruta


def quitar_cuenta(cuenta_id: str, ultima_confirmada: bool = False) -> Dict[str, Any]:
    """Quita una cuenta, con copia antes. Devuelve {"ok", "motivo", "quitada", "copia",
    "falta_confirmar_ultima"}.

    Todo en un candado: una rotación no puede activarla antes del borrado.
    """
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuentas = raw.get("cuentas") or {}
        motivo, ultima = porque_no_se_quita(cuentas, raw.get("activa"), cuenta_id)
        if motivo:
            return {"ok": False, "motivo": motivo}
        if ultima and not ultima_confirmada:
            return {"ok": False, "falta_confirmar_ultima": True,
                    "motivo": "Es la última cuenta viva: sin ella el proxy no tiene con qué pedir. Confírmalo para quitarla."}
        try:
            copia = _copiar_cuenta_quitada(cuenta_id, cuentas[cuenta_id])
        except OSError as e:
            return {"ok": False, "motivo": f"No se pudo guardar la copia de seguridad ({type(e).__name__}): no se ha quitado."}
        del cuentas[cuenta_id]
        try:
            _guardar_archivo_tokens(raw)
        except OSError as e:
            return {"ok": False, "copia": copia,
                    "motivo": f"No se pudo escribir {os.path.basename(TOKEN_FILE)} ({type(e).__name__}): sigue vinculada."}
    print(f"✓ [OAuth] Cuenta '{cuenta_id}' quitada; su copia de seguridad queda en {copia}")
    return {"ok": True, "quitada": cuenta_id, "copia": copia, "ultima": ultima}


# Vinculación en dos mitades, en el proxy, único que escribe antigravity_tokens.json.
# El verificador PKCE nunca va en la URL.
PLAZO_VINCULACION_SEG = 600.0
MAX_VINCULACIONES_PENDIENTES = 3
_VINCULACIONES: Dict[str, Dict[str, Any]] = {}
_CANDADO_VINCULACIONES = threading.Lock()
_ULTIMAS_VINCULACIONES: "collections.deque[Dict[str, Any]]" = collections.deque(maxlen=10)
# Candado propio: `_CANDADO_VINCULACIONES` no es reentrante y `_purgar_vinculaciones`
# ya lo tiene. Sin él, leer mientras otro hilo escribe puede fallar.
_CANDADO_ULTIMAS = threading.Lock()
# Sin este permiso ningún modelo contesta: si Google deja desmarcarlo, la cuenta no sirve.
PERMISO_IMPRESCINDIBLE = "https://www.googleapis.com/auth/cloud-platform"
# El `destino` es quien recoge el code: el node_id de un Sentinel o «esta_maquina» (la CLI).
_FORMA_DESTINO = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_FORMA_STATE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_FORMA_CORREO = re.compile(r"^[^@\s<>\"']{1,64}@[^@\s<>\"']{1,190}$")
DESTINO_ESTA_MAQUINA = "esta_maquina"


class VinculacionRechazada(RuntimeError):
    """Vinculación no empezada. `codigo`: «destino», «activar», «login_hint», «credenciales» o
    «demasiadas»."""

    def __init__(self, codigo: str, motivo: str):
        super().__init__(motivo)
        self.codigo = codigo


def url_de_google(challenge: str, state: str, forzar_selector: bool = True, login_hint: Optional[str] = None) -> str:
    """URL de permiso de Google. Con `select_account consent` se elige cuenta;
    `consent` hace que Google devuelva refresh_token aunque ya hubiera permiso.
    Levanta `SinCredencialesOAuth` si falta el cliente OAuth.
    """
    client_id, _ = credenciales_oauth()
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": " ".join(SCOPES),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "select_account consent" if forzar_selector else "consent",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"


def huella_del_state(state: str) -> str:
    """Huella del state para resultados y registro; nunca el state en sí."""
    return hashlib.sha256(str(state or "").encode("utf-8")).hexdigest()[:12]


def correo_tapado(correo: Any) -> str:
    """Correo tapado para el registro, como «abc…z@dominio»; nunca el correo entero."""
    usuario, arroba, dominio = str(correo or "").partition("@")
    if len(usuario) > 4:
        usuario = f"{usuario[:3]}…{usuario[-1]}"
    elif usuario:
        usuario = f"{usuario[0]}…"
    return usuario + arroba + dominio


def _apuntar_vinculacion(state: str, destino: str, ok: bool, cuenta: str, codigo: str, motivo: str,
                         **extra: Any) -> Dict[str, Any]:
    """El resultado de una vinculación, sin tokens ni state: se guarda en `_ULTIMAS_VINCULACIONES` y se devuelve."""
    fila = {"huella": huella_del_state(state), "destino": destino, "ok": bool(ok), "cuenta": cuenta or "",
            "codigo": codigo, "motivo": motivo, "t": time.time()}
    fila.update(extra)
    with _CANDADO_ULTIMAS:
        _ULTIMAS_VINCULACIONES.append(dict(fila))
    return fila


def _purgar_vinculaciones(ahora: float) -> None:
    """Quita las caducadas (bajo `_CANDADO_VINCULACIONES`)."""
    for state in [s for s, v in _VINCULACIONES.items() if v["caduca"] <= ahora]:
        v = _VINCULACIONES.pop(state)
        _apuntar_vinculacion(state, v["destino"], False, "", "caducada",
                             "Pasaron 10 minutos sin volver de Google: no se ha vinculado nada.")


def empezar_vinculacion(destino: str, activar: Any = "si_hace_falta", login_hint: Optional[str] = None,
                        forzar_selector: bool = True) -> Dict[str, Any]:
    """Primera mitad: devuelve {"state", "url", "caduca_en", "plazo_seg", "puerto", "ruta"}.

    `activar` «si_hace_falta» activa solo si no hay otra viva. Levanta
    `VinculacionRechazada` si algo no vale.
    """
    destino = str(destino or "").strip()
    if not _FORMA_DESTINO.match(destino):
        raise VinculacionRechazada("destino", "Falta el equipo que recoge el permiso (destino), o no tiene forma de uno.")
    if activar not in ("si_hace_falta", True, False):
        raise VinculacionRechazada("activar", "activar tiene que ser «si_hace_falta», true o false.")
    pista = None
    if login_hint is not None and str(login_hint).strip():
        pista = str(login_hint).strip()
        if not _FORMA_CORREO.match(pista):
            raise VinculacionRechazada("login_hint", "login_hint tiene que ser un correo.")
    # Sin cliente OAuth la vinculación no puede acabar bien: se rechaza ya,
    # en vez de mandar a la persona a Google para nada.
    try:
        credenciales_oauth()
    except SinCredencialesOAuth as e:
        raise VinculacionRechazada("credenciales", str(e))
    verifier, challenge = _generar_pkce()
    state = secrets.token_urlsafe(32)
    ahora = time.time()
    with _CANDADO_VINCULACIONES:
        _purgar_vinculaciones(ahora)
        # Una nueva vinculación para el mismo destino sustituye a la anterior.
        for viejo in [s for s, v in _VINCULACIONES.items() if v["destino"] == destino]:
            _VINCULACIONES.pop(viejo)
            _apuntar_vinculacion(viejo, destino, False, "", "sustituida", "Se pidió otra para el mismo equipo.")
        if len(_VINCULACIONES) >= MAX_VINCULACIONES_PENDIENTES:
            raise VinculacionRechazada(
                "demasiadas", f"Ya hay {len(_VINCULACIONES)} vinculaciones a medias: espera a que acaben o caduquen "
                              f"({int(PLAZO_VINCULACION_SEG // 60)} min).")
        _VINCULACIONES[state] = {"verifier": verifier, "destino": destino, "creada": ahora,
                                 "caduca": ahora + PLAZO_VINCULACION_SEG,
                                 "activar": None if activar == "si_hace_falta" else bool(activar)}
    return {"state": state, "url": url_de_google(challenge, state, forzar_selector, pista),
            "caduca_en": ahora + PLAZO_VINCULACION_SEG, "plazo_seg": PLAZO_VINCULACION_SEG,
            "puerto": PORT, "ruta": urlparse(REDIRECT_URI).path}


def cancelar_vinculacion(state: Optional[str] = None, destino: Optional[str] = None) -> int:
    """Quita lo pendiente de ese state o, sin state, lo de ese destino. Devuelve cuántas quitó."""
    quitadas = 0
    with _CANDADO_VINCULACIONES:
        for s, v in list(_VINCULACIONES.items()):
            if (state and s != state) or (destino and v["destino"] != destino) or (not state and not destino):
                continue
            _VINCULACIONES.pop(s)
            _apuntar_vinculacion(s, v["destino"], False, "", "cancelada", "Se canceló antes de volver de Google.")
            quitadas += 1
    return quitadas


def vinculaciones_en_curso() -> Dict[str, Any]:
    """{"pendientes": [{destino, caduca_en, huella}], "ultimas": [...]}: sin state, code, verifier ni tokens."""
    ahora = time.time()
    with _CANDADO_VINCULACIONES:
        _purgar_vinculaciones(ahora)
        pendientes = [{"destino": v["destino"], "caduca_en": v["caduca"], "huella": huella_del_state(s)}
                      for s, v in _VINCULACIONES.items()]
        with _CANDADO_ULTIMAS:
            ultimas = [dict(f) for f in _ULTIMAS_VINCULACIONES]
    return {"pendientes": pendientes, "ultimas": ultimas}


# Mensajes para los valores de `error` que devuelve Google, en lenguaje legible.
_ERRORES_DE_GOOGLE = {
    "access_denied": ("cancelada_en_google", "Cancelaste el permiso en la página de Google: no se ha vinculado nada."),
    "plazo_agotado": ("plazo_agotado", "Se acabó el plazo sin volver de Google: no se ha vinculado nada."),
}


def canjear_vinculacion(state: str, destino: str, code: Optional[str] = None, error: Optional[str] = None,
                        probar=None) -> Dict[str, Any]:
    """Canjea el code una sola vez; nunca devuelve tokens. Un codigo state, desconocida u
    otro_destino no gasta la vinculación.
    Devuelve {ok, codigo, motivo, cuenta, huella}. Bloquea ~40 s: en asyncio, en un hilo.
    """
    state = str(state or "")
    destino = str(destino or "").strip()
    if not _FORMA_STATE.match(state):
        return {"ok": False, "codigo": "state", "motivo": "Falta el state o no tiene forma de uno.", "cuenta": "",
                "huella": ""}
    with _CANDADO_VINCULACIONES:
        v = _VINCULACIONES.get(state)
        if v is None:
            return {"ok": False, "codigo": "desconocida", "cuenta": "", "huella": huella_del_state(state),
                    "motivo": "Esa vinculación no está en curso: ya se usó, caducó o el proxy se reinició. Pide otra."}
        if v["destino"] != destino:
            return {"ok": False, "codigo": "otro_destino", "cuenta": "", "huella": huella_del_state(state),
                    "motivo": "Esa vinculación la pidió otro equipo: no se canjea."}
        # Un solo uso: fuera de la lista ANTES de ir a Google.
        _VINCULACIONES.pop(state)
    if time.time() > v["caduca"]:
        return _apuntar_vinculacion(state, destino, False, "", "caducada",
                                    "Pasaron 10 minutos sin volver de Google: no se ha vinculado nada. Pide otra.")
    if error:
        clave = re.sub(r"[^a-z_]", "", str(error).lower())[:40] or "desconocido"
        codigo, motivo = _ERRORES_DE_GOOGLE.get(clave, ("google", f"Google no dio el permiso ({clave})."))
        return _apuntar_vinculacion(state, destino, False, "", codigo, motivo)
    code = str(code or "")
    if not code or len(code) > 4096 or not code.isprintable():
        return _apuntar_vinculacion(state, destino, False, "", "sin_codigo", "No llegó el código de Google. Pide otra.")

    try:
        client_id, client_secret = credenciales_oauth()
    except SinCredencialesOAuth as e:
        return _apuntar_vinculacion(state, destino, False, "", "credenciales", str(e))
    try:
        resp = requests.post("https://oauth2.googleapis.com/token", timeout=15, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": v["verifier"],
            "grant_type": "authorization_code",
            "redirect_uri": REDIRECT_URI,
        })
    except (requests.exceptions.RequestException, OSError) as e:
        return _apuntar_vinculacion(state, destino, False, "", "red",
                                    f"No se pudo hablar con Google ({type(e).__name__}). Pide otra.")
    try:
        tokens = resp.json()
    except ValueError:
        tokens = None
    if resp.status_code != 200 or not isinstance(tokens, dict):
        fallo = str((tokens or {}).get("error") or "") if isinstance(tokens, dict) else ""
        fallo = re.sub(r"[^a-z_]", "", fallo.lower())[:40]
        if fallo == "invalid_grant":
            return _apuntar_vinculacion(state, destino, False, "", "codigo_usado",
                                        "Google dice que ese código ya se usó o caducó. Pide otra.")
        return _apuntar_vinculacion(state, destino, False, "", "google",
                                    f"Google no hizo el canje (HTTP {resp.status_code}"
                                    f"{', ' + fallo if fallo else ''}). Pide otra.")

    if not tokens.get("access_token"):
        return _apuntar_vinculacion(state, destino, False, "", "google", "Google no devolvió acceso. Pide otra.")
    if not tokens.get("refresh_token"):
        return _apuntar_vinculacion(state, destino, False, "", "sin_refresh",
                                    "Google no dio un permiso duradero: sin él la cuenta deja de servir en una hora. "
                                    "Pide otra.")
    if PERMISO_IMPRESCINDIBLE not in str(tokens.get("scope") or "").split():
        return _apuntar_vinculacion(state, destino, False, "", "faltan_permisos",
                                    "Faltan permisos: en la página de Google hay que dejar marcadas todas las casillas. "
                                    "Pide otra.")
    # El correo es el id de la cuenta; sin él dos cuentas se pisarían.
    # Se guarda el que devuelve Google (`_guardar_cuenta(..., email=...)`).
    del_id = decodificar_jwt_payload(tokens.get("id_token") or "")
    email, nombre = str(del_id.get("email") or ""), str(del_id.get("name") or del_id.get("given_name") or "")
    if not _FORMA_CORREO.match(email):
        email, nombre = (str(x or "") for x in _extraer_info_de_token(tokens))
    if not _FORMA_CORREO.match(email):
        return _apuntar_vinculacion(state, destino, False, "", "sin_correo",
                                    "Google no dijo de qué cuenta es el permiso. Pide otra.")

    prueba: Dict[str, Any] = {}
    if probar is not None:
        try:
            prueba = probar(tokens["access_token"]) or {}
        except Exception as e:
            prueba = {"estado": "sin_respuesta", "motivo": type(e).__name__}
    activar = v["activar"]
    deshabilitada = prueba.get("estado") == "deshabilitada"
    if deshabilitada:
        tokens["deshabilitada"] = time.time()
        tokens["motivo_deshabilitada"] = str(prueba.get("motivo") or "TOS_VIOLATION")[:300]
        activar = False
    elif prueba.get("usa_gcp_tos") is not None:
        # `usa_gcp_tos` viene de `loadCodeAssist`, aunque la generación no se pudiera comprobar (un
        # 429).
        tokens["usa_gcp_tos"] = bool(prueba["usa_gcp_tos"])

    # `viva` es True o False con prueba, y None sin ella.
    viva = (prueba.get("estado") == "viva") if probar is not None else None
    try:
        guardada = _guardar_cuenta(tokens, activar, email=email, name=nombre, viva=viva)
    except (OSError, RuntimeError) as e:
        return _apuntar_vinculacion(state, destino, False, email, "no_guardada",
                                    f"No se pudo guardar en {os.path.basename(TOKEN_FILE)} ({type(e).__name__}).")
    cuenta = guardada["cuenta"]
    extra = {"activa": guardada["activa"], "nueva": guardada["nueva"], "vivas": guardada["vivas"],
             "era_deshabilitada": guardada["era_deshabilitada"], "usa_gcp_tos": tokens.get("usa_gcp_tos")}
    # El correo en el registro va tapado; el completo solo va en el resultado.
    tapada = correo_tapado(cuenta)
    # Motivo de la prueba si no pudo generar.
    # Va sin correos ni tokens, recortado a 120 caracteres.
    por_que = ""
    if probar is not None and viva is False and not deshabilitada:
        por_que = str(prueba.get("motivo") or "no contestó").strip()[:120]
    if guardada.get("sigue_deshabilitada"):
        print(f"⚠️ [OAuth] '{tapada}' estaba deshabilitada y la prueba de vida no pudo generar ({por_que}): "
              f"sigue apartada.")
        return _apuntar_vinculacion(state, destino, False, cuenta, "sin_comprobar",
                                    "Google tenía deshabilitada esa cuenta y la prueba no confirmó que ya genere: se "
                                    "guardó el permiso nuevo, pero sigue apartada. Vuelve a vincularla más tarde. "
                                    f"La prueba: {por_que}.", **extra)
    if deshabilitada:
        print(f"⚠️ [OAuth] Se vinculó '{tapada}', pero Google la tiene bloqueada (al generar da 403): queda guardada "
              f"y apartada.")
        return _apuntar_vinculacion(state, destino, False, cuenta, "deshabilitada",
                                    "Google tiene bloqueada esta cuenta: la deshabilitó por sus condiciones de uso "
                                    "(TOS_VIOLATION) y no deja generar con ella. Queda guardada y apartada, sin "
                                    "usarse. Vincula otra, o apela a Google para recuperarla.", **extra)
    if guardada["activa"]:
        motivo = "Vinculada y en uso: ya es la cuenta con la que pide Atlas."
    else:
        motivo = "Vinculada de reserva: la activa sigue siendo la de antes (se cambia con «Usar esta»)."
    # Si estaba marcada y la prueba generó con ella, se desmarca: Google pudo levantar el bloqueo.
    desmarcada = viva is True and guardada["era_deshabilitada"]
    if desmarcada:
        motivo = "Google ya no la tiene bloqueada (la prueba generó texto con ella): se desmarcó. " + motivo
    if por_que:
        motivo += (f" Sin comprobar si genera ({por_que}): si Google la tuviera bloqueada, se apartará sola al "
                   f"usarla.")
    print(f"✓ [OAuth] Cuenta '{tapada}' vinculada{' y activa' if guardada['activa'] else ' de reserva'}"
          f"{', y desmarcada: vuelve a generar' if desmarcada else ''}"
          f"{'; la prueba de vida no pudo generar: ' + por_que if por_que else ''}.")
    return _apuntar_vinculacion(state, destino, True, cuenta, "vinculada", motivo, **extra)


# CLI `--login` sobre las dos mitades, con plazo. Escucha en 127.0.0.1 y solo acepta
# su state.
# No imprime la URL: lleva el state.
PLAZO_LOGIN_SEG = 300.0


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    """Recibe la vuelta de Google. Lo recibido se guarda en `self.server.recibido`, no en la clase.

    Si el servidor trae `al_recibir`, canjea ahí mismo y la página dice el resultado.
    """

    # Una conexión que no manda nada no puede bloquear la escucha, que atiende de una en una.
    timeout = 10

    def _pagina(self, estado: int, titulo: str, texto: str) -> None:
        volver = str(getattr(self.server, "volver_a", "") or "")
        enlace = (f"<p style=\"margin-top: 24px;\"><a style=\"color: #8b5cf6;\" href=\"{_html.escape(volver)}\">"
                  f"Volver a las cuentas del proxy</a></p>") if volver else ""
        cuerpo = (
            "<!doctype html><html><head><meta charset=\"utf-8\"><title>Atlas</title></head>"
            "<body style=\"font-family: system-ui, -apple-system, sans-serif; background: #0b0f19; color: #f8fafc; "
            "text-align: center; padding: 60px 20px;\"><div style=\"max-width: 480px; margin: 0 auto; background: "
            "#1e293b; border: 1px solid #334155; border-radius: 12px; padding: 32px;\">"
            f"<h1 style=\"color: #38bdf8; font-size: 22px;\">{_html.escape(titulo)}</h1>"
            f"<p style=\"font-size: 15px; color: #94a3b8; line-height: 1.6;\">{_html.escape(texto)}</p>"
            f"{enlace}</div></body></html>"
        )
        self.send_response(estado)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        # La dirección de esta página lleva el code: nada de ella sale hacia otro sitio.
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; "
                         "frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(cuerpo.encode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != urlparse(REDIRECT_URI).path:
            self.send_response(404)
            self.end_headers()
            return
        params = parse_qs(parsed.query)
        state = (params.get("state") or [""])[0]
        esperado = getattr(self.server, "state_esperado", "")
        if not esperado or not hmac.compare_digest(state.encode("utf-8"), esperado.encode("utf-8")):
            self._pagina(400, "Esta página no es de esta vinculación", "Vuelve a la terminal y pídela de nuevo.")
            return
        recibido = self.server.recibido
        if recibido:
            self._pagina(200, "Ya estaba recibido", "Puedes cerrar esta pestaña y mirar la terminal.")
            return
        if "code" in params:
            recibido["code"] = params["code"][0]
        else:
            recibido["error"] = (params.get("error") or ["sin_codigo"])[0]
        al_recibir = getattr(self.server, "al_recibir", None)
        if al_recibir is not None:
            try:
                r = al_recibir(dict(recibido)) or {}
            except Exception as e:
                r = {"ok": False, "motivo": f"El canje falló dentro del proxy ({type(e).__name__})."}
            quien = f"{correo_tapado(r['cuenta'])}: " if r.get("cuenta") else ""
            self._pagina(200 if r.get("ok") else 400,
                         "Cuenta vinculada" if r.get("ok") else "No se vinculó ninguna cuenta",
                         quien + str(r.get("motivo") or "No se pudo vincular."))
        elif "code" in recibido:
            self._pagina(200, "Permiso recibido", "Puedes cerrar esta pestaña: la terminal dice cómo acaba.")
        else:
            self._pagina(400, "Google no dio el permiso", f"Motivo: {recibido['error']}. Vuelve a la terminal.")

    def log_message(self, format, *args):
        pass


class _ServidorDeLaVuelta(HTTPServer):
    """HTTPServer que no le quita el puerto a quien ya escucha en él."""

    # En Windows, SO_REUSEADDR deja enlazar un puerto que otro ya escucha (el Sentinel): ahí se
    # pide en exclusiva.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class EscuchaDeLaVuelta:
    """Escucha temporal en 127.0.0.1:PORT para la vuelta de Google, en un hilo.

    Abre el puerto al crearla (OSError si está ocupado) y lo cierra siempre: al recibir, al vencer
    el plazo o con `parar`. `al_recibir(recibido)` corre en su hilo y devuelve el resultado del
    canje que pinta la página; al vencer el plazo recibe {"error": "plazo_agotado"}.
    """

    def __init__(self, plazo_seg: float = PLAZO_LOGIN_SEG, volver_a: str = ""):
        self._servidor = _ServidorDeLaVuelta(("127.0.0.1", PORT), _OAuthCallbackHandler)
        self._servidor.timeout = 0.25
        self._servidor.state_esperado = ""
        self._servidor.recibido = {}
        self._servidor.al_recibir = None
        self._servidor.volver_a = volver_a
        self.puerto = self._servidor.server_address[1]
        self.plazo_seg = max(1.0, float(plazo_seg))
        self.fin = time.time() + self.plazo_seg
        self._parada = threading.Event()
        self._hilo: Optional[threading.Thread] = None

    def empezar(self, state: str, al_recibir) -> None:
        self._servidor.state_esperado = state
        self._servidor.al_recibir = al_recibir
        self.fin = time.time() + self.plazo_seg
        self._hilo = threading.Thread(target=self._correr, name="vuelta-de-google", daemon=True)
        self._hilo.start()

    def _correr(self) -> None:
        servidor = self._servidor
        try:
            while not servidor.recibido and not self._parada.is_set() and time.time() < self.fin:
                servidor.handle_request()
        finally:
            servidor.server_close()
        if not servidor.recibido and not self._parada.is_set():
            try:
                servidor.al_recibir({"error": "plazo_agotado"})
            except Exception:
                pass

    def abierta(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    def parar(self) -> None:
        """Cierra el puerto sin canjear nada; espera a que quede libre salvo desde su propio hilo."""
        self._parada.set()
        if self._hilo is None:
            self._servidor.server_close()
        elif self._hilo is not threading.current_thread():
            self._hilo.join(3)


def _prueba_de_vida_de_la_cli(token: str) -> Dict[str, Any]:
    """La misma prueba que hace el proxy (`client.probar_cuenta_nueva`); si no se puede importar, sin prueba."""
    try:
        from .client import probar_cuenta_nueva
    except ImportError:
        try:
            from modulos.antigravity_bridge.client import probar_cuenta_nueva
        except ImportError:
            return {}
    return probar_cuenta_nueva(token)


def iniciar_login_interactivo(forzar_selector: bool = True, plazo_seg: float = PLAZO_LOGIN_SEG) -> dict:
    """Abre el navegador de esta máquina para autorizar una cuenta de Google (CLI --login).
    La cuenta queda de reserva salvo que haga falta activarla.

    Levanta RuntimeError con el motivo si no sale.
    """
    inicio = empezar_vinculacion(DESTINO_ESTA_MAQUINA, "si_hace_falta", forzar_selector=forzar_selector)
    state = inicio["state"]
    print("\n" + "=" * 68)
    print(" [ANTIGRAVITY BRIDGE] Vinculación OAuth con Google (Multi-Cuenta)")
    print("=" * 68)
    try:
        server = HTTPServer(("127.0.0.1", PORT), _OAuthCallbackHandler)
    except OSError as e:
        cancelar_vinculacion(state)
        raise RuntimeError(f"El puerto {PORT} de esta máquina está ocupado ({type(e).__name__}): cierra lo que "
                           f"esté iniciando sesión con Google y vuelve a probar.")
    server.timeout = 1.0
    server.state_esperado = state
    server.recibido = {}
    try:
        if not webbrowser.open(inicio["url"]):
            cancelar_vinculacion(state)
            raise RuntimeError(f"No se pudo abrir el navegador en esta máquina. {como_vincular_sin_atlas()} Con "
                               f"Atlas: Ajustes → Proxy de Antigravity → «Vincular cuenta de Google» (con Atlas "
                               f"Sentinel en tu PC).")
        plazo_seg = max(1.0, float(plazo_seg))
        plazo_txt = f"{int(plazo_seg // 60)} min" if plazo_seg >= 120 else f"{int(plazo_seg)} s"
        print(f"Se abrió la página de Google en el navegador de esta máquina. Esperando hasta {plazo_txt} a que "
              f"elijas la cuenta...")
        fin = time.time() + plazo_seg
        while not server.recibido and time.time() < fin:
            server.handle_request()
    finally:
        server.server_close()
    recibido = dict(server.recibido)
    if not recibido:
        cancelar_vinculacion(state)
        raise RuntimeError(f"Pasaron {plazo_txt} sin volver de Google: no se ha vinculado nada.")
    print("Permiso recibido. Canjeándolo con Google...")
    r = canjear_vinculacion(state, DESTINO_ESTA_MAQUINA, code=recibido.get("code"), error=recibido.get("error"),
                            probar=_prueba_de_vida_de_la_cli)
    if not r.get("ok"):
        raise RuntimeError(r.get("motivo") or "No se pudo vincular.")
    print(f"✓ {r['cuenta']}: {r['motivo']}\n")
    return r


RUTA_DE_LA_PAGINA = "/vincular"


def como_vincular_sin_atlas(puerto: int = 8088) -> str:
    """Las dos vías sin Atlas: la página del proxy y la CLI que no abre navegador."""
    return (f"Con el proxy en marcha, abre http://127.0.0.1:{puerto}{RUTA_DE_LA_PAGINA} en un navegador de esa "
            f"máquina (o por un túnel SSH al mismo puerto), o usa --login-sin-navegador.")


def leer_la_vuelta_pegada(texto: Any) -> Dict[str, str]:
    """{"state", "code", "error"} de lo pegado: la dirección entera a la que devolvió Google, lo que va
    tras «?» o solo el code. Lo que falta va vacío; {} si no se entiende.
    """
    t = str(texto or "").strip()
    if not t or len(t) > 8192:
        return {}
    if "?" in t or "=" in t:
        consulta = (t.split("?", 1)[1] if "?" in t else t).split("#", 1)[0]
        p = parse_qs(consulta)
        return {k: (p.get(k) or [""])[0].strip() for k in ("state", "code", "error")}
    if any(c.isspace() for c in t):
        return {}
    return {"state": "", "code": unquote(t), "error": ""}


def canjear_lo_pegado(state: str, texto: Any, canjear=None) -> Dict[str, Any]:
    """Canjea lo pegado para la vinculación `state` de esta máquina.

    Si lo pegado trae otro state, no se canjea ni se gasta la vinculación. `canjear(state, code,
    error)`; por defecto `canjear_vinculacion` con la prueba de vida de la CLI.
    """
    vuelta = leer_la_vuelta_pegada(texto)
    if not (vuelta.get("code") or vuelta.get("error")):
        return {"ok": False, "codigo": "sin_vuelta", "cuenta": "",
                "motivo": "Eso no parece la dirección a la que te devolvió Google: pega la dirección entera "
                          "(empieza por http://localhost:51121/oauth-callback?) o solo el valor de code."}
    pegado = vuelta.get("state") or ""
    if pegado and not hmac.compare_digest(pegado.encode("utf-8"), str(state or "").encode("utf-8")):
        return {"ok": False, "codigo": "otro_state", "cuenta": "",
                "motivo": "Esa dirección es de otra vinculación, no de la que está en curso aquí: no se canjea. "
                          "Pega la de la última vez que elegiste cuenta en Google."}
    if canjear is None:
        def canjear(s, code, error):
            return canjear_vinculacion(s, DESTINO_ESTA_MAQUINA, code=code, error=error,
                                       probar=_prueba_de_vida_de_la_cli)
    return canjear(state, vuelta.get("code") or None, vuelta.get("error") or None)


def iniciar_login_sin_navegador(forzar_selector: bool = True, leer=input, intentos: int = 3) -> dict:
    """Vincula sin abrir navegador aquí: imprime la URL de Google y canjea la dirección de vuelta que
    se pegue. Levanta RuntimeError con el motivo si no sale.
    """
    inicio = empezar_vinculacion(DESTINO_ESTA_MAQUINA, "si_hace_falta", forzar_selector=forzar_selector)
    state = inicio["state"]
    print("\n" + "=" * 68)
    print(" [ANTIGRAVITY BRIDGE] Vinculación OAuth con Google, sin navegador en esta máquina")
    print("=" * 68)
    # Aquí la URL sí se imprime: es la única forma de llevarla a un navegador de otra máquina.
    print("1. Abre esta dirección en un navegador y elige la cuenta:\n")
    print(inicio["url"] + "\n")
    print(f"2. Google te devolverá a {REDIRECT_URI}?… Si esa página no carga, es lo normal: copia la "
          f"dirección entera de la barra (o solo el valor de code) y pégala aquí. Línea vacía para cancelar. "
          f"Tienes {int(PLAZO_VINCULACION_SEG // 60)} min.")
    for _ in range(max(1, int(intentos))):
        try:
            texto = leer("Dirección de vuelta: ")
        except (EOFError, KeyboardInterrupt):
            texto = ""
        if not str(texto or "").strip():
            cancelar_vinculacion(state)
            raise RuntimeError("Cancelada: no se ha vinculado nada.")
        print("Canjeándolo con Google...")
        r = canjear_lo_pegado(state, texto)
        if r.get("codigo") in ("sin_vuelta", "otro_state"):
            print(f"❌ {r['motivo']}")
            continue
        if not r.get("ok"):
            raise RuntimeError(r.get("motivo") or "No se pudo vincular.")
        print(f"✓ {r['cuenta']}: {r['motivo']}\n")
        return r
    cancelar_vinculacion(state)
    raise RuntimeError("Ninguna de las direcciones pegadas era la de vuelta de Google: no se ha vinculado nada.")


def refrescar_access_token(refresh_token: str, cuenta_id: Optional[str] = None) -> str:
    """Refresca el access_token usando el refresh_token guardado para la cuenta indicada.
    Levanta `SinCredencialesOAuth` si falta el cliente OAuth en el `.env`."""
    client_id, client_secret = credenciales_oauth()
    token_url = "https://oauth2.googleapis.com/token"
    data = {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    resp = requests.post(token_url, data=data, timeout=15)
    if resp.status_code != 200:
        raise RuntimeError(f"No se pudo refrescar el token ({resp.status_code}): {resp.text}")

    nuevos = resp.json()
    # Llamada a Google fuera del candado; leer y escribir tokens, dentro.
    with _CANDADO_TOKENS:
        raw = cargar_archivo_tokens()
        cuentas = raw.get("cuentas", {})

        target_id = cuenta_id or raw.get("activa")
        if target_id and target_id in cuentas:
            cuentas[target_id]["access_token"] = nuevos.get("access_token")
            cuentas[target_id]["expires_in"] = nuevos.get("expires_in", 3600)
            cuentas[target_id]["guardado_en"] = time.time()
            if "refresh_token" in nuevos:
                cuentas[target_id]["refresh_token"] = nuevos["refresh_token"]

        # Replicar a la raíz si es la cuenta activa
        if not target_id or target_id == raw.get("activa"):
            raw["access_token"] = nuevos.get("access_token")
            raw["expires_in"] = nuevos.get("expires_in", 3600)
            raw["guardado_en"] = time.time()
            if "refresh_token" in nuevos:
                raw["refresh_token"] = nuevos["refresh_token"]

        _guardar_archivo_tokens(raw)
    return nuevos["access_token"]


# Un refresco a la vez: dos hilos podrían refrescar el mismo token y escribir el fichero.
# El segundo ya encuentra el token fresco.
_CANDADO_REFRESCO = _CANDADO_TOKENS

_COMO_VINCULAR = ("Vincula una en Ajustes → Proxy de Antigravity (con Atlas Sentinel en tu PC) "
                  "o con --login en una máquina con navegador.")
# Versión corta para una cuenta ya vinculada: el proxy recorta los errores
# a 200 caracteres.
_COMO_REVINCULAR = "Vuelve a vincularla en Ajustes → Proxy de Antigravity (o con --login)."


def obtener_access_token_valido(cuenta_id: Optional[str] = None) -> str:
    """Devuelve un access_token vigente de la cuenta activa o de la pedida,
    refrescándolo si expiró.

    Sin sesión levanta `SinSesionDeGoogle`: no abre el login, que bloquearía
    las peticiones siguientes.
    """
    with _CANDADO_TOKENS:
        tokens = cargar_tokens(cuenta_id=cuenta_id)
        if not tokens or "access_token" not in tokens:
            raise SinSesionDeGoogle(f"No hay ninguna cuenta de Google vinculada a Antigravity. {_COMO_VINCULAR}")

        guardado_en = tokens.get("guardado_en", 0)
        expires_in = tokens.get("expires_in", 3600)
        # Si queda menos de 60 segundos, refrescar
        if time.time() > (guardado_en + expires_in - 60):
            refresh = tokens.get("refresh_token")
            if not refresh:
                quien = str(tokens.get("email") or "la cuenta activa")
                quien = quien if len(quien) <= 60 else quien[:59] + "…"
                raise SinSesionDeGoogle(f"La sesión de '{quien}' caducó sin refresh_token. {_COMO_REVINCULAR}")
            print(f"[OAuth] Refrescando access_token para cuenta '{correo_tapado(tokens.get('email', 'activa'))}'...")
            target_cuenta = cuenta_id or tokens.get("email")
            return refrescar_access_token(refresh, cuenta_id=target_cuenta)

        return tokens["access_token"]


def imprimir_tabla_cuentas():
    """Imprime en consola las cuentas registradas y su estado."""
    cuentas = listar_cuentas()
    print("\n" + "=" * 70)
    print(" 👥 CUENTAS DE GOOGLE VINCULADAS EN ANTIGRAVITY BRIDGE")
    print("=" * 70)
    if not cuentas:
        print("No hay cuentas configuradas todavía. Usa --login para vincular una.")
        print("=" * 70 + "\n")
        return

    for c in cuentas:
        estado = "🟢 ACTIVA" if c["activa"] else "⚪ DISPONIBLE"
        if c.get("deshabilitada"):
            # Si la cuenta es la activa, se indica igual: una renovación o una imagen
            # puede dejarla activa sin rotar.
            estado = "⛔ ACTIVA·DESHAB." if c["activa"] else "⛔ DESHABILITADA"
        elif c.get("por_verificar"):
            # Google pide verificar la cuenta: no se elige hasta que genere otra vez.
            estado = "🔐 ACTIVA·VERIFICAR" if c["activa"] else "🔐 POR VERIFICAR"
        vigencia = f"Válido ({c['expira_en_segundos']}s)" if c["token_vigente"] else "Requiere refresco"
        print(f" {estado:<16} | Email: {c['email']:<30} | Nombre: {c['name']:<18} | {vigencia}")
    print("=" * 70)
    print("Comandos disponibles:")
    print("  --switch <email>  : Cambiar cuenta activa en caliente")
    print("  --login           : Vincular otra cuenta de Google adicional")
    print("  --login-sin-navegador : Vincular pegando la dirección de vuelta de Google")
    print("  --rotate          : Rotar a la siguiente cuenta")
    print("=" * 70 + "\n")


def main():
    parser = argparse.ArgumentParser(description="Gestor Multi-Cuenta en caliente para Antigravity Bridge")
    parser.add_argument("--list", "-l", action="store_true", help="Listar todas las cuentas guardadas")
    parser.add_argument("--login", "-a", "--add", action="store_true", help="Vincular una nueva cuenta de Google")
    parser.add_argument("--login-sin-navegador", action="store_true",
                        help="Vincular una cuenta sin abrir navegador aquí: imprime la dirección de Google y espera "
                             "a que pegues la dirección a la que te devolvió")
    parser.add_argument("--switch", "-s", type=str, help="Cambiar cuenta activa en caliente por email o ID")
    parser.add_argument("--rotate", "-r", action="store_true", help="Rotar a la siguiente cuenta disponible")
    args = parser.parse_args()

    if args.login_sin_navegador:
        try:
            iniciar_login_sin_navegador(forzar_selector=True)
        except RuntimeError as e:
            print(f"❌ {e}")
        imprimir_tabla_cuentas()
    elif args.login:
        try:
            iniciar_login_interactivo(forzar_selector=True)
        except RuntimeError as e:
            # Muestra el motivo sin traza: plazo agotado, permiso cancelado o puerto ocupado.
            print(f"❌ {e}")
        imprimir_tabla_cuentas()
    elif args.switch:
        res = seleccionar_cuenta_activa(args.switch)
        if res:
            imprimir_tabla_cuentas()
        else:
            print(f"❌ Error: No se encontró ninguna cuenta que coincida con '{args.switch}' "
                  f"(las deshabilitadas por Google no se eligen).")
            imprimir_tabla_cuentas()
    elif args.rotate:
        nueva = rotar_cuenta_siguiente()
        if nueva:
            print(f"✓ Rotación completada. Nueva cuenta activa: '{nueva}'")
        else:
            print("Solo hay una cuenta configurada o no queda otra a la que rotar "
                  "(las deshabilitadas por Google se saltan).")
        imprimir_tabla_cuentas()
    else:
        imprimir_tabla_cuentas()


if __name__ == "__main__":
    main()
