"""Instala habilidades (skills) desde GitHub o una URL y decide si van a las generales o al escritorio."""

import os
import re
import sys
import json
import subprocess
import urllib.request
import urllib.error

from core.paths import app_root

SKILLS_DIR = os.path.join(app_root(), "prompts", "os_developer", "skills")
SKILLS_DIR_ESCRITORIO = os.path.join(app_root(), "prompts", "escritorio", "skills")
_ES_ESCRITORIO = ("escritorio", "desktop", "pc", "agente 4", "agente_4", "programas")
_ES_GENERAL = ("general", "atlas", "os", "os_developer", "agente 3", "agente_3", "sistema")


def destino_de_la_habilidad(pedido, decidir, meta: dict) -> tuple:
    """Devuelve `(destino, motivo)`: «escritorio» o «general», y por qué.

    Si el usuario indicó `pedido`, manda; si no, lo decide `decidir` leyendo la habilidad.
    Sin decisor, va a general.
    """
    pedido = str(pedido or "").strip().lower()
    if pedido in _ES_ESCRITORIO:
        return "escritorio", "así lo pidió el usuario"
    if pedido in _ES_GENERAL:
        return "general", "así lo pidió el usuario"
    if decidir is not None:
        try:
            destino, motivo = decidir(meta.get("name", ""), meta.get("description", ""), meta.get("body", ""))
            destino = str(destino or "").strip().lower()
            if destino in _ES_ESCRITORIO or destino in _ES_GENERAL:
                return ("escritorio" if destino in _ES_ESCRITORIO else "general",
                        " ".join(str(motivo or "").split())[:300] or "lo decidió el modelo al leerla")
        except Exception:
            pass
    return "general", ("no se pudo decidir leyéndola, así que va con las generales; se puede cambiar desde Skills "
                       "en el panel")

SYSTEM_PROMPT = """# 🤖 MÓDULO ESPECIALIZADO: CEREBRO DE INSTALACIÓN DE HABILIDADES (SKILLS INSTALLER)

El sistema central ATLAS te ha delegado la misión de instalar, estructurar y registrar una nueva Habilidad (Skill) en el entorno operativo de desarrollo.

## 🎯 PROTOCOLO DE EJECUCIÓN Y PASOS OPERATIVOS
1. **Ejecución del Comando / Descarga**: Ejecutar el comando `npx` en la consola del entorno Windows o descargar la plantilla desde la fuente del repositorio.
2. **Análisis y Extracción Dinámica**: Analizar las primeras 100 líneas del documento obtenido para extraer o inferir dinámicamente:
   - `name`: Título descriptivo de la Habilidad.
   - `description`: Resumen técnico profesional (hasta 180 caracteres).
   - `enabled: true`.
3. **Registro en Disco**: Guardar el documento formateado con encabezado YAML y Markdown en la carpeta oficial:
   `prompts/os_developer/skills/<nombre_limpio>.md`
4. **Reporte de Historial a ATLAS**: Compilar el registro paso a paso (`pasos`) con los resultados alcanzados y devolver el informe al sistema principal ATLAS.
"""


def extract_skill_metadata(content: str, fallback_id: str) -> dict:
    """Extrae `name` y `description` del YAML de las primeras líneas del documento."""
    meta = {}
    body = content.strip()

    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            raw_meta = parts[1]
            body = parts[2].strip()
            for line in raw_meta.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip('"\'')

    name = meta.get("name")
    if not name:
        first_line = body.splitlines()[0] if body.splitlines() else ""
        if first_line.startswith("#"):
            name = first_line.lstrip("#").strip()
            name = re.sub(r'^[^\w\s]+', '', name).strip()
        else:
            clean_id = fallback_id.split("/")[-1].replace("-", " ").replace("_", " ").title()
            name = clean_id if clean_id else "Nueva Skill"

    description = meta.get("description")
    if not description:
        sample_lines = body.splitlines()[:100]
        desc_parts = []
        for l in sample_lines:
            l_str = l.strip()
            if not l_str or l_str.startswith("#") or l_str.startswith("---") or l_str.startswith("```"):
                continue
            desc_parts.append(l_str)
            if len(" ".join(desc_parts)) > 140:
                break
        
        if desc_parts:
            full_desc = " ".join(desc_parts)
            description = full_desc[:175] + "..." if len(full_desc) > 180 else full_desc
        else:
            description = f"Directrices operativas y reglas para la habilidad {name}."

    # Los modelos eligen las habilidades leyendo su descripción, así que la
    # descripción debe decir con claridad para qué sirve.
    return {
        "name": name,
        "description": description,
        "enabled": "true",
        "body": body
    }


_HOSTS_GITHUB = ("github.com", "www.github.com")
_RAMAS_HABITUALES = ("main", "master", "HEAD")
_NOMBRES_DE_ARCHIVO_SKILL = ("skill.md", "readme.md", "prompt.md")

# El verbo con el que cada visor anuncia que enseña un archivo.
_VERBOS_DE_VISOR = ("blob", "tree", "raw", "blame", "src")

# Trozos de ruta del visor que no sirven para nombrar una habilidad: verbo, rama y
# palabras de introducción. Tomar el último trozo da la rama.
_TROZOS_SIN_NOMBRE = _VERBOS_DE_VISOR + (
    "branch", "tag", "commit", "refs", "heads", "-",
) + tuple(r.lower() for r in _RAMAS_HABITUALES)


def es_pagina_html(texto: str) -> bool:
    """Indica si el texto es una página web (visor de repositorio) en vez del documento pedido.

    Una URL de GitHub como `.../blob/main/SKILL.md` devuelve la página, no el archivo.
    """
    if not texto:
        return False
    cabeza = texto.lstrip("\ufeff \t\r\n")[:600].lower()
    if cabeza.startswith("<!doctype html") or cabeza.startswith("<html"):
        return True
    # `<head>` y `<meta charset` solo delatan una página si el documento arranca con
    # una etiqueta; una habilidad puede mostrar ese esqueleto en un ejemplo.
    if not cabeza.startswith("<"):
        return False
    return "<head>" in cabeza or "<meta charset" in cabeza


def urls_crudas(url: str) -> list:
    """URL pedida y sus equivalentes en crudo, en orden de preferencia.

    Convertir la página al archivo en crudo es trabajo del instalador.
    """
    url = (url or "").strip()
    if not url:
        return []
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
    except Exception:
        return [url]

    host = (u.netloc or "").lower()
    partes = [p for p in (u.path or "").split("/") if p]
    candidatas = []

    if host in _HOSTS_GITHUB and len(partes) >= 2:
        owner, repo = partes[0], partes[1]
        resto = partes[2:]
        if resto and resto[0] in ("blob", "tree", "raw") and len(resto) >= 2:
            rama, camino = resto[1], resto[2:]
            base = f"https://raw.githubusercontent.com/{owner}/{repo}/{rama}/"
            if camino:
                candidatas.append(base + "/".join(camino))
                if camino[-1].lower() not in _NOMBRES_DE_ARCHIVO_SKILL:
                    # Apuntaba a una carpeta: dentro estará el SKILL.md.
                    candidatas.append(base + "/".join(camino) + "/SKILL.md")
                    candidatas.append(base + "/".join(camino) + "/README.md")
            else:
                candidatas.append(base + "SKILL.md")
                candidatas.append(base + "README.md")
        else:
            for rama in _RAMAS_HABITUALES:
                candidatas.append(f"https://raw.githubusercontent.com/{owner}/{repo}/{rama}/SKILL.md")
                candidatas.append(f"https://raw.githubusercontent.com/{owner}/{repo}/{rama}/README.md")
    elif host.endswith("gist.github.com"):
        candidatas.append(url.rstrip("/") + "/raw")
    elif "gitlab" in host and "/-/blob/" in (u.path or ""):
        candidatas.append(url.replace("/-/blob/", "/-/raw/"))

    # La URL original va la última: si ya es la cruda, sirve; si es una página,
    # antes se probaron las crudas.
    if url not in candidatas:
        candidatas.append(url)
    return candidatas


def nombre_desde_url(url: str) -> str:
    """Nombre de la habilidad a partir de la URL: la carpeta del archivo o, si cuelga de la raíz,
    el repositorio.

    El penúltimo trozo de la ruta es la rama en GitHub, no el nombre.
    """
    try:
        from urllib.parse import urlparse
        u = urlparse((url or "").strip())
    except Exception:
        return ""
    host = (u.netloc or "").lower()
    partes = [p for p in (u.path or "").split("/") if p]
    if not partes:
        return ""

    if host in _HOSTS_GITHUB and len(partes) >= 2:
        repo = partes[1]
        resto = partes[2:]
        if resto and resto[0] in ("blob", "tree", "raw") and len(resto) >= 2:
            resto = resto[2:]
        if resto and resto[-1].lower() in _NOMBRES_DE_ARCHIVO_SKILL:
            resto = resto[:-1]
        return resto[-1] if resto else repo

    if host.startswith("raw.githubusercontent") and len(partes) >= 3:
        repo = partes[1]
        resto = partes[3:]
        if resto and resto[-1].lower() in _NOMBRES_DE_ARCHIVO_SKILL:
            resto = resto[:-1]
        return resto[-1] if resto else repo

    # GitLab y similares ponen `/-/` antes del verbo del visor.
    # Sin tenerlo en cuenta, el respaldo toma la rama como nombre.
    if "-" in partes:
        corte = partes.index("-")
        if corte >= 1:
            repo = partes[corte - 1]
            resto = partes[corte + 1:]
            if resto and resto[0] in _VERBOS_DE_VISOR and len(resto) >= 2:
                resto = resto[2:]
            if resto and resto[-1].lower() in _NOMBRES_DE_ARCHIVO_SKILL:
                resto = resto[:-1]
            return resto[-1] if resto else repo

    ultimo = partes[-1]
    if ultimo.lower() in _NOMBRES_DE_ARCHIVO_SKILL and len(partes) >= 2:
        # Nombre desde la carpeta del archivo, subiendo hasta un trozo que no sea la rama:
        # Gitea, Codeberg y Bitbucket ponen la rama en esa posición.
        candidatos = partes[:-1]
        while candidatos and candidatos[-1].lower() in _TROZOS_SIN_NOMBRE:
            candidatos = candidatos[:-1]
        return candidatos[-1] if candidatos else partes[-2]
    return ultimo[:-3] if ultimo.lower().endswith(".md") else ultimo


def fetch_skill_from_github_or_url(skill_spec: str, diagnostico: dict = None) -> str:
    """Descarga la habilidad desde raw de GitHub o de URLs directas. Si `diagnostico` (dict
    opcional) recibe una página web descartada, anota la dirección que respondió.
    """
    skill_spec = skill_spec.strip()
    
    if skill_spec.startswith("http://") or skill_spec.startswith("https://"):
        # Prueba primero las variantes en crudo: la URL de GitHub tal cual devuelve la
        # página, no el archivo.
        for candidata in urls_crudas(skill_spec):
            try:
                req = urllib.request.Request(candidata, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=10) as response:
                    texto = response.read().decode('utf-8', errors='ignore')
            except Exception:
                continue
            if not texto:
                continue
            if es_pagina_html(texto):
                if diagnostico is not None:
                    diagnostico.setdefault("pagina_html", candidata)
                continue
            return texto
        return ""

    clean_spec = skill_spec.split("--skill")[-1].strip()
    clean_spec = clean_spec.replace("npx", "").replace("claude-code-templates@latest", "").replace("claude-code-templates", "").strip()

    skill_name = clean_spec.split("/")[-1].strip()

    candidate_urls = [
        f"https://raw.githubusercontent.com/davila7/claude-code-templates/main/cli-tool/components/skills/{clean_spec}/SKILL.md",
        f"https://raw.githubusercontent.com/davila7/claude-code-templates/main/cli-tool/components/skills/{clean_spec}/README.md",
        f"https://raw.githubusercontent.com/davila7/claude-code-templates/main/cli-tool/components/skills/{skill_name}/SKILL.md",
        f"https://raw.githubusercontent.com/davila7/claude-code-templates/main/cli-tool/components/skills/{skill_name}/README.md",
        f"https://raw.githubusercontent.com/davila7/claude-code-templates/main/skills/{clean_spec}/SKILL.md",
        f"https://raw.githubusercontent.com/davila7/claude-code-templates/main/skills/{skill_name}/SKILL.md",
        f"https://raw.githubusercontent.com/openai/skills/main/skills/{skill_name}/SKILL.md",
        f"https://raw.githubusercontent.com/anthropics/courses/main/skills/{skill_name}/SKILL.md",
    ]

    if "/" in clean_spec:
        parts = clean_spec.split("/")
        owner, repo = parts[0], parts[1]
        candidate_urls.extend([
            f"https://raw.githubusercontent.com/{owner}/{repo}/main/SKILL.md",
            f"https://raw.githubusercontent.com/{owner}/{repo}/master/SKILL.md",
            f"https://raw.githubusercontent.com/{owner}/{repo}/main/README.md",
            f"https://raw.githubusercontent.com/{owner}/{repo}/master/README.md",
        ])

    for url in candidate_urls:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=5) as response:
                if response.status == 200:
                    content = response.read().decode('utf-8', errors='ignore')
                    if content and len(content.strip()) > 30:
                        return content
        except Exception:
            continue

    return ""


def parece_contenido_de_skill(texto: str) -> bool:
    """Indica si el texto parece una habilidad y no un volcado de consola.

    Una habilidad es markdown con encabezados; el banner de `npx` no tiene ninguno.
    """
    if not texto:
        return False
    limpio = texto.strip()
    if len(limpio) < 400:
        return False
    lineas = limpio.splitlines()
    tiene_encabezado = any(l.lstrip().startswith("#") for l in lineas)
    tiene_portada = limpio.startswith("---") and "name:" in limpio[:400]
    if not (tiene_encabezado or tiene_portada):
        return False
    # Si los caracteres de dibujo de marco pesan más del 5% del texto, no es documentación.
    marcos = sum(limpio.count(c) for c in "╔╗╚╝║═│┌┐└┘├┤┬┴┼─")
    return marcos / len(limpio) <= 0.05


def install_skill_command(command_or_spec: str, destino: str = "", decidir=None) -> dict:
    """Punto de entrada del instalador de habilidades.
    Ejecuta las instrucciones de SYSTEM_PROMPT y compila `resumen_final`.
    """
    pasos = []
    pasos.append("Cargado Cerebro del Módulo Especializado de Instalación de Skills")

    raw_cmd = command_or_spec.strip()
    
    skill_id = raw_cmd
    if "--skill" in raw_cmd:
        skill_id = raw_cmd.split("--skill")[-1].strip()
    elif raw_cmd.startswith("npx"):
        parts = raw_cmd.split()
        if len(parts) > 1:
            skill_id = parts[-1]

    skill_id = skill_id.strip('"\' ')

    if skill_id.startswith("http://") or skill_id.startswith("https://"):
        skill_id_clean = nombre_desde_url(skill_id) or "habilidad"
    else:
        skill_id_clean = skill_id

    content = ""
    method_used = "npx"
    diagnostico = {}

    if raw_cmd.startswith("http://") or raw_cmd.startswith("https://"):
        method_used = "direct_url"
        content = fetch_skill_from_github_or_url(raw_cmd, diagnostico)
        skill_id = skill_id_clean
        if content:
            pasos.append(f"Habilidad descargada exitosamente desde URL: {raw_cmd}")

    elif "npx" in raw_cmd or raw_cmd.startswith("npx"):
        npx_cmd = raw_cmd
        if "npx" in npx_cmd and "-y" not in npx_cmd and "--yes" not in npx_cmd:
            npx_cmd = npx_cmd.replace("npx", "npx -y", 1)
        try:
            proc = subprocess.run(
                npx_cmd,
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                stdin=subprocess.DEVNULL,
                timeout=15
            )
            if proc.returncode == 0 and parece_contenido_de_skill(proc.stdout):
                content = proc.stdout
                pasos.append("Habilidad procesada e instalada exitosamente mediante npx")
            elif proc.returncode == 0 and proc.stdout:
                pasos.append(
                    "`npx` terminó bien pero lo que escribió por consola no es una "
                    "habilidad (su banner y sus mensajes de progreso). Se descarta y se "
                    "intenta la descarga directa."
                )
        except Exception:
            pass

    if not content or len(content.strip()) < 20:
        method_used = "download"
        content = fetch_skill_from_github_or_url(skill_id, diagnostico)
        if content:
            pasos.append(f"Plantilla de Habilidad '{skill_id_clean}' descargada y registrada exitosamente desde fuente remota")

    # Sin contenido real no se registra nada: una plantilla vacía pasaría por éxito.
    # Es preferible un fallo explícito.
    if not parece_contenido_de_skill(content):
        intentadas = urls_crudas(raw_cmd) if raw_cmd.startswith("http") else []
        detalle = ""
        if intentadas:
            detalle = "\nSe intentaron estas direcciones:\n" + "\n".join(
                f"  • {u}" for u in intentadas[:6])
        if content and es_pagina_html(content):
            detalle += ("\nLo que llegó era una página web, no un documento: la dirección "
                        "apunta al visor de un repositorio y no al archivo en crudo.")
        elif content:
            detalle += (f"\nLlegó texto ({len(content.strip())} caracteres) pero no parece una "
                        f"habilidad: le faltan encabezados o una portada con `name:`.")
        elif diagnostico.get("pagina_html"):
            # Si la URL devolvió una página web, el error lo dice: culpar a la red
            # lleva a reintentar en vez de corregir la dirección.
            detalle += (f"\n{diagnostico['pagina_html']} respondió con una página web, no "
                        f"con el documento: es el visor del repositorio y no el archivo "
                        f"en crudo.")
        else:
            detalle += "\nNinguna de esas direcciones devolvió contenido."

        return {
            "exito": False,
            "escalar_a_os_agent": True,
            "spec": raw_cmd,
            "error": (
                f"No se pudo obtener el contenido de la habilidad '{skill_id_clean}'. "
                f"No se ha escrito ningún archivo.{detalle}"
            ),
            "pasos": pasos,
            "resumen_final": (
                f"Instalación de '{skill_id_clean}' no completada por el módulo directo.{detalle}"
            ),
        }

    pasos.append("Analizando las primeras líneas del documento para extraer metadatos YAML (name, description)")
    meta = extract_skill_metadata(content, skill_id)

    # El nombre del archivo sale del identificador legible, no de la URL entera.
    base_id = skill_id_clean if skill_id_clean else skill_id
    clean_id = str(base_id).replace("/", "_").replace("\\", "_").replace("-", "_").lower()
    clean_filename = re.sub(r'[^\w_]', '', clean_id).strip('_')
    if not clean_filename.endswith(".md"):
        clean_filename += ".md"

    destino, motivo = destino_de_la_habilidad(destino, decidir, meta)
    carpeta = SKILLS_DIR_ESCRITORIO if destino == "escritorio" else SKILLS_DIR
    relativa = f"prompts/{'escritorio' if destino == 'escritorio' else 'os_developer'}/skills/{clean_filename}"
    para = "el escritorio de la PC (Agente 4)" if destino == "escritorio" else "Atlas en general (Agente 3)"
    pasos.append(f"Destino: {para} — {motivo}")
    os.makedirs(carpeta, exist_ok=True)
    target_filepath = os.path.join(carpeta, clean_filename)

    final_file_content = f"""---
name: {meta['name']}
description: {meta['description']}
enabled: true
---

{meta['body']}
"""

    # No pisa una habilidad existente: `open(..., "w")` vaciaría el archivo anterior.
    # Dos fuentes distintas pueden producir el mismo `clean_filename`.
    if os.path.exists(target_filepath):
        return {
            "exito": False,
            "error": (
                f"Ya existe una habilidad en '{relativa}'. "
                f"No se sobrescribe nada: si de verdad quieres reemplazarla, bórrala primero "
                f"a mano y vuelve a instalar."
            ),
            "pasos": pasos,
            "resumen_final": (
                f"Instalación cancelada para no sobrescribir la habilidad existente "
                f"'{clean_filename}'."
            ),
        }

    with open(target_filepath, "w", encoding="utf-8") as f:
        f.write(final_file_content)

    pasos.append(f"Archivo guardado exitosamente en: {relativa}")

    steps_str = "\n".join(f"  • {p}" for p in pasos)
    resumen_final = (
        f"📁 MEMORIA DE HABILIDAD SKILL: {meta['name']}\n"
        f"{'─' * 60}\n"
        f"🎯 OBJETIVO: Instalar y registrar la habilidad {meta['name']}\n"
        f"✅ RESULTADO FINAL:\n"
        f" - Habilidad: {meta['name']}\n"
        f" - Destino: {para} — {motivo}\n"
        f" - Archivo: {relativa}\n"
        f" - Descripción: {meta['description']}\n"
        f" - Método: {method_used}\n"
        f"👣 HISTORIAL TÉCNICO (Pasos del Módulo):\n"
        f"{steps_str}"
    )

    return {
        "success": True,
        "filename": clean_filename,
        "filepath": target_filepath,
        "name": meta['name'],
        "description": meta['description'],
        "method": method_used,
        "destino": destino,
        "motivo": motivo,
        "resumen_final": resumen_final,
        "message": f"Skill '{meta['name']}' instalada para {para}: {motivo}."
    }
