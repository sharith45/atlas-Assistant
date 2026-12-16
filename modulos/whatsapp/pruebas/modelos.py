# -*- coding: utf-8 -*-
"""Qué modelo de NVIDIA sirve para el chat de WhatsApp, con llamadas reales.

Sirve si devuelve el JSON del contrato, responde antes de 7 s y contesta en español.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time

_RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
if _RAIZ not in sys.path:
    sys.path.insert(0, _RAIZ)

from dotenv import load_dotenv                      # noqa: E402
from core.paths import env_path                     # noqa: E402

load_dotenv(env_path())

# Silencia las trazas del cliente. Un modelo retirado es un resultado, no un fallo.
# Con `--ruido` se ven.
if "--ruido" not in sys.argv:
    import logging
    logging.getLogger("NvidiaAPI").setLevel(logging.CRITICAL)
    logging.disable(logging.ERROR)

# El catálogo no marca qué modelos no sirven para conversar: se filtra por nombre.
NO_SON_DE_CHARLA = (
    "embed", "retriev", "nvclip", "bge-", "arctic-",       # vectores
    "guard", "safety", "topic-control", "reward", "gliner",  # filtros
    "code", "starcoder", "codestral",                      # código
    "translate", "parse", "video-detector", "calibration",  # utilidades
    "kosmos", "neva-", "vila", "fuyu", "-vl-", "nvclip",   # visión pura
    "-med-", "-fin-",                                      # verticales
)

# Tiempo máximo por modelo antes de darlo por perdido. En la llamada importa si responde en 7 s.
PLAZO_CHAT = 30.0
PLAZO_LLAMADA = 15.0

# Plazo de la llamada, importado de `llamadas.py` para medir contra el valor real.
try:
    from modulos.whatsapp.llamadas import SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA as TOPE_LLAMADA
except Exception:
    TOPE_LLAMADA = 7.0


def candidatos(todos: bool = False, proveedor: str = "nvidia") -> list:
    """Modelos de un proveedor a probar, del catálogo real: NVIDIA por defecto, o `--proveedor
    google` para los Gemini.
    """
    from core.models import MODEL_REGISTRY
    nv = [c for c in MODEL_REGISTRY.values()
          if getattr(c, "provider", "nvidia") == proveedor]
    if not todos:
        nv = [c for c in nv
              if not any(p in c.id.lower() for p in NO_SON_DE_CHARLA)
              and getattr(c, "supports_json_object", False)
              and getattr(c, "supports_system", True)
              and c.context_window >= 16000]  # el prompt solo ocupa ~4K
    return sorted(nv, key=lambda c: c.id.lower())


def carga_real() -> tuple:
    """El prompt de sistema y los turnos que usa el módulo de verdad."""
    from modulos.whatsapp import agente, almacen

    # Prompt real: hora al minuto y el bloque de ahora al final.
    prompt = agente.prompt_de_sistema_del_contacto("un contacto")
    sistema = prompt.get("content", "") if isinstance(prompt, dict) else str(prompt)

    # Turnos de un chat real si hay; si no, unos de mentira con la misma forma.
    turnos = []
    try:
        for cid, e in almacen.chats().items():
            if isinstance(e, dict) and almacen.historial(cid):
                turnos = agente._turnos_del_chat(cid, almacen.como_llamar_al_chat(cid))
                if len(turnos) >= 4:
                    break
    except Exception:
        pass
    if not turnos:
        turnos = [{"role": "user", "content": "un contacto: Buenas, está por ahí?"},
                  {"role": "assistant", "content": "Ahora mismo no, dime qué necesitas."}]
    return sistema, turnos[-8:]


def _porque_fallo(r) -> str:
    """Traduce el error del cliente a algo accionable, en una línea."""
    err = ""
    if isinstance(r, dict):
        err = str(r.get("error") or "")
    b = err.lower()
    if "end of life" in b or "410" in b:
        return "RETIRADO por el proveedor (fin de vida) -- sobra en core/models.py"
    if "404" in b or "no está disponible para tu cuenta" in b or "not found" in b:
        return "no habilitado en tu cuenta"
    if "401" in b or "403" in b or "authorization" in b:
        return "la clave no vale para este modelo"
    if "429" in b or "rate" in b:
        return "te limitó por ritmo (429)"
    if "503" in b or "no da abasto" in b:
        return "saturado ahora mismo (503)"
    if not err:
        return "la petición falló sin decir por qué"
    return err.strip().splitlines()[0][:70]


async def probar_chat(api, sistema, turnos) -> dict:
    """El camino del CHAT: JSON del contrato, como `agente._redactar_y_enviar`."""
    mensajes = ([{"role": "system", "content": sistema}] + turnos +
                [{"role": "user", "content": "un contacto: Hola, cómo estás?"},
                 {"role": "user", "content": "Responde según las instrucciones, en el JSON pedido."}])
    t0 = time.perf_counter()
    try:
        r = await asyncio.wait_for(
            api.chat_completion(mensajes, parse_json=True,
                                agent_source="whatsapp_contacts"),
            timeout=PLAZO_CHAT)
    except asyncio.TimeoutError:
        return {"ok": False, "seg": PLAZO_CHAT, "porque": f"no contestó en {PLAZO_CHAT:.0f}s"}
    except Exception as e:
        return {"ok": False, "seg": time.perf_counter() - t0, "porque": type(e).__name__}
    seg = time.perf_counter() - t0

    if not isinstance(r, dict) or not r.get("success"):
        # Un 410 es modelo retirado: hay que quitarlo de `core/models.py`.
        # Un 404 es que la cuenta no lo tiene habilitado: no es un fallo del modelo.
        return {"ok": False, "seg": seg, "porque": _porque_fallo(r)}
    datos = r.get("data")
    if not isinstance(datos, dict):
        return {"ok": False, "seg": seg, "porque": "no devolvió un JSON"}
    texto = (datos.get("response") or "").strip()
    if not texto:
        return {"ok": False, "seg": seg, "porque": "el JSON vino sin `response`"}
    # `urgente`, `necesita_tu_respuesta` y `para_el_usuario`: a la par del JSON de
    # `prompts/whatsapp/whatsapp.md`. Si faltan se avisa, no se descarta.
    faltan = [c for c in ("urgente", "necesita_tu_respuesta", "para_el_usuario")
              if c not in datos]
    return {"ok": True, "seg": seg, "texto": texto, "faltan": faltan,
            "espanol": es_espanol(texto)}


async def probar_llamada(api, sistema, turnos) -> dict:
    """El camino de la LLAMADA: streaming, y lo que importa es la 1ª palabra."""
    mensajes = ([{"role": "system", "content": sistema}] + turnos +
                [{"role": "user", "content": "un contacto: Hola, cómo estás?"}])
    primera = {}
    t0 = time.perf_counter()

    async def al_trozo(trozo):
        if "t" not in primera and (trozo or "").strip():
            primera["t"] = time.perf_counter() - t0

    try:
        await asyncio.wait_for(
            api.chat_completion(mensajes, parse_json=False, max_tokens=256,
                                content_streaming_callback=al_trozo,
                                agent_source="whatsapp_contacts"),
            timeout=PLAZO_LLAMADA)
    except asyncio.TimeoutError:
        return {"ok": False, "seg": primera.get("t", PLAZO_LLAMADA),
                "porque": f"ni una palabra en {PLAZO_LLAMADA:.0f}s"}
    except Exception as e:
        return {"ok": False, "seg": -1, "porque": type(e).__name__}
    if "t" not in primera:
        return {"ok": False, "seg": -1, "porque": "no escribió nada"}
    return {"ok": primera["t"] < TOPE_LLAMADA, "seg": primera["t"], "porque": ""}


_PISTAS_ES = (" que ", " de ", " para ", " está", " cómo", " qué", " gracias",
              " hola", " bien", " puedo", " dime", " ahora", "ñ", "¿", "¡")


def es_espanol(texto: str) -> bool:
    """Heurística para distinguir español de inglés en respuestas cortas."""
    t = " " + (texto or "").lower() + " "
    return sum(1 for p in _PISTAS_ES if p in t) >= 2


async def medir(modelo_id: str, sistema, turnos) -> dict:
    """Las dos pruebas de un modelo, cada una con cliente nuevo: el calentamiento de una no ayuda a
    la otra.
    """
    from core.api_client import NvidiaAPI
    api = NvidiaAPI(role="whatsapp_contacts")
    try:
        api.reconfigure(model=modelo_id)
    except Exception as e:
        return {"modelo": modelo_id, "error": f"no se pudo elegir ({type(e).__name__})"}
    try:
        chat = await probar_chat(api, sistema, turnos)
        # Si el chat no devuelve JSON válido, no tiene sentido probar la llamada.
        llam = await probar_llamada(api, sistema, turnos) if chat["ok"] else None
        return {"modelo": modelo_id, "chat": chat, "llamada": llam}
    finally:
        try:
            await api.cerrar()
        except Exception:
            pass


def pintar(resultados: list) -> None:
    buenos = [r for r in resultados if r.get("chat", {}).get("ok")]
    malos = [r for r in resultados if not r.get("chat", {}).get("ok")]
    def clave(r):
        ll = r.get("llamada") or {}
        return (0 if ll.get("ok") else 1, ll.get("seg") if ll.get("seg", -1) > 0 else 999)
    buenos.sort(key=clave)

    print("\n" + "=" * 78)
    print(f"  SIRVEN PARA EL MODULO ({len(buenos)} de {len(resultados)})")
    print("=" * 78)
    print(f"  {'modelo':46} {'chat':>7} {'1a palabra':>11}  veredicto")
    print(f"  {'-'*46} {'-'*7} {'-'*11}  {'-'*22}")
    for r in buenos:
        ll = r.get("llamada") or {}
        seg = ll.get("seg", -1)
        marca = (f"{seg:.2f}s" if seg > 0 else "  --")
        if ll.get("ok"):
            veredicto = f"SIRVE tambien en llamada (<{TOPE_LLAMADA:.0f}s)"
        else:
            veredicto = "solo chat, lenta para llamar"
        avisos = []
        if not r["chat"].get("espanol"):
            avisos.append("contesto en ingles")
        if r["chat"].get("faltan"):
            avisos.append("JSON sin " + ",".join(r["chat"]["faltan"]))
        print(f"  {r['modelo']:46} {r['chat']['seg']:6.2f}s {marca:>11}  {veredicto}"
              + (("  [" + "; ".join(avisos) + "]") if avisos else ""))

    if malos:
        print(f"\n  NO SIRVEN ({len(malos)}) -- no devolvieron el JSON del contrato:")
        for r in malos:
            porque = r.get("error") or r.get("chat", {}).get("porque", "?")
            print(f"    {r['modelo']:46} {porque}")

    if buenos:
        mejor = buenos[0]
        ll = mejor.get("llamada") or {}
        print("\n" + "=" * 78)
        print(f"  RECOMENDADO: {mejor['modelo']}")
        if ll.get("ok"):
            print(f"  1a palabra en {ll['seg']:.2f}s (el limite de la llamada son "
                  f"{TOPE_LLAMADA:.0f}s) y el chat entero en {mejor['chat']['seg']:.2f}s.")
        else:
            print(f"  Chat en {mejor['chat']['seg']:.2f}s. NINGUNO llego a tiempo para "
                  f"las llamadas ({TOPE_LLAMADA:.0f}s).")
        print(f"  Se pone en Ajustes -> Modelos -> WhatsApp (Contactos), "
              f"proveedor NVIDIA NIM.")
        print("=" * 78)


async def main() -> None:
    todos = "--todos" in sys.argv
    uno = None
    if "--modelo" in sys.argv:
        i = sys.argv.index("--modelo")
        uno = sys.argv[i + 1] if len(sys.argv) > i + 1 else None
    limite = None
    if "--limite" in sys.argv:
        i = sys.argv.index("--limite")
        try:
            limite = int(sys.argv[i + 1])
        except (IndexError, ValueError):
            limite = None

    proveedor = "nvidia"
    if "--proveedor" in sys.argv:
        i = sys.argv.index("--proveedor")
        proveedor = sys.argv[i + 1] if len(sys.argv) > i + 1 else "nvidia"

    from core.config import get_api_key_for_provider
    if not get_api_key_for_provider(proveedor):
        print(f"No hay clave de {proveedor} puesta. Ponla en Ajustes -> Modelos.")
        return

    sistema, turnos = carga_real()
    lista = ([uno] if uno else [c.id for c in candidatos(todos, proveedor)])
    if limite:
        lista = lista[:limite]

    print("=" * 78)
    print("  QUE MODELO SIRVE PARA WHATSAPP")
    print("=" * 78)
    print(f"  proveedor: {proveedor}  |  a probar: {len(lista)} modelo(s)")
    print(f"  carga real: prompt de {len(sistema):,} caracteres + {len(turnos)} turnos")
    print(f"  se exige: JSON del contrato · 1a palabra < {TOPE_LLAMADA:.0f}s · español")
    print(f"  ojo: son llamadas de verdad, gastan cuota.\n")

    resultados = []
    for i, mid in enumerate(lista, 1):
        print(f"  [{i:>3}/{len(lista)}] {mid:52}", end="", flush=True)
        r = await medir(mid, sistema, turnos)
        resultados.append(r)
        ch = r.get("chat") or {}
        if r.get("error"):
            print(f" {r['error']}")
        elif ch.get("ok"):
            ll = r.get("llamada") or {}
            print(f" chat {ch['seg']:.1f}s · 1a palabra "
                  + (f"{ll['seg']:.1f}s" if ll.get("seg", -1) > 0 else "--")
                  + ("  OK" if ll.get("ok") else "  (lenta)"))
        else:
            print(f" no sirve: {ch.get('porque','?')}")

    pintar(resultados)

    salida = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "modelos_resultado.json")
    with open(salida, "w", encoding="utf-8") as f:
        json.dump(resultados, f, indent=1, ensure_ascii=False)
    print(f"\n  Detalle completo: {salida}")


if __name__ == "__main__":
    asyncio.run(main())
