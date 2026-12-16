# -*- coding: utf-8 -*-
"""Procesos que Atlas necesita vivos; se reponen si se caen.

Nunca se levanta un segundo proceso de algo vivo: `comprobar()` va antes de
`levantar()`.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

INTERVALO_SEG = 30.0

# Espera tras un fallo; se dobla hasta el tope.
# Evita reintentar cada pocos segundos un servicio que no puede arrancar.
ESPERA_INICIAL_SEG = 30.0
ESPERA_MAXIMA_SEG = 300.0

# Fallos seguidos tras los que se deja de insistir: después solo se mira de tanto en tanto.
FALLOS_PARA_RENDIRSE = 5
ESPERA_RENDIDO_SEG = 900.0


@dataclass
class Servicio:
    clave: str
    nombre: str
    comprobar: Callable[[], bool]
    levantar: Callable[[], Tuple[bool, str]]
    porque_no_toca: Callable[[], str] = lambda: ""
    # Estado interno del supervisor.
    fallos: int = field(default=0, init=False)
    proximo_intento: float = field(default=0.0, init=False)
    ultimo_motivo: str = field(default="", init=False)
    dicho: str = field(default="", init=False)


# Servicios

def _proxy_hace_falta() -> bool:
    """Indica si algún modelo configurado pasa por el puente local de Antigravity.

    Los roles salen de `core.config._VALID_ROLES`: un rol desconocido caería al modelo
    global.
    """
    return any(":8088" in base for _, _, _, base in _modelo_de_cada_rol())


def _modelo_de_cada_rol():
    """Devuelve (rol, modelo, proveedor, base_url) de cada rol con modelo; `None` es el
    global.

    Los roles salen de `core.config._VALID_ROLES`; el modelo, de `get_model_for_role`.
    """
    try:
        from core.config import (_VALID_ROLES, get_base_url_for_provider,
                                 get_model_for_role, get_provider_for_model)
    except Exception:
        return
    for rol in (None, *sorted(_VALID_ROLES)):
        try:
            modelo = get_model_for_role(rol)
            if not modelo:
                continue
            proveedor = get_provider_for_model(modelo)
            yield rol, modelo, proveedor, (get_base_url_for_provider(proveedor) or "")
        except Exception:
            continue


def roles_de_antigravity() -> List[str]:
    """Devuelve los roles, sin el global, cuyo modelo va por Antigravity, local o remoto."""
    return [rol for rol, _, proveedor, _ in _modelo_de_cada_rol() if rol and proveedor == "antigravity"]


def url_del_proxy(ruta: str = "") -> str:
    """Devuelve la URL del proxy de Antigravity para `ruta`, p. ej. «/v1/models».

    Usa `get_base_url_for_provider("antigravity")`, como los clientes; respeta
    `ANTIGRAVITY_BASE_URL`.
    """
    try:
        from core.config import get_base_url_for_provider
        base = (get_base_url_for_provider("antigravity") or "").strip().rstrip("/")
    except Exception:
        base = ""
    base = base or "http://127.0.0.1:8088/v1"
    if base.endswith("/v1"):
        base = base[:-3]
    return base + ruta


def _proxy_vivo() -> bool:
    try:
        import requests
        r = requests.get(url_del_proxy("/v1/models"), timeout=1.0)
        return r.status_code == 200
    except Exception:
        return False


def _proxy_levantar() -> Tuple[bool, str]:
    try:
        from modulos.antigravity_bridge.proxy_server import asegurar_proxy_activo
    except Exception as e:
        return False, f"no se pudo importar el proxy: {e}"
    try:
        return (True, "") if asegurar_proxy_activo() else (False, "no abrió su puerto")
    except Exception as e:
        return False, str(e)


def _proxy_no_toca() -> str:
    return "" if _proxy_hace_falta() else "ningún modelo configurado lo usa"


def _al_motor(ruta: str, plazo: float, post: bool = False) -> Optional[dict]:
    """Hace una petición al motor de WhatsApp. Devuelve su JSON como dict, o None si no
    hubo respuesta.

    No lanza excepciones. La petición real está en `motor_llamadas.peticion_al_motor`.
    """
    try:
        from modulos.whatsapp.motor_llamadas import peticion_al_motor
        # Un JSON que no es objeto llega como {}; aquí se vuelve None.
        return peticion_al_motor(ruta, plazo, post=post) or None
    except Exception:
        return None


def _cable_caido(foto: Optional[dict]) -> bool:
    """¿El proceso está en pie pero sin conexión con WhatsApp?

    Sin `conectado` (binario viejo) se da por sano. Con `vinculado` falso no hay conexión
    que reponer.
    """
    if not foto:
        return False
    return foto.get("conectado") is False and foto.get("vinculado") is True


def _whatsapp_vivo() -> bool:
    """¿Hay motor de WhatsApp y con conexión?

    Usa `/estado`: `/salud` contesta aunque el websocket con WhatsApp esté muerto, y
    solo `/estado` trae `conectado`.
    """
    foto = _al_motor("/estado", plazo=1.5)
    if foto is None:
        return False                    # ni el proceso contesta
    return not _cable_caido(foto)


def _whatsapp_levantar() -> Tuple[bool, str]:
    # Con el motor vivo sin conexión no se lanza otro sobre `meow.db`: se pide
    # `POST /reconectar`. No `router.reconectar()`: pisa `quedarse_desconectado`.
    foto = _al_motor("/estado", plazo=1.5)
    if _cable_caido(foto):
        respuesta = _al_motor("/reconectar", plazo=15.0, post=True)
        if respuesta and respuesta.get("ok"):
            porque = "el cable con WhatsApp está caído; se pidió /reconectar"
        else:
            detalle = (respuesta or {}).get("error") or "no contestó"
            porque = f"el motor no pudo reconectar ({detalle})"
        # Devuelve False aunque la petición vaya bien: lo confirma `comprobar()`.
        # Con True, `/reconectar` se repetiría sin freno y podría bloquear la cuenta.
        return False, porque

    try:
        from modulos.whatsapp.motor_llamadas import asegurar_servidor_en_marcha
    except Exception as e:
        return False, f"no se pudo importar el motor: {e}"
    try:
        return asegurar_servidor_en_marcha()
    except Exception as e:
        return False, str(e)


def _whatsapp_no_toca() -> str:
    """Motivos legítimos para dejar WhatsApp apagado.

    Si el usuario pulsó «Desconectar», eso pesa más que cualquier automatismo y el
    supervisor no lo vuelve a levantar.
    """
    try:
        from modulos.whatsapp import configuracion as wa_config
        if wa_config.quedarse_desconectado():
            return "el usuario lo desconectó a mano"
    except Exception:
        pass
    try:
        from core.instancia import puede_con_whatsapp
        se_puede, porque = puede_con_whatsapp()
        if not se_puede:
            return porque or "otra Atlas tiene el mando de WhatsApp"
    except Exception:
        pass
    try:
        from modulos.whatsapp.motor_llamadas import URL_DEL_MOTOR
        if not URL_DEL_MOTOR:
            return "no hay ATLAS_WHATSAPP_URL en el .env"
    except Exception:
        pass
    return ""


# Ejecutable de la PC: se comprueba y se repone como un servicio.
# Si el VPS cambia de dirección, el .exe sigue llamando a la antigua.


def _sentinel_al_dia() -> bool:
    try:
        from core import sentinel_builder
        return sentinel_builder.esta_al_dia()
    except Exception:
        return True      # ante la duda, no compilar nada


def _sentinel_poner_al_dia() -> Tuple[bool, str]:
    from core import sentinel_builder
    return sentinel_builder.poner_al_dia()


def _sentinel_no_toca() -> str:
    try:
        from core import sentinel_builder
        return sentinel_builder.porque_no_toca()
    except Exception:
        return ""


# Comprobar no toca la red: lee la última síntesis de `core.voice`.
# Levantar repite la prueba de verdad; si sale, todo vuelve solo.

# Segundos sin voz antes de avisar. Un 403 no se arregla solo.
# Debe ser menor que la quinta prueba del supervisor (510-540 s).
SEGUNDOS_SIN_VOZ_RECHAZADA = 60.0
SEGUNDOS_SIN_VOZ = 480.0

_VOZ_CONTADA = "voz_sin_salir.json"


def _voz_contada() -> Optional[str]:
    """Versión de edge-tts ya notificada a Atlas, o None si no hay ninguna."""
    try:
        from core.paths import dato
        with open(dato(_VOZ_CONTADA), "r", encoding="utf-8") as f:
            return str((json.load(f) or {}).get("edge_tts") or "")
    except Exception:
        return None


def _apuntar_voz_contada(version: Optional[str]) -> None:
    """Guarda la versión notificada a Atlas; None la borra."""
    try:
        from core.paths import dato, escribir_entero
        ruta = dato(_VOZ_CONTADA)
        if version is not None:
            escribir_entero(ruta, json.dumps({"edge_tts": version, "cuando": time.time()}))
        elif os.path.isfile(ruta):
            os.remove(ruta)
    except Exception:
        pass


def _voz_sale() -> bool:
    # No importa `core.voice`: sin uso en este arranque no hay nada que mirar.
    # Se comprueba ante un fallo sin aclarar, para separar lo puntual de lo real.
    voz = sys.modules.get("core.voice")
    por_comprobar = getattr(voz, "voz_por_comprobar", None)
    if por_comprobar is not None and por_comprobar():
        return False
    if _voz_contada() is None:
        return True
    ha_salido = getattr(voz, "la_voz_ha_salido", None)
    if ha_salido is not None and ha_salido():
        _apuntar_voz_contada(None)
        return True
    # Si ya se avisó de que no sale y nadie la ha usado en este arranque, se prueba:
    # el reinicio pudo arreglarla.
    return False


def _voz_probar() -> Tuple[bool, str]:
    """Vuelve a probar la voz y, si sigue sin salir, avisa a Atlas una sola vez."""
    from core import voice
    from core.bucles import correr
    from modulos.whatsapp.llamadas_voz import VozParaLlamada
    # `calentar` sintetiza un «Hola» sin reproducirlo y sin lanzar excepciones.
    # Una librería que falta no se ve ahí: lo mira `disponible()`.
    de_las_notas = VozParaLlamada()
    puede, motivo = de_las_notas.disponible()
    if puede:
        correr(de_las_notas.calentar())
    else:
        voice.anotar_sintesis(RuntimeError(motivo))
    if voice.la_voz_ha_salido():
        _apuntar_voz_contada(None)
        return True, ""
    fallo = voice.voz_caida()
    if fallo is None:
        return False, "falló ahora mismo; se vuelve a probar"
    lleva = time.time() - fallo["desde"]
    version = str(getattr(getattr(voice, "edge_tts", None), "__version__", "") or "")
    if (lleva >= (SEGUNDOS_SIN_VOZ_RECHAZADA if fallo["rechazada"] else SEGUNDOS_SIN_VOZ)
            and _voz_contada() != version and _contar_que_no_hay_voz(fallo, version)):
        _apuntar_voz_contada(version)
    return False, fallo["motivo"]


def _contar_que_no_hay_voz(fallo: dict, cargada: str) -> bool:
    """Evento de «no hay voz» para Atlas; False si aún no hay a quién avisar.

    `cargada` es la versión de edge-tts cargada en este proceso, que puede no ser la
    instalada.
    """
    if fallo["rechazada"]:
        # Con Atlas en marcha, la instalada puede no servir si falló el pip de este arranque.
        # Reiniciar lo reintenta, sin asegurarlo.
        no_sirve, basta_reiniciar, por_que = False, False, ""
        try:
            from importlib.metadata import version
            from core.instalador import _leer_marca, versiones_incompatibles
            no_sirve = "edge-tts" in versiones_incompatibles()
            basta_reiniciar = not no_sirve and version("edge-tts") != cargada
            if no_sirve:
                por_que = " ".join(str((_leer_marca().get("pasos") or {}).get("versiones") or "sin detalle").split())[:300]
        except Exception:
            pass
        arreglo = ("Lo arregla reiniciarte: se arranca con la versión que sirve." if basta_reiniciar else
                   f"Al arrancar no se pudo poner la versión que sirve ({por_que}). Reiniciarte solo lo vuelve a "
                   "intentar: si tras reiniciar sigue igual, hay que arreglar eso en el servidor." if no_sirve else
                   "La versión de edge-tts es la que pide el programa, así que reiniciarte no lo arregla: hay que "
                   "probar una más nueva y subirla en requirements.txt y en core/instalador.py (trabajo de código).")
    else:
        arreglo = ("No vuelve sola: hay que instalar lo que falta en el servidor." if "falta " in fallo["motivo"]
                   else "Puede volver sola.")
    texto = (
        "[EVENTO DEL SISTEMA: TU VOZ NO ESTÁ SALIENDO]\n"
        f"{fallo['motivo']}. Se acaba de probar otra vez y sigue igual.\n"
        "Mientras siga así, lo que etiquetes `voz` le llega escrito, en una llamada no se te oye y en el panel "
        "tampoco. El sistema la sigue probando solo.\n"
        f"{arreglo}\n"
        "Esto no lo escribió el usuario: es el sistema avisándote. Cuéntaselo una vez, en una o dos frases y con tus "
        "palabras: que tu voz no está saliendo, que mientras tanto le escribes y, si hace falta que haga algo él, "
        "qué. Si ya se lo dijiste en los mensajes de antes, no se lo repitas: dile solo lo que falte. No le prometas "
        "audios mientras «Por dónde te habla ahora» diga que tu voz no está saliendo; cuando deje de decirlo, volvió.")
    try:
        from core.tunnel_server import _encolar_evento_del_sistema, atlas_puede_oir
        # Sin poder pensar, la puerta lo callaría y quedaría anotado para esta versión:
        # False, y se repite cuando vuelva.
        if not atlas_puede_oir():
            return False
        # Va por WhatsApp; sin WhatsApp vinculado, va al panel (lo resuelve
        # `ConversationalLoop._origen_del_evento`).
        return bool(_encolar_evento_del_sistema("voz_sin_salir", texto, datos={"origen": {"channel": "whatsapp"}}))
    except Exception:
        return False


def servicios() -> List[Servicio]:
    return [
        Servicio("proxy_antigravity", "el proxy de Antigravity",
                 _proxy_vivo, _proxy_levantar, _proxy_no_toca),
        Servicio("motor_whatsapp", "el motor de WhatsApp",
                 _whatsapp_vivo, _whatsapp_levantar, _whatsapp_no_toca),
        Servicio("sentinel_al_dia", "el ejecutable de la PC",
                 _sentinel_al_dia, _sentinel_poner_al_dia, _sentinel_no_toca),
        Servicio("voz", "la voz de Atlas", _voz_sale, _voz_probar),
    ]


# Supervisor

_SERVICIOS: List[Servicio] = []
_HILO: Optional[threading.Thread] = None
_PARAR = threading.Event()


def _atender(s: Servicio, avisar: Callable[[str], None], primera_vez: bool) -> None:
    ahora = time.time()
    if ahora < s.proximo_intento:
        return

    motivo = ""
    try:
        motivo = s.porque_no_toca() or ""
    except Exception:
        motivo = ""
    if motivo:
        # Avisa una vez por motivo, no en cada vuelta.
        if s.dicho != motivo:
            avisar(f"[servicios] {s.nombre}: apagado porque {motivo}.")
            s.dicho = motivo
        s.proximo_intento = ahora + ESPERA_RENDIDO_SEG
        return
    s.dicho = ""

    try:
        if s.comprobar():
            # `> 1` y no `!= 0`: un arranque normal deja fallos=1, y «de vuelta» justo después
            # de «en marcha» sobra.
            if s.fallos > 1:
                avisar(f"[servicios] {s.nombre}: de vuelta.")
            s.fallos = 0
            s.ultimo_motivo = ""
            return
    except Exception:
        pass  # comprobar nunca debe tumbar al supervisor

    if not primera_vez:
        avisar(f"[servicios] {s.nombre} no responde; levantándolo…")
    try:
        ok, porque = s.levantar()
    except Exception as e:
        ok, porque = False, str(e)

    # «Levantado» no es «vivo»: eso lo dice `comprobar()`. Solo él borra `fallos`; si no, un
    # servicio que muere solo se relanzaría sin fin.
    s.fallos += 1
    if ok:
        s.ultimo_motivo = ""
        avisar(f"[servicios] {s.nombre}: en marcha.")
    else:
        s.ultimo_motivo = porque or "sin detalle"

    if s.fallos >= FALLOS_PARA_RENDIRSE:
        s.proximo_intento = ahora + ESPERA_RENDIDO_SEG
        que_pasa = ("se levanta y se vuelve a caer" if ok
                    else f"no arranca ({s.ultimo_motivo})")
        avisar(f"[servicios] {s.nombre} {que_pasa}. "
               f"Se deja de insistir; se volverá a mirar en "
               f"{ESPERA_RENDIDO_SEG / 60:.0f} min.")
    else:
        espera = min(ESPERA_INICIAL_SEG * (2 ** (s.fallos - 1)), ESPERA_MAXIMA_SEG)
        s.proximo_intento = ahora + espera
        if not ok:
            avisar(f"[servicios] {s.nombre} no arrancó ({s.ultimo_motivo}); "
                   f"se reintenta en {espera:.0f} s.")


def arrancar_todo(avisar: Callable[[str], None] = print) -> None:
    """Levanta los servicios que falten y deja un supervisor vigilándolos.

    Se llama una vez, después del instalador. Bloquea solo mientras cada servicio abre su puerto;
    cada uno se protege solo.
    """
    global _SERVICIOS, _HILO
    if _HILO is not None and _HILO.is_alive():
        return
    _PARAR.clear()
    _SERVICIOS = servicios()
    for s in _SERVICIOS:
        try:
            _atender(s, avisar, primera_vez=True)
        except Exception as e:
            avisar(f"[servicios] {s.nombre}: no se pudo atender ({e}); se sigue.")

    _HILO = threading.Thread(target=_bucle, args=(avisar,), daemon=True,
                             name="atlas-supervisor-servicios")
    _HILO.start()


def _bucle(avisar: Callable[[str], None]) -> None:
    while not _PARAR.wait(INTERVALO_SEG):
        for s in _SERVICIOS:
            try:
                _atender(s, avisar, primera_vez=False)
            except Exception:
                pass  # el supervisor no se muere nunca


def parar_supervisor() -> None:
    _PARAR.set()


def _estado_de(s: Servicio) -> dict:
    """Estado de un servicio. `vivo` lo dice `comprobar()`, aunque haya motivo para no levantarlo:
    el proxy solo deja de reponerse, no se apaga.

    `apagado_porque` dice por qué no se repone.
    """
    try:
        motivo = s.porque_no_toca() or ""
    except Exception:
        motivo = ""
    try:
        vivo = bool(s.comprobar())
    except Exception:
        vivo = False
    return {
        "clave": s.clave, "nombre": s.nombre, "vivo": vivo,
        "apagado_porque": motivo, "fallos": s.fallos,
        "ultimo_motivo": s.ultimo_motivo,
    }


def estado() -> List[dict]:
    """Cómo está cada servicio, para el panel o para diagnóstico."""
    return [_estado_de(s) for s in (_SERVICIOS or servicios())]


def estado_del_proxy() -> dict:
    """Estado del proxy de Antigravity, sin mirar WhatsApp ni la voz.

    Usa el supervisor en marcha si lo hay; si no, uno nuevo, sin fallos.
    """
    s = next((x for x in _SERVICIOS if x.clave == "proxy_antigravity"), None) \
        or next(x for x in servicios() if x.clave == "proxy_antigravity")
    return _estado_de(s)


# `al_proxy` bloquea hasta ~8 s con el proxy caído: desde asyncio, usar asyncio.to_thread.

def al_proxy(metodo: str, ruta: str, cuerpo: Optional[dict] = None, plazo: float = 5.0):
    """Petición al proxy de Antigravity: (estado HTTP, JSON como dict); (0, {"error"}) si no
    contesta. URL: `url_del_proxy`.

    Usa HTTP, no `oauth_auth`: el proxy puede ser otro proceso. No llamar desde asyncio.
    """
    import requests
    try:
        if metodo == "GET":
            r = requests.get(url_del_proxy(ruta), timeout=plazo)
        else:
            r = requests.post(url_del_proxy(ruta), json=cuerpo or {}, timeout=plazo)
    except Exception as e:
        return 0, {"error": f"no contesta ({type(e).__name__})"}
    try:
        datos = r.json()
    except ValueError:
        datos = {}
    return r.status_code, (datos if isinstance(datos, dict) else {})


# Campos de cada cuenta que recibe Ajustes. No incluye tokens ni el proyecto.
_CAMPOS_DE_CUENTA_DEL_PROXY = ("id", "email", "activa", "deshabilitada", "motivo_deshabilitada",
                               "deshabilitada_desde", "se_puede_quitar", "porque_no_se_quita", "ultima_viva",
                               "sin_capacidad", "por_verificar", "por_verificar_desde", "motivo_verificacion",
                               "url_verificacion", "sin_cuota_hasta", "sin_cuota_por_modelo")


def _url_de_verificacion(url) -> Optional[str]:
    """Dirección de Google para verificar la cuenta, o None si no es https de Google. La pestaña
    nueva nunca abre una web ajena ni `javascript:`.
    """
    import urllib.parse
    try:
        sitio = urllib.parse.urlparse(str(url or ""))
    except ValueError:
        return None
    host = (sitio.hostname or "").lower()
    if sitio.scheme == "https" and (host == "google.com" or host.endswith(".google.com")):
        return str(url)[:2000]
    return None


def _cuota_ya_renovada(reinicio, leida_hace_s, ahora: float) -> bool:
    """Indica si Google renovó la cuota tras leerla; la lectura ya no vale.

    `reinicio` (resetTime, ISO UTC) ya pasado al leer no cuenta: los relojes no coinciden.
    Tampoco uno que no se entiende.
    """
    from datetime import datetime
    if not reinicio:
        return False
    try:
        vuelve = datetime.fromisoformat(str(reinicio).strip().replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return False
    leida_en = ahora - float(leida_hace_s) if isinstance(leida_hace_s, (int, float)) else None
    return vuelve <= ahora and (leida_en is None or vuelve > leida_en)


# La cuota es por modelo (`quotaInfo` de Google), no total de la cuenta. Solo cambia lo que se
# muestra, no qué se pide ni con qué cuenta.

# Pasado este tiempo sin turnos no se muestra quién contesta:
# no se sabe qué contestaría ahora.
_CONTESTA_CADUCA_SEG = 3 * 3600.0
_NIVELES_LEGIBLES = {"low": "bajo", "medium": "medio", "high": "alto", "xhigh": "máximo"}


def _nombre_de_modelo(backend, de_google="") -> str:
    """Nombre visible del modelo: el de Google o, si no lo da, el del backend legible.
    («gemini-4-hydrogen-high» → «Gemini 4 Hydrogen (alto)»).
    """
    if str(de_google or "").strip():
        return str(de_google).strip()[:80]
    partes = [p for p in str(backend or "").split("-") if p]
    nivel = _NIVELES_LEGIBLES.get(partes[-1]) if len(partes) > 1 else None
    if nivel:
        partes = partes[:-1]
    palabras = [p.capitalize() if p.isalpha() and p != "tiered" else p for p in partes]
    nombre = " ".join(palabras) or str(backend or "")
    return (f"{nombre} ({nivel})" if nivel else nombre)[:80]


def _fraccion_o_nada(valor) -> Optional[float]:
    return float(valor) if isinstance(valor, (int, float)) and not isinstance(valor, bool) else None


def _modelos_de_la_cuenta(cuota_modelos: dict, cadena: list, leida_hace_s, ahora: float) -> tuple:
    """Modelos de la cuenta: los de la cadena en orden, luego los que lista Google.
    Lo renovado tras leer queda sin dato; un modelo de la cadena no listado, con `listado` False.
    """
    def fila(nombre, m):
        m = m if isinstance(m, dict) else {}
        renovada = _cuota_ya_renovada(m.get("reinicio"), leida_hace_s, ahora)
        return {"modelo": str(nombre)[:80], "nombre": _nombre_de_modelo(nombre, m.get("nombre")),
                "fraccion": None if renovada else _fraccion_o_nada(m.get("fraccion")),
                "reinicio": m.get("reinicio") if isinstance(m.get("reinicio"), str) else None,
                "renovada": renovada, "listado": nombre in cuota_modelos}
    de_cadena = [fila(n, cuota_modelos.get(n)) for n in cadena]
    otros = [fila(n, m) for n, m in sorted(cuota_modelos.items()) if n not in cadena]
    return de_cadena, otros


def _iso_utc(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(epoch)))


def _con_lo_apuntado(modelos: list, marcas: list, ahora: float) -> None:
    """Aplica a cada modelo lo que dicen los 429 de Google: sin cuota (0) y `sin_cuota_hasta` (ISO,
    hora de Google). La marca de cuenta entera («*») vale para todos.
    """
    por_modelo = {str(s["modelo"]): float(s["hasta"]) for s in marcas or [] if float(s["hasta"]) > ahora}
    toda = por_modelo.get("*", 0.0)
    for m in modelos or []:
        hasta = max(por_modelo.get(m["modelo"], 0.0), toda)
        if hasta:
            m.update(fraccion=0.0, renovada=False, reinicio=_iso_utc(hasta), sin_cuota_hasta=_iso_utc(hasta))


def _resumen_de_modelos(modelos: list) -> dict:
    """Resume los modelos: «3 de 5 con cuota» y la media de los que tienen dato, no de la cuenta."""
    sabidas = [m["fraccion"] for m in modelos if m.get("fraccion") is not None]
    return {"total": len(modelos), "con_cuota": sum(1 for f in sabidas if f > 0),
            "sin_dato": len(modelos) - len(sabidas), "media": (sum(sabidas) / len(sabidas)) if sabidas else None}


def _segundos_de_iso(iso) -> Optional[float]:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(iso).strip().replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _quien_contesta_ahora(contesta, cadena: list, modelos_activa: list, ahora: float) -> Optional[dict]:
    """Modelo que contesta ahora, o None si no se sabe o ya no vale.

    Caduca tras `_CONTESTA_CADUCA_SEG` sin turnos, si cambia el elegido o, si contestó uno de
    reserva, cuando Google renueva el elegido.
    """
    if not isinstance(contesta, dict) or not contesta.get("modelo"):
        return None
    hace = _fraccion_o_nada(contesta.get("hace_s"))
    if hace is None or hace > _CONTESTA_CADUCA_SEG:
        return None
    modelo = str(contesta["modelo"])[:80]
    relevo = bool(contesta.get("relevo"))
    elegido = cadena[0] if cadena else str(contesta.get("elegido") or modelo)[:80]
    if (relevo and str(contesta.get("elegido") or "") != elegido) or (not relevo and modelo != elegido):
        return None
    por_modelo = {m["modelo"]: m for m in modelos_activa or []}
    suyo, del_elegido = por_modelo.get(modelo) or {}, por_modelo.get(elegido) or {}
    if relevo:
        vuelve = _segundos_de_iso(del_elegido.get("reinicio"))
        if vuelve is not None and ahora - hace < vuelve <= ahora:
            return None
    return {"modelo": modelo, "nombre": suyo.get("nombre") or _nombre_de_modelo(modelo),
            "elegido": elegido, "nombre_elegido": del_elegido.get("nombre") or _nombre_de_modelo(elegido),
            "relevo": relevo, "por": str(contesta.get("por") or "") if relevo else "", "hace_s": hace,
            "fraccion": suyo.get("fraccion"), "reinicio": suyo.get("reinicio"),
            "elegido_fraccion": del_elegido.get("fraccion"), "elegido_reinicio": del_elegido.get("reinicio")}


def _cuando_vuelve_al_elegido(por: str) -> str:
    """Devuelve cómo vuelve Atlas al elegido según por qué no contesta.

    Sin cuota, se prueba cada 15 min con un mensaje real (`client._sin_cuota_sabida`). Sin
    capacidad, se salta: lo prueba la comprobación de fondo.
    """
    if por == "cuota":
        return "Atlas volverá al elegido en cuanto tenga cuota; lo comprueba cada 15 min."
    if por == "capacidad":
        return "Atlas vuelve a él en cuanto Google le haga hueco."
    return "En cada mensaje se vuelve a probar primero el elegido."


def _por_ciento(fraccion: float) -> str:
    """Porcentaje: «un 42 %»; menos de medio punto, «menos del 1 %». El 0 es solo de Google."""
    p = float(fraccion) * 100
    return "menos del 1 %" if 0 < p < 0.5 else f"un {round(p)} %"


def diagnostico_del_proxy(leer: str = "nada", forzar: bool = False, pedir: Optional[Callable] = None,
                          nombres: Optional[dict] = None) -> dict:
    """Estado del proxy: `motivo` es «no_se_usa», «caido», «sin_datos», «sin_cuentas»,
    «deshabilitadas», «sin_cuota» (vuelve en `sin_cuota_hasta`, ISO UTC) u «ok».

    `leer` «nada» no pregunta a Google.
    """
    import urllib.parse
    from core import config as _config
    pedir = pedir or al_proxy
    nombres = nombres or {}
    roles = roles_de_antigravity()
    url = url_del_proxy("/v1")
    remoto = urllib.parse.urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1")
    estado = {"se_usa": bool(roles), "usado_por": [nombres.get(r, r) for r in roles], "url": url,
              "remoto": remoto, "vivo": False, "fallos": 0, "ultimo_motivo": "", "activa": None,
              "cuentas": [], "principal": "gemini", "le_queda": None, "que_pasa": [],
              "pildora": {"texto": "", "nivel": "info"},
              "motivo": "no_se_usa", "deshabilitadas": 0, "sin_cuota_hasta": None, "ninguna_puede": "",
              # Modelos que se piden con cada cuenta y quién contesta ahora.
              "cadena": [], "contesta": None, "usables": 0}
    dice = estado["que_pasa"]

    def linea(texto, nivel="info", hora=None):
        dice.append({"texto": texto, "nivel": nivel, "hora": hora})

    def pildora(texto, nivel):
        estado["pildora"] = {"texto": texto, "nivel": nivel}

    # Si no se usa, no se pregunta ni al proxy ni a Google.
    if not roles:
        pildora("No se usa", "info")
        linea("No se usa: ningún agente tiene un modelo de Antigravity. Se elige en «Agentes y Proveedores».")
        linea("Las imágenes sí pueden salir por las cuentas de Google vinculadas, sin pasar por el proxy.")
        return estado

    linea("En uso por: " + ", ".join(estado["usado_por"]) + ".", "ok")
    if remoto:
        linea(f"Usa un proxy en otra máquina: {url}. Atlas no lo levanta ni lo repone.")
    sup = estado_del_proxy()
    estado.update(vivo=sup["vivo"], fallos=sup["fallos"], ultimo_motivo=sup["ultimo_motivo"])
    if not sup["vivo"]:
        estado["motivo"] = "caido"
        pildora("No responde", "warn")
        detalle = f": {sup['ultimo_motivo']}" if sup["ultimo_motivo"] else ""
        intentos = f" Lleva {sup['fallos']} intentos de levantarlo." if sup["fallos"] and not remoto else ""
        linea(f"El proxy no responde en {url}{detalle}.{intentos} Los agentes de arriba no pueden contestar.",
              "warn")
        return estado

    st, datos = pedir("GET", "/v1/auth/accounts", plazo=4.0)
    if st != 200:
        estado["motivo"] = "sin_datos"
        pildora("Sin datos", "warn")
        linea(f"El proxy responde, pero no da sus cuentas ({datos.get('error') or f'HTTP {st}'}).", "warn")
        return estado
    estado["activa"] = datos.get("activa")
    for fila in datos.get("cuentas") or []:
        if not isinstance(fila, dict) or not fila.get("id"):
            continue
        cuenta = {k: fila.get(k) for k in _CAMPOS_DE_CUENTA_DEL_PROXY}
        cuenta["activa"] = bool(cuenta["activa"])
        cuenta["deshabilitada"] = bool(cuenta["deshabilitada"])
        cuenta["por_verificar"] = bool(cuenta["por_verificar"]) and not cuenta["deshabilitada"]
        cuenta["url_verificacion"] = _url_de_verificacion(cuenta["url_verificacion"]) if cuenta["por_verificar"] else None
        for k in ("por_verificar_desde", "sin_cuota_hasta"):
            if not isinstance(cuenta[k], (int, float)) or isinstance(cuenta[k], bool):
                cuenta[k] = None
        # Hasta cuándo no tiene cuota cada modelo, según los 429 de Google.
        cuenta["sin_cuota_por_modelo"] = [
            {"modelo": str(s.get("modelo"))[:80], "hasta": float(s["hasta"]), "desde": _fraccion_o_nada(s.get("desde"))}
            for s in (cuenta.get("sin_cuota_por_modelo") if isinstance(cuenta.get("sin_cuota_por_modelo"), list) else [])
            if isinstance(s, dict) and s.get("modelo") and _fraccion_o_nada(s.get("hasta"))]
        cuenta["sin_capacidad"] = [
            {"modelo": str(s.get("modelo"))[:80], "desde": s.get("desde")}
            for s in (cuenta.get("sin_capacidad") if isinstance(cuenta.get("sin_capacidad"), list) else [])
            if isinstance(s, dict) and s.get("modelo") and isinstance(s.get("desde"), (int, float))]
        if "se_puede_quitar" not in fila:
            cuenta["se_puede_quitar"] = False
            cuenta["porque_no_se_quita"] = "Este proxy no sabe quitar cuentas (es de antes de PANEL1)."
        cuenta.update(cuota=None, cuota_motivo="", cuota_leida_hace_s=None,
                      modelos=None, otros_modelos=None, resumen_modelos=None)
        estado["cuentas"].append(cuenta)

    # La cuota sale de la caché del proxy. Con `leer` se pregunta antes a Google,
    # y eso es un POST: un GET solo lee la caché.
    preferido = _config.get_model_for_role("conversational") if "conversational" in roles else ""
    consulta = urllib.parse.urlencode({"leer": leer, "forzar": "1" if forzar else "0", "preferido": preferido})
    if leer == "nada":
        stc, cuota = pedir("GET", "/v1/auth/cuota?" + consulta, plazo=4.0)
    else:
        stc, cuota = pedir("POST", "/v1/auth/cuota?" + consulta, {},
                           plazo=60.0 * max(1, len(estado["cuentas"])))
    leidas = (cuota.get("cuentas") or {}) if stc == 200 else {}
    estado["principal"] = (cuota.get("principal") if stc == 200 else None) or "gemini"
    # La cadena de modelos solo viene de proxies que la dan; con uno más antiguo
    # se usan las familias.
    cadena = cuota.get("cadena") if stc == 200 else None
    estado["cadena"] = [str(m)[:80] for m in cadena if isinstance(m, str) and m][:12] if isinstance(cadena, list) else []
    ahora_cuota = time.time()
    for cuenta in estado["cuentas"]:
        q = leidas.get(cuenta["id"])
        if cuenta["deshabilitada"]:
            cuenta["cuota_motivo"] = "No se lee: Google la deshabilitó."
        elif stc == 404:
            cuenta["cuota_motivo"] = "Este proxy no da la cuota (es de antes de PANEL1)."
        elif stc != 200:
            cuenta["cuota_motivo"] = f"Sin leer ({cuota.get('error') or f'HTTP {stc}'})."
        elif not isinstance(q, dict):
            cuenta["cuota_motivo"] = ("Sin leer todavía." if cuenta["activa"]
                                      else "Sin leer: pulsa «Actualizar cuota».")
        else:
            cuenta["cuota_leida_hace_s"] = q.get("leida_hace_s")
            if q.get("ok"):
                cuenta["cuota"] = q.get("familias") or {}
                if estado["cadena"] and isinstance(q.get("modelos"), dict):
                    cuenta["modelos"], cuenta["otros_modelos"] = _modelos_de_la_cuenta(
                        q["modelos"], estado["cadena"], q.get("leida_hace_s"), ahora_cuota)
                    cuenta["resumen_modelos"] = _resumen_de_modelos(cuenta["modelos"])
            else:
                cuenta["cuota_motivo"] = f"Google no la dio: {q.get('motivo') or 'sin respuesta'}."
        if not cuenta["deshabilitada"] and estado["cadena"] and cuenta["sin_cuota_por_modelo"]:
            # Un 429 con hora vale más que una lectura vieja: se muestra «sin cuota hasta …» sin
            # pulsar «Actualizar». Una lectura con cuota lo quita.
            if cuenta["modelos"] is None:
                cuenta["modelos"], cuenta["otros_modelos"] = _modelos_de_la_cuenta(
                    {}, estado["cadena"], cuenta["cuota_leida_hace_s"], ahora_cuota)
                for m in cuenta["modelos"]:
                    m["listado"] = None  # Sin lectura no se sabe si Google lo lista (no es un no).
            _con_lo_apuntado(cuenta["modelos"], cuenta["sin_cuota_por_modelo"], ahora_cuota)
            _con_lo_apuntado(cuenta["otros_modelos"] or [], cuenta["sin_cuota_por_modelo"], ahora_cuota)
            cuenta["resumen_modelos"] = _resumen_de_modelos(cuenta["modelos"])
        # Lo renovado tras leerlo queda con `fraccion` None y `renovada`, nunca como 0.
        # No cuenta para «Sin cuota»; la hora de reinicio se conserva.
        for fam_c in (cuenta["cuota"] or {}).values():
            if isinstance(fam_c, dict) and _cuota_ya_renovada(fam_c.get("reinicio"), cuenta["cuota_leida_hace_s"],
                                                              time.time()):
                fam_c.update(fraccion=None, renovada=True)

    cuentas = estado["cuentas"]
    vivas = [c for c in cuentas if not c["deshabilitada"]]
    deshab = len(cuentas) - len(vivas)
    estado["deshabilitadas"] = deshab
    activa = next((c for c in cuentas if c["activa"]), None)

    def de_su_familia(c):
        """(familia, {fraccion, reinicio, modelo}) de la cuenta principal o, si no tiene, de la
        primera.
        """
        todas = c["cuota"] or {}
        nombre = estado["principal"] if estado["principal"] in todas else next(iter(todas), None)
        fam = todas.get(nombre) if nombre else None
        return (nombre, fam) if isinstance(fam, dict) else (None, None)

    familia_activa, fam = de_su_familia(activa) if activa is not None and not activa["deshabilitada"] else (None, None)
    if fam is not None:
        estado["le_queda"] = {"familia": familia_activa, "fraccion": fam.get("fraccion"),
                              "reinicio": fam.get("reinicio"), "modelo": fam.get("modelo")}

    # Vincular otra cuenta: abre Google en la PC del usuario con Atlas Sentinel.
    # «--login» es la otra vía, en una máquina con navegador.
    if not cuentas:
        estado["motivo"] = "sin_cuentas"
        pildora("Sin cuentas", "warn")
        linea("Sin cuentas vinculadas: el proxy no tiene con qué pedir. Vincula una con «Vincular cuenta de Google» "
              "(abre Google en tu PC con Atlas Sentinel), o en la máquina de Atlas con "
              "python modulos/antigravity_bridge/oauth_auth.py --login", "warn")
        return estado
    if not vivas:
        estado["motivo"] = "deshabilitadas"
        pildora("Sin cuentas vivas", "warn")
        linea(f"Google deshabilitó todas las cuentas vinculadas ({len(cuentas)}): vincula otra con «Vincular cuenta "
              f"de Google», o apela a Google.", "warn")
        return estado
    # Ninguna cuenta contesta y alguna está por verificar. El motivo va en `ninguna_puede`; con él,
    # Atlas contesta el texto fijo de «no puedo pensar».
    por_verificar = [c for c in vivas if c["por_verificar"]]
    ninguna = str(datos.get("ninguna_puede") or "").strip()[:600]
    if por_verificar and ninguna:
        estado["motivo"] = "ninguna_cuenta"
        estado["ninguna_puede"] = ninguna
        pildora("Ninguna puede contestar", "warn")
        linea(f"Ninguna cuenta puede contestar ahora: {ninguna}. Verifícala con «Verificar en Google» y luego pulsa "
              f"«Ya la verifiqué: probar ahora».", "warn")
        return estado
    estado["motivo"] = "ok"
    pildora("En uso", "ok")
    for c in por_verificar:
        linea(f"Google pide verificar {c['email'] or c['id']}: Atlas no la usa y sigue con otra hasta que la "
              f"verifiques («Verificar en Google» en su fila) y la pruebes.", "warn")
    # Cuentas usables: sin las deshabilitadas ni las que Google pide verificar; el proxy las salta.
    # Contarlas daría un «pasa a otra» sin destino.
    usables = [c for c in vivas if not c["por_verificar"]]
    estado["usables"] = len(usables)
    por_modelo = activa is not None and activa in usables and bool(activa.get("modelos"))
    contesta = None
    if por_modelo:
        contesta = _quien_contesta_ahora(datos.get("contesta"), estado["cadena"], activa["modelos"], time.time())
    estado["contesta"] = contesta
    del_elegido = activa["modelos"][0] if por_modelo else None
    if por_modelo and del_elegido.get("fraccion") is not None and not (contesta and contesta["relevo"]):
        # La cuota es de cada modelo, no de la familia. Si contesta uno de reserva,
        # lo dice su línea.
        if del_elegido["fraccion"] == 0:
            linea(f"A la activa no le queda cuota de {del_elegido['nombre']}, el modelo elegido"
                  + (": vuelve {hora}." if del_elegido["reinicio"] else "."), "warn", del_elegido["reinicio"])
        else:
            linea(f"A la activa le queda {_por_ciento(del_elegido['fraccion'])} de cuota de {del_elegido['nombre']}, "
                  f"el modelo elegido" + ("; se renueva {hora}." if del_elegido["reinicio"] else "."), "info",
                  del_elegido["reinicio"])
    elif not por_modelo:
        # Con un proxy antiguo, sin cuota por modelo, la línea usa la familia.
        le_queda = estado["le_queda"]
        if le_queda is not None and le_queda["fraccion"] is not None:
            nombre = {"gemini": "Gemini", "claude": "Claude", "gpt-oss": "GPT-OSS"}.get(le_queda["familia"],
                                                                                    le_queda["familia"])
            # Menos de medio punto no se muestra como «0 %»: el 0 es solo el de Google.
            # `{hora}` la pone el navegador, con «a las» o «el 2 dic a las».
            linea(f"A la activa le queda {_por_ciento(le_queda['fraccion'])} de cuota de {nombre}"
                  + (", se renueva {hora}." if le_queda["reinicio"] else "."), "info", le_queda["reinicio"])
    if contesta and contesta["relevo"]:
        # Quién contesta: sin códigos de Google; la hora, la del modelo elegido.
        if contesta["por"] == "cuota" or contesta.get("elegido_fraccion") == 0:
            porque = "está sin cuota" + (" hasta {hora}" if contesta.get("elegido_reinicio") else "")
        elif contesta["por"] == "capacidad":
            porque = "no tiene hueco en Google ahora mismo"
        else:
            porque = "no está disponible ahora"
        linea(f"El elegido, {contesta['nombre_elegido']}, {porque}; mientras tanto contesta {contesta['nombre']}. "
              + _cuando_vuelve_al_elegido("cuota" if "sin cuota" in porque else contesta["por"]), "warn",
              contesta.get("elegido_reinicio") if "{hora}" in porque else None)
    if deshab:
        linea(f"Google deshabilitó {deshab} cuenta{'s' if deshab > 1 else ''} (TOS): no se usa"
              f"{'n' if deshab > 1 else ''} y se puede{'n' if deshab > 1 else ''} quitar.", "warn")
    if activa is not None and activa["deshabilitada"]:
        linea("La activa está deshabilitada: la próxima petición pasará sola a la siguiente viva." if usables else
              "La activa está deshabilitada y no queda otra cuenta que se pueda usar.", "warn")
    if por_modelo:
        # Sin cuota solo si ningún modelo pedido tiene cuota en una cuenta usable.
        # Con el elegido a 0 pero otro con cuota, no es «sin cuota».
        filas = [m for c in usables for m in (c.get("modelos") or [])]
        sabidas = [m for m in filas if m.get("fraccion") is not None]
        if (all(c.get("modelos") for c in usables) and sabidas and len(sabidas) == len(filas)
                and all(m["fraccion"] == 0 for m in sabidas)):
            estado["motivo"] = "sin_cuota"
            pildora("Sin cuota", "warn")
            horas = sorted(m["reinicio"] for m in sabidas if m.get("reinicio"))
            estado["sin_cuota_hasta"] = horas[0] if horas else None
            linea("Ninguna cuenta que se pueda usar tiene cuota en ninguno de los modelos que usa Atlas"
                  + (": el primero vuelve {hora}." if horas else "."), "warn", horas[0] if horas else None)
        elif del_elegido is not None and del_elegido.get("fraccion") == 0:
            otra = [c for c in usables if c is not activa and (c.get("modelos") or [{}])[0].get("fraccion") != 0]
            if otra:
                linea(f"Al siguiente intento sin cuota, Atlas pasa sola a otra cuenta que puede pedir "
                      f"{del_elegido['nombre']}, o pulsa «Usar esta».", "info")
            elif not (contesta and contesta["relevo"]):
                linea(f"No hay otra cuenta que pueda pedir {del_elegido['nombre']}: mientras vuelve, Atlas contesta "
                      f"con los modelos de reserva.", "info")
        return estado
    # Con un proxy antiguo, «sin cuota» se calcula con las familias sobre las vivas.
    # La familia sola no dice si la reserva tiene cuota.
    fracciones = [de_su_familia(c)[1] for c in vivas]
    if fracciones and all(f is not None and f.get("fraccion") == 0 for f in fracciones):
        estado["motivo"] = "sin_cuota"
        pildora("Sin cuota", "warn")
        horas = sorted(f["reinicio"] for f in fracciones if f.get("reinicio"))
        estado["sin_cuota_hasta"] = horas[0] if horas else None
        linea("Todas las cuentas vivas, sin cuota" + (": la primera vuelve {hora}." if horas else "."), "warn",
              horas[0] if horas else None)
    elif estado["le_queda"] is not None and estado["le_queda"]["fraccion"] == 0:
        # Solo se dice «pasa sola a otra» si hay otra cuenta usable; las que Google
        # pide verificar no cuentan.
        linea("La activa se quedó sin cuota" + (" (vuelve {hora})" if estado["le_queda"]["reinicio"] else "")
              + (": al siguiente 429 pasa sola a otra viva, o pulsa «Usar esta»." if len(usables) >= 2
                 else " y no hay otra cuenta que se pueda usar."), "warn", estado["le_queda"]["reinicio"])
    return estado
