# -*- coding: utf-8 -*-
"""Recursos que viajan junto al ejecutable, para PyInstaller y Nuitka.

Solo plantillas sin claves; vive aquí porque un `.spec` no se puede importar.
"""
import os
import shutil


def recursos_al_lado_del_exe(raiz: str):
    """Devuelve `[(origen_absoluto, destino_relativo)]` de lo que va junto al .exe, no en
    `_internal/`.

    Son los que el usuario edita en vivo; `app_root()` (`core/paths.py`) los busca ahí.
    """
    salida = [
        (os.path.join(raiz, "prompts"), "prompts"),
        # `herramientas/` va también suelta, solo para usarla como script desde el fuente:
        # compilado, `sys.executable` es Atlas.exe y relanzaría Atlas.
        (os.path.join(raiz, "herramientas"), "herramientas"),
        (os.path.join(raiz, "browser", "hud_assets"), os.path.join("browser", "hud_assets")),
        (os.path.join(raiz, "browser", "commands", "js"), os.path.join("browser", "commands", "js")),
        (os.path.join(raiz, "adblock_list.txt"), "adblock_list.txt"),
        (os.path.join(raiz, "assets", "atlas_icon.png"), os.path.join("assets", "atlas_icon.png")),
        # Sin `silero_vad.onnx` el oído cae a la energía: confunde un portazo con una voz.
        # `core/vad.py` lo busca en `assets/`, junto al .exe.
        (os.path.join(raiz, "assets", "silero_vad.onnx"), os.path.join("assets", "silero_vad.onnx")),
    ]

    # Se empaqueta `obsidian_vault_plantilla/` como `obsidian_vault`, nunca la bóveda real.
    # Sin plantilla se compila sin bóveda, con aviso.
    vault_tpl = os.path.join(raiz, "obsidian_vault_plantilla")
    if os.path.isdir(vault_tpl):
        salida.append((vault_tpl, "obsidian_vault"))
    else:
        print("[recursos] AVISO: no hay `obsidian_vault_plantilla/`. Se compila "
              "SIN boveda -- nunca con la del que compila.")

    # Se empaqueta `.env.ejemplo` como `.env`, sin claves reales.
    # Si falta la plantilla, se compila sin `.env`; nunca se usa el real.
    env_tpl = os.path.join(raiz, ".env.ejemplo")
    if os.path.isfile(env_tpl):
        salida.append((env_tpl, ".env"))
    else:
        print("[recursos] AVISO: no hay `.env.ejemplo`. Se compila SIN .env -- "
              "nunca con el del que compila.")

    servidor = os.path.join(raiz, "modulos", "whatsapp", "servidor", "servidor.exe")
    if os.path.isfile(servidor):
        salida.append((servidor, os.path.join("modulos", "whatsapp", "servidor", "servidor.exe")))

    return salida


def copiar_recursos(raiz: str, destino_dist: str) -> None:
    """Copia los recursos a la carpeta de un ejecutable ya construido. Lo usan PyInstaller y Nuitka.
    """
    for origen, destino_rel in recursos_al_lado_del_exe(raiz):
        destino = os.path.join(destino_dist, destino_rel)
        if os.path.isdir(origen):
            # Los respaldos de prompts (`*.respaldo-*`, `*.bak`) no se copian al ejecutable.
            ignorar = shutil.ignore_patterns("*.respaldo-*", "*.bak") if destino_rel == "prompts" else None
            shutil.copytree(origen, destino, dirs_exist_ok=True, ignore=ignorar)
        elif os.path.isfile(origen):
            os.makedirs(os.path.dirname(destino), exist_ok=True)
            shutil.copy2(origen, destino)
