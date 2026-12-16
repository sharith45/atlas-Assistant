# -*- coding: utf-8 -*-
"""Comprueba las costuras de las pestañas Voz y WhatsApp: JavaScript, puente Python y manejador.

Uso: python -m modulos.whatsapp.pruebas.ajustes_voz
"""
from __future__ import annotations

import ast
import os
import re
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

bien = 0
mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"         {detalle}")


def main() -> int:
    ruta_servidor = os.path.join(RAIZ, "core", "web_server.py")
    ruta_panel = os.path.join(RAIZ, "web", "panel.html")
    with open(ruta_servidor, "r", encoding="utf-8") as f:
        servidor = f.read()
    with open(ruta_panel, "r", encoding="utf-8") as f:
        panel = f.read()

    print("\n== La interfaz se sigue pudiendo leer ==")
    try:
        ast.parse(servidor)
        comprobar("core/web_server.py compila", True)
    except SyntaxError as e:
        comprobar("core/web_server.py compila", False, f"línea {e.lineno}: {e.msg}")
        return 1

    print("\n== Las pestañas existen ==")
    for nombre, etiqueta in (("voz", "Voz"), ("whatsapp", "WhatsApp")):
        comprobar(f"botón de «{etiqueta}»",
                  f"switchSettingsSubTab('{nombre}')" in panel)
        comprobar(f"sección de «{etiqueta}»",
                  f"settings-section-{nombre}" in panel)

    # Las pestañas de Ajustes se listan en `SUBTABS_AJUSTES`: un botón que falte
    # en esa lista no hace nada.
    m = re.search(r"const SUBTABS_AJUSTES = \[([^\]]*)\]", panel)
    comprobar("las pestañas están en una sola lista", bool(m))
    if m:
        listadas = set(re.findall(r"'([a-z]+)'", m.group(1)))
        botones = set(re.findall(r"switchSettingsSubTab\('([a-z]+)'\)", panel))
        # `'perfil'` también aparece como valor por defecto al pintar, por eso solo se exige
        # que ningún botón falte en la lista.
        faltan = botones - listadas
        comprobar("ningún botón se quedó fuera de la lista",
                  not faltan, f"fuera: {sorted(faltan)}" if faltan else
                  f"{len(listadas)} pestañas: {sorted(listadas)}")

    print("\n== La costura JS -> Python ==")
    # Cada botón envía un prefijo por console.log que Python reconoce. Un carácter de
    # diferencia hace que el botón no haga nada, sin ningún error.
    COSTURAS = [
        ("GUARDAR_VOZ:", "guardar_la_voz"),
        ("PROBAR_VOZ:", "probar_la_voz"),
        ("GUARDAR_ESCUCHA:", "guardar_la_escucha"),
        ("GUARDAR_WA_PROMPT:", "guardar_prompt_de_whatsapp"),
    ]
    # El console.log del botón solo viaja si su prefijo está en `actionPrefixes`. Un prefijo que
    # falte en esa lista falla en silencio.
    m_lista = re.search(r"const actionPrefixes = \[(.*?)\]", panel, re.S)
    comprobar("el panel tiene su lista de prefijos que sí viajan", bool(m_lista))
    permitidos = set(re.findall(r'"([^"]+)"', m_lista.group(1))) if m_lista else set()
    for prefijo, metodo in COSTURAS:
        # Se busca `console.log(` completo: el prefijo suelto también aparece en `actionPrefixes`,
        # y daría verde con el botón borrado.
        comprobar(f"el JS manda «{prefijo}»", f'console.log("{prefijo}"' in panel)
        comprobar(f"el panel deja viajar «{prefijo}»", prefijo in permitidos)
        comprobar(f"el puente reconoce «{prefijo}»",
                  f'message.startswith("{prefijo}")' in servidor)
        comprobar(f"existe el manejador {metodo}()",
                  f"def {metodo}(" in servidor)

    print("\n== La vista recibe lo que necesita pintar ==")
    comprobar("renderSettings acepta el estado de la voz",
              "vozEstado, waPrompt" in panel)
    comprobar("Python se lo manda",
              "_estado_de_la_voz()" in servidor and "_leer_prompt_de_whatsapp()" in servidor)
    # El número de argumentos que manda Python debe coincidir con los de `renderSettings`
    # en JavaScript: si no, la pestaña sale vacía sin error.
    m_js = re.search(r"function renderSettings\(([^)]*)\)", panel)
    m_py = re.search(r'f"renderSettings\((.*?)\);"', servidor, re.S)
    if m_js and m_py:
        n_js = len([x for x in m_js.group(1).split(",") if x.strip()])
        n_py = m_py.group(1).count("json.dumps(")
        comprobar("cuadran los argumentos entre JS y Python",
                  n_js == n_py, f"JS pide {n_js}, Python manda {n_py}")
    else:
        comprobar("cuadran los argumentos entre JS y Python", False,
                  "no encontré una de las dos firmas")

    print("\n== El catálogo de voces está enchufado ==")
    from core import voice
    comprobar("existe catalogo_de_voces()", hasattr(voice, "catalogo_de_voces"))
    comprobar("VozAtlas se puede cambiar en caliente",
              hasattr(voice.VozAtlas, "aplicar_ajustes"))
    # Debe llamarse `voces_disponibles()` al armar el estado de la vista; si no, el catálogo no se
    # usa.
    comprobar("la interfaz llama al catálogo de verdad",
              "catalogo_de_voces" in servidor,
              "antes existía voces_disponibles() y no la usaba nadie")

    print("\n== La voz ya no está clavada en el código ==")
    with open(os.path.join(RAIZ, "core", "voice.py"), "r", encoding="utf-8") as f:
        voz_src = f.read()
    comprobar("la voz sale del entorno", 'os.getenv("ATLAS_VOZ_NOMBRE")' in voz_src)
    comprobar("la velocidad se aplica de verdad",
              "rate=self.velocidad" in voz_src,
              "en llamadas la constante existía y NO se pasaba a Communicate")
    comprobar("el tono se aplica de verdad", "pitch=self.tono" in voz_src)

    print("\n== El prompt de WhatsApp se puede leer y no se pierde ==")
    ruta_md = os.path.join(RAIZ, "prompts", "whatsapp", "whatsapp.md")
    hay = os.path.exists(ruta_md)
    comprobar("prompts/whatsapp/whatsapp.md está donde la interfaz lo busca", hay,
              f"{os.path.getsize(ruta_md)} bytes" if hay else ruta_md)
    # Se guarda una copia antes de sobrescribir el prompt de WhatsApp: el cuadro de texto puede
    # borrarse entero con Ctrl+A.
    comprobar("se guarda una copia antes de sobrescribir",
              '".bak"' in servidor or '".bak"' in panel,
              "guardar_prompt_de_whatsapp() abre el .md en 'w' y escribe encima; "
              "no queda copia en ninguna de las dos mitades")
    comprobar("no se guarda vacío (el guardia del navegador)",
              "if (!texto.trim())" in panel,
              "web/panel.html: guardarElPromptDeWhatsapp()")
    # El guardia va también en el servidor: guardar_prompt_de_whatsapp() escribe en «w» lo que le
    # llegue, y otro emisor podría vaciar el prompt.
    comprobar("...y tambien el guardia de quien escribe el fichero",
              "if not texto.strip():" in servidor or "if not (texto or \"\").strip():" in servidor,
              "core/web_server.py: guardar_prompt_de_whatsapp() escribe lo que le llegue")
    # Al guardar hay que vaciar la caché del gestor de prompts.
    comprobar("se le tira el caché al gestor de prompts",
              'PromptManager._cache.pop("whatsapp/whatsapp.md"' in servidor,
              "sin esto guardaría bien y los chats seguirían con el texto viejo")

    # Interruptor de voz: permite que Atlas solo escriba, sin hablar.
    comprobar("existe el interruptor en Ajustes → Voz", 'id="voz-encendida"' in panel)
    comprobar("y viaja al guardar la voz", "encendida: g('voz-encendida')" in panel)
    comprobar("el panel enseña el estado de verdad, no siempre «encendida»",
              "v.encendida" in panel,
              "un interruptor que dice lo contrario de lo que pasa es peor que ninguno")

    # Apagar la voz envía «0», que es falso: los demás ajustes se omiten si llegan vacíos,
    # y con esa regla la voz nunca se apagaría.
    comprobar("apagarla se guarda igual que encenderla",
              'datos.get("encendida") is not None' in servidor,
              'con `if valor:` un "0" se descarta y no se apaga nunca')
    comprobar("y se aplica en caliente, sin reiniciar", "encendida=encendida" in servidor)

    with open(os.path.join(RAIZ, "core", "voice.py"), encoding="utf-8") as f:
        voz_py = f.read()
    comprobar("la regla vive en `core/voice.py`, no repetida en la ventana",
              "def voz_encendida(" in voz_py
              and "from core.voice import voz_encendida" in servidor,
              "dos getenv distintos son dos sitios que pueden decir cosas distintas")
    # Encenderla no basta con poner `self.activa` a True: sin edge-tts o pygame
    # la voz no podría hablar y fallaría en cada turno en vez de callarse.
    comprobar("volver a encenderla respeta si hay audio o no",
              "self.activa = self._hay_audio and bool(encendida)" in voz_py)
    # Al apagar la voz se calla en el acto. Se busca la llamada en el árbol de aplicar_ajustes, no
    # por posición de caracteres.
    _ajustes = next((n for n in ast.walk(ast.parse(voz_py))
                     if isinstance(n, ast.FunctionDef) and n.name == "aplicar_ajustes"), None)
    comprobar("y al apagarla se calla en el acto",
              bool(_ajustes) and any(
                  isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "detener"
                  for n in ast.walk(_ajustes)),
              "si no, termina de decir el párrafo que tuviera empezado")

    print(f"\n  {bien} bien, {mal} mal\n")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
