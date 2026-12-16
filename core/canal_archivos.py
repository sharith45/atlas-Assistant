# -*- coding: utf-8 -*-
"""Canal de ficheros entre Atlas y la PC. El túnel del Sentinel solo lleva órdenes.

Si el HTTP falla, pasa a trozos por el túnel, más lento.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

# `Request` a nivel de módulo: con `from __future__ import annotations`,
# FastAPI resuelve las anotaciones con los globales, no con las locales.
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

# Tamaño de cada trozo. Con base64 el binario engorda un tercio, y la salida de `cmd_exec` se
# corta en 2 MiB.
TROZO_BYTES = 1_200_000

# Un vale caduca pronto a propósito: debe usarse poco después de crearse.
VIDA_DEL_VALE_SEG = 900.0

# Tamaño máximo aceptado por el canal, para que un fichero enorme no llene el disco.
# El límite de WhatsApp lo pone el motor, no esto.
TOPE_TRANSFERENCIA_BYTES = 512 * 1024 * 1024

# Segundos que se dan a una transferencia, además de un margen fijo. Se calcula con una
# velocidad pesimista, para que una red lenta no la aborte.
MARGEN_SEG = 90.0
BYTES_POR_SEGUNDO_PESIMISTA = 500_000

# Carpetas ajenas al usuario: dependencias, cachés y el perfil del navegador.
# `atlas_cache` es de Atlas: no va en el zip de entrega.
CARPETAS_QUE_NO_VIAJAN = ("node_modules", "__pycache__", ".git", "vendor",
                          ".venv", "venv", ".atlas_navegador", "dist", "build",
                          ".next", ".cache", "atlas_cache")


def es_andamio(nombre: str) -> bool:
    """Indica si un nombre es andamio: dependencias, cachés, perfil del navegador o cualquier
    elemento oculto (empieza por punto).

    El zip de entrega y el explorador lo usan: ven lo mismo.
    """
    n = (nombre or "").strip()
    return (not n) or n.startswith(".") or n in CARPETAS_QUE_NO_VIAJAN


def plazo_para(bytes_: int) -> float:
    return MARGEN_SEG + max(0, bytes_) / BYTES_POR_SEGUNDO_PESIMISTA


# Vales

class _Vale:
    __slots__ = ("node_id", "ruta", "sentido", "caduca", "usado", "sha256", "bytes")

    def __init__(self, node_id: str, ruta: str, sentido: str):
        self.node_id = node_id
        self.ruta = ruta
        self.sentido = sentido          # "subida" (el nodo escribe) | "bajada" (el nodo lee)
        self.caduca = time.time() + VIDA_DEL_VALE_SEG
        self.usado = False
        self.sha256 = ""
        self.bytes = 0


_VALES: Dict[str, _Vale] = {}
_CERROJO = threading.Lock()


def _barrer_vales() -> None:
    ahora = time.time()
    for clave in [k for k, v in _VALES.items() if v.caduca < ahora or v.usado]:
        _VALES.pop(clave, None)


def crear_vale(node_id: str, ruta: str, sentido: str) -> str:
    """Un vale de un solo uso para UNA ruta que decide el servidor."""
    with _CERROJO:
        _barrer_vales()
        clave = secrets.token_urlsafe(32)
        _VALES[clave] = _Vale(node_id, ruta, sentido)
        return clave


def _tomar_vale(clave: str, sentido: str) -> Optional[_Vale]:
    """Devuelve el vale si sirve para ese sentido, sin gastarlo: lo gasta `_gastar_vale` al terminar
    bien.

    No se gasta al entrar: un fallo (500, corte, dirección muerta) no debe quemar el vale.
    """
    with _CERROJO:
        vale = _VALES.get(clave or "")
        if not vale or vale.usado or vale.sentido != sentido:
            return None
        if vale.caduca < time.time():
            _VALES.pop(clave, None)
            return None
        return vale


def _gastar_vale(clave: str) -> None:
    """Marca el vale como usado. Solo se llama cuando la transferencia termina bien."""
    with _CERROJO:
        vale = _VALES.get(clave or "")
        if vale:
            vale.usado = True


# Direcciones de Atlas

# Dirección que funcionó para cada nodo. La primera transferencia prueba la lista; las siguientes
# van directas.
_DIRECCION_QUE_FUNCIONO: Dict[str, str] = {}


def direcciones_http() -> List[str]:
    """Devuelve las direcciones HTTP por las que la PC puede alcanzar a Atlas.

    Sale de la lista que sella el Sentinel, convertida de ws a http.
    """
    try:
        from core.sentinel_builder import _direcciones_candidatas
        crudas = _direcciones_candidatas()
    except Exception:
        crudas = []
    salida: List[str] = []
    for d in crudas:
        base = str(d or "").strip()
        if not base:
            continue
        base = base.replace("wss://", "https://").replace("ws://", "http://")
        base = base.split("/api/")[0].rstrip("/")
        if base and base not in salida:
            salida.append(base)
    return salida


def _urls_para(node_id: str, ruta_endpoint: str) -> List[str]:
    bases = direcciones_http()
    preferida = _DIRECCION_QUE_FUNCIONO.get(node_id)
    if preferida:
        bases = [preferida] + [b for b in bases if b != preferida]
    return [b + ruta_endpoint for b in bases]


def _recordar_direccion(node_id: str, url: str) -> None:
    try:
        base = url.split("/api/")[0].rstrip("/")
        if base:
            _DIRECCION_QUE_FUNCIONO[node_id] = base
    except Exception:
        pass


# Guiones que ejecuta la PC.

def _ps_quote(s: str) -> str:
    # PowerShell cierra las cadenas con la comilla recta y con las tipográficas
    # ‘ ’ ‚ ‛. Todas se doblan para que un texto con ellas no escape de la cadena.
    t = str(s)
    for q in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        t = t.replace(q, q + q)
    return "'" + t + "'"


def _sh_quote(s: str) -> str:
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def guion_comprimir(ruta: str, es_win: bool, solo_ficheros_sueltos: bool,
                    nombre: str) -> str:
    """Comprime la carpeta en el nodo y escribe `ATLAS_ZIP|ruta|bytes|nficheros`.

    Los ficheros se abren con FileShare.ReadWrite y los ilegibles se saltan: `Compress-Archive`
    falla entero.
    """
    nom_base = re.split(r"[\\/]", (nombre or "").strip().rstrip("\\/"))[-1].strip() or "proyecto"
    seguro = re.sub(r"[^A-Za-z0-9_.-]", "_", nom_base)[:60] or "proyecto"
    if es_win:
        patron = "|".join(c.replace(".", "\\.") for c in CARPETAS_QUE_NO_VIAJAN)
        listar = ("Get-ChildItem -LiteralPath $src -File -ErrorAction SilentlyContinue"
                  if solo_ficheros_sueltos else
                  "Get-ChildItem -LiteralPath $src -Recurse -File -ErrorAction SilentlyContinue | "
                  "Where-Object { $_.FullName -notmatch $re }")
        return (
            "$ErrorActionPreference='Stop'; "
            f"$src={_ps_quote(ruta)}; "
            f"$re='[\\\\/](?:{patron})[\\\\/]'; "
            f"$z=Join-Path $env:TEMP 'atlas_{seguro}.zip'; "
            "if(Test-Path $z){Remove-Item $z -Force}; "
            "Add-Type -AssemblyName System.IO.Compression.FileSystem; "
            f"$items=@({listar}); "
            "$zip=[IO.Compression.ZipFile]::Open($z,'Create'); $n=0; "
            "foreach($f in $items){ try{ "
            "$rel=$f.FullName.Substring($src.Length).TrimStart('\\','/').Replace('\\','/'); "
            "if($rel -eq '' -or $rel -like '*.zip'){continue}; "
            "$e=$zip.CreateEntry($rel); $o=$e.Open(); "
            "$in=[IO.File]::Open($f.FullName,'Open','Read','ReadWrite'); "
            "$in.CopyTo($o); $in.Close(); $o.Close(); $n++ } catch { } }; "
            "$zip.Dispose(); "
            "Write-Output ('ATLAS_ZIP|'+$z+'|'+((Get-Item $z).Length)+'|'+$n)"
        )
    excl = " ".join(f"--exclude='{c}'" for c in CARPETAS_QUE_NO_VIAJAN)
    armar = ("find . -maxdepth 1 -type f -printf '%P\\0' | tar --null -T - -czf \"$z\""
             if solo_ficheros_sueltos else f"tar {excl} -czf \"$z\" .")
    return (
        f"set -e; src={_sh_quote(ruta)}; z=\"/tmp/atlas_{seguro}.tar.gz\"; rm -f \"$z\"; "
        f"cd \"$src\"; {armar}; "
        'echo "ATLAS_ZIP|$z|$(stat -c%s "$z")|$(find . -type f | wc -l)"'
    )


# Sonda de alcance en PowerShell: deja en `$urls` solo las que contestan.
_SONDA_PS = (
    "$vivas=@(); "
    "foreach($u in $urls){ try{ "
    "$s=New-Object System.Net.Http.HttpClient; $s.Timeout=[TimeSpan]::FromSeconds(5); "
    "$null=$s.GetAsync((($u -split '/api/')[0] + '/api/health')).GetAwaiter().GetResult(); "
    "$vivas += $u } catch { $fallos += ((($u -split '/api/')[0]) + ' -> no contesta') } }; "
    "if($vivas.Count -gt 0){ $urls=$vivas }; "
)

# Misma sonda en shell. Las URLs no llevan espacios, así que separarlas por
# espacios es seguro.
_SONDA_SH = (
    'vivas=""; '
    'for u in $URLS; do base="${u%%/api/*}"; '
    '  if curl -sS -m 5 -o /dev/null "$base/api/health" 2>/dev/null; then vivas="$vivas $u"; '
    '  else fallos="$fallos $base -> no contesta"; fi; done; '
    '[ -n "$vivas" ] && URLS="$vivas"; '
)


def guion_subir(ruta_en_el_nodo: str, urls: List[str], node_id: str,
                es_win: bool, plazo: float) -> str:
    """El nodo sube el fichero por HTTP y escribe `ATLAS_SUBIDO|sha|bytes|url`.

    Prueba las direcciones en orden (Tailscale, LAN o pública) y las sondea antes de subir: no
    gasta la espera larga en una inalcanzable.
    """
    if es_win:
        lista = ",".join("'" + u.replace("'", "''") + "'" for u in urls)
        return (
            "$ErrorActionPreference='Stop'; "
            f"$f={_ps_quote(ruta_en_el_nodo)}; "
            "$h=(Get-FileHash -Algorithm SHA256 -LiteralPath $f).Hash.ToLower(); "
            "$n=(Get-Item -LiteralPath $f).Length; "
            "Add-Type -AssemblyName System.Net.Http; "
            f"$urls=@({lista}); $hecho=$false; $fallos=@(); "
            + _SONDA_PS +
            "foreach($u in $urls){ try{ "
            "$c=New-Object System.Net.Http.HttpClient; "
            f"$c.Timeout=[TimeSpan]::FromSeconds({int(plazo)}); "
            "$fs=[IO.File]::OpenRead($f); "
            "$ct=New-Object System.Net.Http.StreamContent($fs); "
            "$rq=New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Post,$u); "
            "$rq.Content=$ct; "
            "$rq.Headers.Add('X-Atlas-Sha256',$h); "
            f"$rq.Headers.Add('X-Atlas-Nodo','{node_id}'); "
            "$r=$c.SendAsync($rq).GetAwaiter().GetResult(); "
            "$fs.Close(); "
            "if($r.IsSuccessStatusCode){ Write-Output ('ATLAS_SUBIDO|'+$h+'|'+$n+'|'+$u); $hecho=$true; break } "
            "else { $fallos += ($u+' -> '+[int]$r.StatusCode) } "
            "} catch { $fallos += ($u+' -> '+$_.Exception.Message) } }; "
            "if(-not $hecho){ Write-Output ('ATLAS_SUBIDA_FALLIDA|'+($fallos -join ' ; ')) }"
        )
    lista = " ".join(u.replace("'", "") for u in urls)
    return (
        f"f={_sh_quote(ruta_en_el_nodo)}; URLS=\"{lista}\"; "
        'h=$(sha256sum "$f" | cut -d" " -f1); n=$(stat -c%s "$f"); hecho=0; fallos=""; '
        + _SONDA_SH +
        'for u in $URLS; do '
        f'  if curl -sS -f --max-time {int(plazo)} -X POST --upload-file "$f" '
        '     -H "X-Atlas-Sha256: $h" -H "X-Atlas-Nodo: ' + node_id + '" "$u" >/dev/null 2>/tmp/atlas_subida.err; then '
        '    echo "ATLAS_SUBIDO|$h|$n|$u"; hecho=1; break; '
        '  else fallos="$fallos $u -> $(tail -c 120 /tmp/atlas_subida.err)"; fi; '
        'done; '
        'if [ "$hecho" = "0" ]; then echo "ATLAS_SUBIDA_FALLIDA|$fallos"; fi'
    )


def guion_bajar(ruta_en_el_nodo: str, urls: List[str], node_id: str,
                es_win: bool, sha: str, plazo: float) -> str:
    """El nodo se descarga el fichero de Atlas y escribe `ATLAS_BAJADO|sha|bytes`."""
    if es_win:
        lista = ",".join("'" + u.replace("'", "''") + "'" for u in urls)
        return (
            "$ErrorActionPreference='Stop'; "
            f"$d={_ps_quote(ruta_en_el_nodo)}; "
            "$dir=Split-Path -Parent $d; if($dir -and -not (Test-Path $dir)){New-Item -ItemType Directory -Force -Path $dir | Out-Null}; "
            "Add-Type -AssemblyName System.Net.Http; "
            f"$urls=@({lista}); $hecho=$false; $fallos=@(); "
            + _SONDA_PS +
            "foreach($u in $urls){ try{ "
            "$c=New-Object System.Net.Http.HttpClient; "
            f"$c.Timeout=[TimeSpan]::FromSeconds({int(plazo)}); "
            "$rq=New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Get,$u); "
            f"$rq.Headers.Add('X-Atlas-Nodo','{node_id}'); "
            "$r=$c.SendAsync($rq,[System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult(); "
            "if(-not $r.IsSuccessStatusCode){ $fallos += ($u+' -> '+[int]$r.StatusCode); continue }; "
            "$st=$r.Content.ReadAsStreamAsync().GetAwaiter().GetResult(); "
            "$fs=[IO.File]::Create($d); $st.CopyTo($fs); $fs.Close(); "
            "$hh=(Get-FileHash -Algorithm SHA256 -LiteralPath $d).Hash.ToLower(); "
            f"if($hh -ne '{sha}'){{ $fallos += ($u+' -> llego corrupto'); continue }}; "
            "Write-Output ('ATLAS_BAJADO|'+$hh+'|'+((Get-Item $d).Length)); $hecho=$true; break "
            "} catch { $fallos += ($u+' -> '+$_.Exception.Message) } }; "
            "if(-not $hecho){ Write-Output ('ATLAS_BAJADA_FALLIDA|'+($fallos -join ' ; ')) }"
        )
    lista = " ".join(u.replace("'", "") for u in urls)
    return (
        f"d={_sh_quote(ruta_en_el_nodo)}; URLS=\"{lista}\"; mkdir -p \"$(dirname \"$d\")\"; hecho=0; fallos=\"\"; "
        + _SONDA_SH +
        'for u in $URLS; do '
        f'  if curl -sS -f --max-time {int(plazo)} -H "X-Atlas-Nodo: {node_id}" -o "$d" "$u"; then '
        '    hh=$(sha256sum "$d" | cut -d" " -f1); '
        f'    if [ "$hh" = "{sha}" ]; then echo "ATLAS_BAJADO|$hh|$(stat -c%s "$d")"; hecho=1; break; '
        '    else fallos="$fallos $u -> llego corrupto"; fi; '
        '  else fallos="$fallos $u -> curl fallo"; fi; '
        'done; '
        'if [ "$hecho" = "0" ]; then echo "ATLAS_BAJADA_FALLIDA|$fallos"; fi'
    )


def guion_leer_trozo(ruta: str, es_win: bool, desde: int, cuantos: int) -> str:
    """Lee `cuantos` bytes desde `desde` y los devuelve en base64."""
    if es_win:
        return (
            f"$fs=[IO.File]::OpenRead({_ps_quote(ruta)}); $null=$fs.Seek({desde},'Begin'); "
            f"$b=New-Object byte[] {cuantos}; $t=0; "
            f"while($t -lt {cuantos}){{ $r=$fs.Read($b,$t,{cuantos}-$t); if($r -le 0){{break}}; $t+=$r }}; "
            "$fs.Close(); [Convert]::ToBase64String($b,0,$t)"
        )
    return f"tail -c +{desde + 1} {_sh_quote(ruta)} | head -c {cuantos} | base64 -w0"


def guion_borrar(ruta: str, es_win: bool) -> str:
    # Las rutas se citan con _ps_quote o _sh_quote: un apóstrofo en la ruta del
    # perfil no debe impedir borrar el zip temporal.
    if es_win:
        return f"Remove-Item -Force -LiteralPath {_ps_quote(ruta)} -ErrorAction SilentlyContinue"
    return f"rm -f {_sh_quote(ruta)}"


# Canal.

def carpeta_de_paso() -> str:
    from core.paths import archivos_dir
    ruta = os.path.join(archivos_dir("temporales"), "canal")
    os.makedirs(ruta, exist_ok=True)
    return ruta


def barrer_lo_viejo(horas: float = 6.0) -> int:
    """Borra lo que quedó a medias hace más de `horas` horas."""
    limite = time.time() - horas * 3600
    tirados = 0
    try:
        base = carpeta_de_paso()
        for nombre in os.listdir(base):
            ruta = os.path.join(base, nombre)
            try:
                if os.path.isfile(ruta) and os.path.getmtime(ruta) < limite:
                    os.remove(ruta)
                    tirados += 1
            except Exception:
                pass
    except Exception:
        pass
    return tirados


async def _cmd(node_id: str, comando: str, plazo: float) -> dict:
    from core.node_manager import node_manager
    res = await node_manager.despachar_llamada_remota(
        "cmd_exec", {"command": comando, "workdir": "", "timeout": max(30, int(plazo) - 15)},
        timeout=plazo, node_id=node_id)
    return res if isinstance(res, dict) else {"error": str(res)}


async def _file_op(node_id: str, payload: dict, plazo: float) -> dict:
    """Envía un `file_op` al Sentinel (read, write, exists...)."""
    from core.node_manager import node_manager
    res = await node_manager.despachar_llamada_remota("file_op", payload, timeout=plazo, node_id=node_id)
    return res if isinstance(res, dict) else {"error": str(res)}


async def dejar_por_el_tunel(node_id: str, datos: bytes, ruta_en_el_nodo: str, es_win: bool) -> dict:
    """Deja `datos` en `ruta_en_el_nodo` de la PC por el túnel: {ok, bytes, via}.

    Trozos de TROZO_BYTES en base64 (`file_op write` a `<ruta>.b64`), decodificados por
    `cmd_exec`. Nunca por la línea de comandos.
    """
    import base64
    b64 = ruta_en_el_nodo + ".b64"
    citar = _ps_quote if es_win else _sh_quote
    d, db = citar(ruta_en_el_nodo), citar(b64)
    # `range` vacío para un fichero de 0 bytes: también se escribe (vacío).
    inicios = list(range(0, len(datos), TROZO_BYTES)) or [0]
    for n, inicio in enumerate(inicios):
        pedazo = base64.b64encode(datos[inicio:inicio + TROZO_BYTES]).decode("ascii")
        w = await _file_op(node_id, {"action": "write", "path": b64, "content": pedazo}, plazo_para(len(pedazo)))
        if not w.get("ok"):
            return {"ok": False, "error": str(w.get("error") or "la PC no aceptó el trozo")[:200]}
        if es_win:
            # `ReadAllText`, no `Get-Content -Raw`: con un trozo vacío este da $null.
            # `$ErrorActionPreference='Stop'` evita pasar un fallo al ok final.
            modo = "Create" if n == 0 else "Append"
            cmd = (f"$ErrorActionPreference='Stop'; "
                   f"$b=[Convert]::FromBase64String([IO.File]::ReadAllText({db})); "
                   f"$fs=New-Object IO.FileStream({d},[IO.FileMode]::{modo}); "
                   f"$fs.Write($b,0,$b.Length); $fs.Close(); "
                   f"Remove-Item -Force -LiteralPath {db}; Write-Output 'ok'")
        else:
            cmd = f"base64 -d {db} {'>' if n == 0 else '>>'} {d} && rm -f {db} && echo ok"
        r = await _cmd(node_id, cmd, 120.0)
        if "ok" not in str(r.get("stdout") or "").lower().split():
            return {"ok": False, "error": str(r.get("stderr") or r.get("error")
                                              or "la PC no confirmó el trozo").strip()[:200]}
    return {"ok": True, "bytes": len(datos), "via": "trozos"}


def _sha256_de(ruta: str) -> str:
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for trozo in iter(lambda: f.read(1 << 20), b""):
            h.update(trozo)
    return h.hexdigest()


def es_windows(nodo, ruta: str = "") -> bool:
    info = (getattr(nodo, "os_info", "") or "").lower() if nodo else ""
    if info:
        return "windows" in info
    return ("\\" in ruta) or bool(re.match(r"^[A-Za-z]:", ruta))


async def comprimir_en_el_nodo(node_id: str, ruta_remota: str, nombre: str,
                               avisar: Callable[[str], None] = print) -> dict:
    """Arma el zip del proyecto en la PC. Devuelve {ok, ruta, bytes, ficheros, es_win}."""
    from core.node_manager import node_manager
    nodo = node_manager._nodo_para_despachar(node_id)
    win = es_windows(nodo, ruta_remota)

    # Si el workspace está en la raíz, solo se comprimen los ficheros sueltos de
    # ese nivel: comprimir la raíz entera enviaría todo el workspace.
    raiz = (getattr(nodo, "workspace_dir", "") or "").rstrip("/\\") if nodo else ""
    solo_sueltos = bool(raiz) and ruta_remota.rstrip("/\\").lower() == raiz.lower()

    res = await _cmd(node_id, guion_comprimir(ruta_remota, win, solo_sueltos, nombre), 240.0)
    marca = re.search(r"ATLAS_ZIP\|([^|]+)\|(\d+)\|(\d+)", str(res.get("stdout") or ""))
    if not marca:
        detalle = str(res.get("stderr") or res.get("error") or res.get("stdout") or "").strip()[:300]
        return {"ok": False, "error": detalle or "la PC no dijo nada al comprimir"}
    return {"ok": True, "ruta": marca.group(1), "bytes": int(marca.group(2)),
            "ficheros": int(marca.group(3)), "es_win": win}


async def traer_del_nodo(node_id: str, ruta_en_el_nodo: str, bytes_esperados: int,
                         es_win: bool, nombre_local: str,
                         avisar: Callable[[str], None] = print) -> dict:
    """Trae un fichero de la PC a este servidor. Devuelve {ok, ruta, bytes, via}.

    Prueba HTTP primero (una conexión, sin base64); si falla, pasa a trozos por el túnel, más
    lento.
    """
    if bytes_esperados > TOPE_TRANSFERENCIA_BYTES:
        return {"ok": False, "error": f"{bytes_esperados // (1024*1024)} MB es más de lo que admite el canal"}

    destino = os.path.join(carpeta_de_paso(), nombre_local)
    plazo = plazo_para(bytes_esperados)

    urls = _urls_para(node_id, "/api/node/archivo/subir")
    if urls:
        vale = crear_vale(node_id, destino, "subida")
        conv = [u + "?vale=" + vale for u in urls]
        res = await _cmd(node_id, guion_subir(ruta_en_el_nodo, conv, node_id, es_win, plazo), plazo + 30)
        salida = str(res.get("stdout") or "")
        ok = re.search(r"ATLAS_SUBIDO\|([0-9a-f]{64})\|(\d+)\|(\S+)", salida)
        if ok:
            _recordar_direccion(node_id, ok.group(3))
            if os.path.isfile(destino) and os.path.getsize(destino) == int(ok.group(2)):
                return {"ok": True, "ruta": destino, "bytes": os.path.getsize(destino), "via": "http"}
            return {"ok": False, "error": "la subida dijo que sí pero el fichero no cuadra"}
        fallo = re.search(r"ATLAS_SUBIDA_FALLIDA\|(.*)", salida)
        motivo = (fallo.group(1).strip() if fallo else
                  str(res.get("stderr") or res.get("error") or "").strip())
        avisar(f"[canal] La PC no pudo subir el fichero por HTTP ({motivo[:200]}); "
               f"se prueba por el túnel, que es más lento.")
        try:
            os.path.isfile(destino) and os.remove(destino)
        except Exception:
            pass

    # Traída por trozos dentro del túnel.
    import base64
    trozos: List[bytes] = []
    traido = 0
    while traido < bytes_esperados:
        cuantos = min(TROZO_BYTES, bytes_esperados - traido)
        r = await _cmd(node_id, guion_leer_trozo(ruta_en_el_nodo, es_win, traido, cuantos), 120.0)
        texto = "".join(str(r.get("stdout") or "").split())
        if not texto or "[salidatruncada" in texto:
            return {"ok": False, "error": f"se cortó a los {traido // 1024} KB de {bytes_esperados // 1024} KB"}
        datos = base64.b64decode(texto, validate=False)
        if not datos:
            return {"ok": False, "error": f"un trozo llegó vacío a los {traido // 1024} KB"}
        trozos.append(datos)
        traido += len(datos)

    datos = b"".join(trozos)
    if len(datos) != bytes_esperados:
        return {"ok": False, "error": f"llegó incompleto ({len(datos)} de {bytes_esperados} bytes)"}
    with open(destino, "wb") as f:
        f.write(datos)
    return {"ok": True, "ruta": destino, "bytes": len(datos), "via": "trozos"}


async def llevar_al_nodo(node_id: str, ruta_local: str, ruta_en_el_nodo: str,
                         es_win: bool, avisar: Callable[[str], None] = print) -> dict:
    """Deja un fichero de este servidor en la PC del usuario. {ok, bytes, via}."""
    if not os.path.isfile(ruta_local):
        return {"ok": False, "error": f"no existe {ruta_local}"}
    tam = os.path.getsize(ruta_local)
    if tam > TOPE_TRANSFERENCIA_BYTES:
        return {"ok": False, "error": f"{tam // (1024*1024)} MB es más de lo que admite el canal"}

    sha = _sha256_de(ruta_local)
    plazo = plazo_para(tam) * 3  # la bajada es ~3 veces más lenta que la subida
    urls = _urls_para(node_id, "/api/node/archivo/bajar")
    if urls:
        vale = crear_vale(node_id, ruta_local, "bajada")
        conv = [u + "?vale=" + vale for u in urls]
        res = await _cmd(node_id, guion_bajar(ruta_en_el_nodo, conv, node_id, es_win, sha, plazo), plazo + 30)
        salida = str(res.get("stdout") or "")
        ok = re.search(r"ATLAS_BAJADO\|([0-9a-f]{64})\|(\d+)", salida)
        if ok and ok.group(1) == sha:
            return {"ok": True, "bytes": int(ok.group(2)), "via": "http"}
        fallo = re.search(r"ATLAS_BAJADA_FALLIDA\|(.*)", salida)
        motivo = (fallo.group(1).strip() if fallo else
                  str(res.get("stderr") or res.get("error") or "").strip())
        avisar(f"[canal] La PC no pudo bajarse el fichero por HTTP ({motivo[:200]}); "
               f"se prueba por el túnel.")

    with open(ruta_local, "rb") as f:
        datos = f.read()
    return await dejar_por_el_tunel(node_id, datos, ruta_en_el_nodo, es_win)


# Endpoints. Los registra core/web_server.py.

def registrar_endpoints(app) -> None:
    """Añade /api/node/archivo/{subir,bajar} a la aplicación web de Atlas.

    No exige sesión: la PC presenta un vale de un solo uso emitido por este proceso.
    """
    @app.post("/api/node/archivo/subir")
    @app.put("/api/node/archivo/subir")
    async def _subir_desde_nodo(request: Request, vale: str = ""):
        v = _tomar_vale(vale, "subida")
        if not v:
            raise HTTPException(status_code=403, detail="vale no válido, caducado o ya usado")
        esperado = (request.headers.get("X-Atlas-Sha256") or "").strip().lower()
        quien = (request.headers.get("X-Atlas-Nodo") or "").strip()
        if quien and quien != v.node_id:
            raise HTTPException(status_code=403, detail="ese vale no es de este nodo")

        os.makedirs(os.path.dirname(v.ruta) or ".", exist_ok=True)
        h = hashlib.sha256()
        escritos = 0
        try:
            with open(v.ruta, "wb") as f:
                async for trozo in request.stream():
                    if not trozo:
                        continue
                    escritos += len(trozo)
                    if escritos > TOPE_TRANSFERENCIA_BYTES:
                        raise HTTPException(status_code=413, detail="fichero demasiado grande")
                    h.update(trozo)
                    f.write(trozo)
        except HTTPException:
            try:
                os.remove(v.ruta)
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                os.remove(v.ruta)
            except Exception:
                pass
            raise HTTPException(status_code=500, detail=f"no se pudo guardar: {e}")

        if esperado and h.hexdigest() != esperado:
            try:
                os.remove(v.ruta)
            except Exception:
                pass
            raise HTTPException(status_code=422, detail="el fichero llegó corrupto")
        v.sha256, v.bytes = h.hexdigest(), escritos
        _gastar_vale(vale)
        return {"ok": True, "bytes": escritos, "sha256": h.hexdigest()}

    @app.get("/api/node/archivo/bajar")
    async def _bajar_hacia_nodo(request: Request, vale: str = ""):
        v = _tomar_vale(vale, "bajada")
        if not v:
            raise HTTPException(status_code=403, detail="vale no válido, caducado o ya usado")
        quien = (request.headers.get("X-Atlas-Nodo") or "").strip()
        if quien and quien != v.node_id:
            raise HTTPException(status_code=403, detail="ese vale no es de este nodo")
        if not os.path.isfile(v.ruta):
            raise HTTPException(status_code=404, detail="el fichero ya no está")
        # Gasta el vale al servir: FileResponse se envía después de devolver, así que
        # es el último momento para marcarlo.
        _gastar_vale(vale)
        return FileResponse(v.ruta, media_type="application/octet-stream",
                            filename=os.path.basename(v.ruta))
