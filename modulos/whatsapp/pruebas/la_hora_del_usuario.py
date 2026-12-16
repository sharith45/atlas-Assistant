# -*- coding: utf-8 -*-
"""Comprueba que la hora de Atlas es la del usuario, no la de la máquina donde corre.

No usa red ni la libreta real.
"""
from __future__ import annotations

import ast
import asyncio
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from core import entorno                                      # noqa: E402
from core.prompt_manager import PromptManager                 # noqa: E402
from modulos.whatsapp import agente                           # noqa: E402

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
            print(f"        -> {detalle}")


# Zona horaria simulada: sustituye las lecturas de `core/entorno.py` (disco y PC) y vacía la
# memoria entre casos.

class _ZonaAislada:

    def __enter__(self):
        self.carpeta = tempfile.mkdtemp(prefix="atlas_zona_")
        self.fichero = os.path.join(self.carpeta, "zona_horaria.json")
        self._real = (
            entorno._fichero_de_zona,
            entorno._nodo_conectado,
            entorno._es_esta_maquina_la_del_usuario,
            entorno._preguntar_zona_a_la_pc,
            os.environ.get("ZONA_HORARIA_USUARIO"),
        )
        entorno._fichero_de_zona = lambda: self.fichero
        entorno._nodo_conectado = lambda: None
        entorno._es_esta_maquina_la_del_usuario = lambda: False
        entorno._preguntar_zona_a_la_pc = lambda nodo: None
        os.environ.pop("ZONA_HORARIA_USUARIO", None)
        self.olvidar()
        return self

    def olvidar(self):
        """Como si Atlas acabara de arrancar sin saber nada."""
        entorno._zona_en_memoria = None
        entorno._zona_leida_del_disco = False
        entorno._ultimo_intento_zona = 0.0
        entorno._preguntando_zona = False
        try:
            os.remove(self.fichero)
        except OSError:
            pass

    def recordar(self, iana: str, desfase_min: int, equipo: str = "PC-DEL-DUENO",
                 hace_segundos: float = 10.0, anterior: str = ""):
        """Deja escrito en disco lo que la PC reporto la ultima vez."""
        datos = {"iana": iana, "nombre": iana, "desfase_min": desfase_min,
                 "equipo": equipo, "cuando": time.time() - hace_segundos}
        if anterior:
            datos["anterior"] = {"nombre": anterior, "desfase_min": 0,
                                 "hasta": time.time() - hace_segundos}
        with open(self.fichero, "w", encoding="utf-8") as f:
            json.dump(datos, f)
        entorno._zona_en_memoria = None
        entorno._zona_leida_del_disco = False

    def pc_conectada(self, nombre: str = "PC-DEL-DUENO", sistema: str = "windows amd64"):
        entorno._nodo_conectado = lambda: type(
            "NodoDeMentira", (), {"name": nombre, "os_info": sistema, "node_id": "n1"})()

    def __exit__(self, *_):
        (entorno._fichero_de_zona, entorno._nodo_conectado,
         entorno._es_esta_maquina_la_del_usuario,
         entorno._preguntar_zona_a_la_pc, env) = self._real
        if env is None:
            os.environ.pop("ZONA_HORARIA_USUARIO", None)
        else:
            os.environ["ZONA_HORARIA_USUARIO"] = env
        entorno._zona_en_memoria = None
        entorno._zona_leida_del_disco = False
        shutil.rmtree(self.carpeta, ignore_errors=True)
        return False


# Instante fijo, para no depender de la hora de ejecución.
MOMENTO = datetime.datetime(2026, 9, 18, 3, 58, tzinfo=datetime.timezone.utc).timestamp()


print("=" * 68)
print("  LA HORA QUE ATLAS DICE ES LA DEL USUARIO, NO LA DE LA MAQUINA")
print("=" * 68)


# Lo que contesta la PC.

print("\n[1] SE ENTIENDE LO QUE CONTESTA LA PC, Y NO ENTRA CRUDO EN EL PROMPT")

comprobar("PowerShell da los minutos pelados ('-300')",
          entorno._minutos_de_desfase("-300") == -300)
comprobar("y `date +%z` los da pegados ('-0500'): misma respuesta",
          entorno._minutos_de_desfase("-0500") == -300,
          "no hay que escribir la cuenta dos veces en dos shells")
comprobar("media hora tambien ('+0530' = India)",
          entorno._minutos_de_desfase("+0530") == 330)
comprobar("UTC es cero, no 'no se sabe'", entorno._minutos_de_desfase("0") == 0)
comprobar("y lo que no es un numero no se inventa",
          entorno._minutos_de_desfase("manana") is None
          and entorno._minutos_de_desfase("") is None)

lectura = entorno._leer_sonda(
    "algo de ruido\nATLASTZ|SA Pacific Standard Time|America/Bogota|-300\n")
comprobar("se lee la linea de la sonda entre el ruido de la consola",
          lectura == {"nombre": "SA Pacific Standard Time",
                      "iana": "America/Bogota", "desfase_min": -300},
          str(lectura))

sin_iana = entorno._leer_sonda("ATLASTZ|CEST|CEST|+0200")
comprobar("un nombre corto ('CEST') no se confunde con un IANA",
          sin_iana is not None and sin_iana["iana"] == "" and sin_iana["desfase_min"] == 120,
          "sin barra no sirve para convertir; queda el desfase")

comprobar("sin linea de sonda no se devuelve nada",
          entorno._leer_sonda("powershell: no se reconoce Get-TimeZone") is None)
comprobar("y un desfase imposible se descarta en vez de creerselo",
          entorno._leer_sonda("ATLASTZ|X|Y|-9999") is None,
          "ningun huso pasa de +/-840 minutos")

sucio = entorno._leer_sonda("ATLASTZ|<script>alert(1)</script>|America/Bogota|-300")
comprobar("lo que llega de la PC se limpia antes de acabar en un prompt",
          sucio is not None and sucio["nombre"] == "",
          "esto se inyecta en el system prompt: no entra crudo")


# Orden de las fuentes de la zona horaria del usuario.

print("\n[2] DE DONDE SALE LA VERDAD, Y EN QUE ORDEN")

with _ZonaAislada() as z:
    zona = entorno.zona_del_usuario()
    comprobar("sin PC, sin memoria y sin .env: no se sabe, y se dice",
              zona.origen == "desconocida" and zona.tz is None, zona.origen)

    frase = entorno.fecha_y_hora_para_prompt()
    comprobar("y el prompt avisa de que esa hora es la del SERVIDOR",
              "SERVIDOR" in frase and "no la de tu" in frase,
              frase[:90])
    comprobar("y le dice al usuario como arreglarlo (encender el ejecutable)",
              "ejecutable" in frase, "es lo que pidio el dueno con esas palabras")

    # El .env admite un desfase fijo (`-05:00`) o un nombre IANA.
    # El nombre IANA solo se prueba si la máquina tiene la base de datos de husos.
    os.environ["ZONA_HORARIA_USUARIO"] = "-05:00"
    z.olvidar()
    zona = entorno.zona_del_usuario()
    comprobar("con solo el .env, se usa el .env (desfase fijo)",
              zona.origen == "env" and zona.tz is not None, zona.origen)

    os.environ["ZONA_HORARIA_USUARIO"] = "America/Bogota"
    z.olvidar()
    zona = entorno.zona_del_usuario()
    comprobar("y tambien admite un nombre de huso",
              zona.origen == "env" and zona.tz is not None, zona.origen)

    # Si la PC reporta una zona distinta a la del .env, gana lo que reporta la PC.
    # Una declaración puede quedar desactualizada sin avisar.
    z.recordar("Europe/Rome", 120)
    zona = entorno.zona_del_usuario()
    comprobar("se fue a Italia y apago la PC: gana lo que reporto la PC, no el .env",
              zona.origen == "recordada" and "Rome" in zona.nombre,
              f"{zona.origen} / {zona.nombre}")

    frase = entorno.fecha_y_hora_para_prompt()
    comprobar("y se dice que es RECORDADA, con de cuando, no como si fuera de ahora",
              "zona que report" in frase and "su PC" in frase, frase[-130:])

    z.pc_conectada()
    z.recordar("Europe/Rome", 120, hace_segundos=5.0)
    zona = entorno.zona_del_usuario()
    comprobar("con la PC conectada y recien leida, la zona es 'de ahora'",
              zona.origen == "pc", zona.origen)

    del os.environ["ZONA_HORARIA_USUARIO"]


# Conversión de un mismo instante con el reloj de cada sitio.

print("\n[3] EL MISMO INSTANTE, LEIDO CON EL RELOJ DE CADA SITIO")

with _ZonaAislada() as z:
    z.recordar("America/Bogota", -300)
    en_colombia = agente._cuando_se_dijo(MOMENTO)
    z.recordar("Europe/Rome", 120)
    en_italia = agente._cuando_se_dijo(MOMENTO)

    comprobar("las 03:58 UTC del viernes son el JUEVES para quien esta en Colombia",
              en_colombia == "17/09/2026 22:58", en_colombia)
    comprobar("y las 05:58 del viernes para quien esta en Italia",
              en_italia == "18/09/2026 05:58", en_italia)
    comprobar("o sea que el sello sigue al usuario, no a la maquina",
              en_colombia != en_italia,
              "con `fromtimestamp` pelado los dos salian iguales")

    # Los dos relojes del prompt de contactos deben usar la misma zona: si no, los
    # sellos se desplazan y un mensaje reciente puede parecer de ayer.
    sello = reloj = esperado = ""
    for _ in range(3):                       # por si cae justo en un cambio de minuto
        reloj = agente._hora_de_ahora()
        sello = agente._cuando_se_dijo(time.time())
        fecha, hora = reloj.split(", ")[1][:10], reloj.split(", ")[1][11:16]
        esperado = f"{fecha[8:10]}/{fecha[5:7]}/{fecha[:4]} {hora}"
        if sello == esperado:
            break
    comprobar("el sello del historial y la hora del prompt salen del mismo reloj",
              sello == esperado, f"sello={sello} prompt={reloj}")


# La zona horaria no se muestra al prompt de un contacto.

print("\n[4] LA ZONA NO SE LE ESCAPA AL PROMPT DE UN CONTACTO")

with _ZonaAislada() as z:
    z.recordar("Europe/Rome", 120)
    corta = entorno.fecha_y_hora_del_usuario()
    larga = entorno.fecha_y_hora_para_prompt()

    comprobar("la version corta no dice donde esta el usuario",
              "Rome" not in corta and "Europe" not in corta and "UTC" not in corta,
              corta)
    comprobar("pero la de Atlas si: ella sabe donde vive su dueno",
              "Rome" in larga, larga[:70])
    comprobar("y el prompt del contacto usa la corta",
              "Rome" not in agente._hora_de_ahora(), agente._hora_de_ahora())

    # llamadas.py quita los tres últimos caracteres (los segundos) de esta hora.
    # El formato debe terminar siempre en `:SS` o se cortarían los minutos.
    comprobar("el formato sigue terminando en segundos (llamadas.py hace [:-3])",
              bool(re.fullmatch(r"\w+, \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", corta)),
              corta)
    comprobar("y al quitarle los tres ultimos queda una hora entera",
              bool(re.fullmatch(r"\w+, \d{4}-\d{2}-\d{2} \d{2}:\d{2}", corta[:-3])),
              corta[:-3])


# Un cambio de zona horaria se registra en vez de ignorarse.

print("\n[5] SI CAMBIA DE HUSO, ATLAS SE ENTERA EN VEZ DE TRAGARSELO")

with _ZonaAislada() as z:
    z.recordar("America/Bogota", -300)
    entorno._guardar_zona({"iana": "Europe/Rome", "nombre": "Europe/Rome",
                           "desfase_min": 120}, "PC-DEL-DUENO")
    guardado = json.load(open(z.fichero, encoding="utf-8"))
    comprobar("la zona nueva le gana a la recordada en cuanto la PC la reporta",
              entorno.zona_del_usuario().nombre == "Europe/Rome",
              entorno.zona_del_usuario().nombre)
    comprobar("al cambiar de zona se apunta cual era la de antes",
              (guardado.get("anterior") or {}).get("nombre") == "America/Bogota",
              str(guardado.get("anterior")))
    comprobar("y el prompt lo cuenta: se movio",
              "antes estaba en America/Bogota" in entorno.fecha_y_hora_para_prompt(),
              "el dueno pidio justo esto")

    entorno._guardar_zona({"iana": "Europe/Rome", "nombre": "Europe/Rome",
                           "desfase_min": 120}, "PC-DEL-DUENO")
    guardado = json.load(open(z.fichero, encoding="utf-8"))
    comprobar("pero leer dos veces la MISMA zona no es una mudanza",
              (guardado.get("anterior") or {}).get("nombre") == "America/Bogota",
              "se conserva la de verdad, no se inventa una nueva")


# Consultar la zona a la PC no bloquea el turno.

print("\n[6] PREGUNTARLE LA ZONA A LA PC NO CUELGA LA CONVERSACION")

with _ZonaAislada() as z:
    z.pc_conectada()
    z.recordar("America/Bogota", -300, hace_segundos=99999.0)   # caducada: toca preguntar

    llamadas = []

    def _sonda_lenta(nodo):
        llamadas.append(time.time())
        time.sleep(1.5)  # Simula una PC que no responde.

    entorno._preguntar_zona_a_la_pc = _sonda_lenta
    arranque = time.time()
    zona = entorno.zona_del_usuario()
    tardanza = time.time() - arranque

    comprobar("el turno sigue sin esperar a la PC", tardanza < 0.5,
              f"{tardanza * 1000:.0f} ms")
    comprobar("y mientras tanto contesta con lo que ya sabia",
              zona.tz is not None, zona.origen)
    time.sleep(0.2)
    comprobar("pero la consulta si se lanzo, en otro hilo", len(llamadas) == 1,
              f"{len(llamadas)} llamada(s)")


# Comprueba con el árbol de sintaxis que ningún sitio arme la hora con `now()` sin zona.

print("\n[7] LOS SITIOS QUE ARMAN LA HORA DEL PROMPT YA NO MIRAN LA MAQUINA")


def _funcion(ruta: str, nombre: str):
    with open(os.path.join(RAIZ, ruta), "r", encoding="utf-8") as f:
        arbol = ast.parse(f.read())
    for n in ast.walk(arbol):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == nombre:
            return n
    return None


def _mira_el_reloj_local(valor) -> bool:
    """Indica si la expresión llama a `now()`/`today()` sin zona."""
    for c in ast.walk(valor):
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) \
                and c.func.attr in ("now", "today") and not c.args:
            return True
    return False


def _usa_alguno(valor, nombres: set) -> bool:
    return any(isinstance(c, ast.Name) and c.id in nombres for c in ast.walk(valor))


def _contagiadas_por_el_reloj_local(nodo) -> set:
    """Devuelve los nombres que acaban valiendo la hora de la máquina, aunque sea por rodeos.

    Sigue las asignaciones hasta que no aparezcan nombres nuevos.
    """
    sucias: set = set()
    while True:
        antes = len(sucias)
        for n in ast.walk(nodo):
            if not isinstance(n, ast.Assign):
                continue
            if not (_mira_el_reloj_local(n.value) or _usa_alguno(n.value, sucias)):
                continue
            sucias |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        if len(sucias) == antes:
            return sucias


def _asigna_desde_el_reloj_local(nodo, variable: str) -> bool:
    """Indica si la variable recibe la hora de la máquina, aunque sea por rodeos."""
    return variable in _contagiadas_por_el_reloj_local(nodo)


bucle = _funcion("core/conversational_loop.py", "get_chat_messages")
comprobar("se encuentra `get_chat_messages`", bucle is not None)
if bucle is not None:
    comprobar("`local_time_str` ya no sale de `datetime.now()`",
              not _asigna_desde_el_reloj_local(bucle, "local_time_str"),
              "era la linea 357: la hora de la maquina en el prompt conversacional")

hora_wa = _funcion("modulos/whatsapp/agente.py", "_hora_de_ahora")
comprobar("se encuentra `_hora_de_ahora`", hora_wa is not None)
if hora_wa is not None:
    fuente = ast.dump(hora_wa)
    comprobar("y pide la hora a `core/entorno.py` antes que nada",
              "fecha_y_hora_del_usuario" in fuente,
              "el `datetime.now()` que queda es el respaldo de emergencia")


# Los prompts se cargan completos, sin marcadores sin sustituir.

print("\n[8] LOS PROMPTS SIGUEN CARGANDO SIN MARCADORES SUELTOS")

with _ZonaAislada() as z:
    z.recordar("America/Bogota", -300)
    prompt = PromptManager.get_whatsapp_contact_prompt("un contacto")["content"]
    comprobar("el prompt de contactos no deja `[[fecha y hora]]` sin sustituir",
              "[[fecha y hora]]" not in prompt)
    comprobar("y la hora que lleva dentro no dice la zona",
              "America/Bogota" not in prompt and "Bogota" not in prompt,
              "ese prompt esta escrito para no saber donde esta el dueno")

    with open(os.path.join(RAIZ, "prompts", "conversational", "conversational.md"),
              "r", encoding="utf-8") as f:
        conversacional = f.read()
    relleno = PromptManager._sustituir_perfil_de_usuario(
        conversacional, entorno.fecha_y_hora_para_prompt(), "", "")
    comprobar("el conversacional tampoco",
              "[[fecha y hora]]" not in relleno)
    comprobar("y ahi si va la zona, que es lo que Atlas tiene que saber",
              "Bogota" in relleno, "es SU prompt, no el de un tercero")


# `wiki/chat_session_YYYY_MM_DD.md` usa la fecha del usuario, igual que el diario.

print("\n[9] EL DIARIO Y LA SESION DE UN MISMO DIA SE LLAMAN IGUAL")

os.environ["GIT_SYNC_ENABLED"] = "false"
from core.obsidian_memory import ObsidianMemoryManager            # noqa: E402

with _ZonaAislada() as z:
    boveda = tempfile.mkdtemp(prefix="atlas_boveda_")
    try:
        z.recordar("America/Bogota", -300)
        memoria = ObsidianMemoryManager(vault_path=boveda, git_enabled=False)

        comprobar("las 03:58 UTC del viernes caen en el JUEVES de la boveda",
                  memoria._en_su_hora(MOMENTO).strftime("%Y_%m_%d") == "2026_09_17",
                  memoria._en_su_hora(MOMENTO).strftime("%Y_%m_%d"))

        z.recordar("Europe/Rome", 120)
        comprobar("y en el viernes para quien esta en Italia",
                  memoria._en_su_hora(MOMENTO).strftime("%Y_%m_%d") == "2026_09_18",
                  memoria._en_su_hora(MOMENTO).strftime("%Y_%m_%d"))

        diario = os.path.basename(memoria.get_today_file())
        comprobar("y el diario de hoy sale del mismo reloj que la sesion de hoy",
                  diario == f"diario_{memoria._hoy():%Y_%m_%d}.md", diario)

        # Estas funciones no deben usar el reloj de la máquina: `auto_ingest_raw_files`,
        # `_ingerir_crudo`, `_guardar_turnos` y `_aplicar_lo_nuevo`.
        for nombre in ("auto_ingest_raw_files", "_ingerir_crudo", "_guardar_turnos", "_aplicar_lo_nuevo"):
            ingesta = _funcion("core/obsidian_memory.py", nombre)
            comprobar(f"se encuentra `{nombre}`", ingesta is not None)
            if ingesta is not None:
                puertas = sorted({c.func.attr for c in ast.walk(ingesta)
                                  if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                                  and c.func.attr in ("now", "today", "fromtimestamp")})
                comprobar(f"y en `{nombre}` no queda ni un reloj de la maquina",
                          not puertas,
                          "quedan: " + ", ".join(puertas) if puertas
                          else "ni `today()` ni `fromtimestamp()` sueltos")
    finally:
        shutil.rmtree(boveda, ignore_errors=True)


# Al cortex de memoria se le indica el día actual para resolver «ayer».

print("\n[10] AL CORTEX DE MEMORIA SE LE DICE QUE DIA ES HOY")


class _CortexDeMentira:
    """Se queda con lo que se le manda al cortex. No llama a ningún modelo: el encargo se comprueba,
    no la respuesta.
    """

    def __init__(self, provider: str, model: str):
        self.provider = provider
        self.model = model
        self.mensajes = None

    async def chat_completion(self, mensajes, **_):
        self.mensajes = mensajes
        return {"success": False, "error": "en esta prueba no se llama al modelo"}


def _lo_que_se_le_manda_al_cortex(memoria) -> tuple:
    from core.config import get_model_for_role, get_provider_for_model
    modelo = get_model_for_role("memory_cortex")
    falso = _CortexDeMentira(get_provider_for_model(modelo), modelo)
    asyncio.run(memoria.load_background_context("que hicimos ayer ?", "", falso))
    if not falso.mensajes:
        return "", ""
    return (falso.mensajes[0]["content"], falso.mensajes[1]["content"])


# Desfase que hace que el día del usuario y el del servidor sean distintos,
# sea cual sea la hora de ejecución.
_utc = datetime.datetime.now(datetime.timezone.utc)
_DESFASE_QUE_CAMBIA_EL_DIA = "+14:00" if _utc.hour >= 12 else "-12:00"

with _ZonaAislada() as z:
    boveda = tempfile.mkdtemp(prefix="atlas_boveda_")
    try:
        os.environ["ZONA_HORARIA_USUARIO"] = _DESFASE_QUE_CAMBIA_EL_DIA
        z.olvidar()
        memoria = ObsidianMemoryManager(vault_path=boveda, git_enabled=False)

        hoy_del_usuario = entorno.ahora_del_usuario()
        ayer = (hoy_del_usuario - datetime.timedelta(days=1)).strftime("%Y_%m_%d")
        hoy = hoy_del_usuario.strftime("%Y_%m_%d")
        del_servidor = _utc.strftime("%Y-%m-%d")
        for nombre in (f"diario_{ayer}", f"chat_session_{ayer}", f"diario_{hoy}"):
            with open(os.path.join(memoria.wiki_dir, nombre + ".md"), "w", encoding="utf-8") as f:
                f.write(f"# {nombre}\n\nLo que se hablo.\n")

        instruccion, encargo = _lo_que_se_le_manda_al_cortex(memoria)

        comprobar("se le manda algo al cortex", bool(encargo))
        comprobar("el encargo dice que dia es hoy", "### HOY ES" in encargo,
                  "antes llevaba el mensaje, el historial y el catalogo, y ninguna fecha")
        comprobar("y es el dia DEL USUARIO, no el del servidor",
                  hoy_del_usuario.strftime("%Y-%m-%d") in encargo
                  and del_servidor not in encargo.split("### ULTIMO")[0],
                  f"usuario={hoy_del_usuario:%Y-%m-%d} servidor={del_servidor}")
        comprobar("con eso, 'ayer' ya se puede resolver contra el catalogo",
                  f"diario_{ayer}" in encargo and f"chat_session_{ayer}" in encargo,
                  f"ayer = {ayer}")
        comprobar("y se le dice que los diarios llevan la fecha en el nombre",
                  "chat_session_" in instruccion and "Ayer" in instruccion)
        comprobar("y que 'que hicimos ayer' NO es el caso de cero notas",
                  "no es charla" in instruccion,
                  "la escala de CERO a CUATRO es del dueno: esto la usa, no la sustituye")
        comprobar("la escala del dueno sigue intacta",
                  "LA REGLA POR DEFECTO ES NO INYECTAR NADA" in instruccion
                  and "CUATRO es el tope duro" in instruccion)

        # Si se desconoce la zona del usuario, se avisa de que la fecha es la del servidor
        # y se dan los dos días probables.
        del os.environ["ZONA_HORARIA_USUARIO"]
        z.olvidar()
        _, encargo = _lo_que_se_le_manda_al_cortex(memoria)
        comprobar("sin saber su zona, se avisa de que esa fecha es la del servidor",
                  "SERVIDOR" in encargo.split("### ULTIMO")[0],
                  encargo.split("### ULTIMO")[0].strip()[-90:])
    finally:
        shutil.rmtree(boveda, ignore_errors=True)


print("\n" + "=" * 68)
print(f"  {bien} bien / {bien + mal}")
print("=" * 68)
raise SystemExit(1 if mal else 0)
