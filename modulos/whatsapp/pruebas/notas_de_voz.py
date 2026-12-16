# -*- coding: utf-8 -*-
"""Cuándo Atlas habla en vez de escribir.

Un texto que no se puede decir, como un bloque de código o una tabla, se escribe; nunca se habla.
"""
import asyncio
import io
import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

MODULO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from modulos.whatsapp import notas_de_voz as nv          # noqa: E402

# Se fijan variables por entorno, para que el .env de quien lo ejecute no cambie el resultado.
# `rutas.leer_del_env` mira el entorno primero.
os.environ["WA_VOZ_NOTAS"] = "1"
os.environ["WA_VOZ_TRAMO_SEG"] = "55"
os.environ["WA_VOZ_TRAMOS"] = "8"

TOPE = nv.tope_de_tramo()

PARRAFO = ("Te cuento como fue. El proyecto arranco en dos mil quince con tres "
           "personas y una idea bastante vaga de lo que queria ser. Nadie tenia "
           "claro si era una herramienta interna o un producto, y esa duda se "
           "arrastro casi tres anios enteros sin que nadie la resolviera.")
LARGO = "\n\n".join([PARRAFO] * 4)
CORTO = "Listo, ya quedo."
SALTO = chr(10) + chr(10)
VALLA = "`" * 3


class PuenteFalso:
    """Apunta lo que le mandan. No habla con nadie."""

    def __init__(self, falla_en=0):
        self.ficheros, self.textos, self.presencias = [], [], []
        self.falla_en = falla_en

    async def set_typing(self, chat, escribiendo, audio=False):
        # Implementa todo lo que usa `mandar`: si le falta un método, el contrato no se prueba.
        self.presencias.append((bool(escribiendo), bool(audio)))

    async def send_file(self, chat, path, caption="", mimetype="", ptt=False,
                        seconds=0, waveform=b""):
        # Lee el fichero aquí, mientras existe: `mandar` borra la carpeta al salir.
        datos = io.open(path, "rb").read() if os.path.isfile(path) else b""
        self.ficheros.append({"chat": chat, "path": path, "bytes": len(datos),
                              "mimetype": mimetype, "ptt": ptt,
                              "seconds": seconds, "waveform": waveform,
                              "existia": bool(datos)})
        if self.falla_en and len(self.ficheros) == self.falla_en:
            return False
        return True

    async def send_text(self, chat, text):
        self.textos.append(text)
        return True


async def _sintetizador_falso(texto):
    """Devuelve algo con la forma de una nota, sin hablar con Microsoft."""
    limpio = nv._limpiar(texto)
    segundos = len(limpio) / nv.CARACTERES_POR_SEGUNDO
    return (b"OggS" + b"\0" * 200, segundos, bytes(range(64)))


async def main() -> int:
    p = []

    # Cuándo se habla y cuándo no.
    def decide(txt, pedido=True):
        return nv.decidir(txt, pedido)[0]

    p.append(("sin etiqueta sale escrito, sea corto o largo",
              not decide(CORTO, None) and not decide(LARGO, None),
              nv.decidir(LARGO)[1]))
    p.append(("con la etiqueta de voz sale hablado, sea corto o largo",
              decide(CORTO) and decide(LARGO), nv.decidir(LARGO, True)[1]))
    # Si al limpiar el texto no queda nada que decir, se escribe sin intentar la voz.
    vacios = ("https://ejemplo.com/uno", "www.ejemplo.com", chr(0x1F44D), "...", "**")
    p.append(("si no queda nada que decir (solo un enlace, un emoji, signos), va escrito",
              not any(decide(x) for x in vacios) and decide("5") and decide("Aqui: https://ejemplo.com"),
              str([nv.decidir(x, True) for x in vacios])))

    # Un bloque de código o una tabla no se dicen: leídos en voz alta, ese contenido dejaría de
    # existir.
    con_codigo = LARGO + "\n\n" + VALLA + "python\nprint('hola')\n" + VALLA
    p.append(("un texto con un bloque de codigo NO se dice",
              not decide(con_codigo), nv.decidir(con_codigo, True)[1]))
    con_tabla = LARGO + "\n\n| uno | dos |\n|-----|-----|\n| 1 | 2 |"
    p.append(("un texto con una tabla NO se dice",
              not decide(con_tabla), nv.decidir(con_tabla, True)[1]))

    # Los enlaces no impiden hablar: se mandan aparte.
    con_enlace = LARGO + "\n\nEsta en https://ejemplo.com/uno y https://ejemplo.com/dos."
    p.append(("un enlace no impide que se diga",
              decide(con_enlace), nv.decidir(con_enlace, True)[1]))
    p.append(("y los enlaces se rescatan para mandarlos aparte",
              nv.enlaces_de(con_enlace) == ["https://ejemplo.com/uno",
                                            "https://ejemplo.com/dos"],
              str(nv.enlaces_de(con_enlace))))
    # `limpiar_para_voz` quita las direcciones del texto hablado; lo que se calla en la voz sigue
    # saliendo por escrito.
    p.append(("y la voz NO los dice: salen del texto hablado",
              "http" not in nv._limpiar(con_enlace),
              repr(nv._limpiar(con_enlace)[-72:])))
    # Al quitar un enlace no queda un hueco antes del signo de puntuación.
    p.append(("y no queda un hueco pegado a la puntuacion",
              nv._limpiar("Lo tienes en https://x.com. Y ademas hay mas.")
              == "Lo tienes en. Y ademas hay mas.",
              repr(nv._limpiar("Lo tienes en https://x.com. Y ademas hay mas."))))
    huecos = (("Lo tienes en **https://x.com**. Y ademas", "Lo tienes en. Y ademas"),
              ("Te dejo el enlace." + chr(10) + "https://x.com." + chr(10) + "Nos vemos", "Te dejo el enlace. Nos vemos"),
              ("Mmm... si. Pues ... no", "Mmm... si. Pues ... no"))
    p.append(("ni en negrita, ni solo en su linea; y los puntos suspensivos no se tocan",
              all(nv._limpiar(a) == b for a, b in huecos), str([nv._limpiar(a) for a, _ in huecos])))
    # De un enlace markdown se extrae la dirección, no su texto.
    # Un `www.` escrito como texto también se toma como enlace.
    markdown = "Pide la cita en [www.x.com](https://www.x.com/cita), o en **www.y.com**. Mira https://z.com/?f[]=1"
    p.append(("de un enlace con un www. de texto sale su direccion, entera y sin marcas pegadas",
              nv.enlaces_de(markdown) == ["https://www.x.com/cita", "www.y.com", "https://z.com/?f[]=1"],
              str(nv.enlaces_de(markdown))))
    # Un `www.` se calla en la voz y sale escrito en el texto.
    con_www = "Entra a www.ejemplo.com. Y me cuentas."
    p.append(("un www. se calla en la voz y sale escrito",
              nv._limpiar(con_www) == "Entra a. Y me cuentas."
              and nv.enlaces_de(con_www) == ["www.ejemplo.com"],
              repr((nv._limpiar(con_www), nv.enlaces_de(con_www)))))
    # Un salto de línea es una pausa al hablar: sin punto, dos párrafos se dirían de corrido.
    p.append(("un salto de parrafo sin punto hace pausa, y con punto no lo dobla",
              nv._limpiar("Ya quedo el informe" + SALTO + "Manana lo vemos") == "Ya quedo el informe. Manana lo vemos"
              and nv._limpiar("Listo." + SALTO + "Manana") == "Listo. Manana",
              repr(nv._limpiar("Ya quedo el informe" + SALTO + "Manana lo vemos"))))

    # Variables de entorno.
    os.environ["WA_VOZ_NOTAS"] = "0"
    apagado = decide(LARGO)
    os.environ["WA_VOZ_NOTAS"] = "1"
    p.append(("WA_VOZ_NOTAS=0 las apaga del todo", not apagado,
              f"con la clave a 0 devolvio {apagado}"))

    # El freno de las veinte notas seguidas.
    monton = "\n\n".join([PARRAFO] * 60)
    p.append(("una respuesta enorme NO se convierte en veinte notas",
              not decide(monton),
              nv.decidir(monton, True)[1]))

    # Troceo.
    # Tres textos que rompen de tres maneras: sin párrafos, sin comas y sin espacios.
    casos = {
        "parrafos normales": "\n\n".join([PARRAFO] * 12),
        "una frase sin comas": ("palabra " * 700).strip() + ".",
        "sin un solo espacio": "a" * 4000,
    }
    for nombre, txt in casos.items():
        tramos = nv.partir_en_tramos(txt)
        largos = [len(nv._limpiar(x)) for x in tramos]
        p.append((f"ningun tramo se pasa del tope ({nombre})",
                  all(x <= TOPE for x in largos),
                  f"{len(tramos)} tramos, el mayor {max(largos)} de {TOPE}"))
        # Comprueba que el troceo no pierde ninguna palabra del texto.
        junto = "".join(nv._limpiar(x) for x in tramos).replace(" ", "")
        entero = nv._limpiar(txt).replace(" ", "")
        p.append((f"no se pierde ni una palabra ({nombre})", junto == entero,
                  f"{len(junto)} caracteres contra {len(entero)}"))

    # Un último tramo muy corto se une al anterior, porque sonaría a un error de envío.
    con_huerfano = "\n\n".join([PARRAFO] * 6) + "\n\nCualquier cosa me avisas."
    tramos = nv.partir_en_tramos(con_huerfano)
    p.append(("un ultimo tramo diminuto se pega al anterior",
              len(nv._limpiar(tramos[-1])) >= nv.TRAMO_HUERFANO,
              f"el ultimo mide {len(nv._limpiar(tramos[-1]))}, "
              f"huerfano por debajo de {nv.TRAMO_HUERFANO}"))

    # Envío de las notas.
    de_verdad, nv.sintetizar = nv.sintetizar, _sintetizador_falso
    try:
        # Varias notas, porque con una sola el orden y el envío por tramo no se comprobarían.
        # Se une con SALTO: un separador roto deja el troceo sin párrafos.
        varias = SALTO.join([PARRAFO] * 12) + SALTO + (
            "Esta en https://ejemplo.com/uno y https://ejemplo.com/dos.")
        puente = PuenteFalso()
        salio = await nv.mandar(puente, "1@s.whatsapp.net", varias)
        envios = puente.ficheros

        p.append(("mandar() dice que salio", salio is True, str(salio)))
        p.append(("cada tramo va en su propio envio",
                  len(envios) == len(nv.partir_en_tramos(varias)) >= 3,
                  f"{len(envios)} envio(s)"))
        # Sin `ptt` y sin el mimetype de Opus, WhatsApp muestra un adjunto descargable
        # en vez de una nota de voz con reproductor.
        p.append(("van marcadas como NOTA DE VOZ, no como fichero adjunto",
                  all(e["ptt"] is True for e in envios),
                  str([e["ptt"] for e in envios])))
        p.append(("con el mimetype de Opus",
                  all("ogg" in e["mimetype"] and "opus" in e["mimetype"]
                      for e in envios),
                  envios[0]["mimetype"] if envios else "(nada)"))
        # Sin duración, la nota marca 0:00 y no se puede adelantar.
        p.append(("con la duracion puesta",
                  all(e["seconds"] > 0 for e in envios),
                  str([e["seconds"] for e in envios])))
        p.append(("y con las 64 barritas de la forma de onda",
                  all(len(e["waveform"]) == 64 and max(e["waveform"]) <= 100
                      for e in envios),
                  f"{len(envios[0]['waveform'])} bytes" if envios else "(nada)"))
        p.append(("el fichero existia de verdad cuando se mando",
                  all(e["existia"] for e in envios),
                  str([e["bytes"] for e in envios])))
        # Las notas deben llegar en su orden: una historia al revés no es la misma.
        p.append(("las notas van numeradas y en orden",
                  [os.path.basename(e["path"]) for e in envios]
                  == sorted(os.path.basename(e["path"]) for e in envios),
                  str([os.path.basename(e["path"]) for e in envios])))
        # Mientras graba, el estado es 'grabando audio' y al terminar se apaga.
        p.append(("mientras graba, WhatsApp dice 'grabando audio', no 'escribiendo'",
                  puente.presencias and puente.presencias[0] == (True, True),
                  str(puente.presencias)))
        p.append(("y se apaga cuando termina, no se deja colgada",
                  puente.presencias and puente.presencias[-1][0] is False,
                  str(puente.presencias)))
        p.append(("los enlaces salen DESPUES, en un mensaje aparte",
                  puente.textos == ["https://ejemplo.com/uno\nhttps://ejemplo.com/dos"],
                  str(puente.textos)))
        # Los ficheros .ogg temporales no deben quedar en el disco.
        p.append(("no queda ni un fichero temporal detras",
                  not any(os.path.exists(e["path"]) for e in envios),
                  os.path.dirname(envios[0]["path"]) if envios else "(nada)"))

        # Si el envío de voz falla, el texto no se pierde. Quien llama solo se atreve a
        # mandar voz porque un False le devuelve el texto escrito.
        roto = PuenteFalso(falla_en=2)
        malo = await nv.mandar(roto, "1@s.whatsapp.net", "\n\n".join([PARRAFO] * 8))
        p.append(("si una nota no sale, mandar() devuelve False",
                  malo is False, f"devolvio {malo} tras {len(roto.ficheros)} envio(s)"))
        p.append(("y no manda los enlaces de un envio a medias",
                  roto.textos == [], str(roto.textos)))

        # Si la voz no puede, `mandar_o_escribir` manda el texto. Devuelve `(hablado, salio)`: una
        # tupla nunca es False, hay que desempaquetarla.
        respaldo = PuenteFalso(falla_en=1)
        # Con `pedido=True` se intenta la voz antes de caer al texto. Sin él, el texto sale
        # sin intentar la nota.
        hablado, salio = await nv.mandar_o_escribir(respaldo, "1@s.whatsapp.net", LARGO, pedido=True)
        p.append(("mandar_o_escribir cae al texto si la voz falla",
                  hablado is False and salio is True and respaldo.textos == [LARGO] and len(respaldo.ficheros) == 1,
                  f"hablado={hablado}, salio={salio}, {len(respaldo.textos)} texto(s), "
                  f"{len(respaldo.ficheros)} nota(s) intentadas"))

        corto = PuenteFalso()
        hablado, salio = await nv.mandar_o_escribir(corto, "1@s.whatsapp.net", CORTO)
        p.append(("y lo que Atlas no pidio en voz sale escrito sin sintetizar nada",
                  hablado is False and salio is True and corto.ficheros == []
                  and corto.textos == [CORTO],
                  f"{len(corto.ficheros)} nota(s), {len(corto.textos)} texto(s), "
                  f"salio={salio}"))
    finally:
        nv.sintetizar = de_verdad

    # Go debe recibir los tres campos, aunque Python los envíe. La prueba lee `whatsapp/`, no
    # `atlas/`, que es una copia vieja.
    go = io.open(os.path.join(MODULO, "servidor", "whatsapp", "wa_enviar_fichero.go"),
                 encoding="utf-8").read()
    ordenes = io.open(os.path.join(MODULO, "servidor", "whatsapp", "wa_ordenes.go"),
                      encoding="utf-8").read()
    p.append(("y Go sabe pintar 'grabando audio'",
              "types.ChatPresenceMediaAudio" in ordenes
              and 'm["audio"]' in ordenes,
              "wa_ordenes.go · typing"))
    p.append(("Go lee ptt, seconds y waveform de la orden",
              all(x in go for x in ('m["ptt"]', 'm["seconds"]', 'm["waveform"]')),
              "wa_enviar_fichero.go · vozDe()"))
    p.append(("y los pone en el AudioMessage",
              "audio.Seconds = proto.Uint32(" in go
              and "audio.Waveform = voz.rayitas" in go
              and "proto.Bool(voz.esNota" in go,
              "Seconds · Waveform · PTT"))
    py = io.open(os.path.join(MODULO, "puente_go.py"), encoding="utf-8").read()
    p.append(("y el puente manda la forma de onda en base64 (JSON no lleva bytes)",
              "base64.b64encode(waveform)" in py,
              "puente_go.send_file"))

    # Comprueba que el cableado existe: un módulo que nadie llama no manda ninguna nota.
    agente = io.open(os.path.join(MODULO, "agente.py"), encoding="utf-8").read()
    # Decide la etiqueta `voz`, no la longitud del texto, también en el canal admin. No hay
    # `preferencia` ni modo guardado.
    p.append(("las respuestas a contactos pasan por aqui",
              "notas_de_voz.decidir(texto, pedido_voz)" in agente
              and "notas_de_voz.mandar(puente, chat_id, texto)" in agente,
              "agente.py · _enviar_con_reintentos"))
    bucle = io.open(os.path.join(RAIZ, "core", "conversational_loop.py"),
                    encoding="utf-8").read()
    p.append(("y las del canal admin tambien, solo con la etiqueta de Atlas",
              "notas_de_voz.mandar_o_escribir(bridge, chat_id, texto, pedido=pedido_voz)" in bucle
              and "notas_de_voz.decidir(texto, pedido_voz)" in bucle
              and "voz_con_el_dueno()" not in bucle,
              "conversational_loop.py · _enviar_a_whatsapp"))

    print("=" * 68)
    mal = 0
    for que, ok, det in p:
        mal += (not ok)
        print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
    print("=" * 68)
    print(f"  {len(p) - mal}/{len(p)} bien")
    return 1 if mal else 0


raise SystemExit(asyncio.run(main()))
