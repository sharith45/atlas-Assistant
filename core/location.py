"""Ubicación real del usuario, vía el servicio de ubicación de Windows (no por IP).

Nunca da por actual una posición antigua. No va a ningún log.
"""
import asyncio
import json
import sys
import time
import urllib.parse
import urllib.request
from typing import Dict, Optional, Tuple

try:
    from winsdk.windows.devices.geolocation import Geolocator, GeolocationAccessStatus
    _WINSDK_OK = sys.platform == "win32"
except ImportError:
    _WINSDK_OK = False

# `ts`: cuándo se resolvió la última posición buena.
# `ts_intento`: cuándo se preguntó, bien o mal.
# `motivo_fallo`: por qué falló; "" si salió bien.
_cache: Dict = {"lat": None, "lon": None, "accuracy": None, "lugar": None, "ts": 0.0,
                "ts_intento": 0.0, "motivo_fallo": ""}

# Guardado en disco para que el primer turno tras arrancar ya tenga ubicación.
# Se refresca en segundo plano. Archivo local, excluido de git.
from core.paths import dato
_CACHE_PATH = dato("ubicacion.json")

# Antigüedad máxima, en segundos (900), para dar una lectura por actual.
# Cero consultaría en cada turno; sin límite, una lectura vieja sería actual.
_FRESCA_S = 15 * 60

# Espera mínima, en segundos, entre consultas a la PC, salga bien o mal.
# Sin ella cada turno consultaría; `_FRESCA_S` no sirve tras un fallo.
_ESPERA_TRAS_INTENTO_S = 120

# Evita lanzar otra comprobación mientras la anterior sigue en el túnel; el turno no la espera.
_refrescando = False


def _cargar_cache_disco():
    try:
        with open(_CACHE_PATH, "r", encoding="utf-8") as f:
            datos = json.load(f)
        if not isinstance(datos, dict):
            return
        # Se carga aunque no haya `lugar`: así no se consulta la PC justo tras reiniciar.
        # Solo se aceptan las claves conocidas de `_cache`.
        _cache.update({k: v for k, v in datos.items() if k in _cache})
    except Exception:
        pass


def _guardar_cache_disco():
    try:
        with open(_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


_cargar_cache_disco()

# Geocodificación inversa con OpenStreetMap (Nominatim), gratuita y sin clave.
# Su política de uso exige identificar la aplicación en el User-Agent.
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
_USER_AGENT = "AtlasAssistant/1.0 (asistente personal, uso no comercial)"

# Respuesta cuando no hay fuente de posición: Atlas lo dice y no usa un lugar de la caché.
_SIN_FUENTE = ("su PC no está conectada, y sin ella no hay forma de comprobar dónde está: "
               "pídele que abra el ejecutable de Atlas en su PC y lo compruebas")


def _nombre_lugar_sync(lat: float, lon: float) -> Optional[str]:
    params = urllib.parse.urlencode({
        "lat": lat, "lon": lon, "format": "json", "accept-language": "es", "zoom": 14,
    })
    req = urllib.request.Request(f"{_NOMINATIM_URL}?{params}", headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            datos = json.loads(resp.read().decode("utf-8")).get("address", {})
    except Exception:
        return None

    # El nivel administrativo con que OSM nombra un sitio depende del país y del tamaño
    # de la población; por eso se prueban varios campos.
    ciudad = next(
        (datos[c] for c in ("city", "town", "village", "municipality", "county") if datos.get(c)),
        None,
    )
    partes = [p for p in (ciudad, datos.get("state"), datos.get("country")) if p]
    return ", ".join(partes) or None


async def get_place_name(lat: float, lon: float) -> Optional[str]:
    """Nombre legible del sitio ("Sincelejo, Sucre, Colombia") a partir de coordenadas."""
    return await asyncio.to_thread(_nombre_lugar_sync, lat, lon)


def fuente_disponible() -> Tuple[bool, str]:
    """Devuelve "local" si Atlas corre en el Windows del usuario, o "pc" si corre en el servidor y
    la PC está en el Sentinel.

    Sin ninguna, no se resuelve: nunca se inventa ni se da por actual una antigua.
    """
    if _WINSDK_OK:
        return True, "local"
    try:
        # Import diferido: `core.entorno` arrastra el gestor de nodos y el servidor web.
        # Importarlo arriba haría de este módulo un nudo de dependencias.
        from core.entorno import pc_windows_disponible
        if pc_windows_disponible():
            return True, "pc"
    except Exception:
        pass
    return False, ""


def edad_de_la_lectura() -> Optional[float]:
    """Segundos desde la última posición buena. None si nunca hubo ninguna, o si viene de una caché
    antigua sin fecha.
    """
    try:
        ts = float(_cache.get("ts") or 0.0)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return max(0.0, time.time() - ts)


def _posicion_fresca() -> bool:
    """Si la posición guardada se resolvió hace tan poco que vale como de ahora."""
    seg = edad_de_la_lectura()
    return seg is not None and seg <= _FRESCA_S and _cache.get("lat") is not None


def _intento_reciente() -> bool:
    """Si ya se le preguntó a la PC hace tan poco que no toca volver a molestarla."""
    try:
        ts = float(_cache.get("ts_intento") or 0.0)
    except (TypeError, ValueError):
        return False
    return ts > 0 and (time.time() - ts) < _ESPERA_TRAS_INTENTO_S


def hace_falta_refrescar() -> bool:
    """Indica si conviene lanzar una comprobación de posición en segundo plano.

    Se decide por la antigüedad de lo guardado y el último intento.
    Un intento fallido también cuenta: no se repite en cada turno.
    """
    if _refrescando or _posicion_fresca() or _intento_reciente():
        return False
    return fuente_disponible()[0]


def _edad_legible(seg: Optional[float]) -> str:
    """Expresa una antigüedad en lenguaje hablado. Sin fecha devuelve «no sabría precisar», nunca un
    número inventado.
    """
    if seg is None:
        return "hace un tiempo que no sabría precisar"
    if seg < 90 * 60:
        n = max(1, int(seg // 60))
        return f"hace {n} minuto" + ("s" if n != 1 else "")
    if seg < 36 * 3600:
        n = max(1, int(seg // 3600))
        return f"hace {n} hora" + ("s" if n != 1 else "")
    n = max(1, int(seg // 86400))
    return f"hace {n} día" + ("s" if n != 1 else "")


async def _posicion_local() -> Tuple[Optional[Tuple[float, float, Optional[float]]], str]:
    """El servicio de ubicación de Windows, llamado desde este mismo proceso."""
    try:
        access = await Geolocator.request_access_async()
        if access != GeolocationAccessStatus.ALLOWED:
            return None, ("Windows no da acceso a la ubicación en esta máquina: está desactivada "
                          "para las aplicaciones de escritorio, o se denegó el permiso del sistema")
        pos = await Geolocator().get_geoposition_async()
        coord = pos.coordinate
        return (coord.point.position.latitude, coord.point.position.longitude, coord.accuracy), ""
    except Exception:
        return None, "el servicio de ubicación de Windows no devolvió una posición"


# Sin comillas dobles: viajan mal por el túnel.
# InvariantCulture: en español ToString() usa coma.
# Esperar Ready, no fin de Initializing: hay NoData.
_GUION_POSICION_PS = "; ".join((
    "Add-Type -AssemblyName System.Device",
    "$w = New-Object System.Device.Location.GeoCoordinateWatcher",
    "$w.Start()",
    "$lim = (Get-Date).AddSeconds(20)",
    ("while ([string]$w.Status -ne 'Ready' -and [string]$w.Status -ne 'Disabled' "
     "-and (Get-Date) -lt $lim) { Start-Sleep -Milliseconds 300 }"),
    "$st = [string]$w.Status",
    "$pm = [string]$w.Permission",
    "$p = $w.Position.Location",
    "$w.Stop()",
    "$ci = [System.Globalization.CultureInfo]::InvariantCulture",
    ("if ($p -and -not $p.IsUnknown) "
     "{ 'ATLAS_POS ' + $p.Latitude.ToString($ci) + ' ' + $p.Longitude.ToString($ci) + ' ' "
     "+ $p.HorizontalAccuracy.ToString($ci) } "
     "else { 'ATLAS_NOPOS ' + $st + ' ' + $pm }"),
))

# Motivos por los que Windows no da posición: permisos o señal que no llega.
# No son avería de Atlas: tratarlos como tal lleva a usar un dato viejo.
_MOTIVOS_WINDOWS = {
    "denied": ("tiene desactivado el acceso a la ubicación para las aplicaciones de escritorio "
               "en Windows; puede encenderlo en Configuración > Privacidad > Ubicación"),
    "disabled": ("el servicio de ubicación de Windows está apagado en su PC; puede encenderlo en "
                 "Configuración > Privacidad > Ubicación"),
    # nodata: no fijó posición en la espera; se resuelve saliendo a una ventana.
    # initializing: el servicio no arrancó a tiempo; se resuelve esperando más.
    "nodata": "Windows no consiguió fijar su posición en este momento",
    "initializing": ("el servicio de ubicación de su PC todavía estaba arrancando cuando se "
                     "acabó la espera; en un momento debería poder verlo"),
}


def _motivo_de_windows(estado: str, permiso: str) -> str:
    if permiso.strip().lower() == "denied":
        return _MOTIVOS_WINDOWS["denied"]
    clave = estado.strip().lower()
    if clave in _MOTIVOS_WINDOWS:
        return _MOTIVOS_WINDOWS[clave]
    return "Windows no devolvió una posición en su PC"


def _leer_respuesta_ps(salida: str) -> Tuple[Optional[Tuple[float, float, Optional[float]]], str]:
    """Traduce la salida de PowerShell. Solo cuentan dos líneas; el resto es ruido de Windows."""
    for linea in (salida or "").splitlines():
        t = linea.strip()
        if t.startswith("ATLAS_POS "):
            trozos = t.split()
            try:
                lat, lon = float(trozos[1]), float(trozos[2])
            except (IndexError, ValueError):
                continue
            try:
                precision = float(trozos[3])
            except (IndexError, ValueError):
                precision = None
            return (lat, lon, precision), ""
        if t.startswith("ATLAS_NOPOS"):
            trozos = t.split()
            return None, _motivo_de_windows(
                trozos[1] if len(trozos) > 1 else "",
                trozos[2] if len(trozos) > 2 else "",
            )
    return None, "su PC no contestó con una posición"


async def _posicion_de_la_pc() -> Tuple[Optional[Tuple[float, float, Optional[float]]], str]:
    """Pide la posición de la PC por el túnel del Sentinel.

    Un solo viaje: el guion va en un cmd_exec y vuelve una línea.
    El tope es el del guion (20 s) más un margen: la primera vez el servicio tarda.
    """
    try:
        from core.node_manager import node_manager
        res = await node_manager.despachar_llamada_remota(
            "cmd_exec",
            {"command": _GUION_POSICION_PS, "workdir": "", "timeout": 25},
            timeout=35.0,
        )
    except Exception:
        return None, "no se pudo hablar con su PC para comprobarlo"
    if not isinstance(res, dict):
        return None, "su PC contestó algo que no se pudo entender"
    if not res.get("ok") and "exit_code" not in res:
        # Desconexión a mitad o túnel sin respuesta. El texto del error no se muestra
        # tal cual: incluye nombres de nodo y detalles internos.
        return None, _SIN_FUENTE
    return _leer_respuesta_ps(str(res.get("stdout") or ""))


async def resolver_posicion() -> Tuple[Optional[Dict], str]:
    """Devuelve la posición de ahora, o None y el motivo de que no se pudo.

    El motivo es una frase que Atlas repite tal cual:
    así se distingue «la PC está apagada» de «el usuario no da permiso».
    """
    global _refrescando
    # Si la lectura guardada sigue fresca, se devuelve sin consultar la PC.
    # Usa el criterio de `_posicion_fresca`, igual que el prompt.
    if _posicion_fresca():
        return {"lat": _cache["lat"], "lon": _cache["lon"],
                "accuracy": _cache.get("accuracy"), "lugar": _cache.get("lugar")}, ""

    hay_fuente, via = fuente_disponible()
    if not hay_fuente:
        # Sin fuente no se consulta nada, así que no se registra ningún intento: el
        # enfriamiento solo aplica a las consultas hechas.
        return None, _SIN_FUENTE

    _refrescando = True
    try:
        crudo, motivo = await (_posicion_local() if via == "local" else _posicion_de_la_pc())
    finally:
        _refrescando = False

    # El intento se registra y se persiste salga como salga.
    # Así `hace_falta_refrescar()` no lo repite y `ubicacion_para_prompt()` da el motivo.
    _cache["ts_intento"] = time.time()
    if crudo is None:
        _cache["motivo_fallo"] = motivo
        _guardar_cache_disco()
        return None, motivo

    lat, lon, precision = crudo
    # El nombre solo se vuelve a pedir si la posición cambia unos 100 m (tres
    # decimales). Quedarse quieto no hace llamadas de red.
    mismo_sitio = (
        _cache.get("lat") is not None
        and round(_cache["lat"], 3) == round(lat, 3)
        and round(_cache["lon"], 3) == round(lon, 3)
    )
    # Si el sitio es nuevo y la geocodificación falla, el nombre queda en None: el
    # nombre anterior ya no describe las coordenadas.
    lugar = _cache.get("lugar") if mismo_sitio else await get_place_name(lat, lon)

    # motivo_fallo se limpia solo aquí: un motivo que sobreviviera a una lectura
    # buena seguiría contando como presente algo que ya no pasa.
    _cache.update({"lat": lat, "lon": lon, "accuracy": precision, "lugar": lugar,
                   "ts": time.time(), "motivo_fallo": ""})
    _guardar_cache_disco()
    return {"lat": lat, "lon": lon, "accuracy": precision, "lugar": lugar}, ""


async def get_current_location() -> Optional[Dict]:
    """Devuelve {"lat", "lon", "accuracy", "lugar"} o None si no se pudo resolver.

    `lugar` puede ser None si falla la geocodificación; las coordenadas siguen valiendo.
    Para el motivo, usar `resolver_posicion()`.
    """
    coords, _motivo = await resolver_posicion()
    return coords


# Cómo se cuenta lo que se sabe de la posición.

def lugar_con_antiguedad() -> Optional[str]:
    """Devuelve el sitio conocido y, si no es de ahora, cuándo se supo; None si nunca se supo.

    Nunca devuelve el nombre de una lectura antigua sin su fecha.
    """
    lugar = _cache.get("lugar") or None
    if not lugar:
        return None
    if _posicion_fresca():
        return lugar
    return f"{lugar} (última vez que se pudo comprobar: {_edad_legible(edad_de_la_lectura())})"


def ubicacion_para_prompt() -> str:
    """Texto de «Dónde se encuentra»: lugar actual, comprobación en curso o no comprobable
    (PC apagada o sin dato de Windows).

    Un sitio antiguo sale con su antigüedad y en pasado, nunca como actual.
    """
    lugar = _cache.get("lugar") or None
    edad = _edad_legible(edad_de_la_lectura())
    # Un sitio antiguo se cuenta siempre con su fecha y en pasado. La frase vive solo aquí.
    en_pasado = (f"La última vez que pudiste verlo, {edad}, estaba en {lugar}; eso es pasado "
                 f"y pudo haberse movido, así que si lo mencionas, cuéntalo como pasado y no "
                 f"como dónde está") if lugar else ""

    if lugar and _posicion_fresca():
        return lugar

    if fuente_disponible()[0]:
        # Tener a quién preguntar no garantiza la consulta. Si el último intento falló se dice por
        # qué; si no, que está en curso, sin prometerla siempre.
        fallo = str(_cache.get("motivo_fallo") or "")
        if fallo:
            return f"NO LO SABES AHORA MISMO: {fallo}" + (f". {en_pasado}" if en_pasado else "")
        # Ningún intento ha fallado todavía y el turno ya lanzó la comprobación en segundo
        # plano: la respuesta dura un solo turno.
        if lugar:
            return (f"comprobándolo ahora mismo en su PC. La última vez que pudiste verlo, {edad}, "
                    f"estaba en {lugar}, pero eso es pasado: no lo des por hecho")
        return "comprobándolo ahora mismo en su PC; todavía no lo sabes"

    if lugar:
        return f"NO LO SABES AHORA MISMO: {_SIN_FUENTE}. {en_pasado}"
    return f"NO LO SABES: {_SIN_FUENTE}"


def format_location(loc: Dict) -> str:
    """Coordenadas "lat,lon". Google Maps las acepta como origen.
    Son más precisas que pasarlas por un nombre de lugar, que añade error.
    """
    if not loc or loc.get("lat") is None or loc.get("lon") is None:
        return ""
    return f"{loc['lat']},{loc['lon']}"
