"""Módulo de búsqueda web rápida por API, sin navegador visible para el agente."""
import asyncio
import json
import logging
import re
import time
import urllib.parse
from types import SimpleNamespace
from typing import Optional
from rich.console import Console
from rich.panel import Panel

console = Console()
# Logger del motor de búsqueda: es el único que atlas.py sube a INFO, para que
# las etapas salgan por la terminal y la GUI sin ruido de más.
logger = logging.getLogger("atlas_nexus_v5")

# Referencias vivas a los aprendizajes del córtex lanzados en segundo plano.
# Sin ellas, una tarea puede recolectarse a medias y perder el aprendizaje.
_APRENDIZAJES_EN_CURSO: set = set()

# Los cinco verbos son `None` hasta la primera búsqueda; `_hay_buscador()` los carga.
# `server.py` arrastra dependencias pesadas.
web_search = web_scrape = web_crawl = web_map = web_batch_scrape = None
_VERBOS = ("web_search", "web_scrape", "web_crawl", "web_map", "web_batch_scrape")
_buscador_cargado = None


# Motivo por el que no hay buscador, con el error real de importación
# (p. ej. una versión de `mcp` incompatible).
_motivo_sin_buscador = ""


def _hay_buscador() -> bool:
    """Trae `server.py` la primera vez. Devuelve si hay buscador disponible."""
    global _buscador_cargado, _motivo_sin_buscador
    if _buscador_cargado is None:
        try:
            from browser.search import server as _s
            for _n in _VERBOS:
                globals()[_n] = getattr(_s, _n)
            _buscador_cargado = True
        except Exception as e:
            # Se captura `Exception` y no solo `ImportError`: una dependencia que falla al
            # importarse también deja el buscador inservible.
            _buscador_cargado = False
            _motivo_sin_buscador = f"{type(e).__name__}: {e}"
            logger.error(f"[BUSQUEDA] El motor de busqueda no carga -> {_motivo_sin_buscador}")
    return _buscador_cargado


def motivo_sin_buscador() -> str:
    """Devuelve el motivo por el que no hay buscador."""
    return _motivo_sin_buscador


def calentar_buscador() -> None:
    """Carga el buscador en segundo plano, para que la primera búsqueda no espere."""
    try:
        _hay_buscador()
    except Exception:
        pass


# Marcas internas de los resultados y del consejo al sub-agente; no son para el usuario.
# Se declaran aquí, junto a quien las escribe.
MARCA_RESULTADO = "[RESULTADO MÓDULO WEB"

# Prefijo de una entrega real del sub-agente (formato en `prompts/api/fast_search.md`).
# Sirve para distinguirla de un aviso de fin.
MARCA_ENTREGA = "📊 Datos:"
MARCA_RESUMEN_IA = "🤖 RESUMEN INTELIGENCIA ARTIFICIAL:"
CONSEJO_SUBAGENTE = (
    "\n\nℹ [CONSEJO ESTRATÉGICO]: Estas son las páginas ya leídas, con su contenido. "
    "Saca de aquí el dato pedido y termina con DONE en este mismo turno: no repitas la "
    "búsqueda ni vuelvas a raspar estas páginas. Si el dato no está, dilo en DONE."
)

# Tope del contenido de cada página que viaja al sub-agente, para que una
# página larga no ocupe el contexto del turno.
_TOPE_CONTENIDO_POR_FUENTE = 2500


def fuentes_leidas(texto: str) -> list:
    """Los dominios que aparecen en un bloque de resultados, sin repetir."""
    dominios = []
    for url in re.findall(r"\((https?://[^\s)]+)\)", texto or ""):
        dominio = urllib.parse.urlparse(url).netloc
        if dominio and dominio not in dominios:
            dominios.append(dominio)
    return dominios


def vistazo_datos(texto: str, ancho: int = 150) -> str:
    """Resumen de una línea del bloque de resultados, para el log: salta las cabeceras y recorta a
    `ancho` caracteres.
    """
    if not texto:
        return ""
    _CABECERAS = ("Resultados de búsqueda web", "⏱ Tiempo:", "🌐 RESULTADOS WEB",
                  "📍 RESULTADOS DE MAPAS", MARCA_RESULTADO, MARCA_RESUMEN_IA)
    for linea in limpiar_andamiaje(texto).splitlines():
        limpia = linea.strip()
        # El titular de cada resultado es un enlace Markdown: informativo para saber
        # de dónde salió, pero el dato viene en la línea de contenido siguiente.
        if not limpia or limpia.startswith(_CABECERAS) or limpia.startswith(("1. [", "2. [", "3. [")):
            continue
        return limpia[:ancho] + ("…" if len(limpia) > ancho else "")
    return ""


def solo_fuentes(texto: str) -> str:
    """Devuelve solo las fuentes, sin el contenido de las páginas: el sub-agente ya extrajo los
    datos. Los resultados de mapas no se tocan; su bloque estructurado es el dato en sí.
    """
    if not texto:
        return ""
    lineas, en_seccion_web = [], False
    for linea in texto.splitlines():
        if linea.startswith("🌐 RESULTADOS WEB:"):
            en_seccion_web = True
            lineas.append(linea)
            continue
        if en_seccion_web:
            # El cuerpo de cada resultado va indentado (ver web_search_api); el titular no.
            if linea.startswith("   "):
                continue
            if linea.strip() and not linea[0].isdigit():
                en_seccion_web = False
        lineas.append(linea)
    return "\n".join(lineas).strip()


def limpiar_andamiaje(texto: str) -> str:
    """Quita las marcas internas del módulo de búsqueda.
    Se aplica al pasar del sub-agente al agente conversacional: solo deben cruzar los datos.
    """
    if not texto:
        return ""
    limpio = texto.replace(CONSEJO_SUBAGENTE, "").replace(MARCA_RESUMEN_IA, "")
    # La cabecera incluye el tiempo entre paréntesis, así que se corta hasta el
    # cierre `]:` en vez de reconstruir la cadena exacta.
    if MARCA_RESULTADO in limpio:
        _, _, resto = limpio.partition(MARCA_RESULTADO)
        _, cierre, tras_cierre = resto.partition("]:")
        if cierre:
            limpio = tras_cierre
    return limpio.strip()


class SearchModule:
    """Cliente de búsqueda rápida que consume el servidor MCP de búsqueda.
    No abre navegador visible: usa APIs internas (Brave, etc.) y el servidor MCP.
    """

    def __init__(self):
        # URL de la API del servidor de búsqueda (si se usa el worker_duck_ai.py)
        self.api_url = "http://127.0.0.1:8000/chat"
        self.last_url = None
        # Posición del usuario en el turno, {"lat":..., "lon":...}. Se limpia al final del turno.
        # Viaja como dato, nunca dentro del texto de la consulta.
        self.user_location = None

    def _punto(self, coords) -> Optional[str]:
        """Devuelve "lat,lon" si `coords` trae coordenadas utilizables, o None si no.
        La validación la comparten las rutas de Maps, para que no haya dos copias.
        """
        try:
            lat, lon = [c.strip() for c in str(coords).split(",")]
            float(lat), float(lon)
        except (ValueError, AttributeError):
            return None
        return f"{lat},{lon}"

    def _origen(self) -> Optional[str]:
        """La posición del usuario como "lat,lon", o None si no se conoce."""
        if not self.user_location:
            return None
        return f"{self.user_location['lat']},{self.user_location['lon']}"

    def _url_ruta_hasta(self, coords_destino: str) -> Optional[str]:
        """URL de Google Maps con la ruta desde el usuario hasta `coords_destino`.
        Devuelve None si falta la posición o el destino no tiene coordenadas: es mejor no
        ofrecer ruta que partir de un punto erróneo.
        """
        origen, destino = self._origen(), self._punto(coords_destino)
        if not origen or not destino:
            return None
        return f"https://www.google.com/maps/dir/{origen}/{destino}/?hl=es"

    def _url_mapa_con_todos(self, coords_lista) -> Optional[str]:
        """URL de Google Maps con la posición del usuario y los destinos. Admite diez paradas con el
        origen: corta a nueve destinos. Con menos de dos devuelve None; para uno basta
        `_url_ruta_hasta`.
        """
        origen = self._origen()
        if not origen:
            return None
        puntos = [p for p in (self._punto(c) for c in coords_lista) if p]
        if len(puntos) < 2:
            return None
        return ("https://www.google.com/maps/dir/" + origen + "/"
                + "/".join(puntos[:9]) + "/?hl=es")

    def _alimentar_cortex(self, estado, query: str, resumen: str) -> None:
        """Registra la búsqueda en el córtex con su propio estado, no el del engine compartido.
        `resumen` es un dato ya extraído o vacío; si va vacío no pisa el dato conocido.
        Nunca propaga excepciones.
        """
        try:
            from browser.search.server import source_cortex
            # Con fuente ya conocida se refresca su dato (actualizar_resultado no escribe
            # vacíos). Si no, el modelo elige qué página raspada merece recordarse.
            cortex_id = getattr(estado, "ultimo_cortex_id", None)
            if cortex_id:
                source_cortex.actualizar_resultado(cortex_id, resumen)
                return
            candidatos = getattr(estado, "ultimos_candidatos", None)
            if not candidatos:
                return
            from core.api_client import NvidiaAPI
            tarea = asyncio.create_task(source_cortex.maybe_register(
                query=query, primary_intent=getattr(estado, "ultima_intencion", None) or "GENERAL",
                candidatos=candidatos, api=NvidiaAPI.compartido("fast_search"), resultado_obtenido=resumen,
            ))
            # Se guarda la referencia hasta que la tarea termina: sin ella puede recolectarse a
            # medias.
            _APRENDIZAJES_EN_CURSO.add(tarea)
            tarea.add_done_callback(_APRENDIZAJES_EN_CURSO.discard)
        except Exception as e_cortex:
            logger.debug(f"[Córtex] No se pudo registrar el aprendizaje: {e_cortex}")

    async def web_search_api(self, query: str, has_plan: bool = False, gui=None) -> str:
        """Búsqueda web rápida: devuelve los resultados formateados para el agente.
        `gui` (opcional) muestra el progreso en vivo.
        """
        # La consulta no se muestra aquí: el panel de arranque de la misión ya la
        # muestra (core/conversational_loop.py) y la tarjeta en vivo la repite.
        from core.search_view import emit_search_start, emit_search_stage, emit_search_finish
        search_block_id = emit_search_start(gui, query)

        try:
            with console.status("[green]🌐 Iniciando motor de inteligencia web...[/green]") as status:
                # No se adivina la categoría por palabras clave: sería estático y podría mentir.
                # El progreso lo muestra la tarjeta en vivo (core/search_view.py).
                status.update(f"[bold green]Investigando '{query}' en la web...[/bold green]")

                if not _hay_buscador():
                    return (" Error: el motor de búsqueda no está disponible en esta máquina "
                            f"({motivo_sin_buscador() or 'motivo desconocido'}). "
                            "Revisa las dependencias del servidor; el resto de Atlas sigue funcionando.")

                def reportar_etapa(texto: str) -> None:
                    """Reporta cada hito real del motor en los sitios donde se muestra el progreso.
                    """
                    status.update(f"[bold green]{texto.capitalize()}...[/bold green]")
                    emit_search_stage(gui, search_block_id, texto)
                    logger.info(f"⚙️ [BÚSQUEDA] {texto}")

                start_time = time.time()
                result = await web_search(query, format="json", user_location=self.user_location,
                                          on_stage=reportar_etapa)
                elapsed = round(time.time() - start_time, 2)
                # Copia el estado de esta búsqueda antes del siguiente await. El engine es uno
                # solo para todo el proceso y otra búsqueda puede cambiar sus atributos.
                from browser.search.server import engine as engine_mod
                estado = SimpleNamespace(
                    ultima_via=getattr(engine_mod, "ultima_via", None),
                    ultima_intencion=getattr(engine_mod, "ultima_intencion", None),
                    ultimo_cortex_id=getattr(engine_mod, "ultimo_cortex_id", None),
                    ultimos_candidatos=list(getattr(engine_mod, "ultimos_candidatos", None) or []),
                )

            if not result:
                return " Error del Módulo: No se obtuvo información."

            try:
                results_list = json.loads(result)
            except json.JSONDecodeError:
                truncated = result[:3000] + "\n... (resultado truncado)" if len(result) > 3000 else result
                return f"🛰️ {MARCA_RESULTADO} ({elapsed}s)]: {truncated}"

            # Nombre legible de cada vía para el resumen de cierre.
            _VIA_LEGIBLE = {
                "weather_api": "datos meteorológicos en vivo",
                "maps_lugar": "lugares desde tu ubicación en Google Maps",
                "maps_ruta": "ruta en Google Maps",
                "wikipedia": "Wikipedia",
                "cortex": "una fuente que ya conocía",
                "full": "búsqueda web completa",
            }
            _via = estado.ultima_via
            _detalle_via = _VIA_LEGIBLE.get(_via)
            emit_search_stage(
                gui, search_block_id,
                f"{len(results_list)} resultados · {_detalle_via}" if _detalle_via
                else f"{len(results_list)} resultados encontrados"
            )

            # Resumen de cierre: vía, páginas leídas (no filas) y tiempo. Una consulta de
            # precio hace dos pasadas sobre la misma página, así que se cuentan páginas.
            _paginas = []
            for r in results_list:
                dominio = urllib.parse.urlparse(r.get("url", "")).netloc
                if dominio and dominio not in _paginas:
                    _paginas.append(dominio)
            _cuantas = f"{len(_paginas)} página{'s' if len(_paginas) != 1 else ''} leída{'s' if len(_paginas) != 1 else ''}"
            logger.info(
                f"📋 [BÚSQUEDA] Resuelta por {_detalle_via or _via or 'vía desconocida'}"
                f" · {_cuantas} ({', '.join(_paginas) or 'ninguna'})"
                f" · {elapsed}s"
            )

            resumen_ia = ""
            try:
                from browser.search.server import engine, SearchResult, ContentType, SearchProvider
                reconstructed_results = []
                for r in results_list:
                    # Los enums llegan por su `.value` (ver ReportFormatter.format_json), así que
                    # se reconstruyen por valor: ContentType("maps_result").
                    c_type_str = r.get("content_type", ContentType.ORGANIC_RESULT.value)
                    p_str = r.get("provider", SearchProvider.BING.value)
                    try:
                        c_type = ContentType(c_type_str) if isinstance(c_type_str, str) else c_type_str
                    except ValueError:
                        c_type = ContentType.ORGANIC_RESULT
                    try:
                        provider = SearchProvider(p_str) if isinstance(p_str, str) else p_str
                    except ValueError:
                        provider = SearchProvider.BING
                        
                    reconstructed_results.append(SearchResult(
                        title=r.get("title", ""),
                        url=r.get("url", ""),
                        snippet=r.get("snippet", ""),
                        content_type=c_type,
                        provider=provider,
                        relevance_score=r.get("relevance_score", 0.0),
                        metadata=r.get("metadata", {}),
                        extracted_content=r.get("extracted_content"),
                    ))
                
                # Maps y clima llegan estructurados: se llevan enteros, sin resumen.
                # Córtex y Wikipedia dan texto crudo; el bloque lleva 120 caracteres de `snippet`.
                from browser.search.server import _PROVEEDORES_YA_ESTRUCTURADOS
                datos_ya_estructurados = bool(reconstructed_results) and all(
                    r.provider in _PROVEEDORES_YA_ESTRUCTURADOS for r in reconstructed_results
                )

                # Sin plan no se resume: el crudo va al sub-agente, que extrae el dato.
                # En modo plan se redacta el informe, porque los hallazgos se acumulan.
                if datos_ya_estructurados:
                    if not has_plan:
                        console.print("[dim green]⚡ Datos directos y estructurados: no hace falta resumirlos.[/dim green]")
                elif has_plan:
                    emit_search_stage(gui, search_block_id, "redactando el informe")
                    resumen_ia = await engine.generate_search_summary(
                        query, reconstructed_results, informe_extenso=True
                    )

                # Al córtex va solo el dato ya extraído, si lo hay: sin plan no hay ninguno
                # aquí y no se usa el texto crudo (ver `_alimentar_cortex`).
                self._alimentar_cortex(estado, query, resumen_ia)
            except Exception as e:
                if not has_plan:
                    console.print(f"[dim yellow]⚠️ Error generando resumen de IA: {e}[/dim yellow]")

            # Construir resumen estructurado
            summary_lines = [
                f" Resultados de búsqueda web para '{query}':",
                f"⏱ Tiempo: {elapsed}s | Total: {len(results_list)} resultados\n",
            ]

            maps_found = [r for r in results_list if r.get("content_type") == "maps_result"]
            other_results = [r for r in results_list if r.get("content_type") != "maps_result"]

            # Resultados de Google Maps
            if maps_found:
                summary_lines.append("📍 RESULTADOS DE MAPAS / UBICACIONES:")
                coords_con_ruta = []
                for i, place in enumerate(maps_found[:5], 1):
                    metadata = place.get("metadata", {})
                    loc = metadata.get("location", {})

                    # Una ruta no tiene ficha (valoración, dirección, coordenadas): se usa su
                    # contenido.
                    if not loc:
                        detalle = (place.get("extracted_content") or place.get("snippet") or "").strip()
                        summary_lines.append(f"{i}. {place['title']}\n   {detalle}")
                        continue

                    coords = loc.get("coordinates", "N/D")
                    rating = loc.get("rating", "?")
                    address = (loc.get("address") or "").strip()
                    horario = (loc.get("horario") or "").strip()
                    # El motor calcula distancia y puesto si conoce la posición
                    # (`_ordenar_lugares`). Se muestran aquí porque el bloque llega al agente
                    # conversacional.
                    km = metadata.get("distancia_km")
                    campos = [f"⭐ {rating}" if rating not in (None, "?") else None,
                              f"📏 a {km} km" if km is not None else None,
                              f"📍 {address}" if address else None,
                              f"🕐 {horario}" if horario else None]
                    # Marca el lugar pedido: no se deduce del orden de la lista.
                    respuesta = " ← ESTE ES EL QUE SE PIDIÓ" if metadata.get("es_el_mejor") else ""
                    linea = (
                        f"{i}. {place['title']}{respuesta} - " + " - ".join(c for c in campos if c) + "\n"
                        f"   Coordenadas: {coords}"
                    )

                    # La URL de la ruta la construye el sistema, no el modelo; basta con copiarla.
                    ruta_url = self._url_ruta_hasta(coords)
                    if ruta_url:
                        linea += f"\n   Ruta lista para abrir: {ruta_url}"
                        coords_con_ruta.append(coords)
                    summary_lines.append(linea)

                # Mapa único con todos los sitios a la vez, cuando hay más de uno.
                url_todos = self._url_mapa_con_todos(coords_con_ruta)
                if url_todos:
                    summary_lines.append(
                        f"   Todos a la vez en un mapa (tu posición y los "
                        f"{len(coords_con_ruta)} sitios): {url_todos}")
                summary_lines.append("")

            if other_results:
                summary_lines.append("🌐 RESULTADOS WEB:")
                for i, res in enumerate(other_results[:5], 1):
                    # Contenido real, no titular: 120 caracteres no bastan para el sub-agente.
                    cuerpo = (res.get("extracted_content") or res.get("snippet") or "")
                    cuerpo = " ".join(cuerpo.split())[:_TOPE_CONTENIDO_POR_FUENTE]
                    # La URL llega descifrada desde el motor (`decrypt_bing_redirect`): no volver a
                    # decodificarla.
                    url_clean = res.get("url", "")
                    if i == 1:
                        self.last_url = url_clean
                    summary_lines.append(f"{i}. [{res['title']}]({url_clean})\n   {cuerpo}")
                if len(other_results) > 5:
                    summary_lines.append(f"... y {len(other_results) - 5} más.")

            summary = "\n".join(summary_lines)

            # Preview en consola
            if has_plan:
                preview = summary[:500] + "..." if len(summary) > 500 else summary
                console.print(Panel(preview, title="📊 Datos Extraídos", border_style="green"))
            else:
                console.print(f"[dim green]✅ {len(results_list)} resultados obtenidos de la web.[/dim green]")

            educational_note = "" if has_plan else CONSEJO_SUBAGENTE

            summary_with_ai = summary
            if resumen_ia:
                summary_with_ai = f"{MARCA_RESUMEN_IA}\n{resumen_ia}\n\n{summary}"

            return f" {MARCA_RESULTADO} ({elapsed}s)]:\n{summary_with_ai}{educational_note}"

        except Exception as e:
            console.print(f"[red]❌ Error en búsqueda:[/red] {e}")
            return f"❌ Error de conexión con el Módulo de Búsqueda: {e}"
        finally:
            emit_search_finish(gui, search_block_id)

    # `only_main_content` se acepta solo por compatibilidad: el servidor extrae siempre en modo
    # lector, también en `crawl_api` y `batch_scrape_api`.
    async def scrape_api(self, url: str, only_main_content: bool = True, remove_base_64: bool = True) -> str:
        """Extrae el contenido limpio de una URL."""
        self.last_url = url
        if not _hay_buscador():
            return "❌ Error: El servidor de búsqueda no está disponible."
        try:
            return await web_scrape(url, remove_base_64=remove_base_64)
        except Exception as e:
            return f"❌ Error en scrape_api: {e}"

    async def crawl_api(self, url: str, limit: int = 5, only_main_content: bool = True) -> str:
        """Rastrea un sitio web de forma asíncrona."""
        if not _hay_buscador():
            return "❌ Error: El servidor de búsqueda no está disponible."
        try:
            return await web_crawl(url, limit=limit)
        except Exception as e:
            return f"❌ Error en crawl_api: {e}"

    async def map_api(self, url: str, search: Optional[str] = None) -> str:
        """Descubre los enlaces del dominio principal."""
        if not _hay_buscador():
            return "❌ Error: El servidor de búsqueda no está disponible."
        try:
            return await web_map(url, search=search)
        except Exception as e:
            return f"❌ Error en map_api: {e}"

    async def batch_scrape_api(self, urls: str, only_main_content: bool = True) -> str:
        """Raspa múltiples URLs separadas por comas en lote."""
        if not _hay_buscador():
            return "❌ Error: El servidor de búsqueda no está disponible."
        try:
            return await web_batch_scrape(urls)
        except Exception as e:
            return f"❌ Error en batch_scrape_api: {e}"


if __name__ == "__main__":
    import sys
    import asyncio
    
    query = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else "inteligencia artificial"
    
    async def main():
        searcher = SearchModule()
        from browser.search.server import engine
        await engine.initialize_browser_pool(size=2)
        try:
            res = await searcher.web_search_api(query)
            print("\n=== RESULTADO DE PRUEBA ===")
            print(res)
        finally:
            await engine.shutdown()
            
    asyncio.run(main())

