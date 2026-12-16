# -*- coding: utf-8 -*-
"""Detección de otra Atlas viva que usa WhatsApp.

El motor acepta una sola conexión: la segunda avisa y no se la quita. `ATLAS_PERMITIR_VARIAS=1`
la salta.
"""
from __future__ import annotations

import os
import time

# Va en `datos/`, no en `logs/`: `logs/` deja de existir al apagar la depuración. Ver
# `core/paths.datos_dir`.
def donde_se_apunta() -> str:
    from core.paths import datos_dir
    return os.path.join(datos_dir(), "instancia.pid")


def _sigue_viva(pid: int) -> bool:
    """Indica si el proceso con ese pid sigue existiendo.

    El pid solo no basta, porque se reutiliza. En Windows se comprueba también el nombre del
    ejecutable.
    """
    if pid <= 0:
        return False
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            p = psutil.Process(pid)
            return "python" in (p.name() or "").lower() or "atlas" in (p.name() or "").lower()
        except Exception:
            return False
    # Si la consulta falla se supone que no hay nadie: así Atlas arranca; al revés, se quedaría sin
    # WhatsApp por un pid fantasma.
    if os.name == "nt":
        try:
            import subprocess
            salida = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return str(pid) in (salida.stdout or "")
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def otra_atlas_viva() -> int:
    """Devuelve el pid de la otra Atlas, o 0 si esta es la única.

    Una marca de proceso muerto se ignora: un cierre sucio no bloquea a la siguiente Atlas.
    """
    if (os.getenv("ATLAS_PERMITIR_VARIAS") or "") not in ("", "0", "no", "false"):
        return 0
    ruta = donde_se_apunta()
    try:
        with open(ruta, encoding="utf-8") as f:
            pid = int((f.read().split()[0] or "0").strip())
    except Exception:
        return 0
    if pid == os.getpid():
        return 0
    return pid if _sigue_viva(pid) else 0


def apuntarse_como_la_que_manda() -> None:
    """Deja escrito que esta Atlas es la dueña del módulo de WhatsApp."""
    ruta = donde_se_apunta()
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    except OSError:
        pass


def puede_con_whatsapp() -> tuple:
    """Devuelve (sí_puede, motivo). Lo llama el arranque antes de engancharse a WhatsApp.

    Si no puede, Atlas arranca igual, pero sin WhatsApp.
    """
    otra = otra_atlas_viva()
    if otra:
        return False, (
            f"ya hay otra ATLAS abierta (pid {otra}) y es la que tiene "
            f"WhatsApp. Dos no pueden: el módulo acepta una sola, y pelearse "
            f"por él las deja sin chats a las dos. Cierra la otra ventana y "
            f"vuelve a abrir esta, o arranca con ATLAS_PERMITIR_VARIAS=1 si "
            f"sabes lo que haces.")
    apuntarse_como_la_que_manda()
    return True, ""


def soltar_mando() -> None:
    """Borra el cerrojo de instancia al salir limpiamente."""
    ruta = donde_se_apunta()
    try:
        if os.path.isfile(ruta):
            with open(ruta, encoding="utf-8") as f:
                pid = int((f.read().split()[0] or "0").strip())
            if pid == os.getpid() or not _sigue_viva(pid):
                os.remove(ruta)
    except Exception:
        pass


def apagar_whatsapp_si_es_mio(gui=None) -> bool:
    """Apaga WhatsApp al salir, si no lo tiene otra Atlas. Devuelve True si apagó.

    Con `gui` usa `apagar_whatsapp`, que sincroniza la libreta; sin `gui` o si falla, apaga solo
    el motor.
    """
    if otra_atlas_viva():
        return False
    if gui is not None and hasattr(gui, "apagar_whatsapp"):
        try:
            gui.apagar_whatsapp()
            return True
        except Exception:
            pass
    try:
        from modulos.whatsapp.motor_llamadas import apagar_motor_whatsapp
        apagar_motor_whatsapp()
    except Exception:
        pass
    return True


import atexit
atexit.register(soltar_mando)
