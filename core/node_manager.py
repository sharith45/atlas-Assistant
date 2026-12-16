"""Gestor central de los nodos de Atlas: PCs, nodo activo y despacho de comandos por el túnel."""

from __future__ import annotations

import os
import json
import time
import uuid
import hmac
import hashlib
import asyncio
import ipaddress
import threading
import re
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field, asdict
from fastapi import WebSocket

from core.paths import datos_dir

_ARCHIVO_NODOS = "nodos_registrados.json"

# `crear_token_nodo` acuña `node_` + 10 hex, y un secreto de 64 hex (dos uuid4).
_FORMA_ID_NODO = re.compile(r"^node_[0-9a-f]{10}$")
_FORMA_TOKEN_NODO = re.compile(r"^[0-9a-f]{64}$")


def _credencial_solida(node_id: str, token: str) -> bool:
    """Comprueba que las credenciales tengan la forma actual; lo que no encaje no carga.

    Sin lista negra, que solo cubre nombres conocidos: `_cargar_registro` puede caer al `.bak`,
    con nodos legados de secreto fijo.
    """
    return bool(_FORMA_ID_NODO.match(str(node_id or ""))
                and _FORMA_TOKEN_NODO.match(str(token or "")))


_REDES_LOCALES = tuple(
    ipaddress.ip_network(r)
    for r in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
)


def _es_ip_local(ip: str) -> bool:
    """Indica si la IP es loopback o de LAN.

    Las redes van a mano: `is_private` da por privados 0.0.0.0/8 y ::, y 0.0.0.0 es centinela de
    `ip_real_del_cliente`.
    """
    if not ip:
        return False
    if ip in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        ip_obj = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if ip_obj.is_unspecified:
        return False
    if ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _es_ip_local(str(ip_obj.ipv4_mapped))
    return any(ip_obj in red for red in _REDES_LOCALES)


def proxies_confiables() -> List[str]:
    """Proxies inversos de confianza: se aceptan sus X-Forwarded-For y CF-Connecting-IP.

    Se leen de ATLAS_TRUSTED_PROXIES. Nunca `*`: un cliente podría enviar `X-Forwarded-For:
    127.0.0.1` y pasar por local.
    """
    crudo = (os.environ.get("ATLAS_TRUSTED_PROXIES") or "").strip()
    if not crudo:
        return ["127.0.0.1", "::1"]
    return [p.strip() for p in crudo.split(",") if p.strip() and p.strip() != "*"] or ["127.0.0.1", "::1"]


def _es_proxy_confiable(peer_ip: str) -> bool:
    if not peer_ip:
        return False
    if peer_ip in ("localhost",):
        return True
    try:
        ip_obj = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    if ip_obj.is_loopback:
        return True
    for entrada in proxies_confiables():
        try:
            if "/" in entrada:
                if ip_obj in ipaddress.ip_network(entrada, strict=False):
                    return True
            elif ip_obj == ipaddress.ip_address(entrada):
                return True
        except ValueError:
            continue
    return False


def ip_real_del_cliente(peer_ip: Optional[str], headers) -> str:
    """IP real del cliente desde el peer de transporte.

    Con peer confiable, X-Forwarded-For de derecha a izquierda; todo confiable da "0.0.0.0".
    CF-Connecting-IP y X-Real-IP no se leen: el cliente puede escribirlas.
    """
    peer = (peer_ip or "").strip()
    if not peer:
        return "0.0.0.0"
    if not _es_proxy_confiable(peer):
        return peer
    try:
        forwarded = headers.get("x-forwarded-for") or ""
    except Exception:
        forwarded = ""
    entradas = [e.strip() for e in forwarded.split(",") if e.strip()]
    if not entradas:
        # Sin cabecera X-Forwarded-For (p. ej. curl desde el propio servidor), el cliente es el
        # peer.
        return peer
    for entrada in reversed(entradas):
        if not _es_proxy_confiable(entrada):
            return entrada
    return "0.0.0.0"


_CONTROL_Y_HTML = re.compile(r"[\x00-\x1f\x7f<>\"'`]")


def _texto_seguro(valor: Any, maximo: int) -> str:
    """Texto plano acotado: sin control, sin `<>`, sin comillas ni backticks."""
    if not isinstance(valor, str):
        return ""
    limpio = _CONTROL_Y_HTML.sub("", valor).strip()
    return limpio[:maximo]


# Validar con `fullmatch`: `$` casa antes de un salto de línea final y dejaría pasar
# una capacidad con ese salto.
_FORMA_CAPACIDAD = re.compile(r"[a-z0-9_-]{1,32}")
_MAX_CAPACIDADES = 10


def _sanear_capacidades(caps: Any) -> List[str]:
    """Capacidades saneadas del handshake: cadenas con la forma de `_FORMA_CAPACIDAD`,
    hasta `_MAX_CAPACIDADES`, sin repetir.

    Lo demás da lista vacía, y un Sentinel anterior sin `caps` también.
    """
    if not isinstance(caps, list):
        return []
    limpias: List[str] = []
    for c in caps[:_MAX_CAPACIDADES]:
        if isinstance(c, str) and _FORMA_CAPACIDAD.fullmatch(c) and c not in limpias:
            limpias.append(c)
    return limpias


def _sanear_navegador(nav: Any) -> dict:
    """Estado del navegador del Sentinel en el saludo; va al prompt, así que es texto plano y
    acotado.
    """
    if not isinstance(nav, dict):
        return {}
    limpio: Dict[str, Any] = {"abierto": bool(nav.get("abierto"))}
    pestanas = nav.get("pestanas")
    if isinstance(pestanas, list):
        lista = []
        for p in pestanas:
            if len(lista) >= 10:  # Cuenta solo las válidas, hasta el tope.
                break
            if not isinstance(p, dict):
                continue
            url = _texto_seguro(p.get("url"), 200)
            titulo = _texto_seguro(p.get("titulo"), 80)
            if url or titulo:
                lista.append({"url": url or "", "titulo": titulo or ""})
        limpio["pestanas"] = lista
    return limpio


def _sanear_specs(specs: Any) -> dict:
    """Specs del handshake en texto plano acotado; lo que no sea cadena o lista de cadenas se
    descarta.
    """
    if not isinstance(specs, dict):
        return {}
    limpio: Dict[str, Any] = {}
    for clave, maximo in (("name", 64), ("os", 96), ("workspace_dir", 260), ("mcp_dir", 260)):
        v = _texto_seguro(specs.get(clave), maximo)
        if v:
            limpio[clave] = v
    software = specs.get("software")
    if isinstance(software, list):
        items = [_texto_seguro(s, 64) for s in software[:20]]
        limpio["software"] = [s for s in items if s]
    if "caps" in specs:
        limpio["caps"] = _sanear_capacidades(specs.get("caps"))
    if isinstance(specs.get("navegador"), dict):
        limpio["navegador"] = _sanear_navegador(specs.get("navegador"))
    # Solo se guardan con su tipo exacto: un bool no vale como número, aunque en Python bool sea un
    # int.
    pantallas = specs.get("pantallas")
    if isinstance(pantallas, int) and not isinstance(pantallas, bool):
        limpio["pantallas"] = max(0, min(16, pantallas))
    if isinstance(specs.get("confinado"), bool):
        limpio["confinado"] = specs["confinado"]
    return limpio


_MAX_APODO = 40


def _sanear_apodo(apodo: Any) -> str:
    """Apodo en texto plano y corto: entra por el chat y la web, y acaba en el prompt y el panel."""
    return " ".join(_texto_seguro(apodo, 200).split())[:_MAX_APODO].strip()


def _clave_de_nombre(texto: Any) -> str:
    """Normaliza un nombre para comparar: minúsculas, sin tildes y los signos pasan a espacios."""
    import unicodedata
    crudo = unicodedata.normalize("NFKD", str(texto or "").lower())
    sin_tildes = "".join(c for c in crudo if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", sin_tildes).split())


# Palabras de relleno en una frase («en el proyector»); no son el nombre.
_RELLENO_DE_NOMBRE = frozenset({
    "en", "el", "la", "los", "las", "del", "de", "al", "a", "mi", "su", "tu",
    "ese", "esa", "este", "esta", "que", "donde", "otro", "otra",
})

# Alias de la PC principal («mi PC»); el nombre exacto de un equipo se mira antes.
_PALABRAS_DE_LA_PRINCIPAL = frozenset({
    "pc", "computador", "computadora", "ordenador", "maquina", "equipo",
    "principal", "escritorio", "portatil", "laptop", "local", "windows",
})


def _palabras_de_nombre(texto: Any) -> List[str]:
    return [p for p in _clave_de_nombre(texto).split() if p not in _RELLENO_DE_NOMBRE]


def _palabras_del_dueno() -> frozenset:
    """Palabras del nombre del dueño: no distinguen equipos, todos las llevan.

    Se lee al llamar: al importar todavía no se ha cargado el `.env`.
    """
    try:
        from core.config import nombre_del_usuario
        return frozenset(_palabras_de_nombre(nombre_del_usuario()))
    except Exception:
        return frozenset()


def bajo_el_workspace(nodo, rel: str = "", respaldo: str = "") -> str:
    """Ruta `rel` bajo el workspace del Sentinel de `nodo`, con su separador.

    Sin workspace devuelve `rel` tal cual. El respaldo `~/.atlas/workspace` es solo para mostrar:
    la `~` no se expande entre comillas.
    """
    ws = (getattr(nodo, "workspace_dir", "") or respaldo or "").rstrip("/\\")
    if not ws:
        return rel
    sep = "\\" if "windows" in (getattr(nodo, "os_info", "") or "").lower() else "/"
    return ws + (sep + rel.replace("/", sep) if rel else "")


def nombre_so(os_info: str) -> str:
    """Sistema operativo en una palabra: primer token del campo `os` que declara el nodo.

    El Sentinel manda "windows amd64 (go1.26)"; los valores antiguos, como "Windows 11", también
    valen.
    """
    primera = (os_info or "").strip().split(" ")[0].lower()
    if primera.startswith("win"):
        return "Windows"
    if primera.startswith("linux"):
        return "Linux"
    if primera.startswith("darwin") or primera.startswith("mac"):
        return "macOS"
    return (os_info or "").strip() or "Windows"


class LlamadaSoltada(Exception):
    """Llamada soltada porque su tarea se detuvo; no es caída de la PC ni plazo agotado."""


def _tarea_en_curso() -> str:
    """Tarea de fondo en despacho (`core/tareas.py::tarea_actual`), o "".

    Se lee en el bucle o hilo de quien llama: uvicorn no la conoce.
    """
    try:
        from core.tareas import tarea_actual
        return tarea_actual.get() or ""
    except Exception:
        return ""


@dataclass
class NodeSession:
    node_id: str
    name: str
    tipo: str  # "permanente" | "temporal"
    token: str
    creado: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    last_ping: float = field(default_factory=time.time)
    ip: str = "127.0.0.1"
    es_lan: bool = True
    os_info: str = "Windows"
    software_detectado: List[str] = field(default_factory=list)
    workspace_dir: str = ""
    mcp_dir: str = ""
    hostname: str = ""
    # Carpeta activa, relativa al workspace; la elige el usuario en el panel y queda guardada.
    carpeta_activa: str = ""
    # Nombre que el usuario da al equipo, fijado al generar el ejecutable o con `nombrar_nodo`; el
    # handshake no lo cambia. `name` es el nombre de red.
    apodo: str = ""
    # Monitores que informa el Sentinel en el saludo; 0 significa que no lo dijo
    # (un .exe anterior).
    pantallas: int = 0
    # None: no lo declaró; solo cuenta como encerrado si es temporal.
    # Los temporales de proyector no van encerrados: deben poder cambiar la pantalla.
    confinado: Optional[bool] = None
    # Capacidades del Sentinel (`caps`), como `browser` o `cdp`. Vacía significa que no sabe abrir
    # el navegador.
    capacidades: List[str] = field(default_factory=list)
    # Estado del navegador del Sentinel al conectar (`navegador` en las specs):
    # si está abierto y sus pestañas. No se persiste.
    navegador: Dict[str, Any] = field(default_factory=dict)
    # Última caída del túnel; None en la primera conexión.
    # No se borra al reconectar: separa los reintentos rápidos de las vueltas reales.
    ultima_desconexion: Optional[float] = None
    ws: Optional[WebSocket] = None
    # Bucle de eventos de `ws` (el de uvicorn). Escrituras y Futures de respuesta se crean ahí:
    # el agente corre en otro hilo.
    loop: Optional[asyncio.AbstractEventLoop] = None
    pending_calls: Dict[str, asyncio.Future] = field(default_factory=dict)
    # `call_id -> id` de `core/tareas.py::tarea_actual`; así `detener` suelta solo las de su tarea.
    # `pending_calls` sigue siendo `call_id -> Future`.
    tarea_de_la_llamada: Dict[str, str] = field(default_factory=dict)

    @property
    def online(self) -> bool:
        return self.ws is not None

    @property
    def esta_expirado(self) -> bool:
        """True si es un nodo temporal cuyo TTL ya venció. Única fuente de la expiración:
        autenticación, despacho y barrido la usan.
        """
        return bool(self.tipo == "temporal" and self.expires_at and time.time() > self.expires_at)

    @property
    def tiempo_restante_str(self) -> str:
        if self.tipo != "temporal" or not self.expires_at:
            return "Permanente (Sin expiración)"
        restante = int(self.expires_at - time.time())
        if restante <= 0:
            return "Expirado"
        horas = restante // 3600
        minutos = (restante % 3600) // 60
        if horas > 0:
            return f"{horas}h {minutos}m restantes"
        return f"{minutos}m restantes"

    @property
    def encerrado(self) -> bool:
        """Si el ejecutable solo puede tocar su carpeta: manda lo declarado por el Sentinel;
        sin declaración, cuenta si es temporal.
        """
        if self.confinado is not None:
            return bool(self.confinado)
        return self.tipo == "temporal"

    @property
    def nombre_visible(self) -> str:
        """El apodo si lo tiene; si no, el nombre del registro."""
        return self.apodo or self.name or self.hostname or self.node_id

    def serializar(self, principal: Optional[bool] = None) -> dict:
        """`principal` lo indica quien conoce la PC principal (`listar_nodos`); si no se pasa,
        se consulta al gestor único del módulo.
        """
        if principal is None:
            gestor = globals().get("node_manager")
            principal = bool(gestor is not None and getattr(gestor, "_nodo_activo_id", None) == self.node_id)
        return {
            "node_id": self.node_id,
            "name": self.name,
            "apodo": self.apodo,
            "pantallas": self.pantallas,
            "confinado": self.confinado,
            "principal": bool(principal),
            "tipo": self.tipo,
            "online": self.online,
            "ip": self.ip,
            "es_lan": self.es_lan,
            "os_info": self.os_info,
            # Nombre de red del equipo. `core/entorno.py` lo usa para reconocer esta máquina
            # aunque el nodo esté desconectado.
            "hostname": self.hostname,
            "carpeta_activa": self.carpeta_activa,
            "software_detectado": self.software_detectado,
            "workspace_dir": self.workspace_dir,
            "mcp_dir": self.mcp_dir,
            "capacidades": list(self.capacidades),
            "tiempo_restante": self.tiempo_restante_str,
            "creado": self.creado,
            "expires_at": self.expires_at,
        }


class NodeManager:
    """Administrador único de nodos conectados a Atlas Madre."""

    def __init__(self):
        self._nodos: Dict[str, NodeSession] = {}
        self._nodo_activo_id: Optional[str] = None
        # Principal fijada por el usuario (`fijar_nodo_activo`), no por el sistema.
        # Un permanente que conecta desplaza a un temporal, pero no a esta.
        self._principal_a_mano: bool = False
        self._ruta_db = os.path.join(datos_dir(), _ARCHIVO_NODOS)
        # Lo tocan tres hilos (bucle del servidor, bucle del agente, executor
        # de compilación): el candado serializa altas, bajas y la escritura a disco.
        self._lock = threading.RLock()
        self._revocados: Dict[str, float] = {}
        # Tareas de `enviar_al_nodo` en curso. El bucle guarda referencias débiles: hay que
        # sujetarlas, o una tarea puede morir a medio `send_text`.
        self._envios_en_vuelo: set = set()
        # Última relectura del disco. Un nodo creado fuera solo se reconoce tras releer;
        # el freno evita que probar IDs relea en cada intento.
        self._ultima_recarga_disco = 0.0
        self._cargar_registro()

    def _recargar_registro_si_toca(self, minimo_seg: float = 5.0) -> bool:
        """Relee el registro como mucho una vez cada `minimo_seg`; devuelve True si recargó.

        Bajo el candado. Pasa por `_cargar_registro`: no revive nodos legados del `.bak`.
        """
        with self._lock:
            ahora = time.time()
            if ahora - self._ultima_recarga_disco < minimo_seg:
                return False
            self._ultima_recarga_disco = ahora
            self._cargar_registro()
        return True

    def esta_revocado(self, node_id: str) -> bool:
        return bool(node_id) and node_id in self._revocados

    def _cargar_registro(self):
        """Carga los nodos del disco: permanentes y temporales vigentes; los vencidos se descartan.

        Los temporales se guardan con `expires_at`, para seguir aceptados si Atlas o el VPS
        se reinician.
        """
        if not os.path.exists(self._ruta_db) and not os.path.exists(self._ruta_db + ".bak"):
            return
        try:
            data = None
            for candidato in (self._ruta_db, self._ruta_db + ".bak"):
                if not os.path.exists(candidato):
                    continue
                try:
                    with open(candidato, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if candidato != self._ruta_db:
                        print(f"[NodeManager] ⚠️ {self._ruta_db} ilegible; cargado desde la copia .bak")
                    break
                except Exception as e_lect:
                    print(f"[NodeManager] ⚠️ No se pudo leer {candidato}: {e_lect}")
            if not isinstance(data, dict):
                print("[NodeManager] ⚠️ Ningún registro de nodos legible; se arranca sin nodos (los .exe instalados no autenticarán hasta regenerarlos).")
                return
            nodos_en_disco = {}
            ahora = time.time()
            for item in data.get("nodos", []):
                tipo = item.get("tipo", "permanente")
                nid = item.get("node_id")
                if not nid or tipo not in ("permanente", "temporal"):
                    continue
                if not _credencial_solida(nid, item.get("token")):
                    # Se avisa por consola: un nodo que desaparece en silencio parece un fallo de
                    # conexión y se busca en otro sitio.
                    print(f"[NodeManager] ⛔ Se descarta el nodo '{nid}': sus credenciales no "
                          f"tienen la forma que acuña este código. Es un resto de una versión "
                          f"anterior. Si era un nodo tuyo, regenera su ejecutable.")
                    continue
                expires_at = item.get("expires_at")
                if tipo == "temporal" and (not expires_at or ahora > float(expires_at)):
                    continue
                previo = self._nodos.get(nid)
                campos = dict(
                    name=item.get("name", "PC-Registrada"),
                    tipo=tipo,
                    token=item.get("token", ""),
                    creado=float(item.get("creado") or ahora),
                    expires_at=float(expires_at) if expires_at else None,
                    os_info=item.get("os_info", "Windows"),
                    software_detectado=item.get("software_detectado", []),
                    workspace_dir=item.get("workspace_dir", ""),
                    mcp_dir=item.get("mcp_dir", ""),
                    hostname=item.get("hostname", ""),
                    carpeta_activa=item.get("carpeta_activa", ""),
                    capacidades=_sanear_capacidades(item.get("capacidades")),
                    ip=item.get("ip", "127.0.0.1"),
                    es_lan=item.get("es_lan", True),
                    # Los registros sin estos campos se leen como vacío, 0 y 'no se sabe'.
                    apodo=_sanear_apodo(item.get("apodo")),
                    pantallas=(item.get("pantallas") if isinstance(item.get("pantallas"), int)
                               and not isinstance(item.get("pantallas"), bool) else 0),
                    confinado=(item.get("confinado") if isinstance(item.get("confinado"), bool) else None),
                )
                if previo is not None:
                    # Actualiza el objeto existente: un handler con el viejo tendría un `ws`
                    # muerto. Así sobreviven `last_ping` y `ultima_desconexion`.
                    for clave, valor in campos.items():
                        setattr(previo, clave, valor)
                    nodos_en_disco[nid] = previo
                else:
                    nodos_en_disco[nid] = NodeSession(node_id=nid, ws=None, loop=None, **campos)
            # Conservar nodos en memoria que no estén en disco (p. ej. recién creados)
            for nid, n in self._nodos.items():
                if nid not in nodos_en_disco and not n.esta_expirado:
                    nodos_en_disco[nid] = n
            self._nodos = nodos_en_disco
            if data.get("nodo_activo_id"):
                self._nodo_activo_id = data.get("nodo_activo_id")
                # Sin este campo en el registro se considera que la principal no la eligió el
                # usuario, y puede desplazarse.
                self._principal_a_mano = data.get("principal_a_mano") is True
            revocados = data.get("revocados")
            if isinstance(revocados, dict):
                self._revocados.update({str(k): float(v) for k, v in revocados.items() if isinstance(v, (int, float))})
            # Los revocados se leen tras los nodos, así que el filtro va aquí.
            # Sin él, el `.bak`, más viejo, devolvería la vida a un revocado.
            for nid in [n for n in self._nodos if n in self._revocados]:
                print(f"[NodeManager] ⛔ El nodo '{nid}' estaba revocado: no se carga.")
                self._nodos.pop(nid, None)
        except Exception as e:
            print(f"[NodeManager] Error cargando {self._ruta_db}: {e}")

    def _guardar_registro(self):
        """Persiste todos los nodos (permanentes y temporales vigentes)."""
        try:
            nodos_guardar = [
                {
                    "node_id": n.node_id,
                    "name": n.name,
                    "tipo": n.tipo,
                    "token": n.token,
                    "creado": n.creado,
                    "expires_at": n.expires_at,
                    "os_info": n.os_info,
                    "software_detectado": n.software_detectado,
                    "workspace_dir": n.workspace_dir,
                    "mcp_dir": n.mcp_dir,
                    "hostname": n.hostname,
                    "carpeta_activa": n.carpeta_activa,
                    "capacidades": list(n.capacidades),
                    "ip": n.ip,
                    "es_lan": n.es_lan,
                    "apodo": n.apodo,
                    "pantallas": n.pantallas,
                    "confinado": n.confinado,
                }
                for n in list(self._nodos.values())
                if not n.esta_expirado
            ]
            datos = json.dumps(
                {"nodos": nodos_guardar, "nodo_activo_id": self._nodo_activo_id,
                 "principal_a_mano": bool(self._principal_a_mano), "revocados": dict(self._revocados)},
                indent=2,
                ensure_ascii=False,
            )
            # Escribe en un temporal propio y hace rename atómico, bajo candado:
            # un `.tmp` fijo podía mezclar dos escrituras y corromper el JSON.
            import tempfile
            with self._lock:
                fd, tmp = tempfile.mkstemp(prefix="nodos_", suffix=".tmp", dir=os.path.dirname(self._ruta_db) or ".")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(datos)
                    if os.path.exists(self._ruta_db):
                        try:
                            os.replace(self._ruta_db, self._ruta_db + ".bak")
                        except OSError:
                            pass
                    os.replace(tmp, self._ruta_db)
                finally:
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
        except Exception as e:
            print(f"[NodeManager] Error guardando {self._ruta_db}: {e}")

    def crear_token_nodo(self, name: str, tipo: str = "permanente", ttl_horas: Optional[float] = None,
                         apodo: str = "") -> dict:
        """Genera un identificador de nodo y su secreto de autenticación.

        `apodo`: nombre que da el usuario, p. ej. "proyector". Se guarda ya; el ejecutable
        solo conoce luego su nombre de red.
        """
        node_id = f"node_{uuid.uuid4().hex[:10]}"
        token = uuid.uuid4().hex + uuid.uuid4().hex
        expires_at = time.time() + (ttl_horas * 3600) if (tipo == "temporal" and ttl_horas) else None

        nodo = NodeSession(
            node_id=node_id,
            name=name,
            tipo=tipo,
            token=token,
            expires_at=expires_at,
            apodo=_sanear_apodo(apodo),
        )
        with self._lock:
            self._nodos[node_id] = nodo
            # Solo si no hay PC principal: ver `_tomar_principal_si_falta`.
            self._tomar_principal_si_falta(nodo)
            self._guardar_registro()

        return {
            "node_id": node_id,
            "token": token,
            "tipo": tipo,
            "name": name,
            "apodo": nodo.apodo,
            "expires_at": expires_at,
        }

    # Principal: destino de lo que se pide sin decir dónde. Solo cambia sola si falta;
    # estar desconectada no basta. A mano, `fijar_nodo_activo`.

    def _hay_principal(self) -> bool:
        return bool(self._nodo_activo_id) and self._nodo_activo_id in self._nodos

    def _puede_ser_principal_sola(self, nodo: NodeSession) -> bool:
        """Indica si `nodo` puede ser principal por su cuenta. Un permanente es la máquina del
        usuario; un temporal (proyector, laboratorio) solo si el usuario no tiene ningún
        permanente.
        """
        if nodo.tipo == "permanente":
            return True
        return not any(n.tipo == "permanente" and n.node_id != nodo.node_id
                       for n in list(self._nodos.values()))

    def _tomar_principal_si_falta(self, nodo: NodeSession) -> bool:
        """Hace principal a `nodo` si no hay otra, o si es un permanente recién conectado y la
        actual no es su PC apagada.

        No desplaza a un temporal fijado con `fijar_nodo_activo`. Sí a uno sin nombre de red.
        """
        if not self._puede_ser_principal_sola(nodo):
            return False
        if self._hay_principal():
            actual = self._nodos[self._nodo_activo_id]
            cede = (actual is not nodo and nodo.tipo == "permanente" and nodo.online
                    and ((actual.tipo == "temporal" and not self._principal_a_mano)
                         or (not actual.online and not actual.hostname)))
            if not cede:
                return False
            print(f"[NodeManager] La principal pasa de '{actual.nombre_visible}' ({actual.node_id}) a "
                  f"'{nodo.nombre_visible}' ({nodo.node_id}): "
                  + ("era un temporal que la tomó solo." if actual.tipo == "temporal" else "nunca llegó a conectar."))
        self._nodo_activo_id = nodo.node_id
        self._principal_a_mano = False
        return True

    def es_principal(self, nodo) -> bool:
        n = self._nodo_de(nodo)
        return bool(n is not None and n.node_id == self._nodo_activo_id)

    def nombrar_nodo(self, node_id: str, apodo: str) -> bool:
        """Pone el apodo del equipo ("" lo quita). Devuelve False si el equipo no existe.

        Se guarda en el registro. En línea, se envía al ejecutable como `{"type": "apodo"}`;
        los anteriores lo ignoran.
        """
        limpio = _sanear_apodo(apodo)
        with self._lock:
            nodo = self._nodos.get(node_id)
            if nodo is None:
                return False
            nodo.apodo = limpio
            self._guardar_registro()
        if nodo.online:
            try:
                self.enviar_al_nodo(nodo, {"type": "apodo", "payload": {"apodo": limpio}})
            except Exception:
                pass
        return True

    def resolver_dispositivo(self, texto: Any) -> Dict[str, Any]:
        """Resuelve el equipo de un texto: {"nodo", "candidatos"}.
        Empate: la principal, luego el único en línea; si no, nodo es None.
        Sin mayúsculas ni tildes: nombre exacto, la principal, nombre contenido.
        """
        vacio: Dict[str, Any] = {"nodo": None, "candidatos": []}
        clave = _clave_de_nombre(texto)
        if not clave:
            return vacio
        palabras = _palabras_de_nombre(texto)
        del_dueno = _palabras_del_dueno()
        sin_dueno = [p for p in palabras if p not in del_dueno]
        nodos = [n for n in list(self._nodos.values()) if not n.esta_expirado]

        def _claves(n: NodeSession) -> List[str]:
            return [c for c in (n.apodo, n.name, n.hostname, n.node_id) if c]

        def _decidir(encajan: List[NodeSession]) -> Dict[str, Any]:
            unicos: List[NodeSession] = []
            for n in encajan:
                if not any(n is u for u in unicos):
                    unicos.append(n)
            if len(unicos) == 1:
                return {"nodo": unicos[0], "candidatos": unicos}
            principal = [n for n in unicos if n.node_id == self._nodo_activo_id]
            if principal:
                return {"nodo": principal[0], "candidatos": unicos}
            en_linea = [n for n in unicos if n.online]
            if len(en_linea) == 1:
                return {"nodo": en_linea[0], "candidatos": unicos}
            return {"nodo": None, "candidatos": unicos}

        exactos = [n for n in nodos
                   if any(_clave_de_nombre(c) == clave
                          or (palabras and _palabras_de_nombre(c) == palabras)
                          for c in _claves(n))]
        if exactos:
            return _decidir(exactos)

        if sin_dueno and set(sin_dueno) <= _PALABRAS_DE_LA_PRINCIPAL:
            principal = self._nodos.get(self._nodo_activo_id) if self._nodo_activo_id else None
            if principal is not None and not principal.esta_expirado:
                return {"nodo": principal, "candidatos": [principal]}
            return vacio

        # Paso 3: solo cuentan las palabras que distinguen; «pc» encajaría con la principal
        # y ganaría el desempate. El nombre del dueño no cuenta.
        buscadas = set(sin_dueno) - _PALABRAS_DE_LA_PRINCIPAL
        if not buscadas:
            return vacio
        parciales = []
        for n in nodos:
            for c in _claves(n):
                suyas = set(_palabras_de_nombre(c)) - _PALABRAS_DE_LA_PRINCIPAL - del_dueno
                if suyas and (suyas <= buscadas or buscadas <= suyas):
                    parciales.append(n)
                    break
        if parciales:
            return _decidir(parciales)
        return vacio

    def equipos_nombrados(self, texto: Any) -> List[NodeSession]:
        """Devuelve los equipos que una frase nombra de paso.

        Solo cuentan las palabras que distinguen; no «pc», «equipo» ni el nombre del dueño.
        Apodo: basta una palabra propia. Nombre de red: hacen falta todas.
        """
        quitar = _PALABRAS_DE_LA_PRINCIPAL | _palabras_del_dueno()
        dichas = set(_palabras_de_nombre(texto)) - quitar
        if not dichas:
            return []
        nodos = list(self._nodos.values())
        claves = {n.node_id: [set(_palabras_de_nombre(c)) - quitar for c in (n.apodo, n.name, n.hostname)]
                  for n in nodos}
        salida: List[NodeSession] = []
        for n in nodos:
            ajenas = set().union(*(p for o in nodos if o is not n for p in claves[o.node_id]))
            propias_del_apodo = claves[n.node_id][0] - ajenas
            if (propias_del_apodo & dichas) or any(suyas and suyas <= dichas for suyas in claves[n.node_id]):
                salida.append(n)
        return salida

    def autenticar_conexion(self, node_id: str, token: str, client_ip: str) -> Optional[NodeSession]:
        """Valida las credenciales de conexión entrante de un Sentinel."""
        nodo = self._nodos.get(node_id)
        if not nodo:
            # Si no está en memoria, relee el disco (con freno) antes de rechazar.
            # La recarga pasa por `_credencial_solida`: no reabre un nodo legado.
            if self._recargar_registro_si_toca():
                nodo = self._nodos.get(node_id)
            if not nodo:
                return None

        # Comprobación repetida a propósito: la primera está al cargar el registro;
        # esta cubre cualquier otra vía a memoria.
        if self.esta_revocado(node_id) or not _credencial_solida(node_id, nodo.token):
            return None

        if nodo.esta_expirado:
            self.revocar_nodo(node_id)
            return None

        # Comparación de tokens en tiempo constante y en bytes: con str, un carácter no ASCII
        # lanzaría TypeError.
        try:
            if not hmac.compare_digest(str(nodo.token).encode("utf-8"), str(token).encode("utf-8")):
                return None
        except Exception:
            return None

        nodo.ip = client_ip
        nodo.es_lan = _es_ip_local(client_ip)
        nodo.last_ping = time.time()
        return nodo

    def registrar_conexion_activa(self, nodo: NodeSession, ws: WebSocket, specs: dict):
        """Registra el WebSocket activo y actualiza las especificaciones del nodo.

        Debe llamarse desde el bucle de eventos del servidor web: queda anotado para el despacho.
        """
        # Si el mismo nodo ya tenía un socket vivo (reconexión antes de que el
        # servidor notara la caída), cerrar el viejo y abortar sus llamadas.
        ws_previo = nodo.ws
        if ws_previo is not None and ws_previo is not ws:
            # Motivo `ERR_DUPLICATE_SESSION` (el nuevo se retira sin tocar su autoarranque).
            # El viejo lo ignora: antes va `kill_node`, o se expulsan por turnos.
            self._cerrar_ws(nodo, ws_previo, code=1008, reason="ERR_DUPLICATE_SESSION", aviso={"type": "kill_node"})
            # Aparece tras «La PC se desconectó durante la llamada:»; suele ser un corte del túnel
            # ya rehecho.
            self._abortar_pendientes(nodo, "el túnel se cortó y se rehízo al momento (o entró otra copia "
                                           "del mismo Sentinel); la respuesta no llegó, la PC ya está de vuelta")
            # Se anota aunque el servidor no lo vea: cloudflared deja vivo el socket viejo hasta 40
            # s. Si no, `ultima_desconexion` apuntaría a un corte anterior.
            nodo.ultima_desconexion = time.time()

        # Primero el bucle, luego el socket: `online` (ws is not None) nunca debe valer sin bucle.
        try:
            nodo.loop = asyncio.get_running_loop()
        except RuntimeError:
            nodo.loop = None
        nodo.ws = ws
        # Se sanea lo que declara el Sentinel: acaba en el panel y en el prompt, y un temporal
        # puede mandar cualquier cosa en el handshake.
        specs = _sanear_specs(specs)
        # El apodo no se toca aquí: ver `NodeSession.apodo`.
        if specs.get("name"):
            nodo.name = specs["name"]
            nodo.hostname = specs["name"]
        if "pantallas" in specs:
            nodo.pantallas = specs["pantallas"]
        # `confinado` se sobrescribe siempre, como las capacidades: lo declara el ejecutable recién
        # conectado; si no, queda sin valor.
        nodo.confinado = specs.get("confinado")
        if specs.get("os"):
            nodo.os_info = specs["os"]
        if specs.get("software"):
            nodo.software_detectado = specs["software"]
        if specs.get("workspace_dir"):
            nodo.workspace_dir = specs["workspace_dir"]
        if specs.get("mcp_dir"):
            nodo.mcp_dir = specs["mcp_dir"]
        # El navegador se sobrescribe siempre: es el estado actual y no se hereda de una conexión
        # previa.
        nodo.navegador = specs.get("navegador") or {}
        # Siempre se sobrescriben, también vacías: son las del ejecutable recién conectado.
        # Un antiguo no tiene `browser`, y Atlas no debe intentar abrirlo.
        nodo.capacidades = list(specs.get("caps") or [])
        # Si la PC tenía una carpeta activa, se avisa al conectar: el Sentinel se reinicia más que
        # Atlas y volvería sin saber dónde se trabaja.
        if nodo.carpeta_activa:
            self._avisar_carpeta_activa(nodo)

        # Un permanente del mismo hostname reemplaza al anterior y hereda apodo y principal.
        # Pasarla antes de revocar: si no, `revocar_nodo` la reparte.
        if nodo.tipo == "permanente" and nodo.hostname:
            for otro in list(self._nodos.values()):
                if (
                    otro.node_id != nodo.node_id
                    and otro.tipo == "permanente"
                    and otro.hostname == nodo.hostname
                    and otro.creado <= nodo.creado
                ):
                    print(f"[NodeManager] Permanente '{otro.name}' ({otro.node_id}) sustituido por {nodo.node_id}; se revoca el anterior.")
                    if not nodo.apodo and otro.apodo:
                        nodo.apodo = otro.apodo
                    if self._nodo_activo_id == otro.node_id:
                        self._nodo_activo_id = nodo.node_id
                    self.revocar_nodo(otro.node_id)

        # Cambia solo si falta o si un permanente la toma a un temporal que la tomó solo
        # o a uno que nunca conectó (ver `_tomar_principal_si_falta`).
        self._tomar_principal_si_falta(nodo)

        self._guardar_registro()

    def _abortar_pendientes(self, nodo: NodeSession, motivo: str):
        """Falla todas las llamadas en vuelo del nodo."""
        pendientes = list(nodo.pending_calls.values())
        nodo.pending_calls.clear()
        marcas = getattr(nodo, "tarea_de_la_llamada", None)
        if marcas:
            marcas.clear()
        self._fallar_futuros(nodo, pendientes, lambda: ConnectionResetError(motivo))

    @staticmethod
    def _fallar_futuros(nodo, futuros, crear_excepcion) -> None:
        """Resuelve con error cada Future de `futuros`, con una excepción nueva para cada uno.

        Viven en el bucle del servidor: desde otro hilo, usar `call_soon_threadsafe` o quien
        espera no despierta hasta el timeout.
        """
        loop_nodo = getattr(nodo, "loop", None)
        try:
            loop_actual = asyncio.get_running_loop()
        except RuntimeError:
            loop_actual = None
        for fut in futuros:
            try:
                fut_loop = fut.get_loop()
            except Exception:
                fut_loop = loop_nodo

            def _fallar(f=fut, exc=crear_excepcion()):
                if not f.done():
                    f.set_exception(exc)

            try:
                if fut_loop is not None and fut_loop is not loop_actual and not fut_loop.is_closed():
                    fut_loop.call_soon_threadsafe(_fallar)
                else:
                    _fallar()
            except Exception:
                pass

    def soltar_llamadas_de_tarea(self, tarea: str, motivo: str = "") -> int:
        """Suelta las llamadas en vuelo de esa tarea en todos los equipos, y devuelve cuántas.

        Cancelar la tarea no despierta a quien espera en un hilo; a ese se le responde
        con `LlamadaSoltada`.
        """
        if not tarea:
            return 0
        sueltas = 0
        for nodo in list(self._nodos.values()):
            marcas = getattr(nodo, "tarea_de_la_llamada", None) or {}
            futuros = []
            for call_id in [c for c, t in list(marcas.items()) if t == tarea]:
                marcas.pop(call_id, None)
                fut = nodo.pending_calls.pop(call_id, None)
                if fut is not None:
                    futuros.append(fut)
            sueltas += len(futuros)
            self._fallar_futuros(nodo, futuros, lambda: LlamadaSoltada(motivo or "la tarea se detuvo"))
        return sueltas

    def _cerrar_ws(self, nodo: NodeSession, ws: WebSocket, code: int = 1008, reason: str = "Nodo revocado", aviso: Optional[dict] = None):
        """Cierra un WebSocket desde cualquier hilo: usa el bucle del nodo si no es el actual."""
        async def _close():
            try:
                if aviso is not None:
                    await ws.send_text(json.dumps(aviso))
            except Exception:
                pass
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass

        loop_nodo = nodo.loop
        try:
            loop_actual = asyncio.get_running_loop()
        except RuntimeError:
            loop_actual = None
        try:
            if loop_nodo is not None and not loop_nodo.is_closed() and loop_nodo is not loop_actual:
                asyncio.run_coroutine_threadsafe(_close(), loop_nodo)
            elif loop_actual is not None:
                loop_actual.create_task(_close())
        except Exception:
            pass

    def registrar_desconexion(self, nodo: NodeSession, ws: Optional[WebSocket] = None):
        """Maneja la desconexión del WebSocket de un nodo."""
        # Si el nodo ya reconectó con otro socket, no pisar la conexión nueva.
        if ws is not None and nodo.ws is not None and nodo.ws is not ws:
            return
        nodo.ws = None
        nodo.loop = None
        nodo.ultima_desconexion = time.time()
        self._abortar_pendientes(nodo, "El nodo se desconectó durante la llamada")

        if nodo.esta_expirado:
            self.revocar_nodo(nodo.node_id)

    def revocar_nodo(self, node_id: str):
        """Revoca y desconecta permanentemente un nodo."""
        with self._lock:
            nodo = self._nodos.pop(node_id, None)
            if nodo:
                if nodo.ws:
                    self._cerrar_ws(nodo, nodo.ws, code=1008, reason="Nodo revocado")
                self._abortar_pendientes(nodo, "El nodo fue revocado durante la llamada")
                nodo.ws = None
            # Lápida del nodo revocado: si ese .exe insiste, recibe un rechazo explícito
            # (`kill_node`) y no cuenta como fuerza bruta. Se guardan como mucho 200.
            self._revocados[node_id] = time.time()
            if len(self._revocados) > 200:
                for k in sorted(self._revocados, key=self._revocados.get)[: len(self._revocados) - 200]:
                    self._revocados.pop(k, None)

            if self._nodo_activo_id == node_id:
                # Si se va la principal, la hereda un permanente en línea (otro equipo del usuario)
                # o nadie. Un temporal nunca la hereda.
                permanentes = [n for n in list(self._nodos.values()) if n.online and n.tipo == "permanente"]
                self._nodo_activo_id = permanentes[0].node_id if permanentes else None
                # Si el usuario había elegido la principal a mano, esa elección se quita al irse:
                # la heredera no la eligió nadie.
                self._principal_a_mano = False

            self._guardar_registro()

    def limpiar_nodos_desconectados(self) -> Dict[str, Any]:
        """Borra los nodos sin conexión, salvo el activo; si no hay activo, el más reciente.

        Cada borrado pasa por `revocar_nodo`, que deja lápida para un rechazo limpio.
        """
        with self._lock:
            nodos = list(self._nodos.values())
            protegido = self._nodo_activo_id if self._nodo_activo_id in self._nodos else None
            if protegido is None and nodos:
                protegido = max(nodos, key=lambda n: getattr(n, "creado", 0.0) or 0.0).node_id
            a_borrar = [(n.node_id, n.name, n.tipo) for n in nodos
                        if not n.online and n.node_id != protegido]
            conservado = next((n for n in nodos if n.node_id == protegido), None)
            info_conservado = ({"node_id": conservado.node_id, "name": conservado.name,
                                "tipo": conservado.tipo, "online": conservado.online}
                               if conservado else None)

        for node_id, _nombre, _tipo in a_borrar:
            self.revocar_nodo(node_id)

        return {
            "borrados": [{"node_id": i, "name": n, "tipo": t} for i, n, t in a_borrar],
            "conservado": info_conservado,
        }

    def fijar_carpeta_activa(self, node_id: str, carpeta: str) -> bool:
        """Activa una carpeta de ese equipo; cadena vacía la quita.

        Solo rutas relativas al workspace del Sentinel, sin subir de nivel: mismo perímetro que
        `os_agent.remote_dispatch.zona_remota`.
        """
        limpia = (carpeta or "").strip().replace("\\", "/").strip("/")
        if limpia in (".", ".."):
            return False
        if any(tramo == ".." for tramo in limpia.split("/")):
            return False
        if ":" in limpia:  # Rutas tipo `C:/...` también son absolutas.
            return False
        with self._lock:
            nodo = self._nodos.get(node_id)
            if nodo is None:
                return False
            nodo.carpeta_activa = limpia
            # Activar una carpeta no hace principal al equipo: la principal la fija el
            # usuario con `fijar_nodo_activo`.
            self._guardar_registro()
        self._avisar_carpeta_activa(nodo)
        return True

    def _texto_de_carpeta_activa(self, nodo: NodeSession) -> str:
        """La ruta tal como la ve el usuario en su máquina, para su consola."""
        sub = (nodo.carpeta_activa or "").strip("/\\")
        if not sub:
            return "📁 Directorio de trabajo activo: ninguno (workspace/)"
        return f"📁 Directorio de trabajo activo: {bajo_el_workspace(nodo, sub)}"

    def _avisar_carpeta_activa(self, nodo: NodeSession) -> None:
        """Avisa en la consola del equipo de su carpeta activa, sin esperar respuesta.

        El aviso es accesorio: si falla, la activación se mantiene. Los ejecutables anteriores
        ignoran el tipo `aviso`.
        """
        if not nodo.online:
            return
        try:
            self.enviar_al_nodo(nodo, {"type": "aviso", "payload": {"texto": self._texto_de_carpeta_activa(nodo)}})
        except Exception:
            pass

    def fijar_nodo_activo(self, node_id: str) -> bool:
        """Hace principal a ese equipo; es la única forma de cambiarla si ya hay una.

        Queda fijada a mano (`_principal_a_mano`): ningún equipo que conecte la desplaza.
        """
        with self._lock:
            if node_id in self._nodos:
                self._nodo_activo_id = node_id
                self._principal_a_mano = True
                self._guardar_registro()
                return True
            return False

    def obtener_nodo_activo(self) -> Optional[NodeSession]:
        """Devuelve la PC principal del usuario, esté o no en línea."""
        if self._nodo_activo_id and self._nodo_activo_id in self._nodos:
            return self._nodos[self._nodo_activo_id]
        # Sin principal, la toma el primer equipo en línea que pueda serlo: un
        # permanente, o un temporal solo si no hay ningún permanente.
        for n in list(self._nodos.values()):
            if n.online and self._puede_ser_principal_sola(n):
                self._nodo_activo_id = n.node_id
                self._principal_a_mano = False
                return n
        return None

    def _purgar_expirados(self) -> None:
        """Revoca los nodos temporales cuyo TTL venció, aunque sigan conectados."""
        for nid in [n.node_id for n in list(self._nodos.values()) if n.esta_expirado]:
            self.revocar_nodo(nid)

    def listar_nodos(self) -> List[dict]:
        """Devuelve la lista serializada de todos los nodos para la API y la web.

        Usa la memoria, no el disco: recargar recrea las NodeSession y pierde `pending_calls`.
        """
        self._purgar_expirados()
        return [
            {
                **n.serializar(principal=n.node_id == self._nodo_activo_id),
                # `es_activo` es el alias de `principal` que todavía lee el panel.
                "es_activo": n.node_id == self._nodo_activo_id,
            }
            for n in list(self._nodos.values())
        ]

    _SIN_PC = "No hay ninguna PC conectada y activa en este momento para ejecutar la tarea local."

    @staticmethod
    def _no_salio(error: str) -> dict:
        """Devuelve un despacho que no llegó a enviarse: sin PC, sin socket o sin su bucle.

        `no_enviada` lo separa de una orden enviada sin respuesta: quien abre algo en la PC
        necesita esa diferencia.
        """
        return {"ok": False, "error": error, "no_enviada": True}

    def _nodo_para_despachar(self, node_id: Optional[str] = None) -> Optional[NodeSession]:
        nodo = self._nodos.get(node_id) if node_id else self.obtener_nodo_activo()
        if nodo and nodo.esta_expirado:
            self.revocar_nodo(nodo.node_id)
            return None
        if not nodo or not nodo.online or not nodo.ws:
            return None
        return nodo

    async def _despachar_en_su_loop(self, nodo: NodeSession, tipo_accion: str, payload: dict, timeout: float,
                                    tarea: str = "") -> dict:
        """Cuerpo del despacho. Debe ejecutarse en `nodo.loop` (el de uvicorn): ahí se crea el
        Future y el handler del túnel lo resuelve.

        `tarea` es la tarea de fondo que lo pidió.
        """
        ws = nodo.ws
        if ws is None:
            return self._no_salio(self._SIN_PC)
        call_id = f"call_{uuid.uuid4().hex[:12]}"
        fut = asyncio.get_running_loop().create_future()
        nodo.pending_calls[call_id] = fut
        # Usa getattr: los nodos simulados de los bancos pueden no llevar el registro.
        marcas = getattr(nodo, "tarea_de_la_llamada", None)
        if tarea and marcas is not None:
            marcas[call_id] = tarea

        mensaje = {
            "type": tipo_accion,  # Tipos: "cmd_exec", "mcp_call", "file_op", "browser_action".
            "call_id": call_id,
            "timestamp": time.time(),
            "payload": payload,
        }

        try:
            await ws.send_text(json.dumps(mensaje))
            resultado = await asyncio.wait_for(fut, timeout=timeout)
            if not isinstance(resultado, dict):
                resultado = {"ok": True, "resultado": resultado}
            return resultado
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"Tiempo de espera agotado ({int(timeout)}s) esperando respuesta de la PC.", "timed_out": True}
        except ConnectionResetError as e:
            return {"ok": False, "error": f"La PC se desconectó durante la llamada: {e}"}
        except LlamadaSoltada as e:
            return {"ok": False, "error": f"Orden soltada: {e}.", "soltada": True}
        except Exception as e:
            return {"ok": False, "error": f"Error en la comunicación con la PC: {e}"}
        finally:
            nodo.pending_calls.pop(call_id, None)
            if marcas is not None:
                marcas.pop(call_id, None)

    async def despachar_llamada_remota(self, tipo_accion: str, payload: dict, timeout: float = 60.0, node_id: Optional[str] = None) -> dict:
        """Envía una orden al nodo activo por el túnel y espera su respuesta. Vale desde cualquier
        bucle.

        No escribir en `ws.send_text` desde otro bucle: no da error, la espera acaba en timeout.
        """
        nodo = self._nodo_para_despachar(node_id)
        if not nodo:
            return self._no_salio(self._SIN_PC)

        loop_nodo = nodo.loop
        try:
            loop_actual = asyncio.get_running_loop()
        except RuntimeError:
            loop_actual = None
        tarea = _tarea_en_curso()

        if loop_nodo is None:
            # Sin bucle conocido, no se escribe en el socket desde aquí.
            return self._no_salio("La conexión con la PC aún no está lista para recibir órdenes; reintenta en unos segundos.")
        if loop_nodo is loop_actual:
            return await self._despachar_en_su_loop(nodo, tipo_accion, payload, timeout, tarea=tarea)

        if loop_nodo.is_closed():
            return self._no_salio("El servidor web que sostiene el túnel ya no está en ejecución.")

        cf = asyncio.run_coroutine_threadsafe(
            self._despachar_en_su_loop(nodo, tipo_accion, payload, timeout, tarea=tarea), loop_nodo
        )
        try:
            return await asyncio.wait_for(asyncio.wrap_future(cf), timeout=timeout + 5)
        except asyncio.TimeoutError:
            cf.cancel()
            return {"ok": False, "error": f"Tiempo de espera agotado ({int(timeout)}s) esperando respuesta de la PC.", "timed_out": True}
        except Exception as e:
            return {"ok": False, "error": f"Error en la comunicación con la PC: {e}"}

    def despachar_llamada_remota_sync(self, tipo_accion: str, payload: dict, timeout: float = 60.0, node_id: Optional[str] = None) -> dict:
        """Variante bloqueante de `despachar_llamada_remota` para hilos sin bucle de eventos.

        No llamarla desde el bucle del servidor web.
        """
        nodo = self._nodo_para_despachar(node_id)
        if not nodo:
            return self._no_salio(self._SIN_PC)
        loop_nodo = nodo.loop
        if loop_nodo is None or loop_nodo.is_closed():
            return self._no_salio("El servidor web que sostiene el túnel ya no está en ejecución.")
        try:
            if asyncio.get_running_loop() is loop_nodo:
                return self._no_salio("despachar_llamada_remota_sync no puede usarse dentro del bucle del servidor web.")
        except RuntimeError:
            pass
        # `asyncio.to_thread` copia el contexto: el hilo sabe de qué tarea es.
        cf = asyncio.run_coroutine_threadsafe(
            self._despachar_en_su_loop(nodo, tipo_accion, payload, timeout, tarea=_tarea_en_curso()), loop_nodo
        )
        try:
            return cf.result(timeout=timeout + 5)
        except TimeoutError:
            cf.cancel()
            return {"ok": False, "error": f"Tiempo de espera agotado ({int(timeout)}s) esperando respuesta de la PC.", "timed_out": True}
        except Exception as e:
            return {"ok": False, "error": f"Error en la comunicación con la PC: {e}"}

    def resolver_respuesta_remota(self, call_id: str, resultado: dict, nodo: Optional[NodeSession] = None):
        """Entrega la respuesta del Sentinel al Future de su llamada.

        Con `nodo` busca solo en las llamadas de ese nodo; sin él, en todas.
        """
        # Copia la lista: otro hilo puede añadir o quitar nodos mientras se recorre.
        donde = [nodo] if nodo is not None else list(self._nodos.values())
        for nodo in donde:
            fut = nodo.pending_calls.get(call_id)
            if fut is not None:
                try:
                    if not fut.done():
                        fut.set_result(resultado)
                except Exception:
                    pass
                break

    def _nodo_de(self, nodo) -> Optional[NodeSession]:
        """Acepta un NodeSession o su `node_id`: quien llama tiene uno u otro."""
        if isinstance(nodo, NodeSession):
            return nodo
        if isinstance(nodo, str):
            return self._nodos.get(nodo)
        return None

    def tiene_capacidad(self, nodo, cap: str) -> bool:
        """True si el ejecutable conectado declaró la capacidad `cap` en su handshake.

        Nodo desconocido o sin capacidades: False, nunca una excepción.
        """
        n = self._nodo_de(nodo)
        return bool(n and cap and cap in n.capacidades)

    def enviar_al_nodo(self, nodo, mensaje: dict) -> bool:
        """Envía un mensaje al nodo sin esperar respuesta.
        Devuelve si se pudo programar, no si llegó.

        Se programa en el bucle del nodo: dos tramas seguidas salen en orden, como
        exige el relé CDP.
        """
        n = self._nodo_de(nodo)
        if n is None:
            return False
        if n.esta_expirado:
            # Un temporal vencido se revoca también aquí: una sesión CDP abierta no debe
            # seguir recibiendo tramas.
            self.revocar_nodo(n.node_id)
            return False
        ws, loop_nodo = n.ws, n.loop
        if ws is None or loop_nodo is None or loop_nodo.is_closed():
            return False
        try:
            texto = json.dumps(mensaje)
        except (TypeError, ValueError) as e:
            print(f"[NodeManager] enviar_al_nodo: mensaje no serializable para '{n.name}': {e}")
            return False

        async def _enviar():
            try:
                await ws.send_text(texto)
            except Exception as e:
                # Sin respuesta que esperar no hay a quién devolver el error. La caída real la ve
                # el handler del túnel al leer.
                print(f"[NodeManager] enviar_al_nodo: fallo escribiendo a '{n.name}' ({mensaje.get('type')}): {e}")

        try:
            loop_actual = asyncio.get_running_loop()
        except RuntimeError:
            loop_actual = None
        try:
            if loop_actual is loop_nodo:
                envio = asyncio.ensure_future(_enviar(), loop=loop_nodo)
            else:
                envio = asyncio.run_coroutine_threadsafe(_enviar(), loop_nodo)
        except Exception as e:
            print(f"[NodeManager] enviar_al_nodo: no se pudo programar el envío a '{n.name}': {e}")
            return False
        self._envios_en_vuelo.add(envio)
        envio.add_done_callback(self._envios_en_vuelo.discard)
        return True

    def hay_pc_conectada(self) -> bool:
        """Indica si hay al menos una PC con túnel WebSocket activo en este momento."""
        return any(n.online for n in list(self._nodos.values()))

    def obtener_nodos_online(self) -> List[NodeSession]:
        """Devuelve los nodos en línea."""
        return [n for n in list(self._nodos.values()) if n.online]

    def obtener_resumen_terminal(self) -> str:
        """Resumen de los nodos para la consola de arranque."""
        online_nodes = self.obtener_nodos_online()
        if not online_nodes:
            if not self._nodos:
                return "⚪ Sin PCs vinculadas (operando en Servidor Cloud/VPS)"
            nombres = ", ".join(f"'{n.nombre_visible}'" for n in list(self._nodos.values()))
            return f"⚪ Desconectada(s) ({len(self._nodos)} registrada(s): {nombres})"

        partes = []
        for n in online_nodes:
            es_act = " [PRINCIPAL]" if n.node_id == self._nodo_activo_id else ""
            partes.append(f"🟢 {n.nombre_visible} ({n.os_info}, {n.ip}){es_act}")
        return " | ".join(partes)

    def get_conversational_summary(self) -> str:
        """Resumen de los equipos del usuario para el prompt conversacional.

        Va al final, porque cambia con cada conexión; el banco `system_one` exige un inicio
        estable.
        """
        if not self._nodos:
            return "No hay ninguna PC local conectada en este momento. Estás operando en el Servidor Cloud (VPS Linux)."

        lineas = ["[ESTADO DE DISPOSITIVOS Y HARDWARE CONECTADO]:"]
        principal = self.obtener_nodo_activo()
        nodos = list(self._nodos.values())

        for n in nodos:
            es_principal = principal is not None and n.node_id == principal.node_id
            if n.apodo:
                quien = f"«{n.apodo}» (nombre de red '{n.hostname or n.name}')"
            else:
                quien = f"'{n.name or n.hostname or n.node_id}' (sin apodo)"
            estado = "🟢 EN LÍNEA" if n.online else "⚪ DESCONECTADA"
            ubicacion = f"LAN ({n.ip})" if n.es_lan else f"remoto ({n.ip})"
            tipo = "permanente" if n.tipo == "permanente" else f"temporal ({n.tiempo_restante_str})"
            encierro = "encerrado en su carpeta" if n.encerrado else "sin encierro"
            pantallas = f" | {n.pantallas} pantalla{'s' if n.pantallas != 1 else ''}" if n.pantallas else ""
            marca = " -> [TU PC PRINCIPAL]" if es_principal else ""
            lineas.append(f"- {quien}: {tipo}, {encierro} | {estado} | {ubicacion} | SO: {n.os_info}{pantallas}{marca}")
            if n.workspace_dir:
                lineas.append(f"  * Workspace dedicado en ese equipo: {n.workspace_dir}")
            if n.carpeta_activa:
                # Hay un único proyecto activo por equipo: si tiene carpeta activa, es ese.
                # Sin esta línea, el conversacional diría que no hay ninguno.
                como = ('"target": "pc"' if es_principal
                        else f'"dispositivo": "{n.apodo or n.name}"')
                lineas.append(f"  * CARPETA DE TRABAJO ACTIVA en este equipo: {n.carpeta_activa} (dentro de su workspace). "
                              f"Es EL proyecto activo ahí: las misiones con {como} arrancan en ella.")
            if n.mcp_dir:
                lineas.append(f"  * Directorio de MCPs locales: {n.mcp_dir}")
            if n.software_detectado:
                lineas.append(f"  * Software detectado: {', '.join(n.software_detectado)}")
            if n.online:
                so = nombre_so(n.os_info)
                if "browser" in n.capacidades:
                    lineas.append(f"  * Modos disponibles aquí: Agente OS ({so}) · Navegación gráfica ({so})")
                else:
                    lineas.append(f"  * Modos disponibles aquí: Agente OS ({so}). Navegación gráfica: NO con este ejecutable (es anterior); si la quiere, genera uno nuevo con \"ejecutable\".")

        otros_en_linea = [n for n in nodos if n.online and (principal is None or n.node_id != principal.node_id)]
        if principal is not None and principal.online:
            lineas.append(
                f"\nSin decir dónde, lo que pida para su PC (sus aplicaciones, PowerShell, proyectos en su máquina, "
                f"MCPs instalados allí) va a TU PC PRINCIPAL, «{principal.nombre_visible}», con \"target\": \"pc\", "
                f"en su workspace ({principal.workspace_dir or '~/.atlas/workspace'}).")
        elif principal is not None:
            lineas.append(f"\nTu PC principal («{principal.nombre_visible}») está APAGADA: lo que se pida para ella "
                          f"no se ejecutará hasta que su ejecutable vuelva a estar abierto; no se hace en el servidor en su lugar.")
        else:
            lineas.append("\nNo hay PC principal elegida (se elige con el comando \"dispositivo\").")
        if otros_en_linea:
            if principal is not None and principal.online:
                duda = "Si no está claro cuál quiere (la petición suena a otro equipo), "
            elif principal is not None:
                duda = "Con la principal apagada y otros en línea, si no dice dónde, "
            else:
                duda = "Sin principal, si no dice dónde, "
            lineas.append(
                "Para otro equipo, pon \"dispositivo\": \"<su apodo o nombre>\" en la delegación. "
                + duda + "pregúntale DÓNDE antes de delegar; nunca lo mandes a otro equipo por tu cuenta.")
        return "\n".join(lineas)


# Instancia única compartida por todo el sistema.
node_manager = NodeManager()
