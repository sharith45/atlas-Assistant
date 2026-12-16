# -*- coding: utf-8 -*-
"""Mantiene calientes las cachés del prompt que caducan.

Las renovaciones no reintentan ni provocan relevos.
"""
import logging
import threading
import time

logger = logging.getLogger("CacheDelPrompt")

# Un proveedor sin caché declarada no se renueva: no se sabe cómo cachea.
POLITICA_POR_DEFECTO = {"tipo": "desconocida", "renovar_cada_s": 0, "minimo_tokens": 0, "modelos": (),
                        "por_turnos": False}

# Roles calientes, con su ventana en segundos sin petición principal. Navegación y llamadas no
# están: cambian de prompt o nunca se enfrían.
VENTANA_POR_ROL = {"conversational": 15 * 60, "os_agent": 15 * 60}

# Máximo de renovaciones seguidas por clave; cada petición principal lo reinicia.
MAX_RENOVACIONES_POR_TANDA = 2

PASO_DEL_VIGIA_S = 10.0

# Un 503 de capacidad de Google suele pasar en segundos; la caché aguanta minutos: la pausa antes
# del segundo intento no la pone en riesgo.
PAUSA_ANTE_CAPACIDAD_S = 4.0

# Ciclos seguidos sin capacidad tras los que la clave se deja hasta su próximo turno.
TOPE_DE_CICLOS_SIN_CAPACIDAD = 2

# Cabecera que lleva cada renovación. El proxy de Antigravity la lee para no rotar
# cuentas ni relevar modelos por ella.
CABECERA_DE_RENOVACION = "X-Atlas-Renovacion"

#: Lo que lleva hecho el vigía en esta sesión. Lo enseña la Telemetría.
contador = {"renovaciones": 0, "fallidas": 0, "entrada": 0, "desde_cache": 0}

_entradas = {}
_en_curso = {}
_cerrojo = threading.Lock()
_vigia = None
_clientes = {}


def politica(proveedor: str) -> dict:
    """Devuelve la política de caché del proveedor, con valores por defecto.

    Usa .get: un proveedor sin "cache" debe seguir funcionando.
    """
    try:
        from core.models import PROVIDERS
        declarada = (PROVIDERS.get(proveedor) or {}).get("cache") or {}
    except Exception:
        declarada = {}
    return {**POLITICA_POR_DEFECTO, **declarada}


def _tokens_de_entrada(uso) -> int:
    if isinstance(uso, dict):
        return int(uso.get("prompt_tokens") or 0)
    return int(getattr(uso, "prompt_tokens", 0) or 0)


# Posiciones crecientes de corte en turnos dentro del texto de un mensaje de usuario (o su primer
# bloque de texto). El proxy repite este nombre.
CLAVE_DE_CORTES = "cortes_de_cache"

# Historial nuevo, en caracteres, a partir del cual se congela otro tramo.
TRAMO_MINIMO = 400


def cortes_del_historial(memoria) -> list:
    """Posiciones en compact_history de los tramos que ya no cambian; [] si no hay.

    Antigravity reaprovecha mensajes enteros: lo ya enviado no se toca. Si el compactador
    reescribe, se empieza de cero.
    """
    texto = getattr(memoria, "compact_history", "") or ""
    if not isinstance(texto, str):
        return []
    reescrituras = getattr(memoria, "reescrituras", 0)
    estado = getattr(memoria, "_tramos_de_cache", None)
    if (not isinstance(estado, dict) or estado.get("reescrituras") != reescrituras
            or (estado["tramos"] and estado["tramos"][-1][0] > len(texto))):
        estado = {"reescrituras": reescrituras, "tramos": []}
        try:
            memoria._tramos_de_cache = estado
        except Exception:
            return []
    tramos = estado["tramos"]           # [[dónde acaba, nivel], ...], creciente
    congelado = tramos[-1][0] if tramos else 0
    if len(texto) - congelado >= TRAMO_MINIMO:
        tramos.append([len(texto), 0])
        while len(tramos) >= 3 and tramos[-1][1] == tramos[-2][1]:
            fin, nivel = tramos[-1][0], tramos[-1][1] + 1
            del tramos[-2:]
            tramos.append([fin, nivel])
    return [t[0] for t in tramos]


def mensajes_para(proveedor: str, modelo: str, mensajes: list) -> list:
    """Mensajes en el formato del proveedor y modelo.

    CLAVE_DE_CORTES solo va a los proveedores con caché por turnos: a los demás una API estricta
    la rechazaría con 400. No modifica la lista recibida.
    """
    if not isinstance(mensajes, list) or not any(
            isinstance(m, dict) and CLAVE_DE_CORTES in m for m in mensajes):
        return mensajes
    pol = politica(proveedor)
    if pol.get("por_turnos") and (not pol["modelos"]
                                  or str(modelo or "").startswith(tuple(pol["modelos"]))):
        return mensajes
    return [({k: v for k, v in m.items() if k != CLAVE_DE_CORTES}
             if isinstance(m, dict) and CLAVE_DE_CORTES in m else m) for m in mensajes]


def anotar(rol: str, proveedor: str, modelo: str, kwargs: dict, uso, clave: str = None,
           modelo_real: str = None, relevo: bool = False, huella: str = "") -> bool:
    """Guarda la última petición principal de la clave para renovar su caché; devuelve si quedó.
    `kwargs` debe ser lo enviado tal cual. `clave` es el rol si no se indica. Cada anotación
    reinicia `renovadas`.
    """
    pol = politica(proveedor)
    ventana = VENTANA_POR_ROL.get(rol)
    if not ventana or not pol["renovar_cada_s"]:
        return False
    if pol["modelos"] and not str(modelo or "").startswith(tuple(pol["modelos"])):
        return False
    if _tokens_de_entrada(uso) < int(pol["minimo_tokens"] or 0):
        return False
    peticion = {k: v for k, v in kwargs.items() if k not in ("stream", "stream_options")}
    peticion["max_tokens"] = 1
    ahora = time.time()
    with _cerrojo:
        _entradas[clave or rol] = {"rol": rol, "proveedor": proveedor, "modelo": modelo,
                                   "peticion": peticion, "cada_s": float(pol["renovar_cada_s"]),
                                   "ventana_s": float(ventana), "ultima_real": ahora, "ultima": ahora,
                                   "renovadas": 0,
                                   # Modelo de reserva que contestó (tras un relevo) y la huella de
                                   # su petición, para renovar.
                                   "modelo_real": str(modelo_real or "") if relevo else "",
                                   "huella": str(huella or "") if relevo else ""}
    _arrancar_vigia()
    return True


def olvidar(clave: str) -> None:
    """Deja de renovar esa caché (misión terminada, modelo cambiado...)."""
    with _cerrojo:
        _entradas.pop(clave, None)


def empieza(clave: str) -> None:
    """Marca una petición real en curso para esa clave; el vigía no la duplica.

    `ConversationalLoop.run_step` la marca entera. Usa un contador: turno y petición pueden
    solaparse.
    """
    with _cerrojo:
        _en_curso[clave] = _en_curso.get(clave, 0) + 1


def termina(clave: str) -> None:
    with _cerrojo:
        quedan = _en_curso.get(clave, 0) - 1
        if quedan > 0:
            _en_curso[clave] = quedan
        else:
            _en_curso.pop(clave, None)


def _modelo_del_rol(rol: str) -> str:
    from core.config import get_model_for_role
    return get_model_for_role(rol)


def pendientes(ahora: float) -> list:
    """Devuelve las claves a renovar ahora.

    Descarta roles fuera de ventana, con MAX_RENOVACIONES_POR_TANDA agotado o con modelo
    cambiado. Con una petición real en curso, espera.
    """
    toca = []
    with _cerrojo:
        for clave, e in list(_entradas.items()):
            if (ahora - e["ultima_real"] > e["ventana_s"]
                    or e.get("renovadas", 0) >= MAX_RENOVACIONES_POR_TANDA):
                _entradas.pop(clave, None)
                continue
            if ahora - e["ultima"] >= e["cada_s"] and not _en_curso.get(clave):
                toca.append((clave, e["rol"], e["modelo"]))
    listas = []
    for clave, rol, modelo in toca:
        try:
            cambiado = _modelo_del_rol(rol) != modelo
        except Exception:
            cambiado = False
        if cambiado:
            olvidar(clave)
        else:
            listas.append(clave)
    return listas


def _cliente(proveedor: str):
    """Cliente propio por proveedor, sin reintentos. Se rehace si cambian clave o dirección en
    Ajustes: con la antigua fallaría hasta reiniciar Atlas.
    """
    from core.config import get_api_key_for_provider, get_base_url_for_provider
    llave = (proveedor, get_api_key_for_provider(proveedor), get_base_url_for_provider(proveedor))
    if llave not in _clientes:
        from openai import OpenAI
        _clientes.clear()
        _clientes[llave] = OpenAI(api_key=llave[1], base_url=llave[2], max_retries=0, timeout=120.0)
    return _clientes[llave]


def renovar(clave: str) -> bool:
    """Reenvía la última petición principal de la clave con 1 token. Si falla, para hasta la próxima
    petición real; un 503 de capacidad se deja al ciclo siguiente, hasta
    `TOPE_DE_CICLOS_SIN_CAPACIDAD` seguidos.
    """
    with _cerrojo:
        e = _entradas.get(clave)
        if e is None:
            return False
        # Se vuelve a mirar antes de salir: el usuario pudo empezar un turno tras elegir la clave.
        if _en_curso.get(clave):
            return False
        e["ultima"] = time.time()
        # Cuenta también las fallidas; un ciclo sin capacidad la devuelve (`_renovacion_fallida`).
        e["renovadas"] = e.get("renovadas", 0) + 1
        proveedor, peticion = e["proveedor"], dict(e["peticion"])
        real, huella = e.get("modelo_real") or "", e.get("huella") or ""
    try:
        from core import relevo_de_modelo
        if relevo_de_modelo.esta_tocado(proveedor):
            olvidar(clave)
            return False
    except Exception:
        pass
    cabeceras = {CABECERA_DE_RENOVACION: "1"}
    if real:
        # Tras un relevo la caché es del modelo que contestó. No renueva si daría el mismo cuerpo
        # (`client.RenovacionDistinta`) ni si ese modelo no tiene cuota.
        if not huella or _sin_cuota_sabida(real):
            olvidar(clave)
            _decir_una_vez(("sin_cuota" if huella else "sin_huella", real),
                           f"[Caché] {clave}: contestó {real} de reserva y "
                           + ("está apuntado sin cuota" if huella else "no se sabe si saldría igual")
                           + ": no se renueva.")
            return False
        peticion["model"] = real
        cabeceras["X-Atlas-Huella"] = huella
    try:
        respuesta = _cliente(proveedor).chat.completions.create(**peticion, extra_headers=cabeceras)
    except Exception as err:
        capacidad, motivo = _motivo_del_fallo(err)
        if capacidad and _sigue_libre_tras_la_pausa(clave, e):
            try:
                respuesta = _cliente(proveedor).chat.completions.create(**peticion, extra_headers=cabeceras)
                err = None
            except Exception as otro:
                err = otro
                capacidad, motivo = _motivo_del_fallo(otro)
        if err is not None:
            return _renovacion_fallida(clave, e, err, capacidad, motivo, real)
    with _cerrojo:
        e["fallos_seguidos"] = 0
    uso = getattr(respuesta, "usage", None)
    from core.api_client import tokens_en_cache
    contador["renovaciones"] += 1
    contador["entrada"] += _tokens_de_entrada(uso)
    contador["desde_cache"] += tokens_en_cache(uso)
    try:
        from utils.logger import linea_de_tokens
        linea = linea_de_tokens({"prompt_tokens": _tokens_de_entrada(uso),
                                 "prompt_cache_hit_tokens": tokens_en_cache(uso),
                                 "completion_tokens": int(getattr(uso, "completion_tokens", 0) or 0)})
    except Exception:
        linea = ""
    _decir(f"[Caché] {clave} renovada por debajo · {linea}")
    return True


def _motivo_del_fallo(err) -> tuple:
    """Devuelve (capacidad, motivo en palabras) de una renovación fallida. `capacidad` solo si el
    proxy (`proxy_server._sin_capacidad_de_google`) marca el 503 de falta de capacidad; la cuota
    y el resto, no.
    """
    cuerpo = getattr(err, "body", None)
    if isinstance(cuerpo, dict):
        if cuerpo.get("capacidad") is True and getattr(err, "status_code", None) == 503:
            return True, "Google sin capacidad ahora"
        texto = str(cuerpo.get("motivo") or cuerpo.get("message") or "")
    else:
        texto = str(err)
    texto = " ".join(texto.split())
    if len(texto) > 120:
        texto = texto[:117] + "..."
    return False, texto or type(err).__name__


def _sigue_libre_tras_la_pausa(clave: str, entrada: dict) -> bool:
    """Espera la pausa y dice si se puede repetir: la misma entrada y ningún turno en curso."""
    time.sleep(PAUSA_ANTE_CAPACIDAD_S)
    with _cerrojo:
        return _entradas.get(clave) is entrada and not _en_curso.get(clave)


def _renovacion_fallida(clave: str, entrada: dict, err, capacidad: bool, motivo: str, real: str) -> bool:
    """Decide qué se hace con la clave tras una renovación fallida y lo cuenta; devuelve False."""
    if not capacidad:
        olvidar(clave)
        if real and "no saldría igual" in str(err):
            _decir_una_vez(("distinta", real), f"[Caché] {clave}: la renovación con {real} no saldría igual que la "
                                               f"petición del turno: no se renueva.")
            return False
        contador["fallidas"] += 1
        _decir(f"[Caché] {clave}: no se pudo renovar ({motivo}); se deja hasta su próximo turno.")
        return False
    contador["fallidas"] += 1
    with _cerrojo:
        if _entradas.get(clave) is not entrada:
            return False
        seguidos = entrada["fallos_seguidos"] = entrada.get("fallos_seguidos", 0) + 1
        if seguidos < TOPE_DE_CICLOS_SIN_CAPACIDAD:
            # Un ciclo sin capacidad no gasta renovación de la tanda: la siguiente sigue a tiempo.
            entrada["renovadas"] = max(0, entrada.get("renovadas", 0) - 1)
        else:
            _entradas.pop(clave, None)
    if seguidos < TOPE_DE_CICLOS_SIN_CAPACIDAD:
        _decir(f"[Caché] {clave}: Google sin capacidad ahora; se reintenta en el próximo ciclo.")
    else:
        _decir(f"[Caché] {clave}: Google sigue sin capacidad tras {seguidos} ciclos; se deja hasta su próximo turno.")
    return False


_DICHOS_UNA_VEZ = set()


def _decir_una_vez(clave, texto: str) -> None:
    """Muestra el texto una sola vez por proceso, en vez de en cada turno."""
    if clave not in _DICHOS_UNA_VEZ:
        _DICHOS_UNA_VEZ.add(clave)
        _decir(texto)


def _sin_cuota_sabida(modelo: str) -> bool:
    """Indica si el proxy de este proceso sabe que ese modelo no tiene cuota en ninguna cuenta. Si
    no lo sabe, devuelve False.
    """
    try:
        from modulos.antigravity_bridge import client as _cli
        return bool(getattr(_cli, "se_sabe_sin_cuota", lambda m: False)(modelo))
    except Exception:
        return False


def _decir(texto: str) -> None:
    """Muestra el texto solo con los logs técnicos activados (como la línea [Tokens])."""
    try:
        from core.registro import logs_tecnicos
        if logs_tecnicos():
            print(texto)
    except Exception:
        pass


def _vigilar() -> None:
    while True:
        time.sleep(PASO_DEL_VIGIA_S)
        try:
            for clave in pendientes(time.time()):
                renovar(clave)
        except Exception as err:
            logger.debug(f"[Caché] el vigía siguió tras un fallo: {err}")


def _arrancar_vigia() -> None:
    """Arranca un único hilo daemon por proceso, y solo si hay algo que renovar.

    El hilo es síncrono a propósito: el bucle principal atiende chat, misiones y audio. Como es
    daemon, `os._exit` no espera por él.
    """
    global _vigia
    with _cerrojo:
        if _vigia is not None and _vigia.is_alive():
            return
        _vigia = threading.Thread(target=_vigilar, name="atlas-cache-del-prompt", daemon=True)
        _vigia.start()
