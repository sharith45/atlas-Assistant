# -*- coding: utf-8 -*-
"""Dónde corren Atlas y sus herramientas.

Una misión en la PC corre en Windows aunque Atlas esté en Linux: no usar `platform.system()`.
"""

from __future__ import annotations

import datetime
import json
import os
import platform
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional, Tuple

# Dónde corre este proceso. Se resuelve una vez, al arrancar: no cambia en caliente.
SISTEMA_ATLAS = platform.system()                  # "Windows" | "Linux" | "Darwin"
ES_WINDOWS_ATLAS = SISTEMA_ATLAS == "Windows"
ES_LINUX_ATLAS = SISTEMA_ATLAS == "Linux"


@dataclass(frozen=True)
class Entorno:
    """La máquina donde se ejecuta algo, con lo que hace falta para hablarle."""

    donde: str  # "vps" = Atlas; "pc" = la del usuario, vía Sentinel.
    sistema: str        # "Windows" | "Linux" | "Darwin"
    shell: str          # "powershell" | "bash"
    python_exe: str     # "python" | "python3"
    nodo: Any = None    # NodeSession cuando donde == "pc"
    motivo: str = ""    # por qué salió esto, para poder leerlo en un log

    @property
    def es_windows(self) -> bool:
        return self.sistema == "Windows"

    @property
    def es_remoto(self) -> bool:
        return self.donde == "pc" and self.nodo is not None

    def __str__(self) -> str:
        sitio = "la PC del usuario" if self.donde == "pc" else "el servidor donde corre Atlas"
        nombre = f" ({getattr(self.nodo, 'name', '')})" if self.es_remoto else ""
        return f"{self.sistema} en {sitio}{nombre}"


def _desde_sistema(sistema: str, donde: str, nodo=None, motivo: str = "") -> Entorno:
    es_win = "windows" in (sistema or "").lower()
    return Entorno(
        donde=donde,
        sistema="Windows" if es_win else ("Darwin" if "darwin" in (sistema or "").lower() else "Linux"),
        shell="powershell" if es_win else "bash",
        # En Windows el ejecutable es `python`; en Linux hay que usar `python3`, porque
        # `python` puede ser Python 2 o no existir.
        python_exe="python" if es_win else "python3",
        nodo=nodo,
        motivo=motivo,
    )


def entorno_de_atlas() -> Entorno:
    """La máquina donde corre este proceso. Lo que contesta `platform.system()`."""
    return _desde_sistema(SISTEMA_ATLAS, "vps", None, "es la máquina donde corre Atlas")


def _campo(nodo, nombre: str) -> str:
    """Lee un campo del nodo, sea NodeSession o dict del registro (`node_manager.listar_nodos()`).
    Leer ambos aquí evita dos comparaciones distintas del mismo dato.
    """
    if isinstance(nodo, dict):
        return str(nodo.get(nombre, "") or "")
    return str(getattr(nodo, nombre, "") or "")


def _sistema_del_nodo(nodo) -> str:
    """Devuelve el sistema que declaró el Sentinel (`os_info`, p. ej.
    «windows amd64 (go1.26.4)»). Si viene vacío se asume Windows.
    """
    crudo = _campo(nodo, "os_info").lower()
    if "linux" in crudo:
        return "Linux"
    if "darwin" in crudo or "mac" in crudo:
        return "Darwin"
    return "Windows"


def entorno_de_mision(target: Optional[str] = None, nodo: Any = None) -> Entorno:
    """Devuelve el entorno de la misión.

    Un `nodo` manda sobre `target`, conectado o no: cambiar a mitad de misión
    daría comandos al sistema equivocado. Sin nodo, "pc" o "local" dan la PC si está conectada.
    """
    if nodo is not None:
        return _desde_sistema(_sistema_del_nodo(nodo), "pc", nodo,
                              "la misión se despacha a la PC del usuario")

    destino = (target or "").strip().lower()
    if destino in ("pc", "local"):
        conectado = _nodo_conectado()
        if conectado is not None:
            return _desde_sistema(_sistema_del_nodo(conectado), "pc", conectado,
                                  "se pidió la PC y hay una conectada")
        return _desde_sistema(SISTEMA_ATLAS, "vps", None,
                              "se pidió la PC pero NO hay ninguna conectada")
    return _desde_sistema(SISTEMA_ATLAS, "vps", None,
                          "el trabajo se queda en la máquina de Atlas")


def _nodo_conectado():
    """El nodo del usuario, si hay uno en línea y vigente. None si no."""
    try:
        from os_agent.remote_dispatch import nodo_online
        return nodo_online()
    except Exception:
        return None


def pc_windows_disponible() -> bool:
    """Indica si hay una PC con Windows conectada por Sentinel.

    Para trabajos que solo tienen sentido en la máquina del usuario; la navegación gráfica usa
    `entorno_para_navegacion()`.
    """
    nodo = _nodo_conectado()
    return nodo is not None and _sistema_del_nodo(nodo) == "Windows"


# Navegación gráfica: el navegador se abre en la PC o aquí.

# Motivo mostrado si el Sentinel de la PC no sabe abrir el navegador remoto.
# La misma frase la da `browser/navegador_remoto.py`.
MOTIVO_EJECUTABLE_ANTERIOR = (
    "el ejecutable instalado en la PC es de una versión anterior y no sabe abrir "
    "el navegador; hay que generar uno nuevo con `ejecutable`"
)


def _es_esta_misma_maquina(nodo) -> bool:
    """Indica si el nodo es la máquina de Atlas; en ese caso el navegador se abre en local.

    Es la única definición: `browser/web_controller.py` la importa para no discrepar
    de `entorno_para_navegacion`.
    """
    # Compara nombres de máquina, no IPs: tras un proxy (Tailscale, Cloudflare, nginx)
    # todo llega desde loopback. El hostname lo envía el Sentinel.
    hostname = _campo(nodo, "hostname").strip().lower()
    if hostname:
        try:
            return hostname == socket.gethostname().strip().lower()
        except Exception:
            return False
    # Sin hostname (un ejecutable antiguo que no lo envía), la IP es la única pista
    # que queda, y solo entonces se acepta.
    ip = _campo(nodo, "ip").strip().lower()
    return ip in ("127.0.0.1", "::1", "localhost")


def _nodo_sabe_navegar(nodo, gestor=None) -> bool:
    """Indica si el Sentinel del nodo declaró `browser`.

    Pregunta a `node_manager.tiene_capacidad` y, si no, mira `capacidades`.
    Con objetos que no son `NodeSession`, responde False.
    """
    try:
        if gestor is None:
            from core.node_manager import node_manager
            gestor = node_manager
        preguntar = getattr(gestor, "tiene_capacidad", None)
        if callable(preguntar) and preguntar(nodo, "browser"):
            return True
    except Exception:
        pass
    return "browser" in (getattr(nodo, "capacidades", None) or [])


# Forma del identificador de un equipo: `node_` + 10 hex, como lo genera
# `node_manager.crear_token_nodo`.
_FORMA_ID_DE_EQUIPO = re.compile(r"^node_[0-9a-f]{10}$")


def _equipo_pedido(target: Any, nodo: Any) -> Any:
    """Devuelve el equipo pedido para navegar, o None si no se pidió o no existe.

    `nodo` acepta un NodeSession o su `node_id`; `target` también puede traer el `node_id`.
    """
    pedido = nodo
    if pedido is None and isinstance(target, str) and _FORMA_ID_DE_EQUIPO.match(target.strip()):
        pedido = target.strip()
    if pedido is None:
        return None
    if isinstance(pedido, str):
        try:
            from core.node_manager import node_manager
            return node_manager._nodos.get(pedido)
        except Exception:
            return None
    return pedido


def entorno_para_navegacion(target: Optional[str] = None, nodo: Any = None) -> Tuple[Entorno, str]:
    """Devuelve el entorno para la navegación gráfica y su motivo.

    A diferencia de `entorno_de_mision`, pide que el nodo declare `browser`.
    "vps": Atlas. "pc" o None: la PC si navega y está conectada; si no, Atlas.
    """
    pedido = _equipo_pedido(target, nodo)
    destino = "" if pedido is not None else (target or "").strip().lower()
    if destino in ("vps", "cloud", "servidor"):
        motivo = "lo pediste en el servidor"
        return _desde_sistema(SISTEMA_ATLAS, "vps", None, motivo), motivo

    if pedido is not None:
        vivo = bool(getattr(pedido, "online", False)) and not bool(getattr(pedido, "esta_expirado", False))
        nombre = getattr(pedido, "nombre_visible", "") or _campo(pedido, "name") or "ese equipo"
        if not vivo:
            motivo = f"«{nombre}» no está conectado"
            return _desde_sistema(SISTEMA_ATLAS, "vps", None, motivo), motivo
        nodo = pedido
    else:
        nodo = _nodo_conectado()
    if nodo is None:
        # Con destino "pc" el usuario la pidió, y el motivo se le contesta a él. Sin
        # destino es solo una explicación de una decisión automática.
        motivo = "tu PC no está conectada" if destino in ("pc", "local") else "no hay PC conectada"
        return _desde_sistema(SISTEMA_ATLAS, "vps", None, motivo), motivo

    # Primero la máquina, luego la capacidad: si Atlas corre en la propia PC, da igual
    # que el ejecutable sea viejo.
    if _es_esta_misma_maquina(nodo):
        motivo = "Atlas corre en tu propia PC: el navegador ya se abre aquí"
        return _desde_sistema(SISTEMA_ATLAS, "vps", None, motivo), motivo
    if not _nodo_sabe_navegar(nodo):
        motivo = MOTIVO_EJECUTABLE_ANTERIOR
        return _desde_sistema(SISTEMA_ATLAS, "vps", None, motivo), motivo

    if pedido is not None:
        motivo = (f"lo pediste en «{getattr(nodo, 'nombre_visible', '') or _campo(nodo, 'name')}», "
                  "que está conectado y su ejecutable sabe abrir el navegador")
    else:
        motivo = "tu PC está conectada y su ejecutable sabe abrir el navegador"
    return _desde_sistema(_sistema_del_nodo(nodo), "pc", nodo, motivo), motivo


# Atlas y la PC del usuario son dos máquinas distintas.
# Estas frases van a los dos prompts; se escriben una vez para que no discrepen.


def nombre_de_esta_maquina() -> str:
    """El nombre de red de la máquina donde corre este proceso."""
    try:
        return socket.gethostname().strip() or "?"
    except Exception:
        return "?"


def _dispositivos_registrados() -> list:
    """Los dispositivos del registro, estén conectados o no."""
    try:
        from core.node_manager import node_manager
        return list(node_manager.listar_nodos() or [])
    except Exception:
        return []


def _es_esta_maquina_la_del_usuario() -> bool:
    """Indica si la máquina de Atlas es la PC vinculada del usuario.

    Sin Sentinel conectado mira el registro, solo las entradas con nombre de máquina:
    la IP por defecto ("127.0.0.1") no sirve.
    """
    nodo = _nodo_conectado()
    if nodo is not None and _es_esta_misma_maquina(nodo):
        return True
    return any(_registrado_es_esta_maquina(d) for d in _dispositivos_registrados())


def _registrado_es_esta_maquina(registrado) -> bool:
    """Indica si una entrada del registro es esta máquina, comparando nombres.

    Compara `hostname` y `name`; las entradas antiguas solo tienen `name`.
    No se usa la IP: las nuevas nacen con «127.0.0.1».
    """
    try:
        mio = socket.gethostname().strip().lower()
    except Exception:
        return False
    if not mio:
        return False
    return mio in (_campo(registrado, "hostname").strip().lower(),
                   _campo(registrado, "name").strip().lower())


def _nombre_de_equipo(d) -> str:
    """Como lo llama el usuario: su apodo si lo tiene, y si no el nombre."""
    return _campo(d, "apodo") or _campo(d, "name") or "?"


def _lista_de_equipos_del_usuario() -> str:
    nombres = [f"'{_nombre_de_equipo(d)}'" for d in _dispositivos_registrados()]
    return ", ".join(nombres)


def equipo_de_atlas() -> str:
    """En qué equipo corre Atlas, dicho para que se lea en un prompt."""
    atlas = entorno_de_atlas()
    yo = f"'{nombre_de_esta_maquina()}', {atlas.sistema}"
    if _es_esta_maquina_la_del_usuario():
        return f"la PC del propio usuario ({yo}): aquí tú y él compartís equipo"
    otros = _lista_de_equipos_del_usuario()
    if otros:
        return f"el servidor donde vives ({yo}), que NO es la PC del usuario ({otros})"
    return (f"la máquina donde vives ({yo}); el usuario no tiene ninguna PC "
            f"vinculada todavía")


def equipo_del_usuario() -> str:
    """Describe la PC principal vinculada por el usuario y si está en línea.

    Puede haber varias; el detalle de cada una lo da el bloque de dispositivos. Sale del mismo
    registro.
    """
    nodo = _nodo_conectado()
    registrados = _dispositivos_registrados()
    en_linea = [d for d in registrados if d.get("online")] if registrados else []
    varios = len(registrados) > 1
    if nodo is not None:
        nombre = _nombre_de_equipo(nodo)
        principal = "su PC principal, " if varios else ""
        if _es_esta_misma_maquina(nodo):
            linea = f"{principal}'{nombre}' ({_sistema_del_nodo(nodo)}), que es esta misma máquina"
        else:
            linea = f"{principal}'{nombre}' ({_sistema_del_nodo(nodo)}), conectada por su ejecutable"
        if varios:
            linea += (f"; tiene {len(registrados)} equipos vinculados, {len(en_linea)} en línea "
                      f"(cada uno, en Dispositivos y PCs conectadas)")
        return linea
    otros = _lista_de_equipos_del_usuario()
    if otros and en_linea:
        principal = next((d for d in registrados if d.get("principal") or d.get("es_activo")), None)
        de_la_principal = (f"su PC principal, '{_nombre_de_equipo(principal)}', está desconectada"
                           if principal is not None else "no tiene PC principal elegida")
        return (f"{de_la_principal}; en línea: "
                + ", ".join(f"'{_nombre_de_equipo(d)}'" for d in en_linea))
    if otros:
        return f"{otros} — ninguna conectada en este momento"
    return "ninguna PC suya vinculada todavía"


def equipo_de_la_mision(remoto: bool, nodo: Any = None) -> str:
    """De quién es la máquina donde corren las herramientas de la misión."""
    if remoto and nodo is not None:
        nombre = _nombre_de_equipo(nodo)
        return (f"la PC del usuario ('{nombre}'), a la que Atlas llega por el ejecutable "
                f"Sentinel. Atlas NO vive aquí: su servidor es otra máquina, y lo que "
                f"instales o borres aquí no le pasa a él")
    return "esta misma máquina — " + equipo_de_atlas()


def resumen_para_prompt() -> str:
    """Devuelve los dos equipos, el de Atlas y el del usuario, para el prompt conversacional."""
    return ("- **En qué equipo te estás ejecutando**: " + equipo_de_atlas() + "\n"
            "- **El equipo del usuario**: " + equipo_del_usuario())


def resumen_al_arrancar() -> str:
    """Devuelve una línea con los equipos para el log de arranque."""
    atlas = entorno_de_atlas()
    partes = [f"Atlas corre en {nombre_de_esta_maquina()} — {atlas.sistema} "
              f"({platform.release()}), Python {sys.version.split()[0]}, shell {atlas.shell}"]
    nodo = _nodo_conectado()
    if nodo is not None:
        partes.append(f"PC del usuario conectada: {getattr(nodo, 'name', '?')} "
                      f"({_sistema_del_nodo(nodo)}) — el Agente OS puede ejecutar allí")
    else:
        partes.append("sin PC conectada — el Agente OS ejecuta en esta misma máquina")
    return " | ".join(partes)


# Orden de fuentes: reloj de la PC, zona de la PC conectada, zona guardada (una medición),
# `ZONA_HORARIA_USUARIO` del .env y, si nada sirve, UTC.

_DIAS_SEMANA = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")

# Una hora: abrir `powershell.exe` en la máquina del usuario no se hace por turno.
# Un cambio de zona entra en la conversación siguiente.
_VIGENCIA_ZONA = 3600.0

# Espera mínima entre intentos cuando la sonda falla. Sin ella, una PC que
# responde mal recibiría una llamada por turno.
_ESPERA_TRAS_FALLO = 300.0

# Tiempo durante el que se sigue contando que el usuario cambió de zona horaria.
# Pasado ese plazo ya no es una novedad.
_AVISO_DE_MUDANZA = 48 * 3600.0

# Sin IANA, `zoneinfo` no conoce el horario de verano.
# `ConvertWindowsIdToIanaId` no existe en PowerShell 5.1: el campo queda vacío.
_SONDA_ZONA_WINDOWS = (
    "$z=Get-TimeZone; $o=[System.DateTimeOffset]::Now; $i=''; "
    "try{$i=[System.TimeZoneInfo]::ConvertWindowsIdToIanaId($z.Id)}catch{}; "
    "Write-Output ('ATLASTZ|'+$z.Id+'|'+$i+'|'+[int]$o.Offset.TotalMinutes)"
)

# Sonda de un Sentinel que no es Windows. `date +%z` da «-0500» y PowerShell «-300»;
# ambos se aceptan (`_minutos_de_desfase`).
_SONDA_ZONA_UNIX = (
    'z=""; [ -f /etc/timezone ] && z=$(cat /etc/timezone); '
    '[ -z "$z" ] && [ -L /etc/localtime ] && z=$(readlink /etc/localtime | sed "s#.*zoneinfo/##"); '
    'echo "ATLASTZ|$(date +%Z)|$z|$(date +%z)"'
)

# Lo que llega de la PC acaba en un prompt: se recorta y se filtra a nombres de zona.
_FORMA_NOMBRE_ZONA = re.compile(r"[A-Za-z0-9 /_+:.-]{1,64}")

_zona_en_memoria: Optional[dict] = None     # lo leído del disco, una sola vez
_zona_leida_del_disco = False
_ultimo_intento_zona = 0.0
_preguntando_zona = False
_candado_zona = threading.Lock()


@dataclass(frozen=True)
class ZonaDelUsuario:
    """Zona horaria del usuario y de dónde salió (`origen`).

    Atlas debe poder decir la fuente: no es lo mismo la hora actual que la última conocida.
    """

    tz: Any = None            # tzinfo con el que convertir; None = no se sabe
    nombre: str = ""          # "America/Bogota", "SA Pacific Standard Time"…
    origen: str = "desconocida"   # esta_maquina | pc | recordada | env | desconocida
    desde: float = 0.0        # cuándo se supo (epoch); 0 si no aplica
    anterior: str = ""        # la zona de antes, si acaba de cambiar


def _fichero_de_zona() -> str:
    from core.paths import dato
    return dato("zona_horaria.json")


def _texto_de_zona(valor: Any) -> str:
    """Un nombre de zona, o "" si lo que llegó no lo parece."""
    if not isinstance(valor, str):
        return ""
    limpio = valor.strip()
    return limpio if _FORMA_NOMBRE_ZONA.fullmatch(limpio) else ""


def _minutos_de_desfase(crudo: Any) -> Optional[int]:
    """Desfase respecto a UTC, en minutos ("-300") o en horas y minutos pegados ("-0500").
    Cuatro dígitos son siempre horas y minutos: ningún huso pasa de ±840 minutos.
    """
    if isinstance(crudo, (int, float)) and not isinstance(crudo, bool):
        return int(crudo)
    texto = str(crudo or "").strip()
    if not texto:
        return None
    signo = -1 if texto[0] == "-" else 1
    digitos = texto.lstrip("+-")
    if not digitos.isdigit():
        return None
    if len(digitos) == 4:
        return signo * (int(digitos[:2]) * 60 + int(digitos[2:]))
    return signo * int(digitos)


def _tz_desde(iana: str, desfase_min: Optional[int], nombre: str) -> Optional[Any]:
    """Zona con la que convertir. Se prefiere el nombre IANA, que conoce el horario de verano;
    el desfase fijo es solo respaldo y no sigue los cambios de hora.
    """
    if iana:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(iana)
        except Exception:
            # Sin base de datos de husos o con un nombre que no existe, se usa el desfase fijo si
            # lo hay.
            pass
    if desfase_min is None:
        return None
    try:
        return datetime.timezone(datetime.timedelta(minutes=int(desfase_min)),
                                 nombre or iana or "")
    except Exception:
        return None


def _zona_recordada() -> dict:
    """Lo último que se supo, leído del disco una sola vez por arranque."""
    global _zona_en_memoria, _zona_leida_del_disco
    if _zona_leida_del_disco:
        return _zona_en_memoria or {}
    _zona_leida_del_disco = True
    try:
        with open(_fichero_de_zona(), "r", encoding="utf-8") as f:
            datos = json.load(f)
        if isinstance(datos, dict):
            _zona_en_memoria = datos
    except Exception:
        _zona_en_memoria = None
    return _zona_en_memoria or {}


def _guardar_zona(lectura: dict, equipo: str) -> None:
    """Guarda la zona en disco, para el próximo arranque y para cuando la PC no esté.
    Si cambió, la anterior queda en `anterior`.
    """
    global _zona_en_memoria, _zona_leida_del_disco
    previa = _zona_recordada()
    nueva = {
        "iana": lectura.get("iana", ""),
        "nombre": lectura.get("nombre", ""),
        "desfase_min": lectura.get("desfase_min"),
        "equipo": equipo,
        "cuando": time.time(),
    }
    cambio = (previa.get("iana", ""), previa.get("desfase_min")) != (nueva["iana"], nueva["desfase_min"])
    if previa and cambio:
        nueva["anterior"] = {
            "nombre": previa.get("iana") or previa.get("nombre") or "",
            "desfase_min": previa.get("desfase_min"),
            "hasta": time.time(),
        }
    elif previa.get("anterior"):
        nueva["anterior"] = previa["anterior"]     # sigue siendo noticia un rato
    _zona_en_memoria = nueva
    _zona_leida_del_disco = True
    try:
        with open(_fichero_de_zona(), "w", encoding="utf-8") as f:
            json.dump(nueva, f, ensure_ascii=False, indent=2)
    except Exception:
        # Si no se puede escribir en disco, la zona se pierde al reiniciar, pero sigue en memoria.
        pass


def _leer_sonda(salida: str) -> Optional[dict]:
    """Lee la línea `ATLASTZ|…` de la salida de la PC. Devuelve None si no viene o no se entiende;
    quien llama conserva lo que ya sabía.
    """
    for linea in (salida or "").splitlines():
        linea = linea.strip()
        if not linea.startswith("ATLASTZ|"):
            continue
        partes = (linea.split("|") + ["", "", ""])[:4]
        nombre = _texto_de_zona(partes[1])
        iana = _texto_de_zona(partes[2])
        if "/" not in iana:
            # Un nombre IANA siempre lleva barra ("America/Bogota"). Sin ella (p. ej. "CEST") no
            # sirve para convertir.
            iana = ""
        minutos = _minutos_de_desfase(partes[3])
        if minutos is None or not (-840 <= minutos <= 840):
            return None
        return {"nombre": nombre, "iana": iana, "desfase_min": minutos}
    return None


def _preguntar_zona_a_la_pc(nodo) -> None:
    """Pregunta la zona a la PC por el túnel y la recuerda.
    Corre en un hilo aparte: la consulta puede tardar y no debe bloquear el turno.
    """
    global _preguntando_zona, _ultimo_intento_zona
    try:
        from core.node_manager import node_manager
        sonda = _SONDA_ZONA_WINDOWS if _sistema_del_nodo(nodo) == "Windows" else _SONDA_ZONA_UNIX
        res = node_manager.despachar_llamada_remota_sync(
            "cmd_exec", {"command": sonda, "workdir": "", "timeout": 15},
            timeout=20, node_id=getattr(nodo, "node_id", None))
        lectura = _leer_sonda(str(res.get("stdout") or "")) if isinstance(res, dict) else None
        if lectura:
            _guardar_zona(lectura, _campo(nodo, "name"))
    except Exception:
        # Si la consulta falla (PC desconectada, .exe viejo, shell con error), se conserva la zona
        # conocida y se reintenta más tarde.
        pass
    finally:
        with _candado_zona:
            _preguntando_zona = False
            _ultimo_intento_zona = time.time()


def _quizas_preguntar_la_zona(nodo) -> None:
    """Lanza la consulta solo si la PC cambió o la zona guardada es vieja. Admite un intento a la
    vez.
    """
    global _preguntando_zona
    guardada = _zona_recordada()
    mismo_equipo = bool(guardada) and guardada.get("equipo") == _campo(nodo, "name")
    fresca = mismo_equipo and (time.time() - float(guardada.get("cuando") or 0)) < _VIGENCIA_ZONA
    if fresca:
        return
    with _candado_zona:
        if _preguntando_zona or (time.time() - _ultimo_intento_zona) < _ESPERA_TRAS_FALLO:
            return
        _preguntando_zona = True
    threading.Thread(target=_preguntar_zona_a_la_pc, args=(nodo,),
                     name="atlas-zona-horaria", daemon=True).start()


def _zona_del_env() -> Optional[ZonaDelUsuario]:
    """Lee `ZONA_HORARIA_USUARIO` del .env: un nombre IANA ("America/Bogota") o un desfase fijo
    ("-05:00"). Se usa si no hay PC vinculada.
    """
    crudo = _texto_de_zona(os.environ.get("ZONA_HORARIA_USUARIO", ""))
    if not crudo:
        return None
    if "/" in crudo:
        tz = _tz_desde(crudo, None, crudo)
        return ZonaDelUsuario(tz, crudo, "env") if tz is not None else None
    minutos = _minutos_de_desfase(crudo.replace(":", ""))
    tz = _tz_desde("", minutos, crudo) if minutos is not None else None
    return ZonaDelUsuario(tz, crudo, "env") if tz is not None else None


def zona_del_usuario() -> ZonaDelUsuario:
    """Devuelve la zona horaria del usuario (`ZonaDelUsuario`), según el orden de fuentes."""
    try:
        if _es_esta_maquina_la_del_usuario():
            local = datetime.datetime.now().astimezone()
            return ZonaDelUsuario(local.tzinfo, local.tzname() or "", "esta_maquina")
    except Exception:
        pass

    nodo = _nodo_conectado()
    if nodo is not None:
        _quizas_preguntar_la_zona(nodo)

    guardada = _zona_recordada()
    tz = _tz_desde(guardada.get("iana", ""), guardada.get("desfase_min"),
                   guardada.get("nombre", "")) if guardada else None
    if tz is not None:
        cuando = float(guardada.get("cuando") or 0)
        conectada = nodo is not None and guardada.get("equipo") == _campo(nodo, "name")
        origen = "pc" if (conectada and (time.time() - cuando) < _VIGENCIA_ZONA * 6) else "recordada"
        anterior = guardada.get("anterior") or {}
        reciente = (time.time() - float(anterior.get("hasta") or 0)) < _AVISO_DE_MUDANZA
        return ZonaDelUsuario(
            tz,
            guardada.get("iana") or guardada.get("nombre") or "",
            origen,
            cuando,
            (anterior.get("nombre") or "") if (anterior and reciente) else "",
        )

    del_env = _zona_del_env()
    if del_env is not None:
        return del_env
    return ZonaDelUsuario()


def _ahora_en(zona: ZonaDelUsuario) -> "datetime.datetime":
    ahora = datetime.datetime.now(datetime.timezone.utc)
    return ahora.astimezone(zona.tz) if zona.tz is not None else ahora


def ahora_del_usuario() -> "datetime.datetime":
    """Instante actual en la zona del usuario; sin zona conocida, UTC, nunca la del servidor."""
    return _ahora_en(zona_del_usuario())


def en_hora_del_usuario(ts: float) -> "datetime.datetime":
    """Convierte un epoch a la hora del usuario, para los sellos del historial de WhatsApp.

    En disco solo hay `ts` en segundos desde 1970: cambiar la zona no altera
    los sellos guardados.
    """
    momento = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc)
    zona = zona_del_usuario()
    return momento.astimezone(zona.tz) if zona.tz is not None else momento


def fecha_y_hora_del_usuario() -> str:
    """Fecha y hora del usuario como "Día, AAAA-MM-DD HH:MM:SS".

    Sin zona a propósito: el prompt de contactos también lo lee. `modulos/whatsapp/llamadas.py`
    recorta los tres últimos caracteres.
    """
    ahora = _ahora_en(zona_del_usuario())
    return f"{_DIAS_SEMANA[ahora.weekday()]}, {ahora:%Y-%m-%d %H:%M:%S}"


def _desfase_legible(momento: "datetime.datetime") -> str:
    desfase = momento.utcoffset()
    if desfase is None:
        return "UTC"
    total = int(desfase.total_seconds() // 60)
    if total == 0:
        return "UTC"
    horas, minutos = divmod(abs(total), 60)
    return f"UTC{'+' if total > 0 else '-'}{horas}" + (f":{minutos:02d}" if minutos else "")


def fecha_y_hora_para_prompt() -> str:
    """Fecha y hora del usuario para el prompt.
    Si la zona no se conoce, lo dice en vez de usar la del servidor.
    """
    zona = zona_del_usuario()
    ahora = _ahora_en(zona)
    reloj = f"{_DIAS_SEMANA[ahora.weekday()]}, {ahora:%Y-%m-%d %H:%M:%S}"

    if zona.origen == "desconocida":
        return (f"{reloj} UTC — **es la hora del SERVIDOR donde te ejecutas, no la de tu "
                f"usuario**: no sabes en qué huso horario está. Puede que ahí sea otra hora "
                f"y hasta otro día. No se la digas como si fuera la suya ni comentes si es "
                f"pronto o tarde; si hace falta saberlo, pídele que encienda su ejecutable "
                f"en la PC y así podrás leer su zona horaria.")

    lugar = f" ({zona.nombre}, {_desfase_legible(ahora)})" if zona.nombre else f" ({_desfase_legible(ahora)})"
    if zona.origen == "esta_maquina":
        detalle = " — su hora: Atlas corre en su propia PC"
    elif zona.origen == "pc":
        detalle = " — su hora, leída de su PC, que está conectada ahora"
    elif zona.origen == "env":
        detalle = " — su hora, según la zona configurada en Atlas"
    else:
        desde = datetime.datetime.fromtimestamp(zona.desde or 0, datetime.timezone.utc)
        detalle = (f" — su hora según la última zona que reportó su PC ({desde:%d/%m}). "
                   f"Si viajó desde entonces sin conectarla, no lo sabes: si la hora parece "
                   f"no cuadrarle, pídele que la encienda antes que insistir")
    aviso = ""
    if zona.anterior:
        aviso = (f". Ojo: antes estaba en {zona.anterior} y ahora no — cambió de huso "
                 f"hace poco, o sea que se movió")
    return reloj + lugar + detalle + aviso


# Nombres de los meses en español. No se usa `strftime("%B")`, que depende del `locale` de la
# máquina.
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def fecha_de_hoy_para_prompt() -> str:
    """Día de hoy, con el día de la semana y el mes escritos,
    y como `AAAA-MM-DD`. Sirve para resolver «ayer».

    Sin zona conocida lo indica: la fecha del servidor puede ir un día por delante.
    """
    zona = zona_del_usuario()
    hoy = _ahora_en(zona)
    escrita = (f"{_DIAS_SEMANA[hoy.weekday()].lower()} {hoy.day} de "
               f"{_MESES[hoy.month - 1]} de {hoy.year} ({hoy:%Y-%m-%d})")
    if zona.origen == "desconocida":
        return (f"{escrita} — pero es la fecha del SERVIDOR: no sabes en qué huso está tu "
                f"usuario, así que para él puede ser el día de antes o el de después.")
    return f"{escrita}, en la hora de tu usuario."
