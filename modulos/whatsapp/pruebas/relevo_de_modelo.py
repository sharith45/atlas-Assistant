# -*- coding: utf-8 -*-
"""Comprueba el relevo de modelo: si un proveedor no da abasto, Atlas pasa a otro de los
configurados.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import sys
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
sys.path.insert(0, RAIZ)

bien = mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"        -> {detalle}")


from core import relevo_de_modelo as R  # noqa: E402

# Saturación frente a otros fallos
print("\n[1] SE DISTINGUE «NO PUEDO AHORA» DE LOS OTROS FALLOS")

for texto, esperado, porque in (
        ("Error code: 503 - This model is currently experiencing high demand.",
         True, "el caso real del 27/08"),
        ("429 RESOURCE_EXHAUSTED: quota exceeded", True, "sin cuota aqui, prueba alla"),
        ("502 Bad Gateway", True, "el proveedor no esta sirviendo"),
        ("Request timed out.", False, "puede ser TU conexion; cambiar de nube no arregla tu wifi"),
        ("Connection error.", False, "igual: es la red, no el proveedor"),
        ("401 - invalid api key", False, "una clave mala no se arregla cambiando de modelo"),
        ("400 - messages: invalid role", False, "el error es NUESTRO: lo mandamos mal")):
    comprobar(f"«{texto[:44]}»", R.es_saturacion(texto) is esperado, porque)


# Los suplentes salen de la configuración del usuario
print("\n[2] LOS SUPLENTES SON MODELOS QUE TU YA ELEGISTE")

import core.config as _config  # noqa: E402

# NVIDIA queda fuera del relevo, tenga o no clave. Las comprobaciones de NVIDIA
# se mantienen aquí: si alguien lo devuelve al relevo, esta prueba falla.

_cfg_orig = _config._load_agent_providers_config
_clave_orig = _config.get_api_key_for_provider


def fingir(config, con_clave=("google", "deepseek", "nvidia")):
    _config._load_agent_providers_config = lambda: config
    _config.get_api_key_for_provider = lambda p: ("k" if p in con_clave else "")


CONFIG = {
    "conversational": {"model": "gemini-flash-lite-latest"},
    "memory_cortex": {"model": "gemini-flash-lite-latest"},  # Mismo modelo que otros roles, a propósito.
    "os_agent": {"model": "deepseek-v4-pro"},
}
try:
    R.olvidar_todo()
    fingir(CONFIG)
    s = R.suplentes("gemini-flash-lite-latest")
    comprobar("si cae Google, los suplentes son los OTROS que tienes",
              [p for _, p in s] == ["deepseek"], str(s))
    comprobar("y el DeepSeek que sale es el que TU configuraste, no otro",
              ("deepseek-v4-pro", "deepseek") in s,
              "no se saca del catalogo de 128 un modelo que nadie eligio")
    comprobar("y al reves, si cae DeepSeek",
              [p for _, p in R.suplentes("deepseek-v4-pro")] == ["google"])
    # Se ofrece un solo suplente por proveedor: con varios roles en Google, no hace
    # falta reintentar contra el que ya no da abasto.
    comprobar("no se repite proveedor aunque se repita en varios roles",
              len({p for _, p in s}) == len(s), f"{len(s)} suplente(s)")

    # Un proveedor sin clave no es un suplente: sustituir un 503 por un 401 no arregla
    # nada.
    fingir(CONFIG, con_clave=("google",))
    comprobar("un proveedor sin clave no se ofrece",
              R.suplentes("gemini-flash-lite-latest") == [],
              "seria cambiar un 503 por un 401")

    # NVIDIA queda fuera, con clave y todo. Lo que queda es lo que el usuario tenga
    # configurado en otros proveedores.
    fingir(CONFIG)
    orden = [p for _, p in R.suplentes("gemini-flash-lite-latest",)]
    comprobar("NVIDIA no entra en el relevo, ni con clave puesta",
              "nvidia" not in orden,
              " -> ".join(orden) if orden else "(ninguno)")

    # Tampoco entra un proveedor con clave pero sin ningún rol asignado. Tener clave
    # no basta para ser suplente.
    sin_nvidia = {"conversational": {"model": "gemini-flash-lite-latest"},
                  "os_agent": {"model": "deepseek-v4-pro"}}
    fingir(sin_nvidia)
    s2 = R.suplentes("gemini-flash-lite-latest")
    comprobar("NVIDIA sigue fuera aunque tenga clave y ningun rol",
              not any(p == "nvidia" for _, p in s2), str(s2))
    # `MODELO_POR_DEFECTO` no debe tener entrada para NVIDIA: estaría excluido en
    # `suplentes()` y preparado a la vez.
    comprobar("y `MODELO_POR_DEFECTO` tampoco le guarda sitio",
              "nvidia" not in R.MODELO_POR_DEFECTO,
              "excluirlo en `suplentes()` y dejarle modelo aqui seria media decision")

    # Sin clave, un proveedor queda fuera aunque esté en la preferencia. NVIDIA sale por decisión:
    # si vuelve al relevo, las dos listas dejan de coincidir.
    fingir(sin_nvidia, con_clave=("google", "deepseek"))
    sin_su_clave = [p for _, p in R.suplentes("gemini-flash-lite-latest")]
    fingir(sin_nvidia)
    con_su_clave = [p for _, p in R.suplentes("gemini-flash-lite-latest")]
    comprobar("a NVIDIA lo deja fuera la decision, no la falta de clave",
              sin_su_clave == ["deepseek"] and con_su_clave == sin_su_clave,
              f"sin clave {sin_su_clave} · con clave {con_su_clave}")

    # Si no hay ningún suplente, no se inventa uno.
    fingir({"conversational": {"model": "gemini-flash-lite-latest"}},
           con_clave=("google",))
    comprobar("con un solo proveedor con clave, no hay relevo",
              R.suplente_para("gemini-flash-lite-latest") is None)
finally:
    _config._load_agent_providers_config = _cfg_orig
    _config.get_api_key_for_provider = _clave_orig
    R.olvidar_todo()


# Un proveedor tocado se recuerda un rato
print("\n[3] NO SE LE VUELVE A PREGUNTAR PARA QUE VUELVA A DECIR QUE NO")

fingir(CONFIG)
try:
    R.olvidar_todo()
    comprobar("de entrada nadie esta tocado",
              R.por_donde_empezar("gemini-flash-lite-latest") is None)
    R.apuntar_tocado("google")
    # Tras un 503, el turno siguiente va directo al suplente de `CONFIG` para el agente OS. Si no,
    # cada mensaje del pico repite el ciclo completo.
    comprobar("tras un 503, el turno siguiente va directo al suplente",
              R.por_donde_empezar("gemini-flash-lite-latest")
              == ("deepseek-v4-pro", "deepseek"),
              str(R.por_donde_empezar("gemini-flash-lite-latest")))
    comprobar("pero el proveedor sano no se toca",
              R.por_donde_empezar("deepseek-v4-pro") is None)

    # Un proveedor caído se avisa una vez por ráfaga, no una por llamada.
    # En un mismo turno hay varias llamadas: avisar en cada una sería ruido.
    R.olvidar_todo()
    comprobar("la primera vez que un proveedor cae, es noticia",
              R.apuntar_tocado("google") is True)
    comprobar("y las siguientes del mismo rato, no",
              R.apuntar_tocado("google") is False
              and R.apuntar_tocado("google") is False,
              "en un turno pasan por aqui el cortex, el conversacional...")
    comprobar("pero otro proveedor distinto si lo es",
              R.apuntar_tocado("nvidia") is True)

    # La penalización de un proveedor caído caduca sola: un pico dura minutos, y castigarlo mucho
    # después quita al usuario su elección.
    R.olvidar_todo()
    original = R.SEGUNDOS_TOCADO
    R.SEGUNDOS_TOCADO = 0.4
    R.apuntar_tocado("google")
    time.sleep(0.5)
    comprobar("y se le perdona sola al pasar el rato",
              R.por_donde_empezar("gemini-flash-lite-latest") is None,
              f"{original}s en produccion")
    R.SEGUNDOS_TOCADO = original
finally:
    _config._load_agent_providers_config = _cfg_orig
    _config.get_api_key_for_provider = _clave_orig
    R.olvidar_todo()


# Relevo ante un 503
print("\n[4] CON UN 503 DE VERDAD, LA LLAMADA CAMBIA DE MODELO Y RESPONDE")

# Dos servidores falsos: uno responde siempre 503 («saturado») y otro bien («suplente»).
# Sin internet se prueba la decisión de `api_client`, no la red.
PEDIDOS = {"saturado": 0, "suplente": 0}
CUANDO = []   # (quien, momento) de cada peticion


def _servidor(quien, responder):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(8)

    def atender():
        while True:
            try:
                c, _ = s.accept()
                c.recv(65535)
                PEDIDOS[quien] += 1
                CUANDO.append((quien, time.time()))
                c.sendall(responder())
                c.close()
            except OSError:
                return
    threading.Thread(target=atender, daemon=True).start()
    return s, s.getsockname()[1]


def _http(codigo, cuerpo: bytes) -> bytes:
    return (f"HTTP/1.1 {codigo}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(cuerpo)}\r\nConnection: close\r\n\r\n"
            ).encode() + cuerpo


CAIDO = _http("503 Service Unavailable", json.dumps(
    {"error": {"code": 503, "status": "UNAVAILABLE",
               "message": "This model is currently experiencing high demand."}}
).encode())
BUENO = _http("200 OK", json.dumps(
    {"id": "x", "object": "chat.completion", "created": 1, "model": "suplente",
     "choices": [{"index": 0, "finish_reason": "stop",
                  "message": {"role": "assistant", "content": "listo"}}],
     "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
).encode())

s1, p1 = _servidor("saturado", lambda: CAIDO)
s2, p2 = _servidor("suplente", lambda: BUENO)

import core.models as _models  # noqa: E402
from core.api_client import NvidiaAPI  # noqa: E402

_prov_orig = dict(_models.PROVIDERS)
try:
    _models.PROVIDERS.clear()
    _models.PROVIDERS.update({
        "elcaido": {"name": "El caido", "base_url": f"http://127.0.0.1:{p1}/v1",
                    "env_key": "CAIDO_KEY"},
        "elbueno": {"name": "El bueno", "base_url": f"http://127.0.0.1:{p2}/v1",
                    "env_key": "BUENO_KEY"},
    })
    _config.get_api_key_for_provider = lambda p: "k"
    _config.get_base_url_for_provider = lambda p: _models.PROVIDERS[p]["base_url"]
    _config.get_provider_for_model = lambda m: "elcaido" if m == "modelo-caido" else "elbueno"
    _config._load_agent_providers_config = lambda: {
        "conversational": {"model": "modelo-caido"},
        "os_agent": {"model": "modelo-bueno"},
    }
    R.olvidar_todo()

    api = NvidiaAPI.__new__(NvidiaAPI)
    api.__init__()
    api.provider = "elcaido"
    api.model = "modelo-caido"
    api.api_key = "k"
    api.base_url = f"http://127.0.0.1:{p1}/v1"
    api._cliente = None

    t = time.time()
    r = asyncio.run(api.chat_completion(
        [{"role": "user", "content": "hola"}],
        model="modelo-caido", parse_json=False, max_tokens=16,
        bypass_tracker=True))
    tardo = time.time() - t
    texto = r if isinstance(r, str) else str(r)

    comprobar("la llamada responde en vez de morir esperando",
              "listo" in texto, texto[:60])
    comprobar("y contestó el SUPLENTE, no el saturado",
              PEDIDOS["suplente"] >= 1, f"saturado {PEDIDOS['saturado']} · "
              f"suplente {PEDIDOS['suplente']} peticion(es)")
    # Al primer 503 se cambia de modelo, sin escalera de esperas. Se mide el relevo, no el import
    # de `openai`.
    _t = {q: m for q, m in CUANDO}
    salto = (_t["suplente"] - _t["saturado"]) if len(_t) == 2 else 99
    comprobar("el cambio es inmediato, sin escalera de esperas", salto < 2.5,
              f"{salto:.2f}s entre el 503 y el suplente "
              f"(antes: espera exponencial contra el mismo modelo)")
    comprobar("y no se insiste con el que no puede",
              PEDIDOS["saturado"] <= 2, f"{PEDIDOS['saturado']} intento(s)")
    comprobar("queda apuntado que ese proveedor esta tocado",
              R.esta_tocado("elcaido"),
              "el turno siguiente ya no pasa por el")
    asyncio.run(api.cerrar())
finally:
    _models.PROVIDERS.clear()
    _models.PROVIDERS.update(_prov_orig)
    _config.get_api_key_for_provider = _clave_orig
    _config._load_agent_providers_config = _cfg_orig
    R.olvidar_todo()
    s1.close()
    s2.close()

# Suplente que razona
print("\n[5] SI EL SUPLENTE RAZONA, HAY QUE DEJARLE PENSAR")

# Con techo bajo, un modelo que razona devuelve `finish_reason='length'` sin texto: hay que
# subirlo, no repetir la petición.
PEDIDOS_2 = []


def _leer_peticion(c):
    """Lee cabeceras y cuerpo de una petición HTTP; un solo `recv` puede dejar el cuerpo sin leer.
    """
    datos = b""
    while b"\r\n\r\n" not in datos:
        t = c.recv(65535)
        if not t:
            return b""
        datos += t
    cab, cuerpo = datos.split(b"\r\n\r\n", 1)
    largo = 0
    for l in cab.decode("latin-1").splitlines():
        if l.lower().startswith("content-length:"):
            largo = int(l.split(":", 1)[1])
    while len(cuerpo) < largo:
        cuerpo += c.recv(65535)
    return cuerpo


def _respuesta_de_uno_que_piensa(max_tokens):
    if not max_tokens or max_tokens < 100:
        return {"choices": [{"index": 0, "finish_reason": "length",
                             "message": {"role": "assistant", "content": "",
                                         "reasoning_content": "dejame pensar"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 16, "total_tokens": 26},
                "id": "x", "object": "chat.completion", "created": 1, "model": "m"}
    return {"choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            "id": "x", "object": "chat.completion", "created": 1, "model": "m"}


s3 = socket.socket()
s3.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s3.bind(("127.0.0.1", 0))
s3.listen(8)
P3 = s3.getsockname()[1]


def _atender_pensador():
    while True:
        try:
            c, _ = s3.accept()
            cuerpo = _leer_peticion(c)
            mt = json.loads(cuerpo).get("max_tokens") if cuerpo else None
            PEDIDOS_2.append(mt)
            b = json.dumps(_respuesta_de_uno_que_piensa(mt)).encode()
            c.sendall(("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                       f"Content-Length: {len(b)}\r\nConnection: close\r\n\r\n").encode() + b)
            c.close()
        except Exception:
            return


threading.Thread(target=_atender_pensador, daemon=True).start()

_prov_orig2 = dict(_models.PROVIDERS)
try:
    _models.PROVIDERS.clear()
    _models.PROVIDERS["pensador"] = {"name": "Pensador",
                                     "base_url": f"http://127.0.0.1:{P3}/v1",
                                     "env_key": "K"}
    _config.get_api_key_for_provider = lambda p: "k"
    _config.get_base_url_for_provider = lambda p: _models.PROVIDERS["pensador"]["base_url"]
    _config.get_provider_for_model = lambda m: "pensador"
    _config._load_agent_providers_config = lambda: {"conversational": {"model": "m"}}
    R.olvidar_todo()

    api2 = NvidiaAPI.__new__(NvidiaAPI)
    api2.__init__()
    api2.provider = "pensador"
    api2.model = "m"
    api2.api_key = "k"
    api2.base_url = _models.PROVIDERS["pensador"]["base_url"]
    api2._cliente = None

    r2 = asyncio.run(api2.chat_completion([{"role": "user", "content": "di ok"}],
                                          model="m", parse_json=False,
                                          max_tokens=16, bypass_tracker=True))
    texto2 = r2.get("data") if isinstance(r2, dict) else str(r2)
    comprobar("con el techo corto se queda vacio (el caso real)",
              PEDIDOS_2 and PEDIDOS_2[0] == 16, str(PEDIDOS_2[:1]))
    comprobar("se le SUBE el techo en vez de repetir lo mismo",
              any(p and p > 16 for p in PEDIDOS_2), str(PEDIDOS_2))
    comprobar("y acaba contestando", texto2 == "ok", repr(texto2))
    # Comprueba que el reintento no repite peticiones de más.
    comprobar("sin gastar seis intentos para nada", len(PEDIDOS_2) <= 3,
              f"{len(PEDIDOS_2)} peticion(es)")
    asyncio.run(api2.cerrar())
finally:
    _models.PROVIDERS.clear()
    _models.PROVIDERS.update(_prov_orig2)
    _config.get_api_key_for_provider = _clave_orig
    _config._load_agent_providers_config = _cfg_orig
    R.olvidar_todo()
    s3.close()

# Comprueba que el calentamiento no pide un techo pequeño de `max_tokens`.
import inspect  # noqa: E402
from core.api_client import calentar_el_modelo  # noqa: E402
_fuente_cal = inspect.getsource(calentar_el_modelo)
comprobar("y el calentamiento ya no pide un techo de juguete",
          "max_tokens=16," not in _fuente_cal,
          "con 16 tokens, un modelo que razona no llega a decir nada")

print("\n" + "=" * 68)
print(f"  {bien} bien / {bien + mal}")
print("=" * 68)
raise SystemExit(1 if mal else 0)
