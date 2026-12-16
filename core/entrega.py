# -*- coding: utf-8 -*-
"""Entrega de ficheros al usuario, por el canal que corresponda.

Qué se entrega lo declara quien hizo el trabajo: `Entregable:` o el comando `entregar`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from core.canal_archivos import CARPETAS_QUE_NO_VIAJAN
from core.paths import agentes_dir, app_root, archivos_dir

logger = logging.getLogger("Entrega")

# `TOPE_WHATSAPP_BYTES` queda por debajo del límite del motor (`topeDelFichero`).
# Si pesa más, no sale: el enlace del chat sigue valiendo.
TOPE_WHATSAPP_BYTES = 180 * 1024 * 1024

# Carpeta de los ficheros entregados (`archivos/entregas/`), desde la que sirven los enlaces del
# chat. No es `temporales/`, que se vacía sola.
CARPETA_ENTREGAS = "entregas"

# Horas que vive una entrega antes de borrarse. Dos días dan margen para bajarla sin que la
# carpeta crezca sin límite.
HORAS_DE_VIDA = 48.0

# True si se confirmó, False si no salió. None: salió, pero el motor no acusó a tiempo.
# No es un fallo: reenviarlo lo mandaría dos veces.
EnvioWhatsApp = Optional[bool]


# Nombres y ficheros

def nombre_de_proyecto(bruto: str, resumen: str = "") -> str:
    """Nombre con el que se entrega el proyecto:
    el último tramo de la ruta, nunca la ruta entera.

    Si ese tramo es el workspace genérico, se usa el título de la misión.
    """
    partes = [p for p in re.split(r"[\\/]", (bruto or "").strip().rstrip("\\/")) if p]
    nombre = partes[-1] if partes else ""
    # Quita el `.zip` del nombre: lo añade quien comprime.
    nombre = re.sub(r"\.zip$", "", nombre, flags=re.IGNORECASE)
    if nombre.lower() in ("", "atlasworkspace", "workspace", ".", "trabajo"):
        # Dentro de `agentes/<agente>/trabajo` el nombre no es la carpeta, sino el título de la
        # misión, como en el workspace genérico.
        de_un_agente = len(partes) >= 3 and partes[-3].lower() == "agentes"
        if len(partes) >= 2 and partes[-1].lower() == "trabajo" and not de_un_agente:
            nombre = partes[-2]
        else:
            # Reconoce las dos formas del rótulo «MEMORIA DE …» de un agente:
            # la de desarrollo y la de un agente con nombre. Sin ninguna, es «proyecto».
            titulo = re.search(r"MEMORIA DE (?:DESARROLLO OS|«[^»]+»[^:]*):\s*([^\n]+)", resumen or "")
            nombre = (titulo.group(1).strip() if titulo else "") or "proyecto"
    return nombre


def nombre_seguro(nombre: str, largo: int = 60) -> str:
    """Un nombre que vale como fichero en cualquier sistema y en una URL."""
    return re.sub(r"[^A-Za-z0-9_.-]", "_", (nombre or "").strip())[:largo].strip("._") or "proyecto"


def carpeta_de_entregas() -> str:
    return archivos_dir(CARPETA_ENTREGAS)


def raiz_del_workspace() -> str:
    return os.path.abspath(os.path.join(app_root(), "workspace"))


def raices_entregables() -> List[str]:
    """Raíces entregables: `workspace/` (proyectos) y `agentes/` (lo que deja cada agente)."""
    return [raiz_del_workspace(), os.path.abspath(agentes_dir())]


def _es_imagen_generada(absoluta: str) -> bool:
    """Dice si `absoluta` es una imagen generada (`imagen_*` en `archivos/medios/`).

    No vale la carpeta entera: también hay fotos de contactos (`wa_imagen_*`),
    adjuntos y capturas.
    """
    try:
        medios = os.path.abspath(archivos_dir("medios"))
    except Exception:
        return False
    return (os.path.dirname(absoluta) == medios
            and os.path.basename(absoluta).startswith("imagen_")
            and os.path.isfile(absoluta))


def se_puede_entregar(ruta: str) -> bool:
    """Dice si una ruta cae dentro del perímetro entregable; fuera de él no sale nada.

    Sin este control, una ruta absoluta sacaría cualquier fichero del servidor, como el `.env`.
    """
    absoluta = os.path.abspath(ruta)
    if _es_imagen_generada(absoluta):
        return True
    for raiz in raices_entregables():
        try:
            if os.path.commonpath([absoluta, raiz]) == raiz:
                return True
        except ValueError:
            continue
    return False


def carpeta_de_la_mision(nombre: str) -> Optional[str]:
    """Carpeta de trabajo que nombra un parte, buscada donde puede estar.

    Acepta ruta relativa o completa, nombre de agente (`programador`)
    o carpeta de `workspace/` (`mi_web`).
    """
    if not nombre:
        return None
    nombre_limpio = str(nombre).strip()
    if os.path.isabs(nombre_limpio) and os.path.isdir(nombre_limpio) and se_puede_entregar(nombre_limpio):
        return os.path.abspath(nombre_limpio)

    candidatas = []
    # Con separadores de ruta, se resuelve desde la raíz de la aplicación (`app_root()`).
    if "/" in nombre_limpio or "\\" in nombre_limpio or os.sep in nombre_limpio:
        candidatas.append(os.path.join(app_root(), nombre_limpio.replace("\\", "/")))

    # Sin separadores, puede ser el nombre de un agente.
    candidatas.append(os.path.join(agentes_dir(), nombre_limpio, "trabajo"))
    candidatas.append(os.path.join(agentes_dir(), nombre_limpio))

    # Raíces entregables (workspace/ y agentes/):
    for raiz in raices_entregables():
        candidatas.append(os.path.join(raiz, nombre_limpio))

    for candidata in candidatas:
        candidata = os.path.abspath(candidata)
        if os.path.isdir(candidata) and se_puede_entregar(candidata):
            return candidata

    norm = nombre_limpio.replace("\\", "/").strip("/")
    if norm.startswith("agentes/") or norm.startswith("workspace/"):
        return os.path.abspath(os.path.join(app_root(), norm))

    return os.path.join(raiz_del_workspace(), nombre_limpio)



def barrer_entregas_viejas(horas: float = HORAS_DE_VIDA) -> int:
    """Borra lo entregado hace más de `horas`. Devuelve cuántos se fueron."""
    carpeta = carpeta_de_entregas()
    limite = time.time() - horas * 3600
    fuera = 0
    try:
        for nombre in os.listdir(carpeta):
            ruta = os.path.join(carpeta, nombre)
            try:
                if os.path.isfile(ruta) and os.path.getmtime(ruta) < limite:
                    os.remove(ruta)
                    fuera += 1
            except OSError:
                pass
    except OSError:
        pass
    return fuera


def _viaja(nombre_fichero: str) -> bool:
    """Indica si un fichero viaja en el zip: ni otros zips ni ocultos."""
    return not (nombre_fichero.endswith(".zip") or nombre_fichero.startswith("."))


# Prefijo de cada entrega en disco, `<8 hex>--<nombre>`. La descarga lo quita
# (`core/web_server.py`).
PATRON_PREFIJO_ENTREGA = re.compile(r"^[0-9a-f]{8}--")


def nombre_unico_de_entrega(nombre: str) -> str:
    """Nombre en disco de una entrega (`<8 hex>--<nombre>`): dos entregas iguales no se pisan."""
    import secrets
    return f"{secrets.token_hex(4)}--{nombre_seguro(PATRON_PREFIJO_ENTREGA.sub('', nombre), largo=108)}"


def comprimir(carpeta_o_ficheros: Union[str, Sequence[Union[str, Tuple[str, str]]]], nombre: str) -> Tuple[str, int]:
    """Arma el zip en `archivos/entregas/`; devuelve (ruta_zip, ficheros_dentro).

    Excluye las carpetas de `CARPETAS_QUE_NO_VIAJAN` (`.venv`, `dist`, `build`).
    """
    barrer_entregas_viejas()
    ruta_zip = os.path.join(carpeta_de_entregas(), nombre_unico_de_entrega(f"{nombre_seguro(nombre)}.zip"))
    total = 0
    with zipfile.ZipFile(ruta_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        if isinstance(carpeta_o_ficheros, str) and os.path.isdir(carpeta_o_ficheros):
            for raiz, dirs, ficheros in os.walk(carpeta_o_ficheros):
                dirs[:] = [d for d in dirs if d not in CARPETAS_QUE_NO_VIAJAN]
                for f in ficheros:
                    if not _viaja(f):
                        continue
                    ruta = os.path.join(raiz, f)
                    zf.write(ruta, arcname=os.path.relpath(ruta, carpeta_o_ficheros))
                    total += 1
        elif not isinstance(carpeta_o_ficheros, str):
            for elemento in carpeta_o_ficheros:
                # Un elemento puede ser (ruta, nombre dentro del zip). Así un fichero con nombre
                # saneado en disco conserva su nombre original en el zip.
                ruta, en_el_zip = elemento if isinstance(elemento, tuple) else (elemento, "")
                if os.path.isfile(ruta):
                    zf.write(ruta, arcname=en_el_zip or os.path.basename(ruta))
                    total += 1
                elif os.path.isdir(ruta):
                    base = os.path.dirname(os.path.abspath(ruta))
                    for raiz, dirs, ficheros in os.walk(ruta):
                        dirs[:] = [d for d in dirs if d not in CARPETAS_QUE_NO_VIAJAN]
                        for f in ficheros:
                            if _viaja(f):
                                r = os.path.join(raiz, f)
                                zf.write(r, arcname=os.path.relpath(r, base))
                                total += 1
    if total == 0:
        try:
            os.remove(ruta_zip)
        except OSError:
            pass
    return ruta_zip, total


# Cuántos ficheros sueltos se mandan uno a uno; más, en un zip.
TOPE_DE_SUELTOS = 4
_ACOMPANAN_A_UNA_WEB = (".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
                        ".woff", ".woff2", ".ttf", ".json", ".map")
_CARPETAS_GENERICAS = ("", "trabajo", "workspace", "atlasworkspace", "entregas", "archivos", ".")


def _van_juntos(rutas: Sequence[str]) -> bool:
    """Dice si varios ficheros van juntos: una web (.html con sus recursos) o demasiados para
    sueltos.
    """
    if len(rutas) > TOPE_DE_SUELTOS:
        return True
    ext = [os.path.splitext(r)[1].lower() for r in rutas]
    return any(e in (".html", ".htm") for e in ext) and any(e in _ACOMPANAN_A_UNA_WEB for e in ext)


def _nombre_para_varios(rutas: Sequence[str], nombre: str = "") -> str:
    """Nombre del zip de varios ficheros: su carpeta común, o el principal si esa es genérica.

    El principal es el .html, o el primero.
    """
    try:
        comun = os.path.commonpath([os.path.dirname(os.path.abspath(r)) for r in rutas])
    except ValueError:
        comun = ""
    return _nombre_por_carpeta([p for p in re.split(r"[\\/]", comun) if p],
                               [os.path.basename(r) for r in rutas], nombre)


def _nombre_por_carpeta(partes: Sequence[str], nombres: Sequence[str], nombre: str = "") -> str:
    """Como `_nombre_para_varios`, con la carpeta ya partida y los nombres de los ficheros.

    Sirve también para los traídos de la PC, cuya ruta no es de este disco.
    """
    carpeta = partes[-1] if partes else ""
    de_un_agente = len(partes) >= 2 and partes[-2].lower() == "agentes"
    if carpeta.lower() not in _CARPETAS_GENERICAS and not de_un_agente and "agentes" not in [p.lower() for p in partes[-3:-1]]:
        return carpeta
    principal = next((n for n in nombres if n.lower().endswith((".html", ".htm"))), nombres[0] if nombres else "")
    return os.path.splitext(principal)[0] or nombre_de_proyecto(nombre or "ficheros")


def hay_algo_dentro(carpeta: str) -> bool:
    """Dice si la carpeta tiene algún fichero que viaje, en cualquier nivel (no solo en la raíz).

    Mismo criterio que `comprimir`: los zips y los ocultos no cuentan.
    """
    for _raiz, dirs, ficheros in os.walk(carpeta):
        dirs[:] = [d for d in dirs if d not in CARPETAS_QUE_NO_VIAJAN]
        if any(_viaja(f) for f in ficheros):
            return True
    return False


# Lo que el panel muestra en el chat, además de la descarga.
_SE_VEN_EN_EL_CHAT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


def tarjeta_de_entrega(nombre_visible: str, enlace: str, nombre_en_disco: str, tamano: int) -> str:
    """Tarjeta del chat del panel al entregar un fichero: nombre, enlace y peso.

    La vista usa la sesión del panel; el ticket de un solo uso es solo para la descarga.
    """
    tarjeta = f"📦 **[{nombre_visible}]({enlace})** · {_kb(tamano)}"
    if os.path.splitext(str(nombre_visible))[1].lower() in _SE_VEN_EN_EL_CHAT:
        from urllib.parse import quote
        alt = str(nombre_visible).replace("[", "(").replace("]", ")")
        vista = "/api/entregas/descargar/" + quote(os.path.basename(nombre_en_disco)) + "?vista=1"
        tarjeta = f"![{alt}]({vista})\n\n" + tarjeta
    return tarjeta


def _kb(bytes_: int) -> str:
    if bytes_ >= 1024 * 1024:
        return f"{bytes_ / (1024 * 1024):.1f} MB"
    return f"{max(1, bytes_ // 1024)} KB"


def _contar_a_atlas(tipo: str, texto: str) -> bool:
    """Avisa a Atlas del evento, que lo dice al usuario. False si no hay a quién avisar.

    False también si Atlas no puede pensar (`tunnel_server.atlas_puede_oir`):
    el llamador usa `Entregador._decir`.
    """
    try:
        from core.tunnel_server import _encolar_evento_del_sistema, atlas_puede_oir
        if not atlas_puede_oir():
            return False
        return bool(_encolar_evento_del_sistema(tipo, texto))
    except Exception:
        return False


# Parte del Agente OS

def _campo_fijo(nombre: str, texto: str) -> str:
    """Valor del último ` - <nombre>: ...` que empieza una línea; "" si no hay.

    Se toma el último porque los campos del Agente OS van detrás de la prosa.
    """
    todos = re.findall(r"^ - " + re.escape(nombre) + r":[ \t]*([^\n]*)", texto, re.M)
    return todos[-1].strip() if todos else ""


def entregable_del_parte(resumen_final: str) -> Optional[Dict[str, Any]]:
    """Lee del parte del Agente OS qué hay que entregar; None si nada.

    Solo cuentan los campos fijos, no la prosa.
    Sin ` - Entregable:` no hay entrega; se toma la última línea que empieza así.
    """
    texto = resumen_final or ""
    corte = texto.rfind("\nHISTORIAL TÉCNICO (Pasos por Turno):")
    fijo = texto if corte < 0 else texto[:corte]
    escritos = [m.start() for m in re.finditer(r"^ - Archivos escritos:", fijo, re.M)]
    declarado = fijo[escritos[-1]:] if escritos else fijo
    bruto = _campo_fijo("Entregable", declarado)
    if not bruto:
        return None
    objetivos = [t.strip().strip("`'\"") for t in bruto.split(",")]
    # «.» es la carpeta del proyecto entera: se marca como `carpeta_entera`, no como objetivo,
    # porque el entregable es relativo a la carpeta de trabajo.
    carpeta_entera = any(t in (".", "./", ".\\") for t in objetivos)
    objetivos = [t for t in objetivos if t and t not in (".", "./", ".\\")]
    ws_raw = _campo_fijo("Workspace", fijo)
    nodo = (_campo_fijo("Nodo remoto", declarado).split() or [""])[0]
    ruta = _campo_fijo("Workspace remoto", declarado)
    carpeta_nombre = nombre_de_proyecto(ws_raw, texto)
    return {
        "objetivos": objetivos,
        "carpeta_entera": carpeta_entera and not objetivos,
        "nombre": carpeta_nombre,
        "carpeta_local": carpeta_de_la_mision(ws_raw) if ws_raw else None,
        "remoto": ({"node_id": nodo, "ruta": ruta} if (nodo and ruta) else None),
    }



def que_entregar(pedido: Dict[str, Any]) -> Dict[str, Any]:
    """Lo que `segun_parte` empaquetaría de un parte local, sin empaquetarlo.

    Devuelve `rutas`, `carpeta`, `faltan` y `motivo` (vacío si se puede entregar).
    `_entregable_sin_resolver` aplica las mismas reglas.
    """
    carpeta = pedido.get("carpeta_local") or raiz_del_workspace()
    objetivos = list(pedido.get("objetivos") or [])
    if not objetivos and pedido.get("carpeta_entera"):
        # «.» en una misión sin carpeta propia sería el workspace entero, con todos los proyectos
        # del usuario: no se manda.
        if not os.path.isdir(carpeta) or os.path.abspath(carpeta) == raiz_del_workspace():
            return {"rutas": [], "carpeta": carpeta, "faltan": [],
                    "motivo": ("es «.», la carpeta del proyecto, y esta misión no tiene carpeta propia: "
                               "trabajó suelta en la raíz del espacio de trabajo")}
        objetivos = [carpeta]
    rutas, faltan = [], []
    for obj in objetivos:
        candidata = obj if os.path.isabs(obj) else Entregador._primera_que_exista(obj, carpeta)
        if candidata and se_puede_entregar(candidata) and os.path.exists(candidata):
            rutas.append(os.path.abspath(candidata))
        else:
            faltan.append(obj)
    if not rutas:
        return {"rutas": [], "carpeta": carpeta, "faltan": faltan,
                "motivo": "no encuentro en el disco: " + ", ".join(objetivos or ["(vacío)"])}
    if all(os.path.isdir(r) and not hay_algo_dentro(r) for r in rutas):
        return {"rutas": [], "carpeta": carpeta, "faltan": faltan,
                "motivo": "está vacío, sin ningún fichero que viaje: "
                          + ", ".join(os.path.basename(r) or r for r in rutas)}
    return {"rutas": rutas, "carpeta": carpeta, "faltan": faltan, "motivo": ""}


class Entregador:
    """Entrega de ficheros por el canal del turno de origen: WhatsApp o chat.

    `canal="contacto"` es un tercero: solo adjunto de WhatsApp, sin enlace ni aviso a Atlas.
    Lo que falla queda en `ultimo_motivo`.
    """

    def __init__(self, origen: Optional[dict], gui: Any = None, bridge: Any = None,
                 canal: str = "auto", avisar: Optional[Callable[[str], None]] = None,
                 ya_dicha: Optional[Callable[[str], bool]] = None):
        self.origen = origen or {}
        self.gui = gui
        self.bridge = bridge
        self.canal = (canal or "auto").strip().lower()
        self.avisar = avisar or (lambda texto: logger.info(texto))
        # Por qué no salió. Solo lo llena el modo `contacto`; en los otros, el motivo ya viaja por
        # `_decir`.
        self.ultimo_motivo = ""
        # Callback: True si la entrega ya quedó escrita en la conversación;
        # entonces sobra el aviso ENTREGA HECHA. Ver `_repartir`.
        self.ya_dicha = ya_dicha
        # Solo mientras `segun_parte` entrega varios de la PC: los fallos que `_decir` contaría uno
        # a uno se juntan aquí, para un único aviso.
        self._recogidos: Optional[List[str]] = None

    @property
    def para_un_contacto(self) -> bool:
        return self.canal == "contacto"

    # Por dónde

    @property
    def chat_id(self) -> Optional[str]:
        return self.origen.get("chat_id") if isinstance(self.origen, dict) else None

    @property
    def por_whatsapp(self) -> bool:
        if self.canal == "chat":
            return False
        if not (self.bridge and self.chat_id):
            return False
        return self.canal in ("whatsapp", "contacto") or self.origen.get("channel") == "whatsapp"

    async def _decir(self, texto: str) -> None:
        """Comunica un fallo de la entrega: se cuenta a Atlas; sin GUI, sale por los canales.

        Para un contacto no sale por ningún canal. Con varios de `segun_parte`, van a
        `_recogidos`.
        """
        self.avisar(texto)
        if self.para_un_contacto:
            self.ultimo_motivo = texto
            return
        recogidos = getattr(self, "_recogidos", None)
        if recogidos is not None:
            recogidos.append(texto)
            return
        if _contar_a_atlas("entrega_fallida",
                           "[EVENTO DEL SISTEMA: ENTREGA FALLIDA]\n" + texto + "\n"
                           "Esto no lo escribió el usuario: es el sistema avisándote. Él está esperando "
                           "ese fichero: dile en una frase qué pasó y qué harías tú, sin dar por hecho "
                           "que llegó y sin enseñar rutas ni mecanismo."):
            return
        if self.por_whatsapp:
            try:
                await self.bridge.send_text(self.chat_id, texto)
            except Exception:
                pass
        self._al_chat(texto)

    def _al_chat(self, texto: str) -> None:
        senal = getattr(self.gui, "append_chat_signal", None) if self.gui else None
        if senal is not None:
            try:
                senal.emit("atlas", texto)
            except Exception:
                pass

    # Qué se entrega

    async def fichero(self, ruta: str, nombre_visible: str = "", caption: str = "",
                      contar: bool = True) -> Dict[str, Any]:
        """Entrega un fichero tal cual; `contar=False` no avisa a Atlas (lo junta quien llama)."""
        nom_vis = os.path.basename(str(nombre_visible or ruta).replace("\\", "/")).strip() or "fichero"
        if not os.path.isfile(ruta):
            await self._decir(f"No encuentro «{nom_vis}» para entregarlo.")
            return {"ok": False, "error": "no existe"}
        return await self._repartir(ruta, nom_vis, caption, contar=contar)

    async def proyecto(self, carpeta: str, nombre: str = "") -> Dict[str, Any]:
        """Una carpeta entera, comprimida."""
        nombre = nombre_de_proyecto(nombre or carpeta)
        if not os.path.isdir(carpeta):
            await self._decir(f"No encuentro la carpeta del proyecto «{nombre}».")
            return {"ok": False, "error": "no existe"}
        if not hay_algo_dentro(carpeta):
            await self._decir(f"El proyecto «{nombre}» está vacío: no hay nada que entregar.")
            return {"ok": False, "error": "vacio"}
        ruta_zip, total = await asyncio.get_running_loop().run_in_executor(None, comprimir, carpeta, nombre)
        if total == 0:
            await self._decir(f"El proyecto «{nombre}» no tiene ficheros que viajen.")
            return {"ok": False, "error": "vacio"}
        return await self._repartir(
            ruta_zip, f"{nombre_seguro(nombre)}.zip",
            f"📦 Proyecto completo «{nombre}» listo para descargar y usar ({total} archivos).")

    async def ficheros(self, rutas: Sequence[str], nombre: str = "ficheros") -> Dict[str, Any]:
        """Entrega varios ficheros, cada uno con su nombre, y un solo aviso a Atlas por todos.

        Van en un zip solo si van juntos (`_van_juntos`) o si son más de `TOPE_DE_SUELTOS`.
        """
        existentes = [r for r in rutas if os.path.isfile(r)]
        if not existentes:
            await self._decir("No encuentro ninguno de esos ficheros para entregarlos.")
            return {"ok": False, "error": "no existe"}
        if len(existentes) == 1:
            return await self.fichero(existentes[0])
        if _van_juntos(existentes):
            nombre = _nombre_para_varios(existentes, nombre)
            ruta_zip, total = await asyncio.get_running_loop().run_in_executor(None, comprimir, existentes, nombre)
            return await self._repartir(ruta_zip, f"{nombre_seguro(nombre)}.zip",
                                        f"📦 {total} archivos de «{nombre}».")
        partes = []
        for r in existentes:
            partes.append(await self._repartir(r, os.path.basename(r), "", contar=False))
        hechos = [p for p in partes if p.get("ok")]
        if self.para_un_contacto or not hechos:
            return {"ok": bool(hechos), "entregados": [p.get("ruta") for p in hechos]}
        self._contar_varios(hechos)
        return {"ok": True, "entregados": [p.get("ruta") for p in hechos],
                "whatsapp": all(p.get("whatsapp") is not False for p in hechos)}

    def _contar_varios(self, hechos: List[Dict[str, Any]], problemas: Sequence[str] = ()) -> None:
        """Único aviso a Atlas por una entrega de varios: dos darían dos respuestas suyas.

        `problemas` van como notas de ese mismo aviso.
        Si solo salió uno de varios, el aviso habla de uno.
        """
        nombres = [p.get("nombre_visible") or os.path.basename(p.get("ruta") or "") for p in hechos]
        total = sum(int(p.get("tamano") or 0) for p in hechos)
        varios = len(nombres) > 1
        por = ([("adjuntos" if varios else "adjunto") + " en su WhatsApp"]
               if all(p.get("whatsapp") not in (False, None) for p in hechos) and self.por_whatsapp else [])
        por.append(("enlaces" if varios else "enlace") + " de descarga debajo de tu mensaje en el chat del panel")
        if varios:
            lista = ", ".join(f"«{n}»" for n in nombres[:-1]) + f" y «{nombres[-1]}»"
            hecho = f"{lista} ({len(nombres)} archivos, {_kb(total)}) ya están en manos del usuario: {' y '.join(por)}."
        else:
            hecho = f"«{nombres[0]}» ({_kb(total)}) ya está en manos del usuario: {' y '.join(por)}."
        notas = ([n for p in hechos for n in (p.get("notas") or [])]
                 + [str(t).strip().rstrip(".") for t in problemas if str(t).strip()])
        ya_dicha = getattr(self, "ya_dicha", None)
        try:
            if not notas and ya_dicha is not None and bool(ya_dicha(hecho)):
                self.avisar(f"{len(nombres)} archivos: el mensaje de Atlas ya los anunciaba; sin segundo aviso.")
                return
        except Exception:
            pass
        # Descripción de cada fichero, si la tiene (p. ej. el zip de una web o de un proyecto).
        que_es = [str(p.get("caption")).strip() for p in hechos if str(p.get("caption") or "").strip()]
        _contar_a_atlas(
            "entrega_hecha",
            "[EVENTO DEL SISTEMA: ENTREGA HECHA]\n" + hecho + "\n"
            + ("Qué es: " + "; ".join(que_es) + "\n" if que_es else "")
            + ("Notas: " + "; ".join(notas) + ".\n" if notas else "")
            + "Esto no lo escribió el usuario: es el sistema avisándote de que lo que prometiste ya llegó. "
              "Díselo en una frase natural diciendo qué son, y según por dónde te habla. Sin rutas ni tamaños "
              "en bytes y sin enseñar el mecanismo.")

    async def proyecto_en_la_pc(self, node_id: str, ruta_remota: str, nombre: str = "",
                                contar: bool = True) -> Dict[str, Any]:
        """Trae un proyecto de la PC del usuario, comprimido allí.

        El transporte es `core/canal_archivos` (HTTP, o troceo por el túnel).
        Aquí se decide qué se comprime y qué se dice si no cabe.
        """
        from core import canal_archivos as canal

        nombre = nombre_de_proyecto(nombre or ruta_remota)
        ruta_en_la_pc = ""
        es_win = True
        try:
            paso = await canal.comprimir_en_el_nodo(node_id, ruta_remota, nombre, self.avisar)
            if not paso.get("ok"):
                await self._decir(f"No pude comprimir el proyecto en tu PC: {paso.get('error')}")
                return {"ok": False, "error": paso.get("error")}
            ruta_en_la_pc = paso["ruta"]
            total, ficheros, es_win = paso["bytes"], paso["ficheros"], paso["es_win"]
            # Un paquete vacío no llega a 0 bytes: un zip vacío ocupa 22. Por eso el umbral es
            # `total <= 22`, no `total <= 0`.
            if ficheros <= 0 or total <= 22:
                self.avisar(f"El paquete salió vacío ({ficheros} ficheros, {total} bytes); no se manda nada.")
                return {"ok": False, "error": "vacio"}

            ext = "zip" if es_win else "tar.gz"
            self.avisar(f"Proyecto comprimido en la PC: {total // 1024} KB, {ficheros} ficheros; trayéndolo…")
            nombre_fichero = f"{nombre_seguro(nombre)}.{ext}"
            traida = await canal.traer_del_nodo(node_id, ruta_en_la_pc, total, es_win,
                                                nombre_fichero, self.avisar)
            if not traida.get("ok"):
                await self._decir(f"No pude traerme el proyecto desde tu PC: {traida.get('error')}")
                return {"ok": False, "error": traida.get("error")}
            self.avisar(f"Proyecto en el servidor ({traida['bytes'] // 1024} KB, por {traida['via']}).")
            return await self._repartir(
                traida["ruta"], nombre_fichero,
                f"📦 Proyecto «{nombre}» hecho en tu PC, listo para usar "
                f"({ficheros} archivos, {traida['bytes'] // 1024} KB).",
                donde_esta_si_no_cabe=ruta_remota, contar=contar)
        except Exception as e:
            logger.exception("No se pudo entregar el proyecto de la PC")
            await self._decir(f"No pude traerte el proyecto desde tu PC: {e}")
            return {"ok": False, "error": str(e)}
        finally:
            # La copia comprimida de la PC se borra siempre, salga bien o mal.
            if ruta_en_la_pc:
                try:
                    await canal._cmd(node_id, canal.guion_borrar(ruta_en_la_pc, es_win), 60.0)
                except Exception:
                    pass

    async def fichero_en_la_pc(self, node_id: str, ruta_remota: str, bytes_esperados: int,
                               nombre_visible: str = "", contar: bool = True) -> Dict[str, Any]:
        """Un fichero individual vive en la PC del usuario: se trae y se entrega sin comprimir."""
        nombre = os.path.basename(str(nombre_visible or ruta_remota or "").replace("\\", "/")).strip() or "fichero"
        local = await self._traer_de_la_pc(node_id, ruta_remota, bytes_esperados, nombre)
        if not local:
            return {"ok": False, "error": "no llegó"}
        return await self.fichero(local, nombre_visible=nombre, contar=contar)

    async def _traer_de_la_pc(self, node_id: str, ruta_remota: str, bytes_esperados: int,
                              nombre: str) -> Optional[str]:
        """Trae de la PC un fichero a la carpeta de paso, sin entregarlo. Devuelve la ruta o None.

        Con varios, se traen todos antes de decidir si van sueltos o en un zip.
        """
        from core import canal_archivos as canal
        from core.node_manager import node_manager
        nodo = node_manager._nodo_para_despachar(node_id)
        es_win = canal.es_windows(nodo, ruta_remota)
        self.avisar(f"Trayendo fichero «{nombre}» desde la PC ({bytes_esperados // 1024} KB)…")

        if bytes_esperados <= 0:
            destino = os.path.join(canal.carpeta_de_paso(), nombre_seguro(nombre))
            try:
                open(destino, "wb").close()
                return destino
            except Exception as e:
                logger.exception("Error creando archivo vacío local")
                await self._decir(f"No pude preparar el archivo vacío: {e}")
                return None

        traida = await canal.traer_del_nodo(node_id, ruta_remota, bytes_esperados, es_win,
                                            nombre_seguro(nombre), self.avisar)
        if not traida.get("ok"):
            await self._decir(f"No pude traerme el archivo «{nombre}» desde tu PC: {traida.get('error')}")
            return None
        self.avisar(f"Fichero «{nombre}» en el servidor ({traida['bytes']} bytes, por {traida['via']}).")
        return traida["ruta"]

    async def _repartir_traidos(self, traidos: List[Dict[str, Any]], ruta_remota: str,
                                nombre: str) -> List[Dict[str, Any]]:
        """Reparte lo traído de la PC con la regla de `ficheros`: sueltos, o en un zip si van
        juntos.

        Sin aviso: lo entrega quien llama.
        """
        nombres = [t["nombre_visible"] for t in traidos]
        if len(traidos) > 1 and _van_juntos(nombres):
            nombre_zip = _nombre_por_carpeta([p for p in re.split(r"[\\/]", str(ruta_remota or "")) if p],
                                             nombres, nombre)
            ruta_zip, total = await asyncio.get_running_loop().run_in_executor(
                None, comprimir, [(t["local"], t["nombre_visible"]) for t in traidos], nombre_zip)
            if not total:
                await self._decir("Lo traído de tu PC no tiene ficheros que viajen.")
                return []
            return [await self._repartir(ruta_zip, f"{nombre_seguro(nombre_zip)}.zip",
                                         f"📦 {total} archivos de «{nombre_zip}».", contar=False)]
        return [await self._repartir(t["local"], t["nombre_visible"], "", contar=False) for t in traidos]

    # Entradas: el parte y la petición

    async def segun_parte(self, pedido: Dict[str, Any]) -> Dict[str, Any]:
        """Lo que `entregable_del_parte` sacó del parte del Agente OS."""
        if pedido.get("remoto"):
            r = pedido["remoto"]
            objetivos = pedido.get("objetivos") or []
            if len(objetivos) == 1 and not str(objetivos[0]).endswith(("/", "\\")):
                # Busca en el equipo del parte, no en el principal, para no entregar un homónimo.
                # Nombre del objetivo, no de la carpeta, o se sirve sin extensión.
                objetivo = os.path.basename(str(objetivos[0]).replace("\\", "/")).strip()
                res_pc = await self._resolver_en_pc(objetivos[0], objetivo or pedido.get("nombre") or "",
                                                    ruta_remota_base=r.get("ruta", ""),
                                                    node_id=r.get("node_id", ""))
                if res_pc and res_pc.get("ok"):
                    return res_pc
                if res_pc is None:
                    # Si lo declarado no está en la PC, se avisa, como en el servidor; nunca se
                    # manda otra cosa en su lugar.
                    await self._decir(f"El parte declara un entregable que no encuentro en tu PC: {objetivos[0]}.")
                    return {"ok": False, "error": "no existe"}
                return res_pc
            if objetivos:
                # Se traen todos al servidor y salen con la regla de `ficheros`; cada carpeta, en
                # su zip. Un solo aviso a Atlas por todo.
                partes, traidos, entregados, faltan = [], [], [], []
                self._recogidos = []
                try:
                    for o in objetivos:
                        nom = os.path.basename(str(o).replace("\\", "/").rstrip("/\\")).strip()
                        res_o = await self._resolver_en_pc(o, nom or pedido.get("nombre") or "",
                                                           ruta_remota_base=r.get("ruta", ""),
                                                           node_id=r.get("node_id", ""), contar=False,
                                                           solo_traer=True)
                        if res_o and res_o.get("ok"):
                            (traidos if res_o.get("local") else partes).append(res_o)
                            entregados.append(o)
                        elif res_o is None:  # Falló al traerlo: queda en `_recogidos`.
                            faltan.append(o)
                    if traidos:
                        partes += await self._repartir_traidos(traidos, r.get("ruta", ""), pedido.get("nombre") or "")
                finally:
                    recogidos, self._recogidos = list(self._recogidos or []), None
                    for t in traidos:  # Ya en archivos/entregas o en el zip: la copia sobra.
                        try:
                            os.remove(t["local"])
                        except OSError:
                            pass
                hechos = [p for p in partes if p.get("ok")]
                problemas = recogidos + (["No encuentro en tu PC: " + ", ".join(map(str, faltan)) + "."]
                                         if faltan else [])
                if hechos and not self.para_un_contacto:
                    self._contar_varios(hechos, problemas)
                elif problemas:
                    await self._decir(" ".join(t if t.rstrip().endswith((".", "!", "?")) else t.rstrip() + "."
                                               for t in problemas))
                return {"ok": bool(hechos), "entregados": entregados, "faltan": faltan}
            return await self.proyecto_en_la_pc(r["node_id"], r["ruta"], pedido["nombre"])
        resuelto = que_entregar(pedido)
        rutas = resuelto["rutas"]
        if resuelto["motivo"]:
            await self._decir(f"El parte declara un entregable que {resuelto['motivo']}.")
            return {"ok": False, "error": "no existe"}
        if len(rutas) == 1 and os.path.isdir(rutas[0]):
            return await self.proyecto(rutas[0], nombre_de_proyecto(rutas[0]))
        if all(os.path.isfile(r) for r in rutas):
            return await self.ficheros(rutas, pedido["nombre"])
        # Mezcla de carpetas y ficheros: se comprime solo lo declarado,
        # no la carpeta del proyecto entera.
        nombre = nombre_de_proyecto(pedido.get("nombre") or "entrega")
        ruta_zip, total = await asyncio.get_running_loop().run_in_executor(None, comprimir, rutas, nombre)
        if not total:
            await self._decir("Lo declarado para entregar no tiene ficheros que viajen.")
            return {"ok": False, "error": "vacio"}
        return await self._repartir(ruta_zip, f"{nombre_seguro(nombre)}.zip", f"📦 {total} archivos de «{nombre}».")

    async def a_peticion(self, que: Any, base: str, nombre: str = "",
                         node_id: str = "") -> Dict[str, Any]:
        """Atiende el comando `entregar` de Atlas.

        `que`: "proyecto", "activo", "pc", una ruta o una lista.
        `node_id`: equipo donde buscar; vacío es la PC principal.
        """
        raiz = raiz_del_workspace()
        base = os.path.abspath(base or raiz)

        if isinstance(que, (list, tuple)):
            rutas = [self._resolver(q, base) for q in que]
            rutas = [r for r in rutas if r]
            if not rutas:
                if len(que) == 1:
                    entrega_pc = await self._resolver_en_pc(que[0], nombre, node_id=node_id)
                    if entrega_pc:
                        return entrega_pc
                await self._decir("No encuentro ninguno de esos ficheros dentro del espacio de trabajo.")
                return {"ok": False, "error": "no existe"}
            return await self.ficheros(rutas, nombre or "ficheros")

        pedido = str(que or "proyecto").strip()
        if pedido.lower() in ("pc", "en_pc", "mi_pc", "pc_activo"):
            return await self._proyecto_activo_de_la_pc(nombre)
        if pedido.lower() in ("proyecto", "activo", "actual", "", "."):
            if base == raiz:
                await self._decir("No hay ningún proyecto activo ahora mismo: activa uno en Archivos o dime cuál quieres.")
                return {"ok": False, "error": "sin proyecto activo"}
            return await self.proyecto(base, nombre or nombre_de_proyecto(base))

        ruta = self._resolver(pedido, base)
        if not ruta:
            entrega_pc = await self._resolver_en_pc(pedido, nombre, node_id=node_id)
            if entrega_pc:
                return entrega_pc
            await self._decir(f"No encuentro «{pedido}» dentro del espacio de trabajo.")
            return {"ok": False, "error": "no existe"}
        if os.path.isdir(ruta):
            return await self.proyecto(ruta, nombre or nombre_de_proyecto(ruta))
        return await self.fichero(ruta, nombre_visible=nombre)

    def _resolver(self, pedido: str, base: str) -> Optional[str]:
        """Una ruta dicha por Atlas, dentro del perímetro o nada."""
        pedido = str(pedido or "").strip().strip("`'\"")
        if not pedido:
            return None
        if os.path.isabs(pedido):
            return os.path.abspath(pedido) if (se_puede_entregar(pedido) and os.path.exists(pedido)) else None
        candidata = self._primera_que_exista(pedido, base)
        return candidata if (candidata and se_puede_entregar(candidata)) else None

    @staticmethod
    def _primera_que_exista(relativa: str, base: str) -> Optional[str]:
        """Primera base donde existe la ruta relativa: misión, raíces entregables, raíz de Atlas.

        Atlas escribe las rutas como las ve en el panel.
        Quién sale lo decide `se_puede_entregar`.
        """
        relativa = str(relativa or "").strip()
        if not relativa:
            return None
        bases = ([base] if base else []) + raices_entregables() + [os.path.abspath(app_root())]
        for b in bases:
            candidata = os.path.abspath(os.path.join(b, relativa))
            if os.path.exists(candidata):
                return candidata

        # Imagen generada: se busca por nombre (`imagen_*`) en `archivos/medios/`.
        # Las `wa_imagen_*` de contactos no salen: las filtra `se_puede_entregar`.
        if os.path.basename(relativa) == relativa and relativa.startswith("imagen_"):
            try:
                candidata = os.path.abspath(os.path.join(archivos_dir("medios"), relativa))
            except Exception:
                candidata = ""
            if candidata and os.path.isfile(candidata):
                return candidata

        try:
            ag_dir = agentes_dir()
            if os.path.isdir(ag_dir):
                for ag in os.listdir(ag_dir):
                    sub = os.path.join(ag_dir, ag, "trabajo", relativa)
                    if os.path.exists(sub):
                        return os.path.abspath(sub)
                    sub2 = os.path.join(ag_dir, ag, relativa)
                    if os.path.exists(sub2):
                        return os.path.abspath(sub2)
        except Exception:
            pass

        return None

    async def _proyecto_activo_de_la_pc(self, nombre: str) -> Dict[str, Any]:
        from core.node_manager import node_manager
        nodo = node_manager.obtener_nodo_activo()
        if nodo is None or not nodo.online:
            await self._decir("Tu PC no está conectada ahora mismo, así que no puedo traerme lo que hay allí.")
            return {"ok": False, "error": "pc desconectada"}
        from core.node_manager import bajo_el_workspace
        sub = (getattr(nodo, "carpeta_activa", "") or "").strip("/\\")
        ws = bajo_el_workspace(nodo)
        ruta = bajo_el_workspace(nodo, sub) if (ws and sub) else (ws or ".")
        return await self.proyecto_en_la_pc(nodo.node_id, ruta,
                                            nombre_de_proyecto(nombre or sub or "proyecto"))

    async def _resolver_en_pc(self, pedido: str, nombre: str = "", ruta_remota_base: str = "",
                              node_id: str = "", contar: bool = True,
                              solo_traer: bool = False) -> Optional[Dict[str, Any]]:
        """Busca en la PC del usuario un fichero o carpeta pedido por Atlas: en `node_id` si llega,
        si no en la principal.

        Para un contacto, solo dentro de su espacio de trabajo: sin `..` ni rutas absolutas.
        """
        from core.node_manager import node_manager
        from core import canal_archivos as canal

        nodo = node_manager._nodo_para_despachar(node_id or None)
        if nodo is None:
            return None

        p = str(pedido or "").strip().strip("`'\"")
        if not p:
            return None
        if self.para_un_contacto and re.search(r"(^|[\\/])\.\.([\\/]|$)", p):
            self.avisar(f"«{p}» sale del espacio de trabajo: a un contacto no se le manda.")
            return None

        es_win = canal.es_windows(nodo, p)
        sep = "\\" if es_win else "/"
        ws = (getattr(nodo, "workspace_dir", "") or "").rstrip("/\\")
        if not ws:
            # Sin workspace declarado por el nodo se usa `~/.atlas/workspace`, el mismo
            # respaldo que el resto del proyecto; la PC lo expande al usuario actual.
            ws = "~/.atlas/workspace"

        def _dentro_del_ws(ruta: str) -> bool:
            """¿Cuelga del espacio de trabajo de ese equipo? Sin distinguir mayúsculas en Windows,
            donde `C:\\\\Users` y `c:\\\\users` son la misma carpeta.
            """
            r = ruta.replace("/", sep).rstrip(sep)
            w = ws.replace("/", sep).rstrip(sep)
            if es_win:
                r, w = r.casefold(), w.casefold()
            return r == w or r.startswith(w + sep)

        es_absoluta = bool((es_win and re.match(r"^[A-Za-z]:[\\/]", p)) or (not es_win and p.startswith("/")))
        if self.para_un_contacto and es_absoluta and not _dentro_del_ws(p):
            self.avisar(f"«{p}» está fuera del espacio de trabajo de ese equipo: a un contacto no se le manda.")
            return None

        candidatas: List[str] = []

        if ruta_remota_base:
            base_clean = ruta_remota_base.rstrip("/\\")
            candidatas.append(f"{base_clean}{sep}{p.replace('/', sep)}")

        if es_absoluta:
            candidatas.append(p)

        m_ag = re.match(r"^agentes[\\/]([^\\/]+)(?:[\\/]trabajo)?(?:[\\/](.+))?$", p, re.IGNORECASE)
        if m_ag:
            ag_nombre = m_ag.group(1)
            resto = m_ag.group(2)
            if resto:
                candidatas.append(f"{ws}{sep}{ag_nombre}{sep}{resto.replace('/', sep)}")
                candidatas.append(f"{ws}{sep}{ag_nombre}{sep}trabajo{sep}{resto.replace('/', sep)}")
                candidatas.append(f"{ws}{sep}{resto.replace('/', sep)}")
            else:
                candidatas.append(f"{ws}{sep}{ag_nombre}")
                candidatas.append(f"{ws}{sep}{ag_nombre}{sep}trabajo")

        sub = (getattr(nodo, "carpeta_activa", "") or "").strip("/\\")
        if sub:
            candidatas.append(f"{ws}{sep}{sub}{sep}{p.replace('/', sep)}")
        candidatas.append(f"{ws}{sep}{p.replace('/', sep)}")
        if self.para_un_contacto:
            candidatas = [c for c in candidatas if _dentro_del_ws(c)]

        base_nombre = os.path.basename(p.replace("\\", "/")).strip()

        # Sin candidatas, la búsqueda por nombre va a la carpeta de la misión si se conoce; en todo
        # el espacio de trabajo saldría antes otro `index.html`.
        raiz_busqueda = ruta_remota_base.rstrip("/\\") if ruta_remota_base else ws
        if self.para_un_contacto and not _dentro_del_ws(raiz_busqueda):
            raiz_busqueda = ws

        # Regla de comillas de `core/canal_archivos.py`. PowerShell cierra también con ‘ ’. En
        # Linux, entre comillas dobles, `$` y las invertidas se expanden.
        if es_win:
            rutas_escapadas = ",".join(canal._ps_quote(c) for c in candidatas)
            ws_q = canal._ps_quote(raiz_busqueda)
            base_q = canal._ps_quote(base_nombre)
            guion = (
                "$ErrorActionPreference='SilentlyContinue'; "
                f"$paths = @({rutas_escapadas}); "
                "$encontrado = $null; "
                "foreach($p in $paths){ "
                "  if(Test-Path -LiteralPath $p){ "
                "    $encontrado = Get-Item -LiteralPath $p -Force; break "
                "  } "
                "} "
                f"if(-not $encontrado -and {base_q}){{ "
                f"  $items = Get-ChildItem -LiteralPath {ws_q} -Filter {base_q} -Recurse -File -Depth 3 -ErrorAction SilentlyContinue | Select-Object -First 1; "
                "  if($items){ $encontrado = $items } "
                "} "
                "if($encontrado){ "
                "  if($encontrado.PSIsContainer){ Write-Output ('ATLAS_ENCONTRADO|DIR|0|' + $encontrado.FullName) } "
                "  else { Write-Output ('ATLAS_ENCONTRADO|FILE|' + $encontrado.Length + '|' + $encontrado.FullName) } "
                "}"
            )
        else:
            rutas_escapadas = " ".join(canal._sh_quote(c) for c in candidatas)
            ws_q = canal._sh_quote(raiz_busqueda)
            base_q = canal._sh_quote(base_nombre)
            guion = (
                f"for p in {rutas_escapadas}; do "
                "  if [ -d \"$p\" ]; then echo \"ATLAS_ENCONTRADO|DIR|0|$p\"; exit 0; "
                "  elif [ -f \"$p\" ]; then "
                "    tam=$(stat -c%s \"$p\" 2>/dev/null || wc -c < \"$p\"); "
                "    echo \"ATLAS_ENCONTRADO|FILE|$tam|$p\"; exit 0; "
                "  fi; "
                "done; "
                f"if [ -n {base_q} ]; then "
                f"  h=$(find {ws_q} -maxdepth 3 -name {base_q} 2>/dev/null | head -n 1); "
                "  if [ -n \"$h\" ]; then "
                "    if [ -d \"$h\" ]; then echo \"ATLAS_ENCONTRADO|DIR|0|$h\"; "
                "    else tam=$(stat -c%s \"$h\" 2>/dev/null || wc -c < \"$h\"); echo \"ATLAS_ENCONTRADO|FILE|$tam|$h\"; fi; "
                "  fi; "
                "fi"
            )

        try:
            res = await canal._cmd(nodo.node_id, guion, 20.0)
            salida = str(res.get("stdout") or "")
            m = re.search(r"ATLAS_ENCONTRADO\|(DIR|FILE)\|(\d+)\|(.*)", salida)
            if not m:
                return None
            tipo, tamano_str, ruta_remota = m.group(1), m.group(2), m.group(3).strip()
            tamano = int(tamano_str)

            if tipo == "DIR":
                return await self.proyecto_en_la_pc(
                    nodo.node_id, ruta_remota,
                    nombre_de_proyecto(nombre or ruta_remota), contar=contar
                )
            else:
                nom_vis = os.path.basename(str(nombre or ruta_remota).replace("\\", "/")).strip() or "fichero"
                # Nombre visible con la extensión del fichero: sin ella no abre con doble clic.
                ext = os.path.splitext(ruta_remota.replace("\\", "/"))[1]
                if ext and not nom_vis.lower().endswith(ext.lower()):
                    nom_vis += ext
                if solo_traer:
                    # Traído sin entregar: quien llama decide si va suelto o en un zip.
                    local = await self._traer_de_la_pc(nodo.node_id, ruta_remota, tamano, nom_vis)
                    return ({"ok": True, "local": local, "nombre_visible": nom_vis} if local
                            else {"ok": False, "error": "no llegó"})
                return await self.fichero_en_la_pc(
                    nodo.node_id, ruta_remota, tamano,
                    nombre_visible=nom_vis, contar=contar
                )
        except Exception as e:
            logger.exception("Error buscando archivo en la PC")
            return None

    # Reparto

    async def _repartir(self, ruta_local: str, nombre_visible: str, caption: str,
                        donde_esta_si_no_cabe: str = "", contar: bool = True) -> Dict[str, Any]:
        """Reparte un fichero ya en el servidor: adjunto por WhatsApp si cabe y siempre con enlace
        de descarga en el chat.

        `contar=False`: no avisa a Atlas; quien llama junta varios en uno (`ficheros`).
        """
        if self.para_un_contacto:
            return await self._al_contacto(ruta_local, nombre_visible)
        ruta_servida = self._dejar_en_entregas(ruta_local)
        tamano = os.path.getsize(ruta_servida)
        resultado: Dict[str, Any] = {"ok": True, "ruta": ruta_servida, "whatsapp": False, "enlace": ""}
        # Los fallos van como notas dentro del único aviso a Atlas, no como avisos
        # aparte: así Atlas responde una sola vez por la entrega.
        notas: List[str] = []

        if self.por_whatsapp:
            # Espera antes de mandar el adjunto: el texto de Atlas debe haber salido ya por
            # WhatsApp.
            await asyncio.sleep(1.2)
            # Si ese mensaje va como nota de voz, tarda varios segundos: se espera a que
            # salga, con tope. Lo fija `ConversationalLoop._entrega_al_fondo`.
            esperar = getattr(self, "espera_al_mensaje", None)
            if esperar is not None:
                try:
                    await esperar()
                except Exception:
                    pass            # el orden es un detalle; que el fichero salga, no
            if tamano > TOPE_WHATSAPP_BYTES:

                donde = f"; lo tiene entero en su PC, en {donde_esta_si_no_cabe}" if donde_esta_si_no_cabe else ""
                notas.append(f"no cupo por WhatsApp ({_kb(tamano)}, el tope es {TOPE_WHATSAPP_BYTES // (1024 * 1024)} MB); "
                             f"queda solo el enlace del chat{donde}")
                self.avisar(notas[-1])
            else:
                # Sin pie de foto: Atlas dice al usuario qué es el adjunto en el evento; un texto
                # del sistema sería genérico.
                try:
                    # Se envía con el nombre visible: el de disco lleva un prefijo único.
                    try:
                        ok: EnvioWhatsApp = await self.bridge.send_file(
                            self.chat_id, ruta_servida, caption="",
                            filename=PATRON_PREFIJO_ENTREGA.sub("", os.path.basename(ruta_servida)))
                    except TypeError:       # un puente que no acepta `filename`
                        ok = await self.bridge.send_file(self.chat_id, ruta_servida, caption="")
                except Exception as e:
                    ok = False
                    self.avisar(f"WhatsApp no aceptó el envío: {e}")
                resultado["whatsapp"] = ok
                if ok is False:
                    notas.append("WhatsApp no aceptó el envío; queda solo el enlace del chat")
                elif ok is None:
                    self.avisar("El fichero salió pero el motor no acusó a tiempo; no se reintenta.")

        enlace = f"/api/entregas/descargar/{os.path.basename(ruta_servida)}"
        try:
            from core.web_server import _crear_ticket_descarga
            enlace += f"?ticket={_crear_ticket_descarga(os.path.basename(ruta_servida))}"
        except Exception as e:
            self.avisar(f"No se pudo emitir el ticket de descarga: {e}")
        resultado["enlace"] = enlace
        # La tarjeta del panel solo muestra el fichero: nombre, enlace y tamaño.
        # Lo que haya que decir lo dice Atlas en su mensaje.
        self._al_chat(tarjeta_de_entrega(nombre_visible, enlace, ruta_servida, tamano))
        self.avisar(f"Entregado «{nombre_visible}» ({_kb(tamano)}): whatsapp={resultado['whatsapp']} enlace={enlace.split('?')[0]}")

        if not contar:
            resultado.update({"nombre_visible": nombre_visible, "tamano": tamano, "notas": notas,
                              "caption": caption})
            return resultado
        por = []
        if resultado["whatsapp"] is not False:
            por.append("adjunto en su WhatsApp")
        por.append("enlace de descarga debajo de tu mensaje en el chat del panel")
        hecho = f"«{nombre_visible}» ({_kb(tamano)}) ya está en manos del usuario: {' y '.join(por)}."
        # No se avisa si el último mensaje de Atlas ya cuenta el fichero (`ya_dicha`),
        # salvo con notas: ese mensaje prometía un adjunto que no llegó.
        ya_dicha = getattr(self, "ya_dicha", None)
        try:
            callada = not notas and ya_dicha is not None and bool(ya_dicha(hecho))
        except Exception:
            callada = False
        if callada:
            self.avisar(f"«{nombre_visible}»: el mensaje de Atlas ya la anunciaba; sin segundo aviso.")
            return resultado
        _contar_a_atlas(
            "entrega_hecha",
            "[EVENTO DEL SISTEMA: ENTREGA HECHA]\n"
            + hecho + "\n"
            + (f"Qué es: {caption}\n" if caption else "")
            + ("Notas: " + "; ".join(notas) + ".\n" if notas else "")
            + "Esto no lo escribió el usuario: es el sistema avisándote de que lo que prometiste ya llegó. "
              "Díselo en una frase natural —«listo, ahí lo tienes»— diciendo qué es, y según por dónde te "
              "habla: «te lo adjunto» por WhatsApp, «te dejo el enlace abajo» en el panel. Si hay notas, "
              "cuéntalas con naturalidad. Sin rutas, sin tamaños en bytes y sin enseñar el mecanismo.")
        return resultado

    async def _al_contacto(self, ruta_local: str, nombre_visible: str) -> Dict[str, Any]:
        """Envía el fichero a un tercero solo como adjunto; si pesa más de lo que admite el motor,
        se avisa al usuario.

        `ok` puede ser `None` (acuse perdido): el envío ya salió; repetirlo lo duplicaría.
        """
        if not (self.bridge and self.chat_id):
            self.ultimo_motivo = "WhatsApp no está conectado ahora mismo"
            return {"ok": False, "error": "sin whatsapp", "whatsapp": False}
        tamano = os.path.getsize(ruta_local)
        if tamano > TOPE_WHATSAPP_BYTES:
            self.ultimo_motivo = (f"«{nombre_visible}» pesa {_kb(tamano)} y por WhatsApp caben "
                                  f"{TOPE_WHATSAPP_BYTES // (1024 * 1024)} MB")
            self.avisar(self.ultimo_motivo)
            return {"ok": False, "error": "no cabe", "whatsapp": False}
        try:
            ok: EnvioWhatsApp = await self.bridge.send_file(
                self.chat_id, ruta_local, caption="", filename=nombre_visible)
        except Exception as e:
            ok = False
            self.avisar(f"WhatsApp no aceptó el envío: {e}")
        if ok is False:
            self.ultimo_motivo = f"WhatsApp no aceptó «{nombre_visible}»"
        self.avisar(f"Adjunto «{nombre_visible}» ({_kb(tamano)}) a un contacto: whatsapp={ok}")
        return {"ok": ok is not False, "ruta": ruta_local, "whatsapp": ok, "enlace": "",
                "nombre": nombre_visible}

    @staticmethod
    def _dejar_en_entregas(ruta: str) -> str:
        """Copia el fichero a `archivos/entregas/`, desde donde lo sirve el chat; si ya está, no se
        toca.
        """
        carpeta = carpeta_de_entregas()
        try:
            if os.path.commonpath([os.path.abspath(ruta), os.path.abspath(carpeta)]) == os.path.abspath(carpeta):
                return ruta
        except ValueError:
            pass
        destino = os.path.join(carpeta, nombre_unico_de_entrega(os.path.basename(ruta.replace("\\", "/"))))
        shutil.copy2(ruta, destino)
        return destino
