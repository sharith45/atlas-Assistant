"""Compila Sentinels en Go con credenciales selladas. Pasa por `_compilar(...)`, que
valida los valores de -ldflags y revoca el token si falla.
"""

from __future__ import annotations

import ipaddress
import os
import time
import json
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from core.paths import app_root, archivos_dir
from core.node_manager import node_manager

SENTINEL_SRC_DIR = os.path.join(app_root(), "sentinel_src")
BINARIOS_DIR = archivos_dir("sentinels")
os.makedirs(BINARIOS_DIR, exist_ok=True)

# Plazo de `go build`, sin contar la descarga de dependencias.
TIMEOUT_COMPILACION_SEG = 240

# Plazo de `go mod download`, aparte del de la compilación: en un enlace lento
# bajar las dependencias puede tardar más que compilar.
TIMEOUT_DESCARGA_SEG = 240

TTL_TEMPORAL_DEFECTO_HORAS = 4.0

# Caracteres prohibidos en un valor de `-X main.Var=valor`: espacios (parten el flag) y comillas
# (cierran el literal).
_CARACTERES_PROHIBIDOS_LDFLAGS = re.compile(r"[\s'\"`]")


_cache_ip_publica: Dict[str, Any] = {"ip": None, "hasta": 0.0}


def _puerto_servidor() -> int:
    """Puerto real en el que escucha el servidor web (puede no ser 8000 si estaba ocupado)."""
    try:
        from core import web_server
        p = getattr(web_server, "_puerto_activo", None)
        if p:
            return int(p)
    except Exception:
        pass
    try:
        return int(os.environ.get("ATLAS_WEB_PORT") or 8000)
    except ValueError:
        return 8000


def _ip_publica() -> Optional[str]:
    """Devuelve la IP pública de esta máquina, consultada a un servicio externo, o None
    sin salida a Internet.

    Tarda hasta 3 s; el resultado se guarda 10 min.
    """
    import time as _t
    import urllib.request
    ahora = _t.time()
    if _cache_ip_publica["ip"] and ahora < _cache_ip_publica["hasta"]:
        return _cache_ip_publica["ip"]
    for url in ("https://api.ipify.org", "https://checkip.amazonaws.com", "https://ifconfig.me/ip"):
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                ip = r.read(64).decode("utf-8", "ignore").strip()
            if ip and re.fullmatch(r"[0-9a-fA-F.:]+", ip):
                _cache_ip_publica["ip"] = ip
                _cache_ip_publica["hasta"] = ahora + 600
                return ip
        except Exception:
            continue
    return None


def _ip_lan() -> Optional[str]:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            return ip if ip and not ip.startswith("127.") else None
    except Exception:
        return None


# Rango CGNAT (100.64.0.0/10) que Tailscale reparte a sus nodos.
_RED_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def _ip_tailscale() -> Optional[str]:
    """IP de esta máquina en la tailnet, si Tailscale está levantado.

    Es la mejor para sellar: no cambia al cambiar de red. Con userspace networking no
    está en ninguna interfaz; se pregunta a Tailscale.
    """
    ruta = shutil.which("tailscale")
    if not ruta:
        return None
    try:
        r = subprocess.run([ruta, "ip", "-4"], capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    for linea in (r.stdout or "").splitlines():
        candidata = linea.strip()
        try:
            if ipaddress.ip_address(candidata) in _RED_TAILSCALE:
                return candidata
        except ValueError:
            continue
    return None


def _ips_de_esta_maquina() -> set:
    """Direcciones puestas en las interfaces de este equipo. Sirve para saber si una IP
    pública es propia (VPS) o del router. Sin psutil se usa el nombre del host.
    """
    ips = set()
    try:
        import psutil
        for direcciones in psutil.net_if_addrs().values():
            for d in direcciones:
                if getattr(d, "address", None):
                    ips.add(str(d.address).split("%")[0])
    except Exception:
        pass
    if not ips:
        try:
            import socket
            for info in socket.getaddrinfo(socket.gethostname(), None):
                ips.add(str(info[4][0]).split("%")[0])
        except Exception:
            pass
    return ips


def _detectar_url_cloudflared() -> Optional[str]:
    """URL del túnel rápido de Cloudflare de esta máquina, o None.

    Cloudflared solo la escribe en `logs/cloudflared.log` y cambia en cada arranque:
    se toma la última.
    """
    ruta = os.path.join(app_root(), "logs", "cloudflared.log")
    try:
        with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
            lineas = f.readlines()
    except OSError:
        return None
    for linea in reversed(lineas):
        # Se excluye `api.trycloudflare.com`: aparece en el registro, pero no lleva a Atlas.
        m = re.search(r"https://(?!api\.)[a-zA-Z0-9-]+\.trycloudflare\.com", linea)
        if m:
            return m.group(0)
    return None


def _es_vps_o_cloud() -> bool:
    """Indica si la máquina es un servidor de nube (la IP pública llega por NAT 1:1).

    Solo cuentan los fabricantes de nube: un KVM o Hyper-V puede estar tras el router.
    `ATLAS_VPS=1` lo fuerza.
    """
    if os.environ.get("ATLAS_VPS") == "1":
        return True
    for p in (
        "/sys/devices/virtual/dmi/id/sys_vendor",
        "/sys/devices/virtual/dmi/id/bios_vendor",
    ):
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                fabricante = f.read().lower()
        except OSError:
            continue
        if any(k in fabricante for k in ("amazon", "google", "digitalocean", "linode", "hetzner")):
            return True
    try:
        import socket
        # El nombre por defecto de una instancia EC2 (ip-172-31-...).
        return socket.gethostname().lower().startswith(("ip-", "ec2-"))
    except Exception:
        return False


def _ip_publica_propia() -> Optional[str]:
    """IP pública, solo si es de esta máquina: en una interfaz o, en la nube, por NAT 1:1.

    Detrás de un router la IP pública es la del router; sellarla dejaría un ejecutable
    que no conecta.
    """
    publica = _ip_publica()
    if publica and (publica in _ips_de_esta_maquina() or _es_vps_o_cloud()):
        return publica
    return None


def _obtener_url_servidor(override_url: Optional[str] = None) -> str:
    """WebSocket del Sentinel, por prioridad: `override_url`; ATLAS_PUBLIC_URL o
    ATLAS_URL_SERVIDOR (https→wss) o el túnel; ATLAS_LOCAL_IP; Tailscale; IP
    pública propia; LAN; 127.0.0.1 (solo en la misma máquina).
    """
    if override_url:
        return override_url.strip()

    public_url = (os.environ.get("ATLAS_PUBLIC_URL") or os.environ.get("ATLAS_URL_SERVIDOR")
                  or _detectar_url_cloudflared())
    if public_url:
        url_limpia = public_url.strip().replace("https://", "wss://").replace("http://", "ws://")
        if not url_limpia.startswith(("ws://", "wss://")):
            url_limpia = "wss://" + url_limpia
        return f"{url_limpia.rstrip('/')}/api/node/tunnel"

    puerto = _puerto_servidor()
    ip = (os.environ.get("ATLAS_LOCAL_IP", "").strip()
          or _ip_tailscale()
          or _ip_publica_propia()
          or _ip_lan()
          or "127.0.0.1")
    if ":" in ip and not ip.startswith("["):
        ip = f"[{ip}]"  # IPv6
    return f"ws://{ip}:{puerto}/api/node/tunnel"


# Máximo de direcciones selladas. Cada una que no responde retrasa hasta 20 s el
# arranque del Sentinel.
MAX_DIRECCIONES_SELLADAS = 6


def _direcciones_candidatas(override_url: Optional[str] = None) -> list:
    """Direcciones por las que la PC puede llegar a Atlas, la mejor primero.

    El .exe las prueba en orden (`direccionesMadre` en sentinel_src/main.go). Sellar
    varias evita recompilar al cambiar de sitio el servidor.
    """
    puerto = _puerto_servidor()
    urls: list = []

    def anadir_url(u: Optional[str]) -> None:
        u = (u or "").strip()
        # Sin espacios ni comas: van dentro de un -ldflags separadas por comas.
        if u and "," not in u and " " not in u and u not in urls:
            urls.append(u)

    def anadir_ip(ip: Optional[str]) -> None:
        if not ip:
            return
        ip = str(ip).strip().split("%")[0]        # fe80::1%eth0 -> fe80::1
        try:
            # psutil también devuelve MAC; no son direcciones IP y se descartan.
            direccion = ipaddress.ip_address(ip)
        except ValueError:
            return
        if direccion.is_link_local or direccion.is_multicast or direccion.is_unspecified:
            return                                 # 169.254.x / fe80:: no llevan a ningun sitio
        if ":" in ip:
            ip = f"[{ip}]"
        anadir_url(f"ws://{ip}:{puerto}/api/node/tunnel")

    # 1. Lo que se pide explícitamente va primero.
    if override_url:
        anadir_url(override_url)

    # La URL pública va antes que cualquier IP: es la única que funciona desde fuera
    # de la red.
    publica = (os.environ.get("ATLAS_PUBLIC_URL") or os.environ.get("ATLAS_URL_SERVIDOR")
               or _detectar_url_cloudflared())
    if publica:
        limpia = publica.strip().replace("https://", "wss://").replace("http://", "ws://")
        if not limpia.startswith(("ws://", "wss://")):
            limpia = "wss://" + limpia
        anadir_url(f"{limpia.rstrip('/')}/api/node/tunnel")

    # Con wss:// no se sellan la IP pública ni las de las interfaces: el token viajaría
    # en claro. La IP forzada y la de la VPN sí se sellan.
    cifrada = any(u.startswith("wss://") for u in urls)

    # 3. Una IP forzada a mano.
    anadir_ip(os.environ.get("ATLAS_LOCAL_IP", "").strip())

    # 4. La IP pública, solo si es de esta máquina (un VPS). La del router no lleva a Atlas.
    if not cifrada:
        anadir_ip(_ip_publica_propia())

    # 5. La IP de una VPN, si hay alguna levantada. No es obligatoria.
    anadir_ip(_ip_tailscale())

    # 6. La de la red local y, tras ella, cualquier otra de las interfaces.
    if not cifrada:
        anadir_ip(_ip_lan())
        for ip in sorted(_ips_de_esta_maquina()):
            try:
                if ipaddress.ip_address(str(ip).split("%")[0]).is_loopback:
                    continue  # el loopback se añade al final
            except ValueError:
                continue              # las MAC que devuelve psutil no son direcciones
            anadir_ip(ip)

    # 7. El loopback va al final: solo sirve si el .exe corre en esta misma máquina.
    anadir_ip("127.0.0.1")

    return urls[:MAX_DIRECCIONES_SELLADAS]


def _url_apunta_a_loopback(url: str) -> bool:
    try:
        host = url.split("://", 1)[1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _valor_seguro_para_ldflags(nombre: str, valor: str) -> Optional[str]:
    """Devuelve un mensaje de error si `valor` no puede sellarse de forma segura en ldflags."""
    if not valor:
        return f"El valor de {nombre} está vacío"
    if _CARACTERES_PROHIBIDOS_LDFLAGS.search(valor):
        return f"El valor de {nombre} contiene espacios o comillas y no puede sellarse en el binario"
    return None


def _compilar(
    *,
    tipo: str,
    name: str,
    ttl_horas: Optional[float],
    server_url: Optional[str],
    apodo: str = "",
    encerrado: Optional[bool] = None,
) -> Dict[str, Any]:
    """Núcleo común: acuña credenciales, valida, compila y devuelve un dict con `ok`.

    En error revoca el token. `apodo` no se sella (puede llevar espacios). `-X
    main.Confinado` va siempre como "1" o "0", nunca vacío.
    """
    if tipo not in ("permanente", "temporal"):
        return {"ok": False, "error": f"Tipo de Sentinel desconocido: {tipo!r}"}

    if tipo == "temporal":
        try:
            ttl_horas = float(ttl_horas if ttl_horas is not None else TTL_TEMPORAL_DEFECTO_HORAS)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"TTL inválido para nodo temporal: {ttl_horas!r}"}
        if ttl_horas <= 0:
            return {"ok": False, "error": "El TTL de un nodo temporal debe ser mayor que cero"}
        ttl_segundos = int(ttl_horas * 3600)
        auto_start = "false"
        prefijo = "atlas-temporal"
        # Un temporal se encierra en su workspace por defecto.
        confinado_sellado = "1" if encerrado else "0"
    else:
        ttl_horas = None
        ttl_segundos = 0
        auto_start = "true"
        prefijo = "atlas-sentinel"
        # Un permanente nunca se encierra: es la PC principal del usuario.
        confinado_sellado = "0"

    nodo_info = node_manager.crear_token_nodo(name=name, tipo=tipo, ttl_horas=ttl_horas, apodo=apodo)
    node_id = str(nodo_info["node_id"])
    token = str(nodo_info["token"])
    # El .exe prueba las direcciones en orden: no hay que regenerarlo al cambiar de red.
    candidatas = _direcciones_candidatas(server_url)
    url = candidatas[0] if candidatas else _obtener_url_servidor(server_url)
    url_sellada = ",".join(candidatas) if candidatas else url

    def _fallo(mensaje: str) -> Dict[str, Any]:
        # Revocar el token para que no quede una credencial registrada sin binario.
        try:
            node_manager.revocar_nodo(node_id)
        except Exception:
            pass
        return {"ok": False, "error": mensaje, "node_id": node_id, "tipo": tipo}

    # Lo sellado no admite espacios ni comillas; `confinado` solo vale "0" o "1". El apodo no se
    # sella.
    for nombre_campo, valor_campo in (
        ("node_id", node_id),
        ("server_url", url_sellada),
        ("token", token),
        ("confinado", confinado_sellado),
    ):
        problema = _valor_seguro_para_ldflags(nombre_campo, valor_campo)
        if problema:
            return _fallo(problema)

    if not os.path.isfile(os.path.join(SENTINEL_SRC_DIR, "main.go")):
        return _fallo(f"No se encontró el código fuente del Sentinel en {SENTINEL_SRC_DIR}")

    salida_exe = os.path.join(BINARIOS_DIR, f"{prefijo}-{node_id}.exe")
    # `-H windowsgui` abre la ventana propia del Sentinel. Sin esta bandera, Windows
    # mostraría también la consola.
    ldflags = (
        f"-s -w -H windowsgui "
        f"-X main.MotherID={node_id} "
        f"-X main.ServerURL={url_sellada} "
        f"-X main.AuthSecret={token} "
        f"-X main.NodeType={tipo} "
        f"-X main.AutoStart={auto_start} "
        f"-X main.TTLSeconds={ttl_segundos} "
        f"-X main.Confinado={confinado_sellado}"
    )

    env = os.environ.copy()
    env["GOOS"] = "windows"
    env["GOARCH"] = "amd64"
    env.setdefault("CGO_ENABLED", "0")

    # Descarga las dependencias con plazo propio, fuera del tiempo del build. Si falla,
    # `go build` da el error real; solo un timeout se reporta aquí.
    try:
        subprocess.run(
            ["go", "mod", "download"],
            cwd=SENTINEL_SRC_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_DESCARGA_SEG,
        )
    except subprocess.TimeoutExpired:
        return _fallo(
            f"La descarga de dependencias del Sentinel superó los {TIMEOUT_DESCARGA_SEG} s. "
            "Suele ser un enlace lento en la primera build; reintenta en unos instantes."
        )
    except FileNotFoundError:
        return _fallo(
            "Go no está instalado o no está en el PATH del servidor. "
            "Instala Go (https://go.dev/dl/) y reinicia Atlas para poder compilar Sentinels."
        )
    except Exception:
        # Un fallo no es fatal: `go build` informa del problema real.
        pass

    cmd = ["go", "build", "-ldflags", ldflags, "-o", salida_exe, "."]

    try:
        res = subprocess.run(
            cmd,
            cwd=SENTINEL_SRC_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_COMPILACION_SEG,
        )
    except FileNotFoundError:
        return _fallo(
            "Go no está instalado o no está en el PATH del servidor. "
            "Instala Go (https://go.dev/dl/) y reinicia Atlas para poder compilar Sentinels."
        )
    except subprocess.TimeoutExpired:
        return _fallo(
            f"La compilación del Sentinel superó los {TIMEOUT_COMPILACION_SEG} s. "
            "El servidor va muy justo de CPU o disco; reintenta o compila en una "
            "máquina con más recursos."
        )
    except Exception as e:
        return _fallo(f"Error inesperado lanzando go build: {e}")

    if res.returncode != 0:
        detalle = (res.stderr or res.stdout or "").strip()
        return _fallo(f"Error al compilar Go: {detalle or f'código de salida {res.returncode}'}")

    if not os.path.isfile(salida_exe):
        return _fallo("go build terminó sin errores pero no se encontró el binario de salida")

    # Guarda las direcciones con que quedó sellado el ejecutable: sirve para detectar
    # que Atlas se ha mudado. Ver `esta_al_dia` y `poner_al_dia`.
    try:
        recordar_direcciones(candidatas)
    except Exception:
        pass

    resultado: Dict[str, Any] = {
        "ok": True,
        "path": salida_exe,
        "filename": os.path.basename(salida_exe),
        "node_id": node_id,
        "tipo": tipo,
        "server_url": url,
        "server_urls": candidatas,
        # True cuando el túnel viaja en claro (ws://). Sirve para avisar al usuario.
        "insecure": url.startswith("ws://"),
        # True si la URL sellada es de loopback: solo conecta desde esta misma máquina.
        "url_local": _url_apunta_a_loopback(url),
        # El apodo lo guarda Atlas Madre y no se sella.
        # `encerrado`: el ejecutable queda en su workspace.
        "apodo": apodo,
        "encerrado": confinado_sellado == "1",
    }
    if tipo == "temporal":
        resultado["ttl_horas"] = ttl_horas
        resultado["expires_at"] = nodo_info["expires_at"]
    return resultado


def compilar_sentinel_permanente(
    name: str = "Mi-PC-Trabajo",
    server_url: Optional[str] = None,
    apodo: str = "",
) -> Dict[str, Any]:
    """Compila el ejecutable permanente de la máquina principal del usuario. Nunca queda
    encerrado.

    `apodo` es el nombre que se muestra; si va vacío, se usa el hostname.
    """
    return _compilar(tipo="permanente", name=name, ttl_horas=None, server_url=server_url, apodo=apodo)


def compilar_sentinel_temporal(
    name: str = "PC-Temporal",
    ttl_horas: float = TTL_TEMPORAL_DEFECTO_HORAS,
    server_url: Optional[str] = None,
    apodo: str = "",
    encerrado: bool = False,
) -> Dict[str, Any]:
    """Compila un ejecutable temporal con TTL automático.

    Por defecto (`encerrado=False`) no queda confinado: puede abrir apps y cambiar la
    pantalla.
    """
    return _compilar(
        tipo="temporal",
        name=name,
        ttl_horas=ttl_horas,
        server_url=server_url,
        apodo=apodo,
        encerrado=encerrado,
    )


# Si una PC registrada se queda sin poder llamar, compila un Sentinel nuevo y avisa
# una vez. No lo entrega solo: la entrega la decide el usuario.

# Dónde se guardan las direcciones con las que se selló el último ejecutable.
_FICHERO = "sentinel_direcciones.json"

# Espera entre intentos de compilación si fallan. El supervisor ya tiene su propio
# freno; esto evita compilar en bucle.
ESPERA_TRAS_FALLO_SEG = 900.0

_ultimo_intento = 0.0


def _ruta() -> Optional[str]:
    try:
        from core.paths import dato
        return dato(_FICHERO)
    except Exception:
        return None


def _leer() -> dict:
    ruta = _ruta()
    if not ruta or not os.path.isfile(ruta):
        return {}
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _guardar(datos: dict) -> None:
    ruta = _ruta()
    if not ruta:
        return
    try:
        carpeta = os.path.dirname(ruta)
        if carpeta:
            os.makedirs(carpeta, exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(datos, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _normalizar(direcciones) -> List[str]:
    """Una lista ordenada y sin repetidos, para poder compararla de verdad."""
    vistas = []
    for d in (direcciones or []):
        d = str(d).strip()
        if d and d not in vistas:
            vistas.append(d)
    return sorted(vistas)


def recordar_direcciones(direcciones) -> None:
    """Apunta con qué direcciones se acaba de sellar un ejecutable. Lo llama el
    compilador; sin este apunte no hay con qué comparar.
    """
    datos = _leer()
    datos["direcciones"] = _normalizar(direcciones)
    datos["cuando"] = time.time()
    datos.pop("anunciadas", None)      # direcciones nuevas: se puede volver a avisar
    _guardar(datos)


def _direcciones_de_ahora() -> List[str]:
    try:
        from core.sentinel_builder import _direcciones_candidatas
        return _normalizar(_direcciones_candidatas())
    except Exception:
        return []


def _hay_pc_registrada() -> bool:
    """Indica si hay alguna PC registrada que no pudo llamar a casa.

    Sin PC registrada no hay nada que avisar.
    """
    try:
        from core.paths import dato
        ruta = dato("nodos_registrados.json")
        if os.path.isfile(ruta):
            with open(ruta, "r", encoding="utf-8") as f:
                datos = json.load(f)
            if isinstance(datos, dict):
                return bool(datos.get("nodos") or [k for k in datos if k != "nodos"])
            return bool(datos)
    except Exception:
        pass
    return False


# Último veredicto de `esta_al_dia`; None hasta comprobarlo.
# Lo lee `ConversationalLoop._ejecutable_viejo` si Atlas no puede pensar, sin red.
_ultimo_veredicto: Optional[bool] = None


def ultimo_veredicto() -> Optional[bool]:
    return _ultimo_veredicto


def esta_al_dia() -> bool:
    """True si el último ejecutable sellado sirve para el Atlas actual; también si no hay
    ninguna PC registrada.
    """
    global _ultimo_veredicto
    _ultimo_veredicto = _esta_al_dia()
    return _ultimo_veredicto


def _esta_al_dia() -> bool:
    if not _hay_pc_registrada():
        return True
    datos = _leer()
    recordadas = datos.get("direcciones")
    ahora = _direcciones_de_ahora()
    # Una URL de loopback no cuenta: desde la PC no lleva a ningún sitio.
    # Contarla daría por buena una URL de túnel que ya cambió.
    alcanzables = [d for d in ahora if not _url_apunta_a_loopback(d)]
    if not alcanzables:
        return True          # todavía no se sabe por dónde se llega: no opinar
    if not recordadas:
        # Sin apunte de direcciones, el ejecutable se da por huérfano. El apunte vive en
        # `datos/` y se pierde al rehacer la máquina.
        return datos.get("anunciadas") == ahora
    # Basta que una de las selladas sirva: el Sentinel las prueba hasta dar con ella.
    if any(d in alcanzables for d in recordadas):
        return True
    # Se avisa una vez por cambio de direcciones.
    return datos.get("anunciadas") == ahora


def _anunciar(nombre_fichero: str) -> bool:
    """Le cuenta a Atlas lo que pasó, por el canal de eventos del sistema."""
    texto = (
        "[EVENTO DEL SISTEMA: EL EJECUTABLE DE LA PC SE QUEDÓ VIEJO]\n"
        "El servidor cambió de dirección (se rehizo la máquina donde vivo), así que "
        "el ejecutable que el usuario tiene en su PC está llamando a un sitio donde "
        "ya no hay nadie: por eso su PC no aparece conectada.\n"
        "Ya le he compilado uno nuevo con las direcciones de ahora; está listo para "
        "entregárselo en cuanto lo pida.\n"
        "Esto no lo escribió el usuario: es el sistema avisándote. Díselo en una frase "
        "natural, sin direcciones ni rutas, y ofrécele mandárselo."
    )
    try:
        from core.tunnel_server import _encolar_evento_del_sistema, atlas_puede_oir
        # Si Atlas no puede pensar, la puerta callaría el aviso y quedaría marcado como
        # anunciado para siempre.
        if not atlas_puede_oir():
            return False
        return bool(_encolar_evento_del_sistema("sentinel_viejo", texto))
    except Exception:
        return False


def poner_al_dia() -> Tuple[bool, str]:
    """Compila un Sentinel con las direcciones de ahora y lo anuncia."""
    global _ultimo_intento
    if time.time() - _ultimo_intento < ESPERA_TRAS_FALLO_SEG:
        return False, "se intentó hace poco"
    _ultimo_intento = time.time()
    # No se compila si Atlas no puede pensar: el aviso se perdería y cada intento
    # crearía un nodo nuevo.
    try:
        from core.tunnel_server import atlas_puede_oir
        if not atlas_puede_oir():
            return False, "Atlas no puede pensar ahora: se le avisa cuando vuelva"
    except Exception:
        pass

    try:
        from core.sentinel_builder import compilar_sentinel_permanente
        res = compilar_sentinel_permanente()
    except Exception as e:
        return False, "no se pudo compilar: %s" % e

    if not (isinstance(res, dict) and res.get("ok")):
        return False, str((res or {}).get("error") or "la compilación falló")

    # Si Atlas aún no puede recibir el aviso, se deja sin marcar para que el supervisor reintente.
    if not _anunciar(res.get("filename") or "el ejecutable nuevo"):
        return False, "compilado, pero Atlas todavía no podía recibir el aviso"

    datos = _leer()
    datos["anunciadas"] = _direcciones_de_ahora()
    _guardar(datos)
    return True, "ejecutable nuevo listo: %s" % res.get("filename")


def porque_no_toca() -> str:
    if not _hay_pc_registrada():
        return "no hay ninguna PC registrada"
    return ""
