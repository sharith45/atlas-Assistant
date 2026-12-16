"""Cliente MCP de Atlas: JSON-RPC 2.0 sobre stdio, igual para cualquier servidor.

El registro vive en datos/mcp_servers.json, en formato mcpServers.
"""
from __future__ import annotations

import asyncio
import collections
import json
import os
from typing import Any, Dict, List, Optional

from core.paths import datos_dir, escribir_entero

_ARCHIVO_REGISTRO = "mcp_servers.json"

# Segundos que se espera una respuesta antes de darla por perdida. Un MCP puede
# tardar en arrancar (npm la primera vez), pero no debe colgar la misión.
_TIMEOUT_RESPUESTA = 30.0

# Tope de `tools/call`; `initialize` y `tools/list` tienen 30 s.
# Quien llama puede pedir otro `timeout`, acotado a [_TIMEOUT_MINIMO, _TIMEOUT_MAXIMO].
_TIMEOUT_LLAMADA = 120.0
_TIMEOUT_MINIMO = 5.0
_TIMEOUT_MAXIMO = 600.0

# Últimas líneas de stderr del servidor, para explicar por qué murió.
# El pipe se vacía siempre (`_ServidorMCP._drenar_stderr`): sin lector se bloquea.
_LINEAS_STDERR = 200

# El límite de asyncio por línea (64 KiB) es corto para un tools/list grande,
# que llega en una sola línea. 8 MiB da margen.
_LIMITE_LINEA_STDOUT = 8 * 1024 * 1024


def _ruta_registro() -> str:
    return os.path.join(datos_dir(), _ARCHIVO_REGISTRO)


def _normalizar_timeout(timeout: Optional[float]) -> float:
    """Timeout efectivo de un `tools/call`: el pedido por quien llama, acotado a [_TIMEOUT_MINIMO,
    _TIMEOUT_MAXIMO]. Sin pedido, o si no es un número, vale `_TIMEOUT_LLAMADA`.
    """
    if timeout is None:
        return _TIMEOUT_LLAMADA
    try:
        valor = float(timeout)
    except (TypeError, ValueError):
        return _TIMEOUT_LLAMADA
    return max(_TIMEOUT_MINIMO, min(_TIMEOUT_MAXIMO, valor))


def _cargar_registro() -> Dict[str, Any]:
    ruta = _ruta_registro()
    if not os.path.exists(ruta):
        return {"mcpServers": {}}
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {"mcpServers": {}}
    if not isinstance(data.get("mcpServers"), dict):
        data["mcpServers"] = {}
    return data


def _guardar_registro(data: Dict[str, Any]) -> None:
    # Escritura atómica (`core.paths.escribir_entero`): un corte a mitad no deja el
    # registro truncado.
    escribir_entero(_ruta_registro(), json.dumps(data, ensure_ascii=False, indent=2))


class _ServidorMCP:
    """Un servidor MCP conectado: su proceso y la sesión JSON-RPC sobre stdio."""

    def __init__(self, nombre: str, config: Dict[str, Any]):
        self.nombre = nombre
        self.config = config
        self.proceso: Optional[asyncio.subprocess.Process] = None
        self.herramientas: List[Dict[str, Any]] = []
        self._siguiente_id = 1
        # Últimas líneas de stderr del servidor (ver `_drenar_stderr`). Sobreviven a
        # `desconectar()`: sirven para explicar por qué murió el proceso.
        self._stderr: "collections.deque[str]" = collections.deque(maxlen=_LINEAS_STDERR)
        self._tarea_stderr: Optional[asyncio.Task] = None

    @property
    def conectado(self) -> bool:
        return self.proceso is not None and self.proceso.returncode is None

    def ultimo_stderr(self, n: int = 15) -> str:
        """Las últimas `n` líneas de stderr del servidor, unidas con saltos de línea.
        Cadena vacía si no ha escrito nada (o todavía no arrancó).
        """
        if n <= 0 or not self._stderr:
            return ""
        return "\n".join(list(self._stderr)[-n:])

    def _con_stderr(self, mensaje: str) -> str:
        """Añade al mensaje de error las últimas líneas de stderr, si las hay."""
        cola = self.ultimo_stderr()
        if not cola:
            return mensaje
        return f"{mensaje}\nÚltimas líneas de stderr de '{self.nombre}':\n{cola}"

    async def _drenar_stderr(self) -> None:
        """Lee stderr en segundo plano mientras viva el proceso, para que el pipe no se llene.
        Termina sola al cerrarse stderr; `desconectar()` la cancela.
        """
        proceso = self.proceso
        if proceso is None or proceso.stderr is None:
            return
        try:
            while True:
                linea = await proceso.stderr.readline()
                if not linea:
                    break
                self._stderr.append(linea.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._stderr.append(f"[atlas] lectura de stderr interrumpida: {e}")

    async def _enviar(self, metodo: str, params: Optional[dict] = None,
                       espera_respuesta: bool = True,
                       timeout: Optional[float] = None):
        mensaje_id = self._siguiente_id
        self._siguiente_id += 1
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": metodo, "params": params or {}}
        if espera_respuesta:
            payload["id"] = mensaje_id
        linea = (json.dumps(payload) + "\n").encode("utf-8")
        self.proceso.stdin.write(linea)
        await self.proceso.stdin.drain()
        if not espera_respuesta:
            return None
        if timeout is None:
            timeout = _TIMEOUT_RESPUESTA
        return await self._leer_respuesta(mensaje_id, timeout, metodo)

    def _error_timeout(self, metodo: str, timeout: float) -> TimeoutError:
        if metodo == "tools/call":
            if self.conectado:
                detalle = ("El proceso del servidor sigue vivo: puede que la llamada haya "
                           "terminado (o siga corriendo) de su lado aunque aquí no llegara la "
                           "respuesta, así que no conviene repetirla a ciegas si tiene efectos. "
                           "Si la herramienta es lenta por naturaleza, vuelve a llamarla con un "
                           "`timeout` mayor.")
            else:
                detalle = "El proceso del servidor ya no está vivo."
            mensaje = (f"El servidor MCP '{self.nombre}' no respondió a `tools/call` en "
                       f"{timeout:.0f} s. {detalle}")
        else:
            mensaje = (f"El servidor MCP '{self.nombre}' no respondió a `{metodo}` en "
                       f"{timeout:.0f} s.")
        return TimeoutError(self._con_stderr(mensaje))

    async def _leer_respuesta(self, mensaje_id: int, timeout: float = _TIMEOUT_RESPUESTA,
                              metodo: str = ""):
        # Las notificaciones con otro id se descartan en silencio.
        # Las excepciones llevan la cola de stderr (`_con_stderr`), que suele dar la causa.
        loop = asyncio.get_event_loop()
        fin = loop.time() + timeout
        while True:
            restante = fin - loop.time()
            if restante <= 0:
                raise self._error_timeout(metodo, timeout)
            try:
                linea = await asyncio.wait_for(self.proceso.stdout.readline(), timeout=restante)
            except asyncio.TimeoutError:
                raise self._error_timeout(metodo, timeout) from None
            if not linea:
                raise ConnectionError(self._con_stderr(
                    f"El servidor MCP '{self.nombre}' cerró la salida estándar"
                    f"{' mientras se esperaba `' + metodo + '`' if metodo else ''}."))
            texto = linea.decode("utf-8", errors="replace").strip()
            if not texto:
                continue
            try:
                data = json.loads(texto)
            except json.JSONDecodeError:
                continue  # línea de log del propio servidor, no es JSON-RPC
            if data.get("id") == mensaje_id:
                if "error" in data:
                    raise RuntimeError(self._con_stderr(
                        f"Error del servidor MCP '{self.nombre}': {data['error']}"))
                return data.get("result")

    async def conectar(self) -> None:
        if self.conectado:
            return
        comando = self.config.get("command")
        if not comando:
            raise ValueError(f"El MCP '{self.nombre}' no tiene 'command' configurado.")
        args = self.config.get("args") or []
        env = {**os.environ, **(self.config.get("env") or {})}
        cwd = self.config.get("cwd") or None

        self._stderr.clear()
        self.proceso = await asyncio.create_subprocess_exec(
            comando, *args, env=env, cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_LIMITE_LINEA_STDOUT,
        )
        # Drena stderr desde el arranque: con el pipe lleno no llega a contestar `initialize`.
        self._tarea_stderr = asyncio.create_task(self._drenar_stderr())

        try:
            await self._enviar("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "atlas", "version": "1.0"},
            })
            await self._enviar("notifications/initialized", espera_respuesta=False)
            resultado = await self._enviar("tools/list", {})
            self.herramientas = (resultado or {}).get("tools", [])
        except Exception as e:
            # Otras excepciones, como un pipe roto en stdin, también llevan la cola de stderr.
            ya_explicada = "stderr de '" in str(e)
            mensaje = self._con_stderr(
                f"El servidor MCP '{self.nombre}' falló durante el arranque: {e}")
            await self.desconectar()
            if ya_explicada:
                raise
            raise RuntimeError(mensaje) from e

    async def desconectar(self) -> None:
        if self.proceso and self.proceso.returncode is None:
            try:
                self.proceso.terminate()
                await asyncio.wait_for(self.proceso.wait(), timeout=5.0)
            except Exception:
                try:
                    self.proceso.kill()
                except Exception:
                    pass
        if self._tarea_stderr is not None:
            if not self._tarea_stderr.done():
                self._tarea_stderr.cancel()
                try:
                    await self._tarea_stderr
                except (asyncio.CancelledError, Exception):
                    pass
            self._tarea_stderr = None
        self.proceso = None

    async def llamar(self, herramienta: str, argumentos: Dict[str, Any],
                     timeout: Optional[float] = None) -> Any:
        """Ejecuta una herramienta. `timeout` en segundos, acotado a [_TIMEOUT_MINIMO,
        _TIMEOUT_MAXIMO].

        Al vencer, lanza `TimeoutError`; el servidor no se cancela, así que la herramienta puede
        acabar igual.
        """
        if not self.conectado:
            await self.conectar()
        return await self._enviar(
            "tools/call",
            {"name": herramienta, "arguments": argumentos or {}},
            timeout=_normalizar_timeout(timeout),
        )


def _firma_herramienta(h: Dict[str, Any]) -> str:
    """`nombre(param: tipo [requerido], otro: tipo = default, ...)` a partir del `inputSchema` de
    `tools/list`.

    Sin la firma solo se ve la descripción de una línea, no los parámetros.
    """
    schema = h.get("inputSchema") or {}
    props = schema.get("properties") or {}
    requeridos = set(schema.get("required") or [])
    partes = []
    for nombre_p, spec in props.items():
        if not isinstance(spec, dict):
            continue
        tipo = spec.get("type", "any")
        if nombre_p in requeridos:
            partes.append(f"{nombre_p}: {tipo} [requerido]")
        elif "default" in spec:
            partes.append(f"{nombre_p}: {tipo} = {spec['default']!r}")
        else:
            partes.append(f"{nombre_p}: {tipo} (opcional)")
    return f"{h.get('name', '?')}({', '.join(partes)})"


def formatear_catalogo(herramientas: List[Dict[str, Any]]) -> str:
    """Catálogo de un MCP con el `inputSchema` de cada herramienta.
    Lo usan `MCPManager.describir` y `escribir_skill`.
    """
    lineas = []
    for h in herramientas:
        firma = _firma_herramienta(h)
        desc = (h.get("description") or "").strip()
        lineas.append(f"- **`{firma}`**: {desc}" if desc else f"- **`{firma}`**")
    return "\n".join(lineas)


class MCPManager:
    """Punto único de acceso a los servidores MCP instalados. Vive mientras Atlas corre."""

    def __init__(self):
        self._servidores: Dict[str, _ServidorMCP] = {}

    # Registro en disco

    def listar_todos(self) -> Dict[str, Any]:
        return _cargar_registro()["mcpServers"]

    def listar_activos(self) -> List[str]:
        return [n for n, c in self.listar_todos().items() if c.get("activo", True)]

    def registrar(self, nombre: str, command: str, args: Optional[List[str]] = None,
                  env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None,
                  origen_url: str = "", activo: bool = True) -> None:
        """Añade o reemplaza una entrada sin comprobar que el servidor arranque.
        Quien llama prueba `herramientas_de` y, si falla, deshace con
        `desregistrar(nombre)`.

        Una entrada previa con el mismo nombre se pierde.
        """
        registro = _cargar_registro()
        entrada = {
            "command": command,
            "args": args or [],
            "env": env or {},
            "activo": activo,
            "origen_url": origen_url,
        }
        if cwd:
            entrada["cwd"] = cwd
        registro["mcpServers"][nombre] = entrada
        _guardar_registro(registro)

    async def activar(self, nombre: str) -> str:
        registro = _cargar_registro()
        if nombre not in registro["mcpServers"]:
            return f"❌ No existe ningún MCP registrado con el nombre '{nombre}'."
        registro["mcpServers"][nombre]["activo"] = True
        _guardar_registro(registro)
        try:
            await self.conectar(nombre)
        except Exception as e:
            return f"⚠️ '{nombre}' marcado como activo, pero no arrancó todavía: {e}"
        return f"✅ MCP '{nombre}' activo."

    async def desactivar(self, nombre: str) -> str:
        registro = _cargar_registro()
        if nombre in registro["mcpServers"]:
            registro["mcpServers"][nombre]["activo"] = False
            _guardar_registro(registro)
        if nombre in self._servidores:
            await self._servidores[nombre].desconectar()
            del self._servidores[nombre]
        return f"🔌 MCP '{nombre}' desactivado."

    def quitar_del_registro(self, nombre: str) -> bool:
        """Edita solo el JSON, sin tocar el proceso vivo: la parte síncrona de
        `eliminar()`.
        """
        registro = _cargar_registro()
        existia = registro["mcpServers"].pop(nombre, None) is not None
        if existia:
            _guardar_registro(registro)
            _borrar_skill_generada(nombre)
        return existia

    def desregistrar(self, nombre: str) -> bool:
        """Quita del registro una entrada que no arrancó, sin tocar procesos.
        Devuelve si la entrada existía.
        """
        return self.quitar_del_registro(nombre)

    async def eliminar(self, nombre: str) -> str:
        """Quita un servidor del registro por completo y mata su proceso si estaba vivo."""
        self.quitar_del_registro(nombre)
        await self.desconectar_si_vivo(nombre)
        return f"🗑️ MCP '{nombre}' eliminado del registro."

    async def desconectar_si_vivo(self, nombre: str) -> None:
        """Mata el proceso de un servidor si sigue corriendo, sin tocar el registro."""
        servidor = self._servidores.pop(nombre, None)
        if servidor:
            await servidor.desconectar()

    # Conexión y uso

    async def conectar(self, nombre: str) -> _ServidorMCP:
        if nombre in self._servidores and self._servidores[nombre].conectado:
            return self._servidores[nombre]
        config = self.listar_todos().get(nombre)
        if config is None:
            raise ValueError(f"No existe ningún MCP registrado con el nombre '{nombre}'.")
        servidor = self._servidores.get(nombre) or _ServidorMCP(nombre, config)
        self._servidores[nombre] = servidor
        await servidor.conectar()
        return servidor

    async def herramientas_de(self, nombre: str) -> List[Dict[str, Any]]:
        servidor = await self.conectar(nombre)
        return servidor.herramientas

    async def llamar_herramienta(self, nombre_servidor: str, herramienta: str,
                                  argumentos: Dict[str, Any],
                                  timeout: Optional[float] = None) -> Any:
        """`timeout` opcional en segundos; ver `_ServidorMCP.llamar`."""
        servidor = await self.conectar(nombre_servidor)
        return await servidor.llamar(herramienta, argumentos, timeout=timeout)

    async def describir(self, nombre: str) -> str:
        """Texto con las herramientas de un MCP, para inyectar en el prompt
        (`mcp_context`).
        """
        try:
            herramientas = await self.herramientas_de(nombre)
        except Exception as e:
            return f"⚠️ No se pudo conectar al MCP '{nombre}': {e}"
        if not herramientas:
            return f"El MCP '{nombre}' no reporta ninguna herramienta."
        return (f"🔌 HERRAMIENTAS DEL MCP '{nombre}' (llámalas con `mcp_call`):\n"
                + formatear_catalogo(herramientas))


def id_skill_mcp(nombre: str) -> str:
    """Id de la habilidad de un MCP: `mcp_` + su nombre limpio.
    Se genera solo aquí para que el orquestador lo compare igual al cargar.
    """
    import re as _re
    return "mcp_" + (_re.sub(r'[^\w\-]', '_', (nombre or "").strip().lower()).strip('_') or "servidor")


# Marca las habilidades escritas por `escribir_skill`: solo las marcadas puede borrar Atlas.
_MARCA_DE_SKILL_GENERADA = "Archivo generado solo por Atlas"


def _borrar_skill_generada(nombre: str) -> bool:
    """Borra la skill de catálogo de un MCP ya desregistrado, solo si lleva
    `_MARCA_DE_SKILL_GENERADA`; una escrita a mano no se toca. Nunca lanza.
    """
    try:
        from modulos.skills_installer import SKILLS_DIR
        ruta = os.path.join(SKILLS_DIR, f"{id_skill_mcp(nombre)}.md")
        with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
            if _MARCA_DE_SKILL_GENERADA not in f.read():
                return False
        os.remove(ruta)
        return True
    except OSError:
        return False
    except Exception:
        return False


def escribir_skill(nombre: str, herramientas: List[Dict[str, Any]]) -> str:
    """Genera la skill de catálogo de un MCP desde `tools/list`; se regenera entera
    en cada registro (a diferencia de `skills_installer.py`).

    Devuelve el nombre del archivo, bajo `prompts/os_developer/skills/`.
    """
    from modulos.skills_installer import SKILLS_DIR

    archivo = f"{id_skill_mcp(nombre)}.md"
    ruta = os.path.join(SKILLS_DIR, archivo)

    cuerpo_herramientas = (formatear_catalogo(herramientas) if herramientas
                           else "_Este servidor no reportó ninguna herramienta._")

    descripcion = (f'Herramientas del servidor MCP "{nombre}" ({len(herramientas)} disponibles). '
                   f'Se usan con la herramienta `mcp_call`.')

    contenido = f"""---
name: MCP: {nombre}
description: {descripcion}
enabled: true
---

# Servidor MCP: {nombre}

{_MARCA_DE_SKILL_GENERADA} al registrar este MCP (ver
`core/mcp_client.py::escribir_skill`) -- se reescribe entero cada vez que se
vuelve a registrar el servidor, así que no tiene sentido editarlo a mano.

Se llama con la herramienta `mcp_call`: pon el nombre exacto de una
herramienta de abajo en `herramienta`, y sus parámetros (si necesita) como
texto JSON en `argumentos`. Si esta misión tiene más de un MCP activo a la
vez, indica también `servidor: "{nombre}"`.

## Herramientas disponibles

{cuerpo_herramientas}
"""
    os.makedirs(SKILLS_DIR, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(contenido)
    return archivo


# Instancia única del gestor de MCP para todo el proceso.
mcp_manager = MCPManager()
