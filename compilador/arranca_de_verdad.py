# -*- coding: utf-8 -*-
"""Comprueba que el ejecutable arranca de verdad, no solo que abre una ventana.

Una ventana puede abrir con los hilos de fondo caídos: se mira también logs/.
"""
import io
import os
import subprocess
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    # Sin esto, imprimir emojis en una consola cp1252 lanza UnicodeEncodeError.
    # Se fuerza utf-8 con `errors="replace"` en stdout y stderr.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI) if os.path.basename(AQUI).lower() == "compilador" else AQUI

# Segundos que se dan para arrancar: Atlas carga el detector de voz, levanta
# el motor de WhatsApp y abre un navegador empotrado.
SEGUNDOS = 75

# Señales de vida de los hilos de fondo: líneas que deben aparecer en el registro.
# Son subsistemas que no corren en el hilo de la ventana.
SENALES_DE_VIDA = [
    ("la ventana", ("gui", "interfaz", "webengine", "qt")),
    ("el oido / la voz", ("oido", "voz", "vad", "microfono", "tts")),
    ("whatsapp", ("whatsapp", "servidor", "meow", "baileys")),
    ("el modelo", ("api", "modelo", "provider", "nvidia", "gemini", "deepseek")),
]


def registro_mas_nuevo(carpeta_logs):
    if not os.path.isdir(carpeta_logs):
        return None
    ficheros = [os.path.join(carpeta_logs, f) for f in os.listdir(carpeta_logs)]
    ficheros = [f for f in ficheros if os.path.isfile(f)]
    return max(ficheros, key=os.path.getmtime) if ficheros else None


def main():
    if len(sys.argv) < 2:
        print("uso: python compilador/arranca_de_verdad.py <carpeta del build>")
        sys.exit(2)
    carpeta = os.path.abspath(sys.argv[1])
    exe = os.path.join(carpeta, "Atlas.exe")
    if not os.path.isfile(exe):
        print(f"[!] No hay ejecutable en {exe}")
        sys.exit(2)

    print("=" * 72)
    print(f"  Arrancando: {exe}")
    print(f"  Se le dan {SEGUNDOS}s y luego se cierra.")
    print("=" * 72)

    salida = os.path.join(carpeta, "_arranque.txt")
    with io.open(salida, "wb") as fh:
        proceso = subprocess.Popen([exe], cwd=carpeta, stdout=fh, stderr=subprocess.STDOUT)

        murio_solo = None
        for segundo in range(SEGUNDOS):
            time.sleep(1)
            if proceso.poll() is not None:
                murio_solo = segundo + 1
                break
            if (segundo + 1) % 15 == 0:
                print(f"  .. {segundo+1}s, sigue vivo")

    if murio_solo:
        print(f"\n  MAL  el ejecutable murio solo a los {murio_solo}s "
              f"(codigo {proceso.returncode})")
    else:
        print(f"\n  OK   siguio vivo los {SEGUNDOS}s. Cerrando.")
        proceso.terminate()
        try:
            proceso.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proceso.kill()

    # Salida de consola del proceso. Los traceback salen por aquí.
    with io.open(salida, "r", encoding="utf-8", errors="replace") as f:
        consola = f.read()
    if consola.strip():
        print("\n  --- lo que dijo por consola ---")
        for linea in consola.strip().splitlines()[-25:]:
            print("    " + linea)

    # Las señales de arranque salen por la consola, no por `logs/`: mirar solo el
    # registro más nuevo da un fallo falso.
    texto_log = ""
    log = registro_mas_nuevo(os.path.join(carpeta, "logs"))
    if log:
        with io.open(log, "r", encoding="utf-8", errors="replace") as f:
            texto_log = f.read()
        print(f"\n  --- su registro: {os.path.basename(log)} "
              f"({len(texto_log):,} caracteres) ---")

    todo = consola + "\n" + texto_log
    bajo = todo.lower()

    vivos = 0
    for que, palabras in SENALES_DE_VIDA:
        if any(p in bajo for p in palabras):
            vivos += 1
            print(f"  OK   {que}: dio senales")
        else:
            print(f"  --   {que}: sin senales")

    # Un módulo que falta rompe el .exe: es un fallo. Un error de API por clave
    # vacía (el .env viaja en blanco) no cuenta.
    ROMPE = ("ModuleNotFoundError", "ImportError", "Failed to execute script",
             "no runtime key", "cannot import")
    fallos = [l for l in todo.splitlines() if any(m in l for m in ROMPE)]
    if fallos:
        print(f"\n  MAL  {len(fallos)} fallo(s) que ROMPEN el build (import/modulo):")
        for l in fallos[:10]:
            print("       " + l.strip()[:110])

    print("\n" + "=" * 72)
    bien = (murio_solo is None) and vivos >= 2 and not fallos
    if bien:
        print(f"  RESULTADO: arranca y los subsistemas de fondo llegan "
              f"({vivos}/{len(SENALES_DE_VIDA)} dieron senales). "
              f"Los errores de API por falta de clave son normales.")
    else:
        print("  RESULTADO: NO se puede dar por bueno. Mira arriba.")
    print("=" * 72)
    sys.exit(0 if bien else 1)


if __name__ == "__main__":
    main()
