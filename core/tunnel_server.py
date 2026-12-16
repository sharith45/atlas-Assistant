"""Servidor de túnel WebSocket con los nodos PC (Atlas Sentinel)."""

import json
import re
import threading
import time
import asyncio
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from fastapi import WebSocket, WebSocketDisconnect
from core.node_manager import node_manager, ip_real_del_cliente

# Sin datos en `_SILENCIO_MAXIMO_SEG`, pinga; sin pong en `_ESPERA_PONG_SEG`, muere.
# Los .exe antiguos no laten: sin ping se cortan.
_SILENCIO_MAXIMO_SEG = 30.0
_ESPERA_PONG_SEG = 10.0

# Anti-fuerza-bruta del handshake: intentos fallidos de autenticación por IP.
_MAX_FALLOS_AUTH = 10
_VENTANA_FALLOS_SEG = 15 * 60
_fallos_auth_por_ip: Dict[str, List[float]] = {}
_MAX_HANDSHAKES_SIMULTANEOS = 5
_ESPERA_HANDSHAKE_SEG = 3.0
_handshakes_en_curso: Dict[str, int] = {}


def _extraer_ip(websocket: WebSocket) -> str:
    """IP real del cliente. Solo se leen las cabeceras de proxy si el peer directo es un
    proxy confiable (`node_manager.proxies_confiables`).
    """
    peer = websocket.client.host if websocket.client and websocket.client.host else "127.0.0.1"
    return ip_real_del_cliente(peer, websocket.headers)


def _ip_bloqueada(ip: str) -> bool:
    ahora = time.time()
    fallos = [t for t in _fallos_auth_por_ip.get(ip, []) if ahora - t < _VENTANA_FALLOS_SEG]
    if fallos:
        _fallos_auth_por_ip[ip] = fallos
    else:
        _fallos_auth_por_ip.pop(ip, None)
    return len(fallos) >= _MAX_FALLOS_AUTH


def _registrar_fallo_auth(ip: str) -> None:
    ahora = time.time()
    _fallos_auth_por_ip.setdefault(ip, []).append(ahora)
    # Al llegar a 500 IPs, se borran las que no tienen fallos dentro de la ventana.
    if len(_fallos_auth_por_ip) > 500:
        for k in [k for k, v in _fallos_auth_por_ip.items() if not v or ahora - v[-1] > _VENTANA_FALLOS_SEG]:
            _fallos_auth_por_ip.pop(k, None)


async def _cerrar(websocket: WebSocket, code: int, reason: str, aviso: Optional[dict] = None, extra: Optional[List[dict]] = None) -> None:
    try:
        if aviso is not None:
            await websocket.send_text(json.dumps(aviso))
        for msg in extra or []:
            await websocket.send_text(json.dumps(msg))
        await websocket.close(code=code, reason=reason)
    except Exception:
        pass


# El relé vive en el bucle del agente, no en el de uvicorn; sus funciones cruzan
# al bucle correcto.
# El fallo de importación se avisa una vez.
_relay_avisado = False


def _relay_cdp():
    global _relay_avisado
    try:
        from browser import navegador_remoto
        return navegador_remoto
    except Exception as e:
        if not _relay_avisado:
            _relay_avisado = True
            print(f"\n💻 [Atlas Sentinel] ⚠️ Sin relé CDP (browser.navegador_remoto): {e}")
        return None


# Avisa al autenticarse solo la primera conexión tras el arranque y las que vuelven
# tras una ausencia real; los reintentos no.
_SILENCIO_RECONEXION_SEG = 90.0
_nodos_anunciados: Set[str] = set()
# Respaldo de `nodo.ultima_desconexion` para un NodeSession que aún no la traiga.
_desconexiones_vistas: Dict[str, float] = {}

# Dentro de `SILENCIO_TRAS_ARRANCAR` la primera conexión de cada equipo no avisa a
# Atlas, pero queda en línea.
# Mide con reloj monotónico.
SILENCIO_TRAS_ARRANCAR = 120.0
_ARRANCO_EN = time.monotonic()
_ARRANCO_EN_PARED = time.time()


def _gui_activa():
    """La misma GUI a la que `core.web_server` entrega el chat web: `_gui_ref` (lo fija
    `set_referencias`), o la del agente si solo se registró él.
    """
    try:
        from core import web_server
    except Exception:
        return None
    gui = getattr(web_server, "_gui_ref", None)
    if gui is None:
        gui = getattr(getattr(web_server, "_agent_ref", None), "gui", None)
    return gui


def atlas_puede_oir() -> bool:
    """Indica si Atlas puede oír ahora un evento del sistema; sin bucle, o ante la duda,
    devuelve True.

    Lo decide `ConversationalLoop.puede_oir`; con False, el bucle calla el evento
    ya encolado.
    """
    conv = getattr(getattr(_gui_activa(), "agent", None), "loop", None)
    puede = getattr(conv, "puede_oir", None)
    if not callable(puede):
        return True
    try:
        return bool(puede())
    except Exception:
        return True


def _encolar_evento_del_sistema(tipo: str, texto: str, datos: Optional[dict] = None) -> bool:
    """Mete un evento del sistema en `gui.input_queue`; devuelve False si no hay GUI.

    `datos` lleva `origen` y `programada` (tarea programada).
    Sin él, se contesta por el último canal del usuario.
    """
    try:
        from core.conversational_loop import EVENTO_SISTEMA_SENTINEL
    except Exception:
        # Valor de respaldo de `EVENTO_SISTEMA_SENTINEL`, por si `core.conversational_loop`
        # no lo define. Debe coincidir con la especificación (§3.6).
        EVENTO_SISTEMA_SENTINEL = "\x00ATLAS_EVENTO\x00"

    gui = _gui_activa()
    cola = getattr(gui, "input_queue", None)
    if cola is None:
        return False
    cuerpo = dict(datos or {})
    cuerpo.update({"tipo": tipo, "texto": texto})
    mensaje = EVENTO_SISTEMA_SENTINEL + json.dumps(cuerpo, ensure_ascii=False)

    # Desde el hilo de uvicorn, `put_nowait` no despierta el bucle del agente: la
    # entrega va por su puerta segura.
    # Sin bucle, se encola directo.
    bucle = getattr(gui, "agent_loop", None)
    try:
        actual = asyncio.get_running_loop()
    except RuntimeError:
        actual = None
    try:
        if bucle is not None and bucle is not actual and bucle.is_running():
            bucle.call_soon_threadsafe(cola.put_nowait, mensaje)
        else:
            cola.put_nowait(mensaje)
    except Exception as e:
        print(f"\n💻 [Atlas Sentinel] ⚠️ No pude encolar el evento '{tipo}': {e}")
        return False
    return True


def _sabe_abrir_navegador(nodo, specs: dict) -> bool:
    """Indica si el nodo sabe abrir el navegador: `browser` en las `caps` del saludo.
    Sin `caps` (un .exe anterior) devuelve False.

    La regla está en `core.entorno._nodo_sabe_navegar`.
    """
    from core.entorno import _nodo_sabe_navegar
    if _nodo_sabe_navegar(nodo, gestor=node_manager):
        return True
    caps = specs.get("caps") if isinstance(specs, dict) else None
    return isinstance(caps, (list, tuple, set)) and "browser" in caps


def _sistema_operativo_legible(os_info: str) -> str:
    """'windows amd64 (go1.26)' → 'Windows': la palabra que usa la línea de modos."""
    base = (os_info or "").strip()
    minus = base.lower()
    if minus.startswith("win"):
        return "Windows"
    if minus.startswith("linux"):
        return "Linux"
    if minus.startswith("darwin") or minus.startswith("mac"):
        return "macOS"
    primera = base.split()[0] if base else ""
    return primera.capitalize() or "esa máquina"


def _ultima_desconexion(nodo) -> Optional[float]:
    valor = getattr(nodo, "ultima_desconexion", None)
    if valor is None:
        valor = _desconexiones_vistas.get(getattr(nodo, "node_id", ""))
    return valor


def _merece_anuncio(nodo) -> bool:
    if nodo.node_id not in _nodos_anunciados:
        return True
    ultima = _ultima_desconexion(nodo)
    if ultima is None:
        # Ya anunciado y sin ausencia registrada: un socket duplicado que
        # sustituye al anterior antes de que se le notara la caída.
        return False
    return (time.time() - ultima) > _SILENCIO_RECONEXION_SEG


def _callar_por_arranque(nodo) -> bool:
    """Marca como anunciada la primera conexión del equipo dentro de
    `SILENCIO_TRAS_ARRANCAR` y devuelve True para no avisar a Atlas. Las siguientes
    pasan por el freno de reconexión habitual.
    """
    if nodo.node_id in _nodos_anunciados:
        return False
    transcurrido = time.monotonic() - _ARRANCO_EN
    if transcurrido >= SILENCIO_TRAS_ARRANCAR:
        return False
    # Dentro de la ventana tras arrancar, solo se calla la PC ya registrada; un
    # Sentinel creado después se anuncia.
    if (getattr(nodo, "creado", 0) or 0) >= _ARRANCO_EN_PARED:
        return False
    _nodos_anunciados.add(nodo.node_id)
    print(f"   └─ '{getattr(nodo, 'name', '')}' se conectó a los {int(transcurrido)} s de arrancar Atlas: tras un "
          f"reinicio la PC no se había ido, no se le cuenta a Atlas (sigue en línea).")
    return True


def _describir_navegador(nav: Any) -> str:
    """Una línea sobre el navegador de la PC, si su Sentinel lo declaró en el saludo.
    Sin ese dato, no se dice nada.
    """
    if not isinstance(nav, dict) or "abierto" not in nav:
        return ""
    if not nav.get("abierto"):
        return "El navegador de Atlas en esa PC está cerrado."
    pestanas = [p for p in (nav.get("pestanas") or []) if isinstance(p, dict)]
    if not pestanas:
        return ("El navegador de Atlas en esa PC sigue abierto de antes "
                "(Atlas se reengancha a él sin abrir otro).")
    partes = []
    for p in pestanas[:5]:
        titulo = (p.get("titulo") or "").strip()
        url = p.get("url") or ""
        dominio = urlparse(url).netloc or url or "pestaña en blanco"
        partes.append(f"«{titulo}» ({dominio})" if titulo else dominio)
    mas = f" y {len(pestanas) - 5} más" if len(pestanas) > 5 else ""
    return (f"El navegador de Atlas en esa PC sigue abierto de antes, con {len(pestanas)} pestaña(s): "
            + "; ".join(partes) + mas + ". Atlas se reengancha a él sin abrir otro.")


def _nombre_de_equipo(nodo) -> str:
    return (getattr(nodo, "apodo", "") or getattr(nodo, "name", "")
            or getattr(nodo, "hostname", "") or "sin nombre")


def _describir_equipos(nodo) -> str:
    """Describe el papel del equipo entre los del usuario y los demás en línea; con
    uno solo, no dice nada.

    La principal recibe lo pedido sin decir dónde. Sin apodo, un equipo nuevo obliga
    a preguntar cómo llamarlo.
    """
    try:
        registrados = len(getattr(node_manager, "_nodos", {}) or {})
        principal = node_manager.obtener_nodo_activo()
        en_linea = node_manager.obtener_nodos_online()
    except Exception:
        return ""
    if registrados <= 1:
        return ""
    otros = [n for n in en_linea if getattr(n, "node_id", None) != getattr(nodo, "node_id", None)]
    partes = []
    if principal is not None and principal.node_id == getattr(nodo, "node_id", None):
        partes.append("Es TU PC PRINCIPAL: lo que pida sin decir dónde va a este equipo.")
    elif principal is not None:
        apagada = "" if principal.online else ", ahora apagada"
        partes.append(f"NO es su PC principal (la principal es «{_nombre_de_equipo(principal)}»{apagada}): "
                      "aquí va solo lo que pida para este equipo.")
    if otros:
        partes.append("También en línea: " + ", ".join(f"«{_nombre_de_equipo(o)}»" for o in otros) + ".")
        if not getattr(nodo, "apodo", ""):
            partes.append("Este equipo NO tiene apodo y no es el único conectado: pregúntale cómo quiere "
                          "llamarlo (\"mi PC\", \"el proyector\"...) y, cuando te lo diga, nómbralo con el "
                          "comando \"dispositivo\".")
    return " ".join(partes)


def redactar_evento_pc_conectada(nodo, specs: Optional[dict] = None) -> str:
    """Redacta el bloque de texto que lee el modelo sobre la PC conectada. Usa los datos
    del nodo ya saneados por `_sanear_specs`; el handshake crudo solo se mira para
    `caps`.
    """
    specs = specs if isinstance(specs, dict) else {}
    # El apodo va primero, porque es como lo llama el usuario; el nombre de red
    # entre paréntesis permite relacionar los dos.
    red_nombre = getattr(nodo, "name", "") or getattr(nodo, "hostname", "") or "sin nombre"
    apodo = getattr(nodo, "apodo", "") or ""
    nombre = f"{apodo} ({red_nombre})" if apodo and apodo != red_nombre else red_nombre
    os_info = getattr(nodo, "os_info", "") or ""
    # 'windows amd64 (go1.26)' → 'windows amd64': la versión de Go no es dato para el usuario.
    plataforma = re.sub(r"\s*\([^)]*\)", "", os_info).strip() or "sistema desconocido"
    tipo = getattr(nodo, "tipo", "") or "permanente"
    if tipo == "temporal":
        restante = getattr(nodo, "tiempo_restante_str", "")
        if restante and restante not in ("Permanente (Sin expiración)", "Expirado"):
            tipo = f"temporal, {restante}"
    red = "red local" if getattr(nodo, "es_lan", True) else "internet"

    software = getattr(nodo, "software_detectado", None) or []
    software_txt = ", ".join(str(s) for s in software if s) or "ninguno reconocido"
    carpeta = getattr(nodo, "workspace_dir", "") or "sin definir"

    so = _sistema_operativo_legible(os_info)
    if _sabe_abrir_navegador(nodo, specs):
        modos = f"Modos disponibles ahí: Agente OS en {so} · Navegación gráfica en {so}."
    else:
        modos = (
            f"Modos disponibles ahí: Agente OS en {so}. Navegación gráfica: no con este ejecutable "
            "(es de una versión anterior); si la quiere, ofrécele generar uno nuevo."
        )

    vincular_txt = _linea_de_vincular(nodo, specs)
    modos = modos + "\n" + vincular_txt if vincular_txt else modos

    nav = getattr(nodo, "navegador", None)
    if not isinstance(nav, dict) or not nav:
        nav = specs.get("navegador")
    navegador_txt = _describir_navegador(nav)
    navegador_txt = navegador_txt + "\n" if navegador_txt else ""

    equipos_txt = _describir_equipos(nodo)
    equipos_txt = equipos_txt + "\n" if equipos_txt else ""

    return (
        "[EVENTO DEL SISTEMA: PC CONECTADA]\n"
        f'Tu Sentinel en la PC "{nombre}" se ha reportado: "estoy conectado, Atlas Madre".\n'
        f'La PC "{nombre}" acaba de conectarse ({plataforma}, {tipo}, {red}).\n'
        f"Software detectado: {software_txt}. Carpeta de trabajo: {carpeta}.\n"
        f"{modos}\n"
        f"{navegador_txt}"
        f"{equipos_txt}"
        "Esto no lo escribió el usuario: es el sistema avisándote. Y todo lo de arriba es para\n"
        "que TÚ sepas con qué cuentas -- no es una lista que haya que recitarle.\n"
        "\n"
        "DÍSELO ENGANCHÁNDOLO CON LO QUE VENÍAN HACIENDO. Mira los turnos de antes: si estaban a\n"
        "mitad de algo que ahora se puede hacer en su PC, ESO es lo que hay que decirle -- que ya\n"
        "se puede, o que te pones con ello --, y no la ficha de la máquina. Encender el ejecutable\n"
        "casi nunca es la noticia: la noticia es lo que desbloquea.\n"
        "\n"
        "Si no venían de nada -- Atlas recién abierta, sin conversación detrás -- basta con que sepa\n"
        "que ya la tienes, con tus palabras y sin fórmula fija. Ahí sí cabe contarle qué puedes hacer\n"
        "en su máquina, porque no hay otra cosa que contar.\n"
        "\n"
        "Y nunca la misma frase dos veces. El 18/09/2026 le llegaron dos avisos calcados, los dos\n"
        "recitando el sistema operativo y el navegador mientras él estaba en otra cosa. "
        "Si el navegador ya estaba abierto y viene al caso, dilo tal cual, con lo que tiene."
    )


def anunciar_pc_conectada(nodo, specs: Optional[dict] = None) -> bool:
    """Avisa a Atlas de que la PC se conectó, con el freno de reconexión. Devuelve True
    solo si el evento quedó encolado.

    Sin GUI no se marca como anunciada: la siguiente conexión reintenta.
    """
    if _callar_por_arranque(nodo):
        return False
    if not _merece_anuncio(nodo):
        ultima = _ultima_desconexion(nodo)
        fuera = f"{max(0, int(time.time() - ultima))} s fuera" if ultima is not None else "sin corte apuntado"
        print(f"   └─ Reconexión de '{getattr(nodo, 'name', '')}' ({fuera}): no se le cuenta a Atlas.")
        return False
    texto = redactar_evento_pc_conectada(nodo, specs)
    if not _encolar_evento_del_sistema("pc_conectada", texto):
        return False
    _nodos_anunciados.add(nodo.node_id)
    print(f"\n💻 [Atlas Sentinel] 📣 El hijo se reportó a la madre: evento 'PC conectada' para '{nodo.name}'")
    return True


def preparar_su_escritorio(nodo) -> threading.Thread:
    """Prepara en un hilo propio el escritorio de la PC al conectar, sin retrasar el
    `auth_ok`. Qué hace lo decide `escritorio.transporte.preparar_al_conectar`.

    Un fallo va al registro. Devuelve el hilo.
    """
    def _en_su_hilo():
        try:
            from escritorio import transporte
            transporte.preparar_al_conectar(nodo)
        except Exception as e:
            print(f"   └─ No se pudo preparar el escritorio de '{getattr(nodo, 'name', '')}': {type(e).__name__}: {e}")
    hilo = threading.Thread(target=_en_su_hilo, name="atlas-escritorio-al-conectar", daemon=True)
    hilo.start()
    return hilo


# Vincula Google: la PC recoge el permiso en 127.0.0.1:51121; el proxy canjea.
# State, code y URL no van al registro, solo su huella.
CAPACIDAD_VINCULAR_GOOGLE = "oauth_google"
# Segundos que la PC espera a Google en 51121 (el Sentinel admite hasta 600).
PLAZO_VINCULACION_EN_LA_PC_SEG = 300
_ESPERA_A_LA_PC_SEG = 30.0
_PLAZO_DEL_CANJE_SEG = 45.0
# Segundos extra que se espera el «plazo_agotado» de la PC antes de caducar aquí.
_MARGEN_DEL_PLAZO_SEG = 30.0
# Hasta que el proxy caduca la vinculación (`oauth_auth.PLAZO_VINCULACION_SEG`),
# un code reenviado tras un corte aún se canjea.
_PLAZO_DEL_PROXY_SEG = 600.0
# Cuánto enseña la tarjeta la última acabada.
_ULTIMA_VINCULACION_SEG = 30 * 60
_candado_vinculacion = threading.Lock()
# state → {node_id, equipo, origen, desde, caduca_en, huella, canjeando}
_vinculaciones_en_curso: Dict[str, Dict[str, Any]] = {}
# Últimas vinculaciones acabadas (state → resultado): para contestar a un reenvío
# de la PC.
_vinculaciones_acabadas: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_lanzando_en: Set[str] = set()
_ultima_vinculacion: Dict[str, Any] = {}


def _huella(state: str) -> str:
    """La misma que apunta el proxy (`oauth_auth.huella_del_state`): con ella se habla de una sin decir su state."""
    try:
        from modulos.antigravity_bridge.oauth_auth import huella_del_state
        return huella_del_state(state)
    except Exception:
        return "?"


def equipo_para_vincular() -> Tuple[Optional[Any], str, str]:
    """Elige la PC donde abrir la vinculación con Google: principal, permanente, no encerrada, en
    línea y con Sentinel.

    Devuelve (nodo, motivo, texto); sin equipo válido, `nodo` es None y `motivo` el porqué.
    """
    try:
        principal = node_manager.obtener_nodo_activo()
        registrados = list((getattr(node_manager, "_nodos", None) or {}).values())
    except Exception:
        principal, registrados = None, []
    if principal is None:
        suyas = [n for n in registrados if getattr(n, "tipo", "") == "permanente"
                 and not getattr(n, "esta_expirado", False)]
        if suyas:
            return None, "apagada", (f"Tu PC «{_nombre_de_equipo(suyas[0])}» no está conectada: enciéndela o abre "
                                     f"Atlas Sentinel en ella, y vuelve a pedirlo.")
        return None, "sin_pc", ("No tengo ninguna PC tuya conectada: para vincular una cuenta de Google necesito "
                                "Atlas Sentinel en tu PC.")
    nombre = _nombre_de_equipo(principal)
    if getattr(principal, "tipo", "") != "permanente":
        return None, "temporal", (f"Tu PC principal («{nombre}») es un equipo temporal: la vinculación solo se abre "
                                  f"en tu PC de siempre. Hazla principal en Dispositivos.")
    if getattr(principal, "encerrado", False):
        return None, "encerrada", (f"El Atlas Sentinel de «{nombre}» está encerrado en su carpeta: así no puede abrir "
                                   f"el navegador para vincular la cuenta.")
    # Solo el Sentinel de Windows abre la vinculación: el ejecutable generado es para Windows, así
    # que otro sistema no se ofrece.
    so = _sistema_operativo_legible(getattr(principal, "os_info", "") or "Windows")
    if so != "Windows":
        return None, "no_windows", (f"Tu PC principal («{nombre}») es {so}, y la vinculación con Google solo la abre "
                                    f"Atlas Sentinel en Windows: conecta tu PC con Windows y hazla principal en "
                                    f"Dispositivos.")
    if not getattr(principal, "online", False):
        return None, "apagada", (f"Tu PC «{nombre}» está apagada o sin Atlas Sentinel abierto: enciéndela o ábrelo, "
                                 f"y vuelve a pedirlo.")
    if not node_manager.tiene_capacidad(principal, CAPACIDAD_VINCULAR_GOOGLE):
        return None, "sentinel_viejo", (f"El Atlas Sentinel de «{nombre}» es de una versión anterior y no sabe "
                                        f"vincular cuentas de Google: genera el nuevo y ábrelo en esa PC (sustituye "
                                        f"al de ahora).")
    return principal, "ok", ""


def _sabe_vincular_google(nodo, specs: dict) -> bool:
    """«oauth_google» en las capacidades del nodo o en las `caps` del saludo que se está atendiendo."""
    if node_manager.tiene_capacidad(nodo, CAPACIDAD_VINCULAR_GOOGLE):
        return True
    caps = specs.get("caps") if isinstance(specs, dict) else None
    return isinstance(caps, (list, tuple, set)) and CAPACIDAD_VINCULAR_GOOGLE in caps


def _linea_de_vincular(nodo, specs: dict) -> str:
    """Línea de «PC conectada» sobre la vinculación con Google. Solo para la principal permanente y
    no encerrada, si algún agente usa el proxy; si no, cadena vacía.
    """
    try:
        if getattr(nodo, "tipo", "") != "permanente" or getattr(nodo, "encerrado", False):
            return ""
        principal = node_manager.obtener_nodo_activo()
        if principal is None or getattr(principal, "node_id", None) != getattr(nodo, "node_id", None):
            return ""
        from core import servicios
        if not servicios.roles_de_antigravity():
            return ""
        so = (specs.get("os") if isinstance(specs, dict) else "") or getattr(nodo, "os_info", "") or "Windows"
        if _sistema_operativo_legible(str(so)) != "Windows":
            return ""
    except Exception:
        return ""
    if _sabe_vincular_google(nodo, specs):
        return ("Vincular cuentas de Google al proxy de Antigravity: sí, este ejecutable sabe abrir ahí la página de "
                "Google para elegir la cuenta.")
    return ("Vincular cuentas de Google al proxy de Antigravity: no con este ejecutable (es de una versión anterior); "
            "si hace falta, ofrécele generar uno nuevo.")


def _texto_de_la_pc(motivo: str, nombre: str, error: Any) -> str:
    """Por qué la PC no abrió la vinculación, para el usuario (los `motivo` estables del Sentinel)."""
    if motivo == "puerto_ocupado":
        return (f"En «{nombre}» otro programa está usando el puerto 51121 (por ejemplo, otra herramienta iniciando "
                f"sesión con Google): ciérralo y vuelve a pedirlo.")
    if motivo == "puerto_reservado":
        # El puerto 51121 reservado por Windows no se libera solo: reintentar no sirve.
        return (f"En «{nombre}» Windows tiene reservado el puerto 51121 (suele ser cosa de Hyper-V, WSL o Docker), y "
                f"Google solo devuelve el permiso a ese puerto. Reiniciar esa PC suele liberarlo; después, vuelve a "
                f"pedirlo.")
    if motivo == "sin_escritorio":
        return (f"Atlas Sentinel de «{nombre}» no tiene un escritorio donde abrir el navegador (¿la sesión de "
                f"Windows está cerrada?).")
    if motivo == "navegador":
        return f"Atlas Sentinel no pudo abrir el navegador de «{nombre}»."
    # Texto del error de la PC, recortado y sin direcciones: la URL nunca sale de aquí.
    dicho = re.sub(r"\S*https?://\S*", "", str(error or "")).strip()[:120]
    return f"«{nombre}» no pudo abrir la vinculación" + (f" ({dicho})." if dicho else ".")


def lanzar_vinculacion_google(origen: Optional[dict] = None, pedir=None) -> Tuple[bool, str, str]:
    """Abre la página de Google en la PC principal para vincular una cuenta. Devuelve (ok, texto,
    motivo).

    Bloquea hasta ~40 s: llamar con asyncio.to_thread, nunca desde el bucle del servidor web.
    """
    nodo, motivo, texto = equipo_para_vincular()
    if nodo is None:
        return False, texto, motivo
    node_id = nodo.node_id
    nombre = _nombre_de_equipo(nodo)
    with _candado_vinculacion:
        if node_id in _lanzando_en:
            return False, f"Ya estoy abriendo la página de Google en «{nombre}»: un momento.", "en_marcha"
        _lanzando_en.add(node_id)
    try:
        return _lanzar_en(nodo, nombre, origen, pedir)
    finally:
        with _candado_vinculacion:
            _lanzando_en.discard(node_id)


def _lanzar_en(nodo, nombre: str, origen: Optional[dict], pedir) -> Tuple[bool, str, str]:
    from core import servicios
    pedir = pedir or servicios.al_proxy
    st, r = pedir("POST", "/v1/auth/vincular", {"destino": nodo.node_id, "activar": "si_hace_falta"}, plazo=8.0)
    r = r if isinstance(r, dict) else {}
    state, url = str(r.get("state") or ""), str(r.get("url") or "")
    if st != 200 or not state or not url:
        if st == 0:
            return False, ("El proxy de Antigravity no responde: así no se puede vincular ninguna cuenta. Atlas lo "
                           "repone sola; vuelve a pedirlo en un momento."), "proxy_caido"
        if st == 429:
            return False, str(r.get("error") or "Hay demasiadas vinculaciones a medias: espera unos minutos."), \
                "demasiadas"
        return False, f"El proxy no pudo empezar la vinculación ({str(r.get('error') or f'HTTP {st}')[:160]}).", "proxy"

    huella = _huella(state)
    ahora = time.time()
    # Hasta cuándo canjea el proxy un code de esta vinculación: lo que diga él, y nunca más de su plazo.
    try:
        caduca_proxy = float(r.get("caduca_en") or 0)
    except (TypeError, ValueError):
        caduca_proxy = 0.0
    if not ahora < caduca_proxy <= ahora + _PLAZO_DEL_PROXY_SEG:
        caduca_proxy = ahora + _PLAZO_DEL_PROXY_SEG
    with _candado_vinculacion:
        # Solo una vinculación en curso por equipo: la nueva sustituye a la anterior en el proxy.
        for viejo in [s for s, v in _vinculaciones_en_curso.items() if v["node_id"] == nodo.node_id]:
            _vinculaciones_en_curso.pop(viejo)
        _vinculaciones_en_curso[state] = {
            "node_id": nodo.node_id, "equipo": nombre, "huella": huella, "desde": ahora,
            "origen": dict(origen) if isinstance(origen, dict) else None,
            "caduca_en": ahora + PLAZO_VINCULACION_EN_LA_PC_SEG + _MARGEN_DEL_PLAZO_SEG,
            "caduca_proxy": caduca_proxy,
        }
    resp = node_manager.despachar_llamada_remota_sync(
        "oauth_vincular", {"url": url, "state": state, "plazo_seg": PLAZO_VINCULACION_EN_LA_PC_SEG},
        timeout=_ESPERA_A_LA_PC_SEG, node_id=nodo.node_id)
    resp = resp if isinstance(resp, dict) else {}
    if resp.get("no_enviada"):
        # Si la PC se desconectó antes de recibir la orden, no se abrió nada: se cancela aquí y en
        # el proxy, y se informa como a una PC apagada.
        with _candado_vinculacion:
            _vinculaciones_en_curso.pop(state, None)
        pedir("POST", "/v1/auth/vincular/cancelar", {"state": state}, plazo=4.0)
        texto = (f"«{nombre}» se desconectó (o se cerró su Atlas Sentinel) antes de que pudiera abrirle la página de "
                 f"Google: no se abrió nada. Vuelve a pedirlo cuando esté conectada.")
        _apuntar_ultima({"ok": False, "codigo": "apagada", "cuenta": "", "motivo": texto}, nombre)
        print(f"\n💻 [Atlas Sentinel] 🔑 La orden de vincular Google {huella} no llegó a «{nombre}»: se desconectó.")
        _repintar_tarjeta_del_proxy()
        return False, texto, "apagada"
    if not resp.get("ok") and not resp.get("motivo") and not resp.get("soltada"):
        # Sin `motivo` es fallo de transporte, no rechazo: la página pudo abrirse igual. La
        # vinculación queda en curso con su temporizador.
        plazo = float(PLAZO_VINCULACION_EN_LA_PC_SEG)
        with _candado_vinculacion:
            v = _vinculaciones_en_curso.get(state)
            if v is not None:
                v["caduca_en"] = time.time() + plazo + _MARGEN_DEL_PLAZO_SEG
        _armar_vencimiento(plazo + _MARGEN_DEL_PLAZO_SEG, state, pedir)
        motivo = "sin_confirmar"
        if resp.get("timed_out"):
            texto = (f"«{nombre}» no me confirmó a tiempo si abrió la página de Google. Si la ves, sigue: elige ahí "
                     f"la cuenta (tienes {int(plazo // 60)} min). Si no, comprueba que Atlas Sentinel sigue abierto "
                     f"y vuelve a pedirlo.")
        else:
            texto = (f"Se cortó la conexión con «{nombre}» mientras abría la página de Google. Si la ves, sigue: "
                     f"elige ahí la cuenta (tienes {int(plazo // 60)} min). Si no, vuelve a pedirlo.")
        print(f"\n💻 [Atlas Sentinel] 🔑 «{nombre}» no confirmó la vinculación de Google {huella}: se deja en curso "
              f"por si la abrió.")
        _repintar_tarjeta_del_proxy()
        return False, texto, motivo
    if not resp.get("ok"):
        with _candado_vinculacion:
            _vinculaciones_en_curso.pop(state, None)
        pedir("POST", "/v1/auth/vincular/cancelar", {"state": state}, plazo=4.0)
        if resp.get("soltada"):
            # Si se pidió cancelar mientras se abría, la PC también cierra su espera.
            node_manager.enviar_al_nodo(nodo.node_id, {"type": "oauth_cancelar", "payload": {"state": state}})
            motivo, texto = "cancelada", "Cancelada: no se ha vinculado nada."
        else:
            motivo = str(resp.get("motivo"))
            if motivo not in ("puerto_ocupado", "puerto_reservado", "sin_escritorio", "navegador"):
                motivo = "otro"
            texto = _texto_de_la_pc(motivo, nombre, resp.get("error"))
        _apuntar_ultima({"ok": False, "codigo": motivo, "cuenta": "", "motivo": texto}, nombre)
        print(f"\n💻 [Atlas Sentinel] 🔑 «{nombre}» no pudo abrir la vinculación de Google {huella} ({motivo}).")
        _repintar_tarjeta_del_proxy()
        return False, texto, motivo

    try:
        plazo = float(resp.get("plazo_seg") or PLAZO_VINCULACION_EN_LA_PC_SEG)
    except (TypeError, ValueError):
        plazo = float(PLAZO_VINCULACION_EN_LA_PC_SEG)
    plazo = min(600.0, max(30.0, plazo))
    with _candado_vinculacion:
        v = _vinculaciones_en_curso.get(state)
        if v is not None:
            v["caduca_en"] = time.time() + plazo + _MARGEN_DEL_PLAZO_SEG
    _armar_vencimiento(plazo + _MARGEN_DEL_PLAZO_SEG, state, pedir)
    print(f"\n💻 [Atlas Sentinel] 🔑 Vinculación de Google {huella} abierta en «{nombre}» ({int(plazo // 60)} min).")
    _repintar_tarjeta_del_proxy()
    return True, (f"Te abrí la página de Google en tu PC «{nombre}»: elige ahí la cuenta y acepta los permisos "
                  f"(tienes {max(1, int(plazo // 60))} min). Si no la ves, mira detrás de las otras ventanas."), "abierta"


def al_recibir_oauth_codigo(nodo, mensaje: dict, pedir=None) -> Optional[threading.Thread]:
    """Procesa `oauth_codigo` de una PC: la vuelta de Google ({state, code} o {state, error}).

    Desde el bucle del túnel solo mira y aparta; el canje va en un hilo (devuelto). No toca
    vinculaciones ajenas.
    """
    payload = mensaje.get("payload") if isinstance(mensaje.get("payload"), dict) else {}
    state, code, error = payload.get("state"), payload.get("code"), payload.get("error")
    state = state if isinstance(state, str) and 0 < len(state) <= 256 else ""
    code = code if isinstance(code, str) and 0 < len(code) <= 4096 else None
    error = (re.sub(r"[^a-z_]", "", error.lower())[:40] or "desconocido") if isinstance(error, str) and error else None
    if not state:
        print(f"\n💻 [Atlas Sentinel] ⚠️ '{getattr(nodo, 'name', '')}' mandó una vuelta de Google sin state: se ignora.")
        return None
    ajena = False
    with _candado_vinculacion:
        hecho = _vinculaciones_acabadas.get(state)
        v = _vinculaciones_en_curso.get(state) if hecho is None else None
        if v is not None:
            if v["node_id"] != getattr(nodo, "node_id", None):
                ajena, v = True, None
            elif v.get("canjeando"):
                return None
            else:
                v["canjeando"] = True
    if hecho is not None:
        _acusar_a_la_pc(nodo.node_id, state, hecho)
        return None
    if v is None:
        print(f"\n💻 [Atlas Sentinel] 🔑 Vuelta de Google {_huella(state)} de '{getattr(nodo, 'name', '')}' que no está "
              f"en curso{' aquí (es de otro equipo)' if ajena else ''}: se le dice que la pida de nuevo.")
        _acusar_a_la_pc(nodo.node_id, state, {
            "ok": False, "cuenta": "",
            "motivo": "Esta vinculación ya no está en curso (caducó, se pidió otra o Atlas se reinició): pídela de nuevo."})
        return None
    hilo = threading.Thread(target=_canjear_y_contar, args=(state, code, error or (None if code else "sin_codigo"),
                                                            pedir), name="atlas-vincular-google", daemon=True)
    hilo.start()
    return hilo


def _buscar_resultado_perdido(state: str, pedir) -> Optional[Dict[str, Any]]:
    """Si la respuesta del canje se perdió, el proxy la tiene apuntada por su huella (GET /v1/auth/vincular)."""
    st, r = pedir("GET", "/v1/auth/vincular", plazo=5.0)
    if st != 200 or not isinstance(r, dict):
        return None
    huella = _huella(state)
    return next((f for f in reversed(r.get("ultimas") or []) if isinstance(f, dict) and f.get("huella") == huella),
                None)


def _resultado_limpio(r: Dict[str, Any]) -> Dict[str, Any]:
    """Lo que se guarda y se cuenta de un canje: sin nada de Google más que el correo."""
    vivas = r.get("vivas")
    return {"ok": bool(r.get("ok")), "codigo": str(r.get("codigo") or "")[:40],
            "cuenta": str(r.get("cuenta") or "")[:254], "motivo": str(r.get("motivo") or "")[:300],
            "activa": bool(r.get("activa")), "vivas": vivas if isinstance(vivas, int) else None}


def _canjear_y_contar(state: str, code: Optional[str], error: Optional[str], pedir) -> None:
    """Canjea el `code` en el proxy y reparte el resultado; tarda hasta ~45 s."""
    from core import servicios
    pedir = pedir or servicios.al_proxy
    with _candado_vinculacion:
        v = dict(_vinculaciones_en_curso.get(state) or {})
    if not v:
        return
    cuerpo = {"state": state, "destino": v["node_id"]}
    if code:
        cuerpo["code"] = code
    else:
        cuerpo["error"] = error or "sin_codigo"
    try:
        st, r = pedir("POST", "/v1/auth/vincular/canjear", cuerpo, plazo=_PLAZO_DEL_CANJE_SEG)
    except Exception as e:
        st, r = 0, {"error": type(e).__name__}
    r = r if isinstance(r, dict) else {}
    if st == 0:
        r = _buscar_resultado_perdido(state, pedir) or {
            "ok": False, "codigo": "sin_respuesta",
            "motivo": "El proxy no contestó al canje: mira en Ajustes → Proxy de Antigravity si la cuenta quedó vinculada."}
    elif st != 200:
        r = {"ok": False, "codigo": str(r.get("codigo") or "proxy"),
             "motivo": str(r.get("motivo") or r.get("error") or f"El proxy no hizo el canje (HTTP {st}).")}
    _cerrar_vinculacion(state, _resultado_limpio(r), v)


def _apuntar_ultima(resultado: Dict[str, Any], equipo: str) -> None:
    with _candado_vinculacion:
        _ultima_vinculacion.clear()
        _ultima_vinculacion.update(resultado, equipo=equipo, t=time.time())


def _acusar_a_la_pc(node_id: str, state: str, resultado: Dict[str, Any]) -> bool:
    """Envía `oauth_resultado` a la PC, que pinta la página final y olvida el estado."""
    ok = bool(resultado.get("ok"))
    return node_manager.enviar_al_nodo(node_id, {"type": "oauth_resultado", "payload": {
        "state": state, "ok": ok, "cuenta": resultado.get("cuenta") or "",
        "error": "" if ok else (resultado.get("motivo") or "No se pudo vincular la cuenta."),
    }})


def _cerrar_vinculacion(state: str, resultado: Dict[str, Any], v: Dict[str, Any], acusar: bool = True,
                        contar: bool = True) -> None:
    """Cierra una vinculación terminada: la quita de las en curso, la anota, avisa a la PC y repinta
    la tarjeta.

    Con `contar`, avisa a quien la pidió (tarjeta o canal).
    """
    with _candado_vinculacion:
        _vinculaciones_en_curso.pop(state, None)
        _vinculaciones_acabadas[state] = dict(resultado)
        while len(_vinculaciones_acabadas) > 10:
            _vinculaciones_acabadas.popitem(last=False)
    _apuntar_ultima(resultado, v.get("equipo") or "")
    if acusar:
        _acusar_a_la_pc(v.get("node_id") or "", state, resultado)
    print(f"\n💻 [Atlas Sentinel] 🔑 Vinculación de Google {v.get('huella') or _huella(state)} en "
          f"«{v.get('equipo') or ''}»: {resultado.get('codigo') or ('vinculada' if resultado.get('ok') else 'falló')}"
          f"{' (' + resultado['cuenta'] + ')' if resultado.get('cuenta') else ''}.")
    origen = v.get("origen")
    desde_la_tarjeta = contar and not isinstance(origen, dict)
    _repintar_tarjeta_del_proxy(_texto_del_resultado(resultado) if desde_la_tarjeta else "",
                                "success" if resultado.get("ok") else "error")
    if contar and isinstance(origen, dict):
        _contar_por_su_canal(origen, resultado, v.get("equipo") or "")


def _texto_del_resultado(resultado: Dict[str, Any]) -> str:
    if resultado.get("ok"):
        return f"{resultado.get('cuenta') or 'La cuenta'}: {resultado.get('motivo') or 'vinculada.'}"
    return resultado.get("motivo") or "No se pudo vincular la cuenta."


def texto_fijo_de_la_vinculacion(resultado: Dict[str, Any]) -> str:
    """Texto fijo con el resultado de una vinculación, para cuando Atlas no puede contarlo."""
    if not resultado.get("ok"):
        return "Aviso del sistema: " + _texto_del_resultado(resultado)
    return f"Aviso del sistema: la cuenta {resultado.get('cuenta')} quedó vinculada."


def _armar_vencimiento(segundos: float, state: str, pedir=None, final: bool = False) -> None:
    """Arma el temporizador de `_vencer_vinculacion`; las pruebas lo sustituyen para no esperar."""
    vence = threading.Timer(max(0.0, segundos), _vencer_vinculacion, args=(state, pedir, final))
    vence.daemon = True
    vence.start()


def _vencer_vinculacion(state: str, pedir=None, final: bool = False) -> None:
    """Vence una vinculación si la PC no da noticias; con la PC conectada no hace nada.

    La primera vez solo espera: la PC puede reenviar el permiso al reconectar. La segunda
    (`final`) la da por caducada.
    """
    with _candado_vinculacion:
        v = _vinculaciones_en_curso.get(state)
        if v is None or v.get("canjeando"):
            return
        resto = float(v.get("caduca_proxy") or 0) - time.time()
        if not final and resto > 1:
            v["caduca_en"] = v["caduca_proxy"]
            _armar_vencimiento(resto, state, pedir, True)
            return
        v["canjeando"] = True
        v = dict(v)
    print(f"\n💻 [Atlas Sentinel] 🔑 La vinculación de Google {v.get('huella') or _huella(state)} caducó sin noticias "
          f"de «{v.get('equipo') or ''}».")
    from core import servicios
    pedir = pedir or servicios.al_proxy
    pedir("POST", "/v1/auth/vincular/cancelar", {"state": state}, plazo=4.0)
    node_manager.enviar_al_nodo(v["node_id"], {"type": "oauth_cancelar", "payload": {"state": state}})
    _cerrar_vinculacion(state, {"ok": False, "codigo": "plazo_agotado", "cuenta": "", "activa": False, "vivas": None,
                                "motivo": "No llegó a tiempo la vuelta de Google desde tu PC: no se ha vinculado "
                                          "nada. Pídelo otra vez."},
                        v, acusar=False)


def cancelar_vinculacion_google(pedir=None) -> str:
    """Cancela la vinculación que espera a Google (el proxy la olvida; la PC recibe
    `oauth_cancelar`). Devuelve el texto para el usuario.

    No la cuenta a la conversación: quien cancela ya lo sabe.
    """
    with _candado_vinculacion:
        pendientes = [(s, dict(v)) for s, v in _vinculaciones_en_curso.items() if not v.get("canjeando")]
        for s, _ in pendientes:
            _vinculaciones_en_curso[s]["canjeando"] = True
    if not pendientes:
        return "No hay ninguna vinculación esperando a Google."
    from core import servicios
    pedir = pedir or servicios.al_proxy
    for s, v in pendientes:
        pedir("POST", "/v1/auth/vincular/cancelar", {"state": s}, plazo=4.0)
        node_manager.enviar_al_nodo(v["node_id"], {"type": "oauth_cancelar", "payload": {"state": s}})
        _cerrar_vinculacion(s, {"ok": False, "codigo": "cancelada", "cuenta": "", "activa": False, "vivas": None,
                                "motivo": "Cancelada: no se ha vinculado nada."}, v, acusar=False, contar=False)
    return "Cancelada: no se ha vinculado nada."


def estado_de_la_vinculacion() -> Dict[str, Any]:
    """Estado de la vinculación para la tarjeta del proxy: {"puede", "motivo", "texto", "equipo",
    "ofrecer_sentinel", "en_curso", "ultima"}.

    Nunca incluye state, code ni URL, y no consulta al proxy.
    """
    nodo, motivo, texto = equipo_para_vincular()
    ahora = time.time()
    with _candado_vinculacion:
        en_curso = max(_vinculaciones_en_curso.values(), key=lambda v: v["desde"], default=None)
        en_curso = dict(en_curso) if en_curso else None
        ultima = dict(_ultima_vinculacion) if _ultima_vinculacion else None
    if ultima and ahora - float(ultima.get("t") or 0) > _ULTIMA_VINCULACION_SEG:
        ultima = None
    return {
        "puede": nodo is not None, "motivo": motivo, "texto": texto,
        "equipo": _nombre_de_equipo(nodo) if nodo is not None else "",
        "ofrecer_sentinel": motivo in ("sin_pc", "apagada", "sentinel_viejo"),
        "en_curso": ({"equipo": en_curso["equipo"], "caduca_en": en_curso["caduca_en"],
                      "canjeando": bool(en_curso.get("canjeando"))} if en_curso else None),
        "ultima": ({k: ultima.get(k) for k in ("ok", "cuenta", "motivo", "equipo", "t")} if ultima else None),
    }


def _repintar_tarjeta_del_proxy(aviso: str = "", tipo: str = "info") -> None:
    """Repinta la tarjeta del proxy en todos los paneles, consultándolo por HTTP. Con `aviso`,
    muestra ese texto; sin paneles no hace nada.
    """
    gui = _gui_activa()
    if gui is None or not hasattr(gui, "update_proxy_view"):
        return

    def _pintar():
        if aviso and hasattr(gui, "_aviso_del_proxy"):
            gui._aviso_del_proxy(aviso, tipo)
        gui.update_proxy_view()

    try:
        from core import web_server
        web_server._en_el_carril_del_proxy("PROXY_VINCULACION", _pintar)
    except Exception as e:
        print(f"\n💻 [Atlas Sentinel] ⚠️ No se pudo repintar la tarjeta del proxy: {type(e).__name__}")


def _atlas_puede_pensar(resultado: Dict[str, Any]) -> bool:
    """Si Atlas puede pensar tras una vinculación: sí con una cuenta recién vinculada; si no, lo
    decide el diagnóstico del proxy, y solo con Antigravity.
    """
    if resultado.get("ok"):
        return True
    try:
        from core import servicios
        if "conversational" not in servicios.roles_de_antigravity():
            return True
        return servicios.diagnostico_del_proxy()["motivo"] == "ok"
    except Exception:
        return False


def _contar_por_su_canal(origen: dict, resultado: Dict[str, Any], equipo: str) -> None:
    """Avisa del resultado por el canal por donde se pidió.

    Si Atlas puede pensar, lo cuenta con un evento del sistema. Si no (sin cuentas vivas), sale
    un texto fijo, sin voz.
    """
    if _atlas_puede_pensar(resultado):
        if resultado.get("ok"):
            que = (f"la cuenta {resultado.get('cuenta')} quedó vinculada "
                   + ("y ya es la activa: con ella piensas desde ahora." if resultado.get("activa") else
                      "de reserva: la activa sigue siendo la de antes (se cambia en Ajustes → Proxy de Antigravity "
                      "con «Usar esta»)."))
        else:
            que = f"no se vinculó ninguna cuenta: {resultado.get('motivo') or 'sin motivo'}"
        texto = ("[EVENTO DEL SISTEMA: VINCULACIÓN DE GOOGLE]\n"
                 f"La vinculación de una cuenta de Google que pidió el usuario en su PC «{equipo}» terminó: {que}\n"
                 "Esto no lo escribió el usuario: es el sistema avisándote. Díselo con tus palabras y corto; no "
                 "le cuentes cómo funciona por dentro.")
        if _encolar_evento_del_sistema("vinculacion_google", texto,
                                       datos={"origen": dict(origen), "vinculacion": dict(resultado)}):
            return
    fijo = texto_fijo_de_la_vinculacion(resultado)
    if _mandar_texto_fijo(origen, fijo):
        _anotar_en_su_historial(fijo)


def _anotar_en_su_historial(aviso: str) -> bool:
    """Anota en el historial el aviso que el sistema dio sin Atlas, marcado como aviso del sistema.

    Se anota en el bucle del agente con `call_soon_threadsafe`, porque corre en el hilo del
    canje.
    """
    gui = _gui_activa()
    conv = getattr(getattr(gui, "agent", None), "loop", None)
    anotar = getattr(conv, "anotar_aviso_del_sistema", None)
    if anotar is None:
        return False
    bucle = getattr(gui, "agent_loop", None)
    try:
        if bucle is not None and bucle.is_running():
            bucle.call_soon_threadsafe(anotar, "[EVENTO DEL SISTEMA: VINCULACIÓN DE GOOGLE]", aviso)
        else:
            anotar("[EVENTO DEL SISTEMA: VINCULACIÓN DE GOOGLE]", aviso)
        return True
    except Exception as e:
        print(f"\n💻 [Atlas Sentinel] ⚠️ El aviso de la vinculación no quedó en el historial: {type(e).__name__}")
        return False


def _mandar_texto_fijo(origen: dict, texto: str) -> bool:
    """Manda un texto fijo del sistema por el canal de `origen`: el chat «Tú» de WhatsApp o el del
    panel.

    Nunca a un contacto: por WhatsApp, solo al chat propio (`self_chat`), si se conoce.
    """
    gui = _gui_activa()
    if origen.get("channel") == "whatsapp":
        chat = origen.get("chat_id")
        bridge = getattr(gui, "whatsapp_bridge", None)
        bucle = getattr(gui, "agent_loop", None)
        propio = (getattr(getattr(gui, "whatsapp", None), "estado", None) or {}).get("self_chat")
        if not (chat and bridge and bucle is not None and bucle.is_running()) or (propio and chat != propio):
            print("\n💻 [Atlas Sentinel] ⚠️ El resultado de la vinculación no pudo salir por WhatsApp.")
            return False
        try:
            asyncio.run_coroutine_threadsafe(bridge.send_text(chat, texto), bucle)
            return True
        except Exception as e:
            print(f"\n💻 [Atlas Sentinel] ⚠️ El resultado de la vinculación no salió por WhatsApp: {type(e).__name__}")
            return False
    try:
        from core.web_server import broadcast_chat_message
        broadcast_chat_message("system", texto)
        return True
    except Exception:
        return False


async def handle_sentinel_websocket(websocket: WebSocket):
    """Maneja el ciclo de vida del túnel WebSocket para un nodo Sentinel."""
    await websocket.accept()
    ip_cliente = _extraer_ip(websocket)

    # Limita los handshakes sin autenticar en curso por IP.
    # Sin el límite, una sola IP podría dejar cientos de sockets esperando el handshake.
    if _handshakes_en_curso.get(ip_cliente, 0) >= _MAX_HANDSHAKES_SIMULTANEOS:
        await _cerrar(websocket, 1008, "ERR_TOO_MANY_HANDSHAKES")
        return
    _handshakes_en_curso[ip_cliente] = _handshakes_en_curso.get(ip_cliente, 0) + 1
    try:
        # Autenticación inicial del Sentinel: handshake en los primeros segundos.
        try:
            raw_handshake = await asyncio.wait_for(websocket.receive_text(), timeout=_ESPERA_HANDSHAKE_SEG)
            datos = json.loads(raw_handshake)
            if not isinstance(datos, dict):
                raise ValueError("handshake no es un objeto")
        except Exception:
            _registrar_fallo_auth(ip_cliente)
            await _cerrar(websocket, 1008, "ERR_HANDSHAKE_TIMEOUT")
            return

        if datos.get("type") != "node_auth":
            _registrar_fallo_auth(ip_cliente)
            await _cerrar(websocket, 1008, "ERR_INVALID_HANDSHAKE")
            return

        node_id = str(datos.get("node_id", ""))[:64]
        token = str(datos.get("token", ""))[:256]
        specs = datos.get("specs", {}) or {}
        if not isinstance(specs, dict):
            specs = {}

        # Las credenciales van antes que el bloqueo por IP: un token de 256 bits no admite fuerza
        # bruta, y así un vecino de NAT no bloquea al Sentinel.
        nodo = node_manager.autenticar_conexion(node_id, token, ip_cliente)
        if not nodo:
            if node_manager.esta_revocado(node_id):
                # Un nodo revocado o expirado que insiste recibe `kill_node` y no cuenta
                # para el bloqueo por IP, que comparte con el nodo legítimo.
                await _cerrar(
                    websocket, 1008, "ERR_AUTH_REVOKED",
                    aviso={"type": "auth_error", "revoked": True, "message": "Este nodo fue revocado o expiró. Cierra este ejecutable."},
                    extra=[{"type": "kill_node"}],
                )
                return
            _registrar_fallo_auth(ip_cliente)
            if _ip_bloqueada(ip_cliente):
                await _cerrar(websocket, 1008, "ERR_RATE_LIMITED")
                return
            print(f"\n💻 [Atlas Sentinel] ⛔ Handshake rechazado desde {ip_cliente} (node_id={node_id[:18]!r})")
            await _cerrar(
                websocket, 1008, "ERR_AUTH_FAILED",
                aviso={"type": "auth_error", "message": "Credenciales de nodo inválidas o expiradas."},
            )
            return
    finally:
        restantes = _handshakes_en_curso.get(ip_cliente, 1) - 1
        if restantes <= 0:
            _handshakes_en_curso.pop(ip_cliente, None)
        else:
            _handshakes_en_curso[ip_cliente] = restantes

    _fallos_auth_por_ip.pop(ip_cliente, None)

    # Si había un socket anterior, su corte no se vio (ver `_SILENCIO_RECONEXION_SEG`); el log lo
    # indica.
    sustituye = getattr(nodo, "ws", None) is not None
    node_manager.registrar_conexion_activa(nodo, websocket, specs)
    rehecho = " · el túnel anterior se cortó sin avisar y este lo sustituye" if sustituye else ""
    print(f"\n💻 [Atlas Sentinel] 🟢 PC CONECTADA: '{nodo.name}' ({nodo.os_info}) desde {nodo.ip} [{nodo.tipo}]{rehecho}")
    if nodo.workspace_dir:
        print(f"   └─ Workspace remoto: {nodo.workspace_dir}")
    if specs.get("software"):
        print(f"   └─ Software detectado: {', '.join(str(s) for s in specs['software'])}")
    if _describir_navegador(specs.get("navegador")):
        print(f"   └─ {_describir_navegador(specs.get('navegador'))}")

    # `ttl_restante_seg` es el plazo que manda: el .exe lo adopta en vez de su propio contador, así
    # no importa que los relojes difieran.
    ttl_restante = None
    if nodo.tipo == "temporal" and nodo.expires_at:
        ttl_restante = max(0.0, nodo.expires_at - time.time())
    await websocket.send_text(json.dumps({
        "type": "auth_ok",
        "message": f"Conectado exitosamente con Atlas Madre ({nodo.name}).",
        "tipo": nodo.tipo,
        "expires_at": nodo.expires_at,
        "ttl_restante_seg": ttl_restante,
        "server_time": time.time(),
        # Apodo del equipo: la consola del .exe lo muestra en vez del nombre de red.
        # Los .exe anteriores lo ignoran.
        "apodo": getattr(nodo, "apodo", "") or "",
    }))

    try:
        from core.web_server import broadcast_js
        broadcast_js("if (typeof updateNodesList === 'function') updateNodesList();")
    except Exception:
        pass

    # Avisa también a Atlas de la conexión. Va después de `auth_ok` para que, si el evento
    # dispara una orden a la PC, el .exe ya esté escuchando.
    try:
        anunciar_pc_conectada(nodo, specs)
    except Exception as e:
        print(f"\n💻 [Atlas Sentinel] ⚠️ No pude anunciar la conexión de '{nodo.name}': {e}")

    try:
        preparar_su_escritorio(nodo)
    except Exception as e:
        print(f"   └─ No se pudo preparar el escritorio de '{nodo.name}': {e}")

    # Bucle de escucha del túnel.
    ping_servidor_pendiente = False
    try:
        while True:
            espera = _ESPERA_PONG_SEG if ping_servidor_pendiente else _SILENCIO_MAXIMO_SEG
            try:
                raw_msg = await asyncio.wait_for(websocket.receive_text(), timeout=espera)
            except asyncio.TimeoutError:
                if not ping_servidor_pendiente:
                    # Primero un ping; solo se corta si tampoco contesta.
                    ping_servidor_pendiente = True
                    try:
                        await websocket.send_text(json.dumps({"type": "ping", "timestamp": time.time()}))
                    except Exception:
                        break
                    continue
                print(
                    f"\n💻 [Atlas Sentinel] ⚠️ '{nodo.name}' lleva "
                    f"{int(_SILENCIO_MAXIMO_SEG + _ESPERA_PONG_SEG)}s sin señales y no contesta al ping; se da por caída."
                )
                await _cerrar(websocket, 1001, "ERR_NODE_SILENT")
                break

            ping_servidor_pendiente = False
            try:
                mensaje = json.loads(raw_msg)
            except Exception:
                continue
            if not isinstance(mensaje, dict):
                continue

            # Un nodo temporal cuyo TTL vence con la sesión abierta se desconecta aquí.
            # Los pings del Sentinel (cada 10 s) hacen que este chequeo se alcance pronto.
            if nodo.esta_expirado:
                await _cerrar(
                    websocket, 1008, "ERR_TTL_EXPIRED",
                    aviso={"type": "node_expired", "message": "El tiempo de vida (TTL) de este nodo temporal ha expirado."},
                )
                break

            msg_type = mensaje.get("type")
            nodo.last_ping = time.time()

            if msg_type == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "timestamp": time.time()}))

            elif msg_type == "pong":
                pass

            elif msg_type == "call_response":
                call_id = mensaje.get("call_id")
                payload = mensaje.get("payload", {})
                if call_id:
                    # Resuelve solo las llamadas de este equipo: con varios conectados,
                    # uno no puede contestar por otro.
                    node_manager.resolver_respuesta_remota(call_id, payload, nodo=nodo)

            elif msg_type == "terminal_output":
                # Salida en vivo en texto plano: se escapa aquí porque el panel no confía en líneas
                # que empiecen por «<span» o «<div».
                import html as _html
                texto = str(mensaje.get("text", ""))[:20000]
                # Con dos o más equipos en línea, se antepone el nombre del equipo
                # para no mezclar la salida de la consola.
                try:
                    if len(node_manager.obtener_nodos_online()) >= 2:
                        texto = f"[{_nombre_de_equipo(nodo)}] {texto}"
                except Exception:
                    pass
                texto = _html.escape(texto)
                try:
                    from core.web_server import broadcast_js
                    broadcast_js(f"appendLog({json.dumps(texto)});")
                except Exception:
                    pass

            elif msg_type == "cdp_frame":
                # Trama CDP para una sesión del relé: se entrega sin tocarla, porque puede pesar
                # varios MB; el relé la escribe a Playwright desde su bucle.
                sesion = str(mensaje.get("call_id") or "")
                relay = _relay_cdp() if sesion else None
                if relay is not None:
                    texto = mensaje.get("text", "")
                    try:
                        relay.entregar_trama(sesion, texto if isinstance(texto, str) else str(texto))
                    except Exception as e:
                        print(f"\n💻 [Atlas Sentinel] ⚠️ Trama CDP perdida (sesión {sesion[:8]}): {e}")

            elif msg_type == "cdp_closed":
                # El navegador de la PC cerró la sesión (o el usuario cerró la ventana):
                # Playwright debe enterarse por su propio socket.
                sesion = str(mensaje.get("call_id") or "")
                relay = _relay_cdp() if sesion else None
                if relay is not None:
                    try:
                        relay.sesion_cerrada(sesion, str(mensaje.get("text", "") or ""))
                    except Exception as e:
                        print(f"\n💻 [Atlas Sentinel] ⚠️ Cierre CDP no entregado (sesión {sesion[:8]}): {e}")

            elif msg_type == "oauth_codigo":
                # Vuelta de Google a la PC. El canje va en un hilo (ver `al_recibir_oauth_codigo`).
                # No se imprime el texto del error: podría llevar el code.
                try:
                    al_recibir_oauth_codigo(nodo, mensaje)
                except Exception as e:
                    print(f"\n💻 [Atlas Sentinel] ⚠️ No se pudo atender la vuelta de Google de '{nodo.name}': "
                          f"{type(e).__name__}")

    except (WebSocketDisconnect, ConnectionResetError, asyncio.CancelledError):
        pass
    except Exception as e:
        print(f"\n💻 [Atlas Sentinel] ⚠️ Error en el túnel de '{nodo.name}': {e}")
    finally:
        # Un socket sustituido por otro del mismo nodo no es una PC que se va:
        # la PC sigue en línea por el nuevo, y el log lo dice así.
        sustituido = getattr(nodo, "ws", None) is not None and nodo.ws is not websocket
        node_manager.registrar_desconexion(nodo, websocket)
        if sustituido:
            print(f"\n💻 [Atlas Sentinel] ↺ Túnel anterior de '{nodo.name}' cerrado: la PC sigue en línea por el nuevo.")
        else:
            _desconexiones_vistas[nodo.node_id] = time.time()
            print(f"\n💻 [Atlas Sentinel] ⚪ PC DESCONECTADA: '{nodo.name}'")
        # Al caer el túnel, Playwright corta sus sesiones CDP: el Sentinel ya cerró las suyas y no
        # llegarán respuestas.
        relay = _relay_cdp()
        if relay is not None:
            try:
                relay.nodo_desconectado(nodo.node_id)
            except Exception as e:
                print(f"\n💻 [Atlas Sentinel] ⚠️ No pude cerrar las sesiones CDP de '{nodo.name}': {e}")
        try:
            from core.web_server import broadcast_js
            broadcast_js("if (typeof updateNodesList === 'function') updateNodesList();")
        except Exception:
            pass
