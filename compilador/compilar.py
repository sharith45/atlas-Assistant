# -*- coding: utf-8 -*-
"""Compila Atlas con PyInstaller (`compilador/atlas.spec`, --onedir) y el servidor de WhatsApp en
Go.
"""
import os
import sys
import time
import shutil
import subprocess

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

AQUI = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(AQUI).lower() == "compilador":
    RAIZ = os.path.dirname(AQUI)
else:
    RAIZ = AQUI

if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from compilador.cifrado import cifrar_codigo_propio  # noqa: E402


def banner(texto: str):
    print("\n" + "=" * 70)
    print(f"  {texto}")
    print("=" * 70)


def matar_procesos_bloqueantes():
    """Cierra instancias previas que puedan bloquear la sobreescritura de archivos."""
    for proc in ["Atlas.exe", "whatsapp.exe"]:
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/IM", proc],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        except Exception:
            pass


def compilar_servidor_go() -> bool:
    """Compila el servidor de WhatsApp escrito en Go a whatsapp.exe."""
    banner("[1/6] Compilando Servidor de WhatsApp en Go")
    servidor_dir = os.path.join(RAIZ, "modulos", "whatsapp", "servidor")
    
    if not os.path.isdir(servidor_dir):
        print(f"[!] No se encontró el directorio del servidor: {servidor_dir}")
        return False

    inicio = time.time()
    print(f"  Directorio Go : {servidor_dir}")
    pkg = "./whatsapp" if os.path.isdir(os.path.join(servidor_dir, "whatsapp")) else "./atlas"
    print(f"  Ejecutando    : go build -o whatsapp.exe {pkg}")
    
    res = subprocess.run(["go", "build", "-o", "whatsapp.exe", pkg], cwd=servidor_dir)
    if res.returncode != 0:
        print("[!] Error compilando whatsapp.exe en Go.")
        return False

    servidor_exe = os.path.join(servidor_dir, "whatsapp.exe")
    if os.path.isfile(servidor_exe):
        tam_mb = os.path.getsize(servidor_exe) / (1024 * 1024)
        print(f"  ✅ Servidor Go compilado con éxito: whatsapp.exe ({tam_mb:.2f} MB en {time.time() - inicio:.1f}s)")
        return True
    else:
        print("[!] Error: No se generó whatsapp.exe.")
        return False


def verificar_entorno_python() -> bool:
    """Comprueba que PyInstaller y las librerías críticas estén instaladas."""
    banner("[2/6] Verificando entorno de Python y dependencias")
    try:
        import PyInstaller
        print(f"  ✅ PyInstaller instalado ({PyInstaller.__version__})")
    except ImportError:
        print("[!] Falta PyInstaller: ejecuta 'pip install pyinstaller'")
        return False

    # La clave de voz->texto no va en el código: el .exe sale sin ella y cada instalación la pone
    # en su `.env` (`VOZ_ATLAS`).
    print("  [i] Voz->texto: la clave no viaja en el .exe; quien lo use la pone en su .env (VOZ_ATLAS).")

    try:
        import scipy
        print(f"  ✅ Scipy instalado ({scipy.__version__}) para llamadas telefónicas")
    except ImportError:
        print("[!] Advertencia: Falta scipy para remuestreo de audio.")

    return True


def preparar_cifrado() -> bool:
    """Cifra el código propio con PyArmor; devuelve True si lo cifró. Lo pasa a `atlas.spec` en
    `ATLAS_OBF_DIR` y `ATLAS_OBF_HIDDEN`.

    Sin PyArmor, o con `--sin-cifrar` o `ATLAS_SIN_CIFRAR=1`, sigue en claro.
    """
    banner("[3/6] Cifrando el codigo propio con PyArmor")
    if "--sin-cifrar" in sys.argv or os.environ.get("ATLAS_SIN_CIFRAR") == "1":
        print("  ..  pedido SIN cifrar (--sin-cifrar): se compila el fuente en claro.")
        return False

    build_dir = os.path.join(RAIZ, "build")
    info = cifrar_codigo_propio(RAIZ, build_dir)
    if not info:
        print("  ⚠️  NO se pudo cifrar: la carpeta saldra con el codigo en claro,")
        print("      recuperable con pyinstxtractor (ver compilador/se_puede_sacar_la_clave.py).")
        # Si falla, quita `ATLAS_OBF_DIR` y `ATLAS_OBF_HIDDEN` del entorno.
        os.environ.pop("ATLAS_OBF_DIR", None)
        os.environ.pop("ATLAS_OBF_HIDDEN", None)
        return False

    os.environ["ATLAS_OBF_DIR"] = info["obf_dir"]
    os.environ["ATLAS_OBF_HIDDEN"] = info["hidden_json"]
    print(f"  OK  codigo propio cifrado; PyInstaller empaquetara {os.path.relpath(info['obf_dir'], RAIZ)}")
    return True


def compilar_atlas_pyinstaller() -> bool:
    """Ejecuta PyInstaller para empaquetar Atlas según atlas.spec."""
    banner("[4/6] Compilando ATLAS con PyInstaller")
    
    spec_file = os.path.join(AQUI, "atlas.spec")
    if not os.path.isfile(spec_file):
        spec_file = os.path.join(RAIZ, "atlas.spec")
    
    if not os.path.isfile(spec_file):
        print(f"[!] No se encontró atlas.spec en {spec_file}")
        return False

    dist_dir = os.path.join(RAIZ, "dist")
    build_dir = os.path.join(RAIZ, "build")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        spec_file,
        "--noconfirm",
        "--distpath", dist_dir,
        "--workpath", build_dir
    ]
    
    print(f"  Archivo spec : {spec_file}")
    print(f"  Ejecutando   : {' '.join(cmd)}")
    inicio = time.time()
    
    res = subprocess.run(cmd, cwd=RAIZ)
    if res.returncode != 0:
        print("[!] Error durante la compilación con PyInstaller.")
        return False

    duracion = time.time() - inicio
    print(f"  ✅ Compilación de PyInstaller finalizada en {duracion:.1f}s")
    return True


def revisar_lo_que_falto() -> bool:
    """Lista los módulos propios que no entraron en el paquete (parte de PyInstaller).

    La verificación de carpetas no los ve. Solo mira `core.`, `modulos.` y `herramientas.`.
    """
    banner("[5/6] Revisando que no falte ningun modulo propio")
    parte = None
    for carpeta in ("atlas", "Atlas"):
        cand = os.path.join(RAIZ, "build", carpeta, "warn-atlas.txt")
        if os.path.isfile(cand):
            parte = cand
            break
    if parte is None:
        print("  ..  PyInstaller no dejo parte de avisos; no se puede revisar.")
        return True

    nuestros = []
    descartados = []
    with open(parte, "r", encoding="utf-8", errors="replace") as f:
        for linea in f:
            if "missing module named" not in linea:
                continue
            trozo = linea.split("missing module named", 1)[1].strip()
            nombre = trozo.split()[0] if trozo else ""
            if not nombre.startswith(("core.", "modulos.", "herramientas.")):
                continue
            if _es_un_nombre_exportado(nombre):
                descartados.append(nombre)
                continue
            nuestros.append((nombre, linea.strip()))

    if descartados:
        print(f"  ..  {len(descartados)} aviso(s) descartados: son clases o")
        print(f"      funciones del paquete, no submodulos ({', '.join(descartados[:4])})")

    if not nuestros:
        print("  OK  ningun modulo propio se quedo fuera.")
        return True

    print(f"  [!] {len(nuestros)} modulo(s) PROPIOS sin resolver:")
    for nombre, linea in nuestros[:20]:
        print(f"      - {nombre}")
    print(f"      Parte completo: {parte}")
    print("      Si es un import de verdad, aniadelo a `hiddenimports` en")
    print("      compilador/atlas.spec. Si no, esta compilacion arrancara mal.")
    return False


def _es_un_nombre_exportado(nombre: str) -> bool:
    """Indica si `paquete.Cosa` es un nombre exportado y no un submódulo.

    El `__all__` del `__init__.py` se lee del fichero, sin importarlo.
    """
    partes = nombre.split(".")
    if len(partes) < 2:
        return False
    paquete, ultimo = partes[:-1], partes[-1]
    # Una clase empieza por mayuscula; un submodulo, por convencion, no.
    if not ultimo[:1].isupper():
        return False
    init = os.path.join(RAIZ, *paquete, "__init__.py")
    if not os.path.isfile(init):
        return False
    try:
        with open(init, "r", encoding="utf-8", errors="replace") as f:
            fuente = f.read()
    except Exception:
        return False
    return f'"{ultimo}"' in fuente or f"'{ultimo}'" in fuente


def poner_env_de_plantilla(dist_atlas: str) -> None:
    """Deja en `dist/Atlas/` solo el `.env` de plantilla, sin claves.

    Va también al final del barrido: el ejecutable reescribe su `.env` al arrancar.
    """
    env_tpl = os.path.join(RAIZ, ".env.ejemplo")
    env_dist = os.path.join(dist_atlas, ".env")
    if os.path.isfile(env_tpl):
        shutil.copy2(env_tpl, env_dist)
        print("  ✅ .env de PLANTILLA (sin claves) puesto en dist/Atlas/.env")
    else:
        # Si no hay plantilla, no se copia el `.env` real: se compila sin `.env`.
        if os.path.isfile(env_dist):
            os.remove(env_dist)
        print("  ⚠️  No hay `.env.ejemplo`: se compila SIN .env, nunca con el tuyo.")

    # Quita `.env.example` de `dist/`: no se borra entre compilaciones y puede
    # conservar una plantilla antigua con una clave.
    sobra = os.path.join(dist_atlas, ".env.example")
    if os.path.isfile(sobra):
        os.remove(sobra)
        print("  ✅ Fuera la plantilla vieja `.env.example` (llevaba una clave).")


def dejar_dist_listo_para_repartir(dist_atlas: str = None) -> None:
    """Quita el estado de uso de `dist/Atlas` (o la carpeta dada) y deja el `.env` de plantilla.

    Debe ser lo último antes de comprimirla: al ejecutar el .exe, el motor escribe `meow.db`.
    """
    if dist_atlas is None:
        dist_atlas = os.path.join(RAIZ, "dist", "Atlas")

    print("\n" + "=" * 70)
    print(f"  Dejando {os.path.relpath(dist_atlas, RAIZ)} listo para repartir")
    print("=" * 70)

    if not os.path.isdir(dist_atlas):
        return

    # Carpetas de estado de uso, no producto.
    CARPETAS = [
        # Permisos, ubicación, sesiones del navegador y caché de páginas viven en
        # `datos/` (ver `core/paths.py::datos_dir`).
        "datos",
        os.path.join("modulos", "whatsapp", "servidor", "datos"),
        os.path.join("modulos", "whatsapp", "datos"),
        "logs",
        "consultas",  # Reportes de búsquedas antiguas por consola
        "workspace",
        "agentes",  # Agentes que crea Atlas: su ficha y su trabajo
        "missions",
        "__pycache__",
        "atlas_cache",  # Caché de páginas leídas.
    ]
    # Ficheros de estado de versiones anteriores. Se barren porque `dist/` no se
    # borra entre compilaciones y puede conservarlos.
    FICHEROS = [
        "atlas_permissions.json",  # Permisos concedidos
        "atlas_cache.json",
        "atlas_location_cache.json",  # Ubicación
        "browser_state.json",  # Sesiones del navegador
        "models_full_spec_report.json",
    ]

    # Borra comprobando el resultado: con `ignore_errors=True` un `meow.db` abierto por el motor de
    # WhatsApp quedaría sin borrar sin aviso.
    quitados, resistieron = [], []
    for rel in CARPETAS:
        ruta = os.path.join(dist_atlas, rel)
        if not os.path.isdir(ruta):
            continue
        shutil.rmtree(ruta, ignore_errors=True)
        (quitados if not os.path.exists(ruta) else resistieron).append(rel + "/")
    for rel in FICHEROS:
        ruta = os.path.join(dist_atlas, rel)
        if not os.path.isfile(ruta):
            continue
        try:
            os.remove(ruta)
        except OSError:
            pass
        (quitados if not os.path.exists(ruta) else resistieron).append(rel)

    # Quita de la bóveda `wiki` y `raw`, que guardan notas de uso.
    vault = os.path.join(dist_atlas, "obsidian_vault")
    for sub in ("wiki", os.path.join("raw", "archivados"), "raw"):
        carpeta = os.path.join(vault, sub)
        if not os.path.isdir(carpeta):
            continue
        for f in os.listdir(carpeta):
            if f in (".gitkeep", "archivados"):
                continue
            objetivo = os.path.join(carpeta, f)
            if os.path.isfile(objetivo):
                os.remove(objetivo)
                quitados.append(f"obsidian_vault/{sub}/{f}".replace("\\", "/"))

    for q in quitados:
        print(f"  🧹 fuera: {q}")
    if not quitados and not resistieron:
        print("  ✅ ya estaba limpio: nada de uso que quitar.")

    # Vuelve a dejar el `.env` de plantilla: probar el ejecutable lo modifica, porque
    # Atlas escribe ahí valores por defecto al arrancar.
    poner_env_de_plantilla(dist_atlas)

    if resistieron:
        print()
        print("  ⛔ NO SE PUDO BORRAR ESTO, Y SIGUE AHI DENTRO:")
        for r in resistieron:
            print(f"       {r}")
        print()
        print("     Casi siempre es que ATLAS o el motor de WhatsApp estan")
        print("     ABIERTOS y tienen esos ficheros tomados. Cierralos y vuelve")
        print("     a lanzar la compilacion, o borra esas rutas a mano.")
        print()
        print("     NO comprimas ni entregues la carpeta hasta que esto salga")
        print("     limpio: ahi va tu sesion de WhatsApp o tus permisos.")
        return

    print("  ✅ La carpeta se puede comprimir y entregar tal cual.")


def estructurar_y_verificar_dist() -> bool:
    """Verifica que la carpeta dist/Atlas contenga la estructura exacta requerida."""
    banner("[6/6] Verificando y estructurando carpeta dist/Atlas/")
    dist_atlas = os.path.join(RAIZ, "dist", "Atlas")
    
    if not os.path.isdir(dist_atlas):
        print(f"[!] No existe el directorio de distribución: {dist_atlas}")
        return False

    exe_principal = os.path.join(dist_atlas, "Atlas.exe")
    if not os.path.isfile(exe_principal):
        print(f"[!] Falta el ejecutable principal: {exe_principal}")
        return False

    carpetas_requeridas = [
        "herramientas",
        "prompts",
        "browser",
        "assets",
        os.path.join("modulos", "whatsapp", "servidor"),
    ]

    for c in carpetas_requeridas:
        ruta = os.path.join(dist_atlas, c)
        if os.path.exists(ruta):
            print(f"  ✅ Estructura correcta: {c}/")
        else:
            print(f"  ⚠️  Creando/Copiando recurso faltante: {c}/")
            origen = os.path.join(RAIZ, c)
            if os.path.isdir(origen):
                # Copia la carpeta sin sus datos de uso (`datos`, `logs`, `meow.db`, ...).
                # `modulos/whatsapp/servidor` contiene la sesión de WhatsApp vinculada.
                shutil.copytree(
                    origen, ruta, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(
                        "datos", "logs", "__pycache__", "*.log",
                        "meow.db", "*.db-wal", "*.db-shm",
                    ),
                )

    servidor_src = os.path.join(RAIZ, "modulos", "whatsapp", "servidor", "whatsapp.exe")
    if os.path.isfile(servidor_src):
        s_dest1 = os.path.join(dist_atlas, "modulos", "whatsapp", "servidor", "whatsapp.exe")
        os.makedirs(os.path.dirname(s_dest1), exist_ok=True)
        shutil.copy2(servidor_src, s_dest1)
        internal_dir = os.path.join(dist_atlas, "_internal")
        if os.path.isdir(internal_dir):
            s_dest2 = os.path.join(internal_dir, "modulos", "whatsapp", "servidor", "whatsapp.exe")
            os.makedirs(os.path.dirname(s_dest2), exist_ok=True)
            shutil.copy2(servidor_src, s_dest2)
            print("  ✅ Servidor Go sincronizado en dist/Atlas/ y dist/Atlas/_internal/")

    # Sin claves: `.env` de plantilla, sin `atlas_permissions.json`.
    # Después del `.spec`, que también trae `.env`: el último en escribir gana.
    poner_env_de_plantilla(dist_atlas)

    perm_dist = os.path.join(dist_atlas, "atlas_permissions.json")
    if os.path.isfile(perm_dist):
        os.remove(perm_dist)
    print("  ✅ Permisos NO incluidos: los concede el usuario en su maquina.")

    # La plantilla de configuración es `.env.ejemplo`, que se copia como `.env`.
    # No lleva claves: la del reconocedor de voz no se reparte con el build.

    total_bytes = 0
    for root, _, files in os.walk(dist_atlas):
        for f in files:
            fp = os.path.join(root, f)
            if os.path.isfile(fp):
                total_bytes += os.path.getsize(fp)
    tam_total_mb = total_bytes / (1024 * 1024)

    banner("🎉 COMPILACIÓN COMPLETADA CON ÉXITO")
    print(f"  Directorio de salida : {dist_atlas}")
    print(f"  Ejecutable Atlas     : {exe_principal}")
    print(f"  Servidor WhatsApp    : {os.path.join(dist_atlas, 'modulos', 'whatsapp', 'servidor', 'whatsapp.exe')}")
    print(f"  Tamaño total paquete : {tam_total_mb:.2f} MB")
    print("=" * 70 + "\n")
    return True


def main():
    inicio_total = time.time()
    matar_procesos_bloqueantes()

    if not compilar_servidor_go():
        sys.exit(1)

    if not verificar_entorno_python():
        sys.exit(1)

    # Cifra el código propio antes de empaquetar; PyInstaller empaqueta lo cifrado.
    # Si no puede, avisa y compila en claro.
    preparar_cifrado()

    if not compilar_atlas_pyinstaller():
        sys.exit(1)

    # No corta la compilación: la carpeta queda hecha para depurar, pero el
    # código de salida lo refleja.
    faltaron = not revisar_lo_que_falto()

    if not estructurar_y_verificar_dist():
        sys.exit(1)

    dejar_dist_listo_para_repartir()

    tiempo_total = time.time() - inicio_total
    print(f"Tiempo total transcurrido: {tiempo_total:.1f}s\n")


    # Sale con 1 si falta un módulo propio: el ejecutable arrancaría mal, y el
    # código de salida evita distribuirlo sin querer.
    if faltaron:
        print("[!] La compilacion termino, PERO faltan modulos propios: "
              "ese ejecutable puede no arrancar. Mira el paso [5/6] de arriba.")
        sys.exit(1)


if __name__ == "__main__":
    main()
