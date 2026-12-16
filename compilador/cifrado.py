# -*- coding: utf-8 -*-
"""PyArmor por fichero; si rechaza el tamaño (~60 KB), Nuitka a .pyd.
Ocultan los import a PyInstaller: cierre_de_imports() los lee del fuente.
"""
import ast
import functools
import glob
import json
import os
import re
import shutil
import subprocess

# `modulos`, `herramientas`, `browser` y `utils` son de espacio de nombres (sin `__init__.py`).
PAQUETES_PROPIOS = ["core", "modulos", "herramientas", "browser", "os_agent", "utils"]

# Scripts sueltos de la raíz que el código importa en caliente; deben viajar protegidos.
# `atlas.py` es la entrada.
SCRIPTS_RAIZ = ["atlas.py"]

# Excluidos igual que en el `.spec`: no se escanean sus imports ni se nombran.
FUERA_DEL_CIERRE = {
    "torch", "torchvision", "torchaudio", "cv2", "opencv_python",
    "sklearn", "vosk", "matplotlib", "pandas", "pyarrow", "llvmlite",
    "numba", "sqlalchemy", "asyncpg", "psycopg2", "psycopg", "MySQLdb",
    "tkinter", "_tkinter", "grpc", "sympy", "IPython", "jupyter",
    "boto3", "botocore", "opentelemetry", "pytest",
}

# Módulo diminuto para una clave de voz literal que PyArmor cifra. Solo se crea en la copia de
# trabajo y si hay clave; no está en el repo.
MODULO_CLAVE = ("core", "_clave_voz")
NOMBRE_CLAVE = "CLAVE_EMPOTRADA"


def pyarmor_disponible():
    """La linea de version de PyArmor, o None. Su interfaz es la de comandos."""
    try:
        res = subprocess.run(["pyarmor", "--version"],
                             capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            return (res.stdout or res.stderr or "").splitlines()[0].strip()
    except (OSError, IndexError):
        pass
    return None


def nuitka_disponible():
    """La version de Nuitka, o None."""
    try:
        res = subprocess.run(["python", "-m", "nuitka", "--version"],
                             capture_output=True, encoding="utf-8", errors="replace")
        if res.returncode == 0:
            return (res.stdout or "").splitlines()[0].strip()
    except (OSError, IndexError):
        pass
    return None


def _cache_nuitka_corta():
    """Carpeta de la caché de Nuitka (MinGW), en ruta corta.

    En ruta honda, gcc no abre cabeceras de nombre largo por el límite de 260 caracteres
    de Windows, y la compilación muere sin decir por qué.
    """
    cache = os.path.join(os.path.expanduser("~"), ".nuitka")
    os.makedirs(cache, exist_ok=True)
    return cache


def _ficheros_py_de(raiz_o_espejo, es_espejo=False):
    """Devuelve los `.py` propios, sin pruebas ni `__pycache__`, de la raíz (en
    claro) o del espejo (a proteger).
    """
    ficheros = []
    bases = PAQUETES_PROPIOS + ([] if es_espejo else [])
    for base in PAQUETES_PROPIOS:
        d = os.path.join(raiz_o_espejo, base)
        if not os.path.isdir(d):
            continue
        for r, dirs, fs in os.walk(d):
            partes = r.split(os.sep)
            if "pruebas" in partes or "__pycache__" in partes:
                dirs[:] = []
                continue
            for f in fs:
                if f.endswith(".py"):
                    ficheros.append(os.path.join(r, f))
    for s in SCRIPTS_RAIZ:
        p = os.path.join(raiz_o_espejo, s)
        if os.path.isfile(p):
            ficheros.append(p)
    return ficheros


@functools.lru_cache(maxsize=None)
def _es_un_modulo(nombre):
    """Indica si `nombre` es un módulo importable, no un nombre definido dentro de otro.
    Usa `find_spec`. Cualquier error salvo ModuleNotFoundError devuelve True:
    faltar un módulo rompe el .exe.
    """
    try:
        import importlib.util
        return importlib.util.find_spec(nombre) is not None
    except ModuleNotFoundError:
        return False
    except Exception:
        return True


def cierre_de_imports(raiz):
    """Reúne los imports directos del código propio, leyendo el fuente, con nombre completo
    (`rich.prompt`, no `rich`). En `from X import Y` añade `X.Y` solo si `Y` es submódulo.
    """
    nombres = set()
    for f in _ficheros_py_de(raiz):
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                arbol = ast.parse(fh.read(), f)
        except (SyntaxError, ValueError):
            continue
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Import):
                for a in nodo.names:
                    nombres.add(a.name)                       # p.ej. scipy.signal
                    nombres.add(a.name.split(".")[0])
            elif isinstance(nodo, ast.ImportFrom):
                if nodo.level == 0 and nodo.module:
                    nombres.add(nodo.module)                  # p.ej. rich.prompt
                    nombres.add(nodo.module.split(".")[0])
                    # En `from X import Y`, `Y` puede ser un submódulo o una clase.
                    # Solo el submódulo se nombra; la diferencia se comprueba con `_es_un_modulo`.
                    for a in nodo.names:
                        if a.name == "*":
                            continue
                        completo = f"{nodo.module}.{a.name}"
                        if _es_un_modulo(completo):
                            nombres.add(completo)
    propios = set(PAQUETES_PROPIOS) | {os.path.splitext(s)[0] for s in SCRIPTS_RAIZ}
    return sorted(n for n in nombres
                  if n.split(".")[0] not in propios
                  and n.split(".")[0] not in FUERA_DEL_CIERRE)


def _submodulos_propios(espejo):
    """Nombres punteados de los módulos propios (`core.orchestrator`, ...) según las rutas del
    espejo.

    No se importan: el código protegido no se puede importar sin su motor.
    """
    nombres = set()
    for base in PAQUETES_PROPIOS:
        d = os.path.join(espejo, base)
        if not os.path.isdir(d):
            continue
        for r, _, fs in os.walk(d):
            if "__pycache__" in r.split(os.sep):
                continue
            for f in fs:
                if f.endswith(".py"):
                    stem = f[:-3]
                elif f.endswith(".pyd"):
                    stem = f.split(".")[0]
                else:
                    continue
                rel = os.path.relpath(os.path.join(r, stem), espejo)
                partes = rel.split(os.sep)
                if partes[-1] == "__init__":
                    partes = partes[:-1]
                if partes:
                    nombres.add(".".join(partes))
                    nombres.add(partes[0])
    return sorted(nombres)


def _apartar_la_clave(espejo):
    """Saca la clave literal de `oido.py` a un módulo del espejo, para que PyArmor la cifre.
    Devuelve su nombre punteado, o None. Nuitka dejaría las cadenas legibles en el .pyd. El repo
    no se toca.
    """
    oido = os.path.join(espejo, "core", "oido.py")
    if not os.path.isfile(oido):
        return None
    texto = open(oido, "r", encoding="utf-8", errors="replace").read()
    # La clave de Google: `AIza` seguido de 20 o más caracteres.
    # Se busca el valor, no el nombre.
    claves = re.findall(r"AIza[0-9A-Za-z_\-]{20,}", texto)
    if not claves:
        return None
    clave = claves[0]

    clave_py = os.path.join(espejo, *MODULO_CLAVE) + ".py"
    os.makedirs(os.path.dirname(clave_py), exist_ok=True)
    with open(clave_py, "w", encoding="utf-8") as fh:
        fh.write(f'# Apartado por el compilador para que PyArmor lo cifre.\n'
                 f'{NOMBRE_CLAVE} = "{clave}"\n')

    # Sustituye el literal por una lectura de ese módulo con `__import__`, en línea: no hace falta
    # un import en el sitio correcto.
    nombre_mod = ".".join(MODULO_CLAVE)
    reemplazo = (f'__import__("{nombre_mod}", fromlist=["{NOMBRE_CLAVE}"]).{NOMBRE_CLAVE}')
    for comilla in ('"', "'"):
        texto = texto.replace(f'{comilla}{clave}{comilla}', reemplazo)
    with open(oido, "w", encoding="utf-8") as fh:
        fh.write(texto)
    return nombre_mod


def _cifrar_pyarmor(destino, runtime_dir):
    """Cifra `destino` en su sitio con PyArmor.

    Devuelve (True, "") si cifra; (False, "grande") si la trial rechaza el tamaño; (False,
    motivo) en otro fallo.
    """
    res = subprocess.run(
        ["pyarmor", "gen", "--use-runtime", runtime_dir,
         "-O", os.path.dirname(destino), destino],
        capture_output=True, encoding="utf-8", errors="replace")
    salida = (res.stdout or "") + (res.stderr or "")
    if "out of license" in salida:
        return False, "grande"
    if res.returncode != 0 or "obfuscate scripts OK" not in salida:
        ultimo = salida.strip().splitlines()[-1] if salida.strip() else "sin salida"
        return False, ultimo
    return True, ""


def _compilar_nuitka(destino, cache_dir):
    """Traduce `destino` a `<modulo>.cp312-win_amd64.pyd` con Nuitka, junto a él, y borra el `.py`.
    Los imports relativos del .pyd se resuelven según su ubicación.
    """
    carpeta = os.path.dirname(destino)
    entorno = dict(os.environ)
    entorno["NUITKA_CACHE_DIR"] = cache_dir
    salida_tmp = os.path.join(carpeta, "_nuitka_out")
    res = subprocess.run(
        ["python", "-m", "nuitka", "--module", os.path.basename(destino),
         f"--output-dir={salida_tmp}", "--no-pyi-file", "--remove-output",
         "--assume-yes-for-downloads"],
        cwd=carpeta, env=entorno,
        capture_output=True, encoding="utf-8", errors="replace")
    pyds = glob.glob(os.path.join(salida_tmp, "*.pyd"))
    if res.returncode != 0 or not pyds:
        shutil.rmtree(salida_tmp, ignore_errors=True)
        ultimo = (res.stderr or res.stdout or "").strip().splitlines()
        return False, (ultimo[-1] if ultimo else "sin salida")
    shutil.copy2(pyds[0], os.path.join(carpeta, os.path.basename(pyds[0])))
    shutil.rmtree(salida_tmp, ignore_errors=True)
    os.remove(destino)  # El .pyd pasa a ser el módulo.
    return True, ""


def cifrar_codigo_propio(raiz, build_dir):
    """Deja el código propio cifrado, listo para que PyInstaller lo empaquete.

    Devuelve un dict (obf_dir, entrada, hidden_json), o None si algo falla.
    """
    version = pyarmor_disponible()
    if not version:
        print("  [!] No hay PyArmor (pip install pyarmor). Sin proteger.")
        return None
    print(f"  OK  {version}")
    nver = nuitka_disponible()
    print(f"  OK  {nver}" if nver else "  [!] No hay Nuitka: los ficheros grandes NO se podran proteger.")
    if "trial" in version.lower():
        print("      (trial: lo cifrado NO caduca; no vale para producto")
        print("       comercial con ventas > 100x el precio de una licencia)")

    cdir = os.path.join(build_dir, "cifrado")
    obf_dir = os.path.join(cdir, "obf")
    runtime_dir = os.path.join(cdir, "rt")
    if os.path.isdir(cdir):
        shutil.rmtree(cdir, ignore_errors=True)
    os.makedirs(obf_dir, exist_ok=True)

    res = subprocess.run(["pyarmor", "gen", "runtime", "-O", runtime_dir],
                        capture_output=True, encoding="utf-8", errors="replace")
    paquete_rt = os.path.join(runtime_dir, "pyarmor_runtime_000000")
    if res.returncode != 0 or not os.path.isdir(paquete_rt):
        print("  [!] PyArmor no genero el runtime:")
        print("      " + ((res.stderr or res.stdout or "").strip()[-300:]))
        return None

    # Espejo con solo los `.py`; los datos viajan aparte (ver `recursos.py`).
    for f in _ficheros_py_de(raiz):
        rel = os.path.relpath(f, raiz)
        dst = os.path.join(obf_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(f, dst)

    mod_clave = _apartar_la_clave(obf_dir)
    if mod_clave:
        print(f"  OK  clave de voz apartada a {mod_clave} (la cifrara PyArmor)")

    ficheros = _ficheros_py_de(obf_dir, es_espejo=True)
    grandes, fallos = [], []
    print(f"  ..  protegiendo {len(ficheros)} ficheros...")
    for i, dst in enumerate(ficheros, 1):
        ok, motivo = _cifrar_pyarmor(dst, runtime_dir)
        if not ok:
            if motivo == "grande":
                grandes.append(dst)
            else:
                fallos.append((os.path.relpath(dst, obf_dir), motivo))
        if i % 30 == 0 or i == len(ficheros):
            print(f"      PyArmor: {i}/{len(ficheros)}")
    if fallos:
        print(f"  [!] {len(fallos)} fichero(s) fallaron en PyArmor por algo que NO es tamanio:")
        for rel, motivo in fallos[:8]:
            print(f"      - {rel}: {motivo}")
        return None
    cifrados = len(ficheros) - len(grandes)
    print(f"  OK  PyArmor cifro {cifrados} ficheros (pequenios)")

    if grandes:
        if not nver:
            print(f"  [!] {len(grandes)} ficheros grandes y no hay Nuitka para ellos.")
            return None
        cache = _cache_nuitka_corta()
        print(f"  ..  compilando {len(grandes)} ficheros grandes a .pyd con Nuitka")
        print(f"      (cache corta: {cache}); tarda ~30-90s cada uno")
        for i, dst in enumerate(grandes, 1):
            rel = os.path.relpath(dst, obf_dir)
            ok, motivo = _compilar_nuitka(dst, cache)
            estado = "OK " if ok else "MAL"
            print(f"      [{i}/{len(grandes)}] {estado} {rel}" + ("" if ok else f"  -> {motivo}"))
            if not ok:
                fallos.append((rel, motivo))
        if fallos:
            print(f"  [!] {len(fallos)} fichero(s) grandes NO se pudieron compilar con Nuitka.")
            return None
        print(f"  OK  Nuitka compilo {len(grandes)} ficheros a .pyd nativo")

    shutil.copytree(paquete_rt, os.path.join(obf_dir, "pyarmor_runtime_000000"))

    # Imports que el `.spec` debe nombrar, porque el código cifrado no se ve:
    # submódulos propios (incluido `core._clave_voz`, si se creó) y cierre externo.
    a_nombrar = sorted(set(
        _submodulos_propios(obf_dir)
        + cierre_de_imports(raiz)
        + ["pyarmor_runtime_000000"]
    ))
    hidden_json = os.path.join(cdir, "hidden_imports.json")
    with open(hidden_json, "w", encoding="utf-8") as fh:
        json.dump(a_nombrar, fh, indent=1)
    print(f"  OK  {len(a_nombrar)} imports listados para PyInstaller")

    return {
        "obf_dir": obf_dir,
        "runtime_dir": runtime_dir,
        "entrada": os.path.join(obf_dir, "atlas.py"),
        "hidden_json": hidden_json,
    }
