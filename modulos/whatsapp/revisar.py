# -*- coding: utf-8 -*-
"""Informe de lo que se envía a cada modelo. Lee la libreta en disco y no se conecta a WhatsApp."""
import os
import sys

_RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _RAIZ not in sys.path:
    sys.path.insert(0, _RAIZ)

from dotenv import load_dotenv  # noqa: E402
from core.paths import env_path  # noqa: E402

load_dotenv(env_path())

from modulos.whatsapp import agenda, almacen, rutas  # noqa: E402
from modulos.whatsapp.agente import (  # noqa: E402
    _HORAS_PARA_CONTESTAR_SOLA, _turnos_del_chat, prompt_de_sistema_del_contacto,
)

SALIDA = os.path.join(rutas.modulo_dir(), "revision_envios.txt")
_lineas = []


def w(texto=""):
    _lineas.append(texto)


def titulo(t):
    w()
    w("=" * 78)
    w(t)
    w("=" * 78)


def bloque(etiqueta, contenido):
    """Formatea un trozo de contenido literal, con sus límites marcados."""
    contenido = str(contenido)
    w(f"\n--- {etiqueta} ({len(contenido)} caracteres, ~{len(contenido) // 4} tokens) ---")
    w(contenido)
    w(f"--- fin de {etiqueta} ---")


def revisar_libreta():
    titulo("1. LA LIBRETA: QUÉ SABE ATLAS")
    chats = almacen.chats()
    archivos = [a for a in os.listdir(rutas.mensajes_dir()) if a.endswith(".json")]
    w(f"  chats en el índice     : {len(chats)}")
    w(f"  chats con mensajes     : {len(archivos)}")
    w(f"  personas conocidas     : {agenda.cuantos_contactos()}")
    w(f"  firma del usuario      : {almacen.nombre_del_usuario()!r}")
    w(f"  ventana para contestar : {_HORAS_PARA_CONTESTAR_SOLA} h")

    pendientes = almacen.chats_sin_responder()
    limite = _HORAS_PARA_CONTESTAR_SOLA * 3600
    contestables = [p for p in pendientes if p[3] < limite]
    w(f"\n  SIN RESPONDER DENTRO DE {_HORAS_PARA_CONTESTAR_SOLA}h ({len(contestables)}):")
    if not contestables:
        w("    (ninguno)")
    for _cid, nombre, texto, edad in contestables:
        w(f"    [CONTESTA] {nombre[:30]:<30} {edad / 3600:7.1f} h  {texto[:40]!r}")


def revisar_chat_de_contacto():
    titulo("2. LO QUE SE LE MANDA AL MODELO EN UN CHAT DE CONTACTO")

    candidatos = [(len(almacen.historial(a[:-5])), a[:-5])
                  for a in os.listdir(rutas.mensajes_dir()) if a.endswith(".json")]
    if not candidatos:
        w("  (no hay ningún chat guardado todavía)")
        return
    _n, chat_id = max(candidatos)
    nombre = almacen.como_llamar_al_chat(chat_id)
    w(f"  chat de ejemplo: {nombre}  ({chat_id})")

    # Usa la misma función que `agente._redactar_y_enviar`. Si se separan, el informe
    # deja de reflejar lo que se envía.
    prompt = prompt_de_sistema_del_contacto(nombre)
    turnos = _turnos_del_chat(chat_id, nombre)
    mensajes = [prompt] + turnos + [
        {"role": "user", "content": "Responde según las instrucciones, en el JSON pedido."}]

    total = sum(len(str(m["content"])) for m in mensajes)
    w(f"\n  ESTRUCTURA: {len(mensajes)} mensajes, {total} caracteres, ~{total // 4} tokens")
    for i, m in enumerate(mensajes):
        c = str(m["content"])
        primera = c.splitlines()[0] if c.splitlines() else ""
        w(f"    [{i:>2}] {m['role']:<9} {len(c):>6} car.  {primera[:60]}")

    bloque("PROMPT DE SISTEMA del chat de contacto", prompt["content"])
    w("\n--- LOS TURNOS, UNO POR UNO ---")
    for m in turnos:
        w(f"  [{m['role']}] {m['content'][:200]}")
    w("--- fin de los turnos ---")


def revisar_conversacional():
    titulo("3. LO QUE SE INYECTA EN LA CONVERSACIÓN PRINCIPAL (canal admin)")
    w("  El chat 'Tú' NO usa el prompt de contactos: entra por la misma cola")
    w("  que el chat de escritorio y lo atiende Atlas con su prompt de siempre.")
    w("  Lo único que este módulo le añade es el resumen de pendientes.")
    w("  (Los logs en vivo de cada chat, con ATLAS_WHATSAPP_DEBUG=1, van a")
    w("   modulos/whatsapp/datos/depuracion/<Nombre>.txt -- ver depuracion.py)")

    from modulos.whatsapp.agente import AgenteDeContactos

    class GuiFalsa:
        agent = None
        agent_loop = None
        input_queue = None
        whatsapp_state = {}

    agente = AgenteDeContactos(GuiFalsa())
    w(f"\n  sin pendientes -> se inyecta: {agente.resumen_pendientes()!r}")

    limite = _HORAS_PARA_CONTESTAR_SOLA * 3600
    pendientes_recientes = [p for p in almacen.chats_sin_responder() if p[3] < limite]
    for chat_id, nombre, texto, edad in pendientes_recientes[:3]:
        agente._pendientes[chat_id] = {
            "nombre": nombre, "ts": 0,
            "nota": f'te escribió y quedó sin respuesta: "{texto[:80]}"'}
    bloque("RESUMEN DE PENDIENTES que ve el conversacional",
           agente.resumen_pendientes() or "(vacío)")

    w("\n  COMPROBACIONES DE FUGA:")
    resumen = agente.resumen_pendientes()
    for etiqueta, aguja in [("chat_id crudo", "@lid"),
                            ("chat_id por número", "@s.whatsapp.net"),
                            ("texto literal del contacto", '"')]:
        w(f"    {etiqueta:<28} {'PRESENTE' if aguja in resumen else 'no aparece'}")


def revisar_recorte():
    titulo("4. EL RECORTE DE UN MENSAJE LARGO DEL CHAT 'Tú'")
    from modulos.whatsapp.router import _MAX_CARACTERES_DEL_ADMIN, _acotar_para_el_modelo
    largo = "linea de prueba\n" * 3000
    w(f"  tope configurado      : {_MAX_CARACTERES_DEL_ADMIN} caracteres")
    w(f"  un mensaje de {len(largo)} -> {len(_acotar_para_el_modelo(largo))}")
    w(f"  uno normal se respeta : {_acotar_para_el_modelo('hola') == 'hola'}")


def main():
    # Antes de revisar se corrigen los nombres guardados: un nombre anotado antes de conocer a la
    # persona queda desactualizado.
    tocados = almacen.revisar_nombres_guardados()
    w("REVISIÓN DE LO QUE SE ENVÍA A LOS MODELOS")
    if tocados:
        w(f"(se corrigieron los nombres de {tocados} historial(es) antes de revisar)")
    w(f"(generado sin conectarse a WhatsApp; libreta en {rutas.almacen_dir()})")
    for paso in (revisar_libreta, revisar_chat_de_contacto,
                 revisar_conversacional, revisar_recorte):
        try:
            paso()
        except Exception as e:
            import traceback
            titulo(f"FALLÓ {paso.__name__}: {e}")
            w(traceback.format_exc())

    with open(SALIDA, "w", encoding="utf-8") as f:
        f.write("\n".join(_lineas))
    print(f"Escrito: {SALIDA}")
    print(f"{len(_lineas)} líneas")


if __name__ == "__main__":
    main()
