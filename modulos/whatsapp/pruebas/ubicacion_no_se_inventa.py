# -*- coding: utf-8 -*-
"""Una ubicación vieja no se da como actual; sin PC, no se inventa.

El túnel y el vigía son falsos; el guion de PowerShell solo corre en Windows.
"""
from __future__ import annotations

import ast
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unicodedata

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

import core.entorno as entorno          # noqa: E402
import core.location as location        # noqa: E402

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


def pide(nombre: str):
    """Devuelve la función `nombre` del módulo, o None si no existe.

    No se usa `from ... import`: así el banco sale en rojo con el motivo en vez de reventar.
    """
    return getattr(location, nombre, None)


# La caché va a una carpeta temporal, nunca a `datos/`: no debe dejar
# coordenadas falsas en el fichero real.
_TMP = tempfile.mkdtemp(prefix="atlas_banco_ubi_")
location._CACHE_PATH = os.path.join(_TMP, "ubicacion.json")

# Sitio de prueba con nombre reconocible. Las coordenadas son el centro
# geográfico de Colombia, redondeadas.
_SITIO = "Sincelejo, Sucre, Colombia"
_LAT, _LON = 4.57, -74.29


def poner_cache(lugar, hace_segundos=None, lat=_LAT, lon=_LON):
    location._cache.update({
        "lat": None if lugar is None else lat,
        "lon": None if lugar is None else lon,
        "accuracy": 80.0,
        "lugar": lugar,
        "ts": 0.0 if hace_segundos is None else (time.time() - hace_segundos),
        # Borra el rastro del último intento en cada caso: si quedara, un fallo
        # previo enfriaría la prueba siguiente y daría verde sin medir nada.
        "ts_intento": 0.0,
        "motivo_fallo": "",
    })


def sin_pc():
    """Escenario: Atlas en el servidor y la PC apagada."""
    location._WINSDK_OK = False
    entorno.pc_windows_disponible = lambda: False


def con_pc():
    """Escenario: Atlas en el servidor y la PC conectada por el Sentinel."""
    location._WINSDK_OK = False
    entorno.pc_windows_disponible = lambda: True


print("=" * 68)
print("  LA UBICACION NO SE INVENTA NI SE HEREDA DE HACE MESES")
print("=" * 68)


# Caso 1: una ciudad de hace meses.

print("\n[1] UN SITIO VIEJO NO SE CUENTA EN PRESENTE")

_para_prompt = pide("ubicacion_para_prompt")
_con_edad = pide("lugar_con_antiguedad")

sin_pc()
poner_cache(_SITIO, hace_segundos=92 * 86400)

# No basta con comprobar que la función exista: se mira lo que devuelve.
_responde = _para_prompt or pide("cached_place_name")
_respuesta = str((_responde() if _responde else "") or "")
comprobar("preguntado por donde esta, el modulo no contesta la ciudad y ya",
          bool(_respuesta) and _respuesta.strip() != _SITIO, repr(_respuesta[:80]))
comprobar("y la respuesta dice algo de cuando o de que no se puede comprobar",
          any(p in _respuesta.lower() for p in ("no lo sabes", "hace ", "última vez", "ultima vez")),
          repr(_respuesta[:80]))

if _para_prompt is None:
    comprobar("existe una forma de contar la ubicacion sin mentir", False,
              "core.location no expone `ubicacion_para_prompt`")
else:
    texto = _para_prompt()
    comprobar("no se sirve el nombre pelado de la ciudad",
              texto.strip() != _SITIO, repr(texto[:90]))
    comprobar("se dice con todas las letras que ahora mismo no se sabe",
              "no lo sabes" in texto.lower(), repr(texto[:60]))
    comprobar("y se pide abrir el ejecutable, que es lo unico que lo arregla",
              "ejecutable" in texto.lower(), "lo que pidio el dueno")
    comprobar("si se menciona el sitio viejo, va con su antiguedad",
              (_SITIO not in texto) or ("92 d" in texto),
              repr(texto[-120:]))
    comprobar("y contado en pasado, nunca como donde esta",
              "estaba en" in texto.lower() or _SITIO not in texto,
              "'estaba en', no 'esta en'")

# Lo mismo para el sitio que se pasa al navegador en formularios: no puede ir sin su antigüedad.
_da_el_sitio = _con_edad or pide("cached_place_name")
_sitio_dado = str((_da_el_sitio() if _da_el_sitio else "") or "")
comprobar("el sitio que se le pasa al navegador tampoco va pelado",
          _sitio_dado.strip() != _SITIO, repr(_sitio_dado[:90]))

if _con_edad is None:
    comprobar("el ultimo sitio conocido se puede pedir CON su fecha", False,
              "core.location no expone `lugar_con_antiguedad`")
else:
    con_fecha = _con_edad()
    comprobar("`lugar_con_antiguedad` tampoco devuelve el nombre pelado",
              con_fecha != _SITIO, repr(con_fecha))
    comprobar("y dice cuando fue la ultima comprobacion",
              "92 d" in (con_fecha or ""), repr(con_fecha))

comprobar("ya no existe la funcion que servia el sitio viejo a secas",
          pide("cached_place_name") is None,
          "`cached_place_name` era la puerta por la que entraba el fallo")


# Caso 2: sin PC y sin nada guardado.

print("\n[2] SIN PC Y SIN NADA GUARDADO, NO SE RELLENA EL HUECO")

sin_pc()
poner_cache(None)

if _para_prompt is not None:
    texto = _para_prompt()
    comprobar("se dice que no se sabe", "no lo sabes" in texto.lower(), repr(texto[:60]))
    comprobar("se pide el ejecutable", "ejecutable" in texto.lower(), "")
    comprobar("y no aparece ninguna ciudad de la nada",
              _SITIO not in texto and "Colombia" not in texto, repr(texto[:90]))

if _con_edad is not None:
    comprobar("sin nada guardado, no hay ultimo sitio que dar",
              _con_edad() is None, repr(_con_edad()))


# Caso 3: una lectura reciente se dice sin rodeos.

print("\n[3] UNA LECTURA DE AHORA SE DICE SIN RODEOS")

con_pc()
poner_cache(_SITIO, hace_segundos=60)

if _para_prompt is not None:
    texto = _para_prompt()
    comprobar("con una lectura reciente, sale el sitio y nada mas",
              texto.strip() == _SITIO, repr(texto))
    comprobar("sin avisos ni advertencias que nadie necesita",
              "no lo sabes" not in texto.lower() and "ejecutable" not in texto.lower(),
              "si avisa siempre, se deja de leer")

if _con_edad is not None:
    comprobar("y el ultimo sitio conocido es el sitio, sin coletilla",
              _con_edad() == _SITIO, repr(_con_edad()))


# Caso 4: una lectura vieja también se vuelve a comprobar.

print("\n[4] UNA CIUDAD DE HACE MESES SE VUELVE A COMPROBAR")

_refrescar = pide("hace_falta_refrescar")
if _refrescar is None:
    comprobar("alguien decide cuando toca volver a comprobar", False,
              "core.location no expone `hace_falta_refrescar`")
else:
    con_pc()
    poner_cache(_SITIO, hace_segundos=92 * 86400)
    comprobar("con la PC conectada y una lectura vieja, se vuelve a preguntar",
              _refrescar() is True,
              "AQUI estaba media averia: como habia algo escrito, no se preguntaba")

    poner_cache(_SITIO, hace_segundos=60)
    comprobar("con una lectura de hace un minuto, no se molesta a nadie",
              _refrescar() is False, "los ~7s del GPS no se pagan por gusto")

    sin_pc()
    poner_cache(_SITIO, hace_segundos=92 * 86400)
    comprobar("y sin PC no se intenta: no hay a quien preguntarle",
              _refrescar() is False, "")

    # Un intento que falla también enfría la consulta, para no repetir `cmd_exec`
    # en cada turno. El enfriamiento es corto.
    con_pc()
    poner_cache(None)
    location._cache["ts_intento"] = time.time()
    comprobar("un intento recien hecho no se repite en el turno siguiente",
              _refrescar() is False,
              "sin esto, un cmd_exec por cada mensaje que escriba el dueno")

    _espera = getattr(location, "_ESPERA_TRAS_INTENTO_S", 120)
    location._cache["ts_intento"] = time.time() - (_espera + 5)
    comprobar("pero pasado el enfriamiento se vuelve a preguntar",
              _refrescar() is True,
              f"enfria {_espera}s, no para siempre: el dueno puede encender la ubicacion")


# La llamada se busca en el árbol de sintaxis: `cmd_exec` y `Sentinel` aparecen también
# en comentarios.

print("\n[5] A LA PC SE LE PREGUNTA POR EL TUNEL QUE YA ENTIENDE SU .EXE")

_ruta_mod = os.path.join(RAIZ, "core", "location.py")
_arbol = ast.parse(open(_ruta_mod, encoding="utf-8").read())


def _nombre_de(func) -> str:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


_despachos = [n for n in ast.walk(_arbol)
              if isinstance(n, ast.Call) and _nombre_de(n.func) == "despachar_llamada_remota"]
comprobar("se despacha una orden a la PC del usuario", bool(_despachos),
          f"{len(_despachos)} llamada(s)")

_tipos = [a.args[0].value for a in _despachos
          if a.args and isinstance(a.args[0], ast.Constant)]
comprobar("y es `cmd_exec`, que cualquier ejecutable instalado ya entiende",
          _tipos == ["cmd_exec"] * len(_despachos) and bool(_tipos),
          f"tipos usados: {_tipos or 'ninguno legible'}")

_guion = getattr(location, "_GUION_POSICION_PS", "")
comprobar("el guion de PowerShell no lleva comillas dobles",
          bool(_guion) and '"' not in _guion,
          "viajan mal por Go y el tunel; el guion llegaba partido")
comprobar("y fuerza `InvariantCulture` al imprimir los numeros",
          "InvariantCulture" in _guion,
          "un Windows en espanol escribe 10,33 y la posicion acaba en otro pais")

# El guion espera a que el vigía esté listo (`Ready`), no a dejar `Initializing`.
# `NoData` llega antes y daría posición desconocida.
comprobar("el guion espera a que el vigia este LISTO, no a que deje de inicializarse",
          "-ne 'Ready'" in _guion and "-eq 'Initializing'" not in _guion,
          "NoData llega ANTES que Ready: salir de Initializing es rendirse enseguida")
comprobar("y conserva las dos salidas de siempre: servicio apagado y tope",
          "-ne 'Disabled'" in _guion and "AddSeconds" in _guion,
          "sin la de 'Disabled', tener la ubicacion apagada costaria los 20s enteros")


# Corre el guion contra un vigía simulado que tarda en estar listo.
# Solo corre en Windows; en el servidor se salta.

print("\n[5b] EL GUION, CORRIDO CONTRA UN VIGIA DE MENTIRA")

_CREA_VIGIA = "$w = New-Object System.Device.Location.GeoCoordinateWatcher"

# Vigía que tarda: dice `NoData` tres vueltas y luego `Ready`, y no tiene posición
# hasta estar listo. Las coordenadas son inventadas.
_VIGIA_TARDON = "; ".join((
    "$script:n = 0",
    "$script:listo = $false",
    "$w = [pscustomobject]@{ Permission = 'Granted' }",
    ("$w | Add-Member -MemberType ScriptProperty -Name Status -Value "
     "{ $script:n++; if ($script:n -gt 3) { $script:listo = $true; 'Ready' } else { 'NoData' } }"),
    ("$w | Add-Member -MemberType ScriptProperty -Name Position -Value "
     "{ if ($script:listo) { [pscustomobject]@{ Location = [pscustomobject]@{ IsUnknown = $false; "
     "Latitude = [double]10.5; Longitude = [double]-20.25; HorizontalAccuracy = [double]42 } } } "
     "else { [pscustomobject]@{ Location = [pscustomobject]@{ IsUnknown = $true } } } }"),
    "$w | Add-Member -MemberType ScriptMethod -Name Start -Value { }",
    "$w | Add-Member -MemberType ScriptMethod -Name Stop -Value { }",
))

# Ubicación desactivada: no hay nada que esperar.
_VIGIA_APAGADO = "; ".join((
    "$w = [pscustomobject]@{ Status = 'Disabled'; Permission = 'Denied'; "
    "Position = [pscustomobject]@{ Location = [pscustomobject]@{ IsUnknown = $true } } }",
    "$w | Add-Member -MemberType ScriptMethod -Name Start -Value { } -Force",
    "$w | Add-Member -MemberType ScriptMethod -Name Stop -Value { } -Force",
))


def correr_guion(vigia):
    """Ejecuta el guion del módulo con el vigía sustituido, por la misma vía que el túnel."""
    g = _guion.replace(_CREA_VIGIA, vigia, 1)
    if g == _guion:
        return None, 0.0, "no se pudo sustituir el vigia: el guion cambio de forma"
    t0 = time.time()
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", g],
        capture_output=True, text=True, timeout=90,
    )
    return (p.stdout or "").strip(), time.time() - t0, (p.stderr or "").strip()[:200]


if sys.platform != "win32":
    print("      (se salta: el guion es de PowerShell y esto no es Windows)")
else:
    _salida, _tardo, _err = correr_guion(_VIGIA_TARDON)
    comprobar("con un vigia que tarda en ponerse listo, SE ESPERA y llega la posicion",
              (_salida or "").startswith("ATLAS_POS "),
              f"{_salida!r} en {_tardo:.1f}s" + (f" | {_err}" if _err else ""))
    _crudo, _motivo = location._leer_respuesta_ps(_salida or "")
    comprobar("y se lee entera, con su precision",
              bool(_crudo) and _crudo[0] == 10.5 and _crudo[1] == -20.25 and _crudo[2] == 42.0,
              "coordenadas de mentira, leidas tal cual" if _crudo else f"no se leyo: {_motivo}")

    _salida, _tardo, _err = correr_guion(_VIGIA_APAGADO)
    comprobar("con el servicio apagado se contesta en el acto, sin quemar el tope",
              _salida == "ATLAS_NOPOS Disabled Denied" and _tardo < 15,
              f"{_salida!r} en {_tardo:.1f}s" + (f" | {_err}" if _err else ""))
    _crudo, _motivo = location._leer_respuesta_ps(_salida or "")
    comprobar("y eso es un 'ahora no se puede', con donde se enciende",
              _crudo is None and "Configuraci" in _motivo, repr(_motivo[:70]))


# Respuesta de la PC.

print("\n[6] LO QUE CONTESTA LA PC SE LEE BIEN, O NO SE LEE")

_resolver = pide("resolver_posicion")


def responde(res: dict):
    """Un `core.node_manager` de mentira que contesta `res` a cualquier orden."""
    falso = types.ModuleType("core.node_manager")

    class _NM:
        async def despachar_llamada_remota(self, tipo, payload, timeout=60.0, node_id=None):
            _NM.visto = {"tipo": tipo, "payload": payload}
            return res

    falso.node_manager = _NM()
    sys.modules["core.node_manager"] = falso
    return _NM


def resolver():
    """`resolver_posicion()` sin tocar la red: la geocodificación es simulada."""
    async def _nombre(lat, lon):
        return _SITIO
    location.get_place_name = _nombre
    return asyncio.run(_resolver())


_nm_de_antes = sys.modules.get("core.node_manager")
try:
    if _resolver is None:
        comprobar("se puede resolver la posicion y saber por que no, si no se pudo",
                  False, "core.location no expone `resolver_posicion`")
    else:
        con_pc()
        poner_cache(None)
        espia = responde({"ok": True, "exit_code": 0,
                          "stdout": "ATLAS_POS 4.5709 -74.2973 65\r\n", "stderr": ""})
        coords, motivo = resolver()
        comprobar("una posicion buena llega entera",
                  bool(coords) and round(coords["lat"], 4) == 4.5709
                  and round(coords["lon"], 4) == -74.2973,
                  "lat/lon leidos" if coords else "no llego nada")
        comprobar("sin motivo de fallo pegado", motivo == "", repr(motivo))
        comprobar("viajo por `cmd_exec`, en un solo viaje",
                  getattr(espia, "visto", {}).get("tipo") == "cmd_exec",
                  str(getattr(espia, "visto", {}).get("tipo")))
        _formatear = pide("format_location")
        comprobar("y sirven para abrir un mapa",
                  _formatear(coords) == "4.5709,-74.2973" if coords else False,
                  _formatear(coords) if coords else "")

        # Una línea con coma decimal (Windows en español) no se interpreta:
        # partida por espacios daría otra posición. Se descarta.
        poner_cache(None)
        responde({"ok": True, "exit_code": 0, "stdout": "ATLAS_POS 4,5709 -74,2973 65"})
        coords, motivo = resolver()
        comprobar("una linea con coma decimal NO se toma por buena",
                  coords is None, repr(coords))
        comprobar("y se dice que la PC no contesto una posicion",
                  bool(motivo), repr(motivo))

        # Ubicación desactivada en Windows: es un estado normal, no un fallo del sistema.
        poner_cache(None)
        responde({"ok": True, "exit_code": 0, "stdout": "ATLAS_NOPOS Disabled Denied"})
        coords, motivo = resolver()
        comprobar("un permiso denegado no devuelve posicion", coords is None, "")
        comprobar("y se explica como respuesta, no como fallo del sistema",
                  "Windows" in motivo and "error" not in motivo.lower(),
                  repr(motivo[:80]))
        comprobar("diciendole donde se enciende",
                  "Configuraci" in motivo, "Configuracion > Privacidad > Ubicacion")

        # «No se puede ahora» y «todavía no ha terminado» son casos distintos:
        # activar algo, o esperar. Cada motivo de Windows se cuenta aparte.
        _motivo_de = pide("_motivo_de_windows")
        if _motivo_de is None:
            comprobar("cada motivo de Windows se cuenta distinto", False,
                      "core.location no expone `_motivo_de_windows`")
        else:
            _apagado = _motivo_de("Disabled", "Granted")
            _sin_fijar = _motivo_de("NoData", "Granted")
            _buscando = _motivo_de("Initializing", "Granted")
            comprobar("apagado, sin fijar y todavia buscando se cuentan distinto",
                      len({_apagado, _sin_fijar, _buscando}) == 3,
                      "tres situaciones, tres arreglos distintos")
            comprobar("y el que seguia buscando lo dice, no lo disfraza de averia",
                      any(p in _buscando.lower() for p in ("arrancando", "todav")),
                      repr(_buscando[:70]))

        # La PC se desconecta a mitad de la consulta.
        poner_cache(_SITIO, hace_segundos=92 * 86400)
        responde({"ok": False, "error": "la PC se desconecto"})
        coords, motivo = resolver()
        comprobar("si la PC se cae a mitad, no hay posicion", coords is None, "")
        comprobar("y se pide el ejecutable en vez de tirar de la cache",
                  "ejecutable" in motivo.lower(), repr(motivo[:80]))
        comprobar("la cache vieja NO se toca ni se da por buena",
                  location._cache.get("lugar") == _SITIO
                  and (location.edad_de_la_lectura() or 0) > 86400,
                  "sigue siendo vieja, y se sabe que lo es")

        # Sin PC conectada no se envía nada por el túnel.
        sin_pc()
        espia = responde({"ok": True, "exit_code": 0, "stdout": "ATLAS_POS 1.0 2.0 5"})
        coords, motivo = resolver()
        comprobar("con la PC apagada no se despacha nada",
                  coords is None and not hasattr(espia, "visto"), "")
        comprobar("y el motivo pide abrir el ejecutable",
                  "ejecutable" in motivo.lower(), repr(motivo[:80]))
finally:
    if _nm_de_antes is None:
        sys.modules.pop("core.node_manager", None)
    else:
        sys.modules["core.node_manager"] = _nm_de_antes


# Consumidores de la posición.

print("\n[7] NADIE VUELVE A SERVIR EL SITIO VIEJO COMO SI FUERA DE AHORA")

_bucle = os.path.join(RAIZ, "core", "conversational_loop.py")
_arbol_bucle = ast.parse(open(_bucle, encoding="utf-8").read())
_llamadas = [_nombre_de(n.func) for n in ast.walk(_arbol_bucle) if isinstance(n, ast.Call)]

comprobar("el bucle conversacional ya no pide el sitio pelado",
          "cached_place_name" not in _llamadas,
          "era lo que entraba en «Donde se encuentra»")
comprobar("lo que inyecta en el prompt sale de `ubicacion_para_prompt`",
          "ubicacion_para_prompt" in _llamadas, "")
comprobar("y el refresco lo decide la FECHA de la lectura",
          "hace_falta_refrescar" in _llamadas, "")
comprobar("al delegar se pide la posicion CON su motivo",
          "resolver_posicion" in _llamadas,
          "sin motivo, 'PC apagada' y 'permiso denegado' se veian igual")
comprobar("y el contexto del navegador lleva la antiguedad pegada",
          "lugar_con_antiguedad" in _llamadas,
          "rellenar un formulario con la ciudad de hace meses se paga despues")


# Dato personal.

print("\n[8] LA UBICACION DEL DUENO NO SE REPARTE")

_wa = os.path.join(RAIZ, "prompts", "whatsapp", "whatsapp.md")
_texto_wa = open(_wa, encoding="utf-8").read()
comprobar("el prompt de los contactos sigue sin saber donde esta su dueno",
          "[[ubicacion usuario]]" not in _texto_wa,
          "lo que no tiene no lo puede soltar sin querer")

_habla = [n for n in ast.walk(_arbol)
          if isinstance(n, ast.Call)
          and _nombre_de(n.func) in ("print", "debug", "info", "warning", "error", "exception")]
comprobar("y `core/location.py` no escribe en ningun log",
          not _habla, f"{len(_habla)} llamada(s) que hablan")

_conv = os.path.join(RAIZ, "prompts", "conversational", "conversational.md")
_texto_conv = open(_conv, encoding="utf-8").read()
comprobar("el prompt conversacional sigue teniendo su hueco",
          "[[ubicacion usuario]]" in _texto_conv, "")

try:
    from core.prompt_manager import PromptManager
    _relleno = PromptManager._sustituir_perfil_de_usuario(
        _texto_conv, "Jueves, 2026-09-17 22:58:00", "NO LO SABES: abre el ejecutable", "no")
    comprobar("y al rellenarlo no queda ningun marcador suelto",
              "[[ubicacion usuario]]" not in _relleno
              and "NO LO SABES: abre el ejecutable" in _relleno, "")
except Exception as e:
    comprobar("y al rellenarlo no queda ningun marcador suelto", False, f"{type(e).__name__}: {e}")


# `ubicacion_para_prompt()` debe mirar también si el último intento salió bien; si no,
# daría por hecha una consulta que no llegó.

print("\n[9] UN INTENTO QUE FALLA SE CUENTA, Y NO SE REPITE EN CADA TURNO")

_nm_de_antes = sys.modules.get("core.node_manager")
try:
    if _resolver is None or _para_prompt is None:
        comprobar("un intento fallido deja su motivo y su fecha", False,
                  "faltan `resolver_posicion` o `ubicacion_para_prompt`")
    else:
        con_pc()
        poner_cache(_SITIO, hace_segundos=92 * 86400)
        responde({"ok": True, "exit_code": 0, "stdout": "ATLAS_NOPOS NoData Granted"})
        coords, motivo = resolver()

        comprobar("el intento fallido queda fechado",
                  float(location._cache.get("ts_intento") or 0) > 0,
                  "sin fecha se repetia en cada mensaje del dueno")
        comprobar("y guarda POR QUE fallo",
                  "Windows" in str(location._cache.get("motivo_fallo") or ""),
                  repr(str(location._cache.get("motivo_fallo") or "")[:60]))
        comprobar("la lectura buena de antes no se toca: sigue siendo vieja",
                  (location.edad_de_la_lectura() or 0) > 86400, "")

        texto = _para_prompt()
        comprobar("tras un intento fallido NO se promete que se esta comprobando",
                  "comprob" not in texto.lower(), repr(texto[:90]))
        comprobar("se dice el motivo real, con todas sus letras",
                  "no consigui" in texto, repr(texto[:90]))
        comprobar("y el sitio viejo, si aparece, sigue yendo en pasado y con su fecha",
                  (_SITIO not in texto) or ("92 d" in texto and "estaba en" in texto),
                  repr(texto[-90:]))

        if _refrescar is not None:
            comprobar("el turno siguiente ya no vuelve a molestar a la PC",
                      _refrescar() is False,
                      "antes: un `cmd_exec` nuevo por cada mensaje")

        # Una lectura de menos de 60 s se reutiliza: no se envía otro viaje por el túnel.
        con_pc()
        poner_cache(_SITIO, hace_segundos=60)
        espia = responde({"ok": True, "exit_code": 0, "stdout": "ATLAS_POS 1.0 2.0 5"})
        coords, motivo = resolver()
        comprobar("con una lectura de hace un minuto no se viaja por el tunel",
                  not hasattr(espia, "visto"),
                  "eran hasta 20s mas el tunel, dentro del turno")
        comprobar("y se sirve lo que ya se sabia, sin motivo de fallo pegado",
                  bool(coords) and coords.get("lat") == _LAT and motivo == "",
                  repr(coords))
finally:
    if _nm_de_antes is None:
        sys.modules.pop("core.node_manager", None)
    else:
        sys.modules["core.node_manager"] = _nm_de_antes


# Sin permiso, el hueco del prompt no promete nada.

print("\n[10] SIN PERMISO, EL HUECO DEL PROMPT NO PROMETE NADA")

try:
    from core.prompt_manager import PromptManager as _PM
    _sin_permiso = _PM._sustituir_perfil_de_usuario(
        _texto_conv, "Jueves, 2026-09-17 22:58:00", "", "no")
    comprobar("ya no se rellena con 'sin determinar todavia'",
              "sin determinar todav" not in _sin_permiso,
              "ese 'todavia' es la misma promesa que no caduca: sin permiso no "
              "hay nada que determinar, ni ahora ni dentro de una hora")
    comprobar("se dice que no lo sabes, y por que",
              "NO LO SABES" in _sin_permiso and "permiso" in _sin_permiso,
              repr(_sin_permiso[_sin_permiso.find("NO LO SABES"):][:90])
              if "NO LO SABES" in _sin_permiso else "")
except Exception as e:
    comprobar("sin permiso, el hueco del prompt no promete nada", False,
              f"{type(e).__name__}: {e}")

comprobar("y el prompt le cuenta a Atlas las formas reales del campo",
          all(p in _texto_conv.lower() for p in
              ("lo estás comprobando", "no lo sabes ahora mismo")),
          "si no se las nombra, el modelo se inventa que significan")


# Los lugares se buscan con la búsqueda web, no con `navigate`: el orquestador la
# rechaza y el motor no arranca.

print("\n[11] LOS LUGARES SE BUSCAN, NO SE NAVEGAN")


def _sin_tildes(texto: str) -> str:
    """Compara a quién se envía el trabajo, sin tener en cuenta las tildes."""
    return "".join(c for c in unicodedata.normalize("NFD", texto)
                   if unicodedata.category(c) != "Mn").lower()


_lineas_conv = _texto_conv.splitlines()
_vineta_1 = [l for l in _lineas_conv
             if l.startswith("- ") and "Agente 1" in l and "fast_search" in l]
_vineta_2 = [l for l in _lineas_conv
             if l.startswith("- ") and "Agente 2" in l and "navigate" in l]

comprobar("el reparto sigue siendo una vineta por agente, localizable sin adivinar",
          len(_vineta_1) == 1 and len(_vineta_2) == 1,
          f"{len(_vineta_1)} del Agente 1 y {len(_vineta_2)} del Agente 2; "
          "si cambio la forma, lo de abajo ya no mide lo que cree medir")

if len(_vineta_1) == 1 and len(_vineta_2) == 1:
    _a1 = _sin_tildes(_vineta_1[0])
    _a2 = _sin_tildes(_vineta_2[0])

    comprobar("la vineta del Agente 1 nombra los lugares",
              "lugar" in _a1 or "sitio" in _a1,
              "decir solo 'internet' no se parece en nada a 'restaurantes cerca de mi'")
    comprobar("y vale aunque le pidan abrir el navegador",
              "navegador" in _a1,
              "'abreme el navegador y busca centros comerciales' es el caso que fallo")
    # Compara solo la enumeración del Agente 2, antes de «solo cuando»: la viñeta nombra el
    # mapa para decir que no es suya.
    _a2_tareas = _a2.split("solo cuando")[0]
    comprobar("la vineta del Agente 2 ya no se queda con el mapa",
              "mapa" not in _a2_tareas and "open_url" in _a2,
              repr(_vineta_2[0][:120]))
    comprobar("y el Agente 2 conserva lo suyo: manejar la pagina",
              "clicar" in _a2 and "sesion" in _a2,
              "esto no va de quitarle trabajo, va de no darle el que no puede hacer")

_ficha_1 = _sin_tildes(_texto_conv.split("## 8. AGENTE 1")[-1].split("\n## ")[0])

comprobar("la ficha del Agente 1 ya habla de lugares, que antes no salian ni una vez",
          "lugar" in _ficha_1 and ("restaurante" in _ficha_1 or "farmacia" in _ficha_1),
          "es la ficha que el modelo lee al decidir, y no mencionaba ningun sitio")
comprobar("y cuenta que la distancia y la ruta salen de aqui",
          "distancia" in _ficha_1 and "ruta lista para abrir" in _ficha_1,
          "es justo lo que la navegacion grafica no puede traer")
comprobar("el mapa se ensena con una direccion de Google Maps, no con un dibujo",
          "open_url" in _ficha_1 and "google maps" in _ficha_1,
          "el dueno lo pidio asi: la url real con los puntos exactos y su ubicacion")


shutil.rmtree(_TMP, ignore_errors=True)

print("\n" + "=" * 68)
print(f"  {bien} bien / {bien + mal}")
print("=" * 68)
raise SystemExit(1 if mal else 0)
