# -*- coding: utf-8 -*-
"""Comprueba que el ejecutable no lleva los datos de quien lo compila."""
from __future__ import annotations

import ast
import io
import os
import re
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

SPEC = os.path.join(RAIZ, "compilador", "atlas.spec")
COMPILAR = os.path.join(RAIZ, "compilador", "compilar.py")
CONFIG = os.path.join(RAIZ, "core", "config.py")
PLANTILLA = os.path.join(RAIZ, "obsidian_vault_plantilla")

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


def _lo_que_se_empaqueta() -> list:
    """Devuelve lo que el build deja al lado del .exe, como rutas relativas a la raíz.

    Llama a la función de `compilador/recursos.py` en vez de leerla con `ast`: parte de la
    decisión se toma al ejecutarse.
    """
    from compilador.recursos import recursos_al_lado_del_exe
    return [os.path.relpath(origen, RAIZ).replace(os.sep, "/")
            for origen, _destino in recursos_al_lado_del_exe(RAIZ)]


def viaja(que: str) -> bool:
    """Indica si `que`, fichero o carpeta de la raíz, va al lado del .exe.

    Compara por tramos de ruta: `datos` abarca `datos/permisos.json`, y una plantilla no cuenta
    como el fichero real.
    """
    return any(r == que or r.startswith(que + "/") for r in rutas)


print("=" * 68)
print("  EL .EXE NO LLEVA LOS DATOS DE QUIEN LO COMPILA")
print("=" * 68)

fuente_spec = io.open(SPEC, encoding="utf-8").read()
rutas = _lo_que_se_empaqueta()

# Una sola lista: la comprobación solo vale si el `.spec` llama a esta lista.
# Si el `.spec` tuviera la suya, se probaría una lista que no decide nada.
print("\n[0] LA LISTA QUE DECIDE ES UNA SOLA")
comprobar("`compilador/recursos.py` dice que va al lado del .exe", bool(rutas),
          f"{len(rutas)} recursos")
_llamadas_spec = {n.func.id for n in ast.walk(ast.parse(fuente_spec))
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
comprobar("y el `.spec` la usa: la pide Y la copia",
          {"recursos_al_lado_del_exe", "copiar_recursos"} <= _llamadas_spec,
          "sin las dos, la lista es decoracion y el build reparte otra cosa")

print("\n[1] LA BOVEDA QUE VIAJA ES LA PLANTILLA, NO LA TUYA")
comprobar("el build empaqueta `obsidian_vault_plantilla`",
          viaja("obsidian_vault_plantilla"),
          f"{len([r for r in rutas if 'obsidian' in r])} ruta(s) de boveda")
comprobar("y NO empaqueta la boveda real",
          not viaja("obsidian_vault"),
          "no se toca la del que compila")

print("\n[2] LAS CLAVES NO VIAJAN")

# El nombre del `.env` real se deriva de la plantilla: `load_dotenv(".env")` carga el del
# directorio actual, no el del proyecto.
PLANTILLA_ENV = ".env.ejemplo"
ENV_REAL = PLANTILLA_ENV.replace(".ejemplo", "")

comprobar(f"el build empaqueta `{PLANTILLA_ENV}`", viaja(PLANTILLA_ENV))
comprobar(f"y NO empaqueta el `{ENV_REAL}` real", not viaja(ENV_REAL),
          "las claves se quedan en casa")
comprobar("ni los permisos concedidos por el que compila",
          not viaja("atlas_permissions.json"),
          "se crean vacios en el primer arranque")
comprobar("ni la carpeta `datos/` de quien compila",
          not viaja("datos"),
          "permisos, ubicacion, sesiones del navegador y cache")
# `agent_providers.json` lo escribe Ajustes al cambiar un modelo: refleja la
# elección de quien lo usa, y no debe viajar con el ejecutable.
comprobar("ni los modelos que eligio quien compila",
          not viaja("agent_providers.json"),
          "el .exe se escribe los suyos en el primer arranque")


def _config_de_fabrica() -> dict:
    """Devuelve la configuración de fábrica de los agentes, leída de `core/config.py` con `ast`.

    No se importa el módulo: importarlo siembra el fichero en `datos/`.
    """
    for n in ast.walk(ast.parse(io.open(CONFIG, encoding="utf-8").read())):
        if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_CONFIG_DE_FABRICA"
                for t in n.targets):
            try:
                return ast.literal_eval(n.value)
            except ValueError:
                return {}
    return {}


# Sin ficheros al lado, la configuración de fábrica sale de `core/config._CONFIG_DE_FABRICA`. Cada
# rol necesita proveedor y modelo.
_fabrica = _config_de_fabrica()
comprobar("pero el .exe SI sabe de fabrica que modelo usa cada agente",
          bool(_fabrica) and all(r.get("model") and r.get("provider")
                                 for r in _fabrica.values()),
          f"{len(_fabrica)} roles en `core/config._CONFIG_DE_FABRICA`"
          if _fabrica else "no se encuentra la configuracion de fabrica")
_siembra = [n for n in ast.walk(ast.parse(io.open(CONFIG, encoding="utf-8").read()))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "_sembrar_si_falta"]
comprobar("y se la escribe sola en `datos/` en el primer arranque",
          bool(_siembra),
          "declarada y llamada" if _siembra
          else "nadie llama a `_sembrar_si_falta`: el .exe arranca sin modelos")

print("\n[3] LA PLANTILLA TRAE ESTRUCTURA Y NI UNA NOTA")
comprobar("existe la plantilla", os.path.isdir(PLANTILLA), PLANTILLA)
if os.path.isdir(PLANTILLA):
    for rel in ("index.md", "ATLAS.md", "README.md", "raw", "raw/archivados", "wiki"):
        ruta = os.path.join(PLANTILLA, rel.replace("/", os.sep))
        comprobar(f"trae `{rel}`", os.path.exists(ruta))

    notas = []
    for r, _, fs in os.walk(PLANTILLA):
        for f in fs:
            if f.endswith(".md") and f not in ("index.md", "ATLAS.md", "README.md"):
                notas.append(os.path.join(r, f))
    comprobar("y NINGUNA nota de nadie", not notas,
              f"{len(notas)} nota(s) colada(s)" if notas else "vacia de contenido")

    # El indice tiene sus secciones pero no enlaces a notas de otro.
    idx = io.open(os.path.join(PLANTILLA, "index.md"), encoding="utf-8").read()
    comprobar("el indice conserva sus secciones", idx.count("\n## ") >= 6,
              f"{idx.count(chr(10) + '## ')} secciones")
    comprobar("y no lleva ni un wikilink a notas ajenas",
              "[[" not in idx, "sin enlaces heredados")

def lo_que_lleva_dentro(texto: str) -> list:
    """Devuelve las variables cuyo valor parece una clave o un dato personal.

    Se mira el valor, no el nombre: una clave como `VOZ_ATLAS="AIza..."` no tiene ninguna palabra
    clave en el nombre.
    """
    sospechosos = []
    for l in texto.splitlines():
        m = re.match(r"^([A-Z0-9_]+)\s*=\s*(.+)$", l.strip())
        if not m:
            continue
        valor = m.group(2).strip().strip('"').strip("'")
        if not valor:
            continue
        parece_clave = (
            len(valor) >= 20 and re.fullmatch(r"[A-Za-z0-9_\-.]+", valor)
        ) or valor.startswith(("AIza", "sk-", "ghp_", "xox"))
        parece_personal = len(valor.split()) >= 3        # una frase sobre alguien
        if parece_clave or parece_personal:
            sospechosos.append(f"{m.group(1)}={valor[:16]}...")
    return sospechosos


print("\n[4] LA PLANTILLA DE CONFIGURACION NO TIENE CLAVES")
tpl = os.path.join(RAIZ, ".env.ejemplo")
comprobar("existe `.env.ejemplo`", os.path.isfile(tpl))
if os.path.isfile(tpl):
    texto = io.open(tpl, encoding="utf-8").read()

    sospechosos = lo_que_lleva_dentro(texto)
    comprobar("ni una clave ni un dato personal con valor", not sospechosos,
              sospechosos[0] if sospechosos else "todas vacias")

    # Comprueba el número de variables, con tope de doce. Lo que protege de verdad es
    # `lo_que_lleva_dentro`, que mira los valores.
    lineas = texto.splitlines()
    comentarios = len([l for l in lineas if l.strip().startswith("#")])
    variables = len([l for l in lineas
                     if re.match(r"^[A-Z0-9_]+\s*=", l.strip())])
    comprobar("y es corta: se puede revisar de un vistazo",
              variables <= 12,
              f"{variables} variables (tope 12) en {len(lineas)} lineas, "
              f"{comentarios} de ellas comentario")
    encendidos = [l for l in texto.splitlines()
                  if re.match(r"^[A-Z0-9_]*(DEBUG|GRABAR)[A-Z0-9_]*\s*=\s*1\b", l)]
    comprobar("y la depuracion viene APAGADA para el usuario nuevo",
              not encendidos,
              encendidos[0][:40] if encendidos else "nada graba de fabrica")

print("\n[5] NI LA SESION DE WHATSAPP POR LA PUERTA DE ATRAS")
fuente_comp = io.open(COMPILAR, encoding="utf-8").read()
copias = [n for n in ast.walk(ast.parse(fuente_comp))
          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
          and n.func.attr == "copytree"]
comprobar("sigue habiendo una copia de carpetas en el build", bool(copias),
          f"{len(copias)} copytree")
con_filtro = [c for c in copias if any(k.arg == "ignore" for k in c.keywords)]
comprobar("y TODAS filtran lo que no debe viajar",
          len(con_filtro) == len(copias),
          f"{len(con_filtro)}/{len(copias)} con `ignore`")
comprobar("el filtro nombra los datos del motor y la libreta",
          all(x in fuente_comp for x in ('"datos"', '"meow.db"')),
          "datos/ y meow.db fuera")

# Mira lo que de verdad se reparte, el contenido de `dist/Atlas/`: `compilar.py` puede cambiar lo
# que dice el `.spec`. Si no existe, se omite.

print("\n[6] Y AHORA LO QUE DE VERDAD SE REPARTE: dist/Atlas/")
DIST = os.path.join(RAIZ, "dist", "Atlas")
if not os.path.isdir(DIST):
    print("      (aun no hay dist/Atlas/ compilado: nada que mirar todavia)")
else:
    env_dist = os.path.join(DIST, ENV_REAL)
    if os.path.isfile(env_dist):
        # Aplica el mismo filtro que a la plantilla, pero sobre el valor (`lo_que_lleva_dentro`),
        # no sobre el nombre de la variable.
        con_valor = lo_que_lleva_dentro(
            io.open(env_dist, encoding="utf-8", errors="ignore").read())
        comprobar("el `.env` REPARTIDO no lleva ni una clave", not con_valor,
                  f"{len(con_valor)} con valor: {con_valor[0]}"
                  if con_valor else "todas vacias")
    else:
        comprobar("no se reparte ningun `.env` con claves", True, "no hay .env")

    # Revisa todos los ficheros de `dist/`, no solo el `.env`.
    # Los `.env.example` también pueden llevar claves en comentarios.
    otros = []
    for f in sorted(os.listdir(DIST)):
        ruta = os.path.join(DIST, f)
        if not os.path.isfile(ruta) or f == ENV_REAL or f.endswith(".exe"):
            continue
        crudo = io.open(ruta, encoding="utf-8", errors="ignore").read()
        # Las claves en comentarios también cuentan.
        sin_almohadillas = "\n".join(l.lstrip("# ") for l in crudo.splitlines())
        if lo_que_lleva_dentro(sin_almohadillas):
            otros.append(f)
    comprobar("ni ningun otro fichero al lado del .exe", not otros,
              ", ".join(otros) if otros else f"{len(os.listdir(DIST))} entradas limpias")

    comprobar("no se reparten los permisos de quien compilo",
              not os.path.isfile(os.path.join(DIST, "atlas_permissions.json")),
              "el usuario los concede en su maquina")

    # El estado de uso vive en `datos/`, así que basta comprobar esa carpeta.
    # No hace falta mantener una lista de ficheros de estado.
    dentro_de_datos = []
    carpeta_datos = os.path.join(DIST, "datos")
    if os.path.isdir(carpeta_datos):
        for r, _, fs in os.walk(carpeta_datos):
            dentro_de_datos.extend(fs)
    comprobar("no se reparte la carpeta `datos/`", not dentro_de_datos,
              f"{len(dentro_de_datos)}: {', '.join(dentro_de_datos[:4])}"
              if dentro_de_datos else "sin estado de uso")

    # Las sesiones del navegador (`navegador.json`, `browser_state.json`) traen cookies: con ellas
    # se entra como quien compiló.
    sesiones_web = [os.path.join(r, f)
                    for r, _, fs in os.walk(DIST) for f in fs
                    if f in ("navegador.json", "browser_state.json")]
    comprobar("ni las sesiones de navegador de quien compilo", not sesiones_web,
              sesiones_web[0] if sesiones_web else "sin cookies de nadie")

    notas = []
    for r, _, fs in os.walk(DIST):
        if "obsidian_vault" not in r:
            continue
        for f in fs:
            if f.endswith(".md") and f not in ("index.md", "ATLAS.md", "README.md"):
                notas.append(f)
    comprobar("la boveda repartida no trae notas de nadie", not notas,
              f"{len(notas)} nota(s)" if notas else "solo estructura y reglas")

    sesiones = []
    for r, _, fs in os.walk(DIST):
        for f in fs:
            if f == "meow.db" or f.endswith(".db-wal"):
                sesiones.append(os.path.join(r, f))
    comprobar("y ninguna sesion de WhatsApp vinculada", not sesiones,
              sesiones[0] if sesiones else "sin meow.db")

print("\n" + "=" * 68)
print(f"  {bien} bien / {bien + mal}")
print("=" * 68)
raise SystemExit(1 if mal else 0)
