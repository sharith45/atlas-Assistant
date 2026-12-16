"""Presupuesto de turnos y ancla de memoria de las misiones largas."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


# Presupuesto de turnos

_BASE_BUDGET: Dict[int, int] = {
    1: 15,   # Consultas simples, abrir apps, comandos sueltos.
    2: 35,   # Scripts de uno o pocos archivos.
    3: 70,   # Proyectos multiarchivo, APIs, integraciones.
}

# Cada prórroga toma su tamaño de la tarea (`tamano_prorroga`).
_MAX_EXTENSIONS = 3

# Si en esta cantidad de turnos seguidos no se registra ningún progreso, se
# considera que el agente está dando vueltas y no se concede más presupuesto.
_STALL_LIMIT = 8


@dataclass
class TurnBudget:
    """Cuántos turnos puede gastar una misión, y si merece más.

    Prórroga solo por progreso observable (tarea, archivo nuevo, prueba que pasa); repetir un
    intento no cuenta.
    """

    complexity: int = 2
    limit: int = 0
    extensions_granted: int = 0
    # Jornada de partida, de la que sale el tamaño de cada prórroga.
    base: int = 0
    turns_since_progress: int = 0
    # Hitos ya alcanzados: decide si algo cuenta como avance nuevo.
    # El checkpoint los guarda.
    _hitos_vistos: Set[str] = field(default_factory=set, repr=False)

    def __post_init__(self):
        if not self.limit:
            self.limit = _BASE_BUDGET.get(int(self.complexity or 2), _BASE_BUDGET[2])
        if not self.base:
            self.base = self.limit

    # Registro de progreso

    def record_progress(self, descripcion: str) -> None:
        """Anota un avance y reinicia el contador de estancamiento, solo si es nuevo.

        Ejecutar un comando no cuenta por sí solo: solo cuenta lo que no se había hecho antes.
        """
        if descripcion in self._hitos_vistos:
            return
        self._hitos_vistos.add(descripcion)
        self.turns_since_progress = 0

    def record_turn(self) -> None:
        self.turns_since_progress += 1

    @property
    def is_stalled(self) -> bool:
        return self.turns_since_progress >= _STALL_LIMIT

    # Prórrogas

    def can_extend(self) -> bool:
        return self.extensions_granted < _MAX_EXTENSIONS and not self.is_stalled

    def tamano_prorroga(self, pendientes: int = 0) -> int:
        """Turnos que da una prórroga: la mitad de la jornada de partida y, como mínimo, 3 por tarea
        pendiente, sin pasar de la jornada.

        Un encargo de 15 turnos gana 7; uno de 70, gana 35.
        """
        base = int(self.base or _BASE_BUDGET.get(int(self.complexity or 2), _BASE_BUDGET[2]))
        return max(5, min(base, max(base // 2, 3 * max(0, int(pendientes or 0)))))

    @staticmethod
    def techo(base: int) -> int:
        """Lo más que puede llegar a durar una jornada de `base` turnos con todas sus prórrogas."""
        base = int(base or 0)
        return base + _MAX_EXTENSIONS * max(5, base)

    def extend(self, pendientes: int = 0) -> int:
        """Concede una prórroga y devuelve el nuevo límite."""
        if not self.can_extend():
            return self.limit
        self.extensions_granted += 1
        self.limit += self.tamano_prorroga(pendientes)
        return self.limit

    def exhaustion_reason(self) -> str:
        """Por qué no se concede más presupuesto. Va al reporte final."""
        if self.is_stalled:
            return (
                f"la misión lleva {self.turns_since_progress} turnos sin progreso medible "
                f"(ninguna tarea completada, ningún archivo nuevo, ninguna página auditada), "
                f"así que se detuvo para no seguir gastando en un bucle"
            )
        if self.extensions_granted >= _MAX_EXTENSIONS:
            return (
                f"se agotaron las {_MAX_EXTENSIONS} prórrogas disponibles "
                f"({self.limit} turnos en total)"
            )
        return f"se alcanzó el límite de {self.limit} turnos"


# Ancla de misión

def sin_secretos(texto: str) -> str:
    """Lo que se anota de un comando no lleva contraseñas ni tokens: va al parte y a la misión siguiente."""
    t = str(texto or "")
    t = re.sub(r"(?i)\b(password|passwd|pwd|contrasena|contraseña|clave|token|secret|api[_-]?key)\b(\s*[=:]\s*)\S+", r"\1\2[oculto]", t)
    t = re.sub(r"(://[^/\s:@]+:)[^@\s]+@", r"\1[oculto]@", t)
    t = re.sub(r"(?i)(\bbearer\s+)\S+", r"\1[oculto]", t)
    t = re.sub(r"(\s-p)[^\s-]\S*", r"\1[oculto]", t)
    return re.sub(r"\b(?:sk|ghp|gho|github_pat|xox[bap])[-_][A-Za-z0-9_-]{10,}", "[oculto]", t)


@dataclass
class MissionAnchor:
    """Hechos verificados de la misión que sobreviven a la compactación.

    Solo guarda lo comprobado en disco o en la salida real de un comando; no intenciones ni
    promesas.
    """

    objetivo: str = ""
    workspace: str = ""
    habilidades: List[str] = field(default_factory=list)
    """Habilidades activas de la misión. Sus directivas viajan en el prompt del
    sistema, que la compactación no toca — pero el agente **razona** sobre lo que
    tiene delante, y tras varias compactaciones deja de mencionarlas y vuelve a
    sus hábitos por defecto. Recordar cuáles están cargadas mantiene viva la
    obligación de aplicarlas."""
    pedido_literal: str = ""
    """Lo que escribió el usuario, tal cual. `objetivo` es la redacción de Atlas, y mandan sus palabras."""
    correcciones: List[str] = field(default_factory=list)
    """Lo que el usuario corrigió a mitad de misión: sobrevive a las compactaciones y manda sobre el objetivo."""
    cambios: List[Dict[str, Any]] = field(default_factory=list)
    """Los comandos que pudieron cambiar el equipo. Es lo que el parte final le cuenta al usuario."""
    fuentes_abiertas: List[str] = field(default_factory=list)
    """Las URL que `webfetch` abrió de verdad; sobreviven a un «continúa»."""
    fuentes_intentadas: List[str] = field(default_factory=list)
    """Las URL que se intentó abrir, salieran bien o mal: solo de esas se puede decir que no se pudo."""
    busquedas: int = 0
    fuentes_compiladas: List[str] = field(default_factory=list)
    """Los ficheros que compiló a un documento (su JSON, su HTML): de ahí salen las referencias que se comprueban."""
    html_de_pdf: List[str] = field(default_factory=list)
    archivos_creados: Set[str] = field(default_factory=set)
    archivos_modificados: Set[str] = field(default_factory=set)
    turnos_archivo: Dict[str, int] = field(default_factory=dict)
    """Turno de la PRIMERA escritura. Es lo que se le dice al agente cuando
    reescribe algo suyo: "lo escribiste en el turno 12"."""
    ultimos_turnos_archivo: Dict[str, int] = field(default_factory=dict)
    """Turno de la ÚLTIMA escritura o edición. Es lo que lee la brújula para saber
    en qué capa se está trabajando AHORA. Sin este segundo diccionario, pulir un
    CSS ya escrito no contaba como escritura —el primero solo guarda el estreno—
    y la fase saltaba a "ejecutar" con el diseño a medias."""
    comandos_ok: List[str] = field(default_factory=list)
    fotos_miradas: List[Dict[str, Any]] = field(default_factory=list)
    """Capturas que el modelo llegó a VER, no las que se tomaron.

    La imagen no se queda para siempre en el historial --son megas de base64:
    las últimas viven mientras caben y ninguna llega al compactador
    ni al checkpoint, que es para lo que existe `_sin_imagenes`--, pero el
    *haberla mirado* sí tiene que quedarse. Sin esto, al retirarse la imagen no quedaba rastro de nada: el
    agente no recordaba haber mirado y volvía a fotografiar lo mismo."""

    _MAX_LISTADO = 12
    # Los archivos creados tienen su propio tope, más alto: la lista evita rehacer
    # trabajo, así que no conviene recortarla.
    _MAX_ARCHIVOS = 80

    # Registro

    def record_file(self, target: str, creado: bool, turno: int = 0) -> None:
        if not target:
            return
        nombre = str(target).replace("\\", "/")
        if creado and nombre not in self.archivos_modificados:
            self.archivos_creados.add(nombre)
        elif not creado:
            self.archivos_modificados.add(nombre)
        # Turno de la primera escritura de cada archivo, para decir cuándo fue.
        if turno and nombre not in self.turnos_archivo:
            self.turnos_archivo[nombre] = turno
        if turno:
            self.ultimos_turnos_archivo[nombre] = turno

    def record_photo(self, nombre: str, url: str = "", turno: int = 0) -> None:
        """Registra una captura que el modelo ha recibido.

        Se llama al entrar la imagen en el historial, no al tomarla: lo no enviado no cuenta como
        visto.
        """
        if not nombre:
            return
        clave = str(nombre).replace("\\", "/")
        sitio = str(url or "")
        for foto in self.fotos_miradas:
            if foto.get("nombre") == clave and foto.get("url") == sitio:
                foto["turno"] = turno or foto.get("turno", 0)
                foto["veces"] = int(foto.get("veces", 1)) + 1
                return
        self.fotos_miradas.append(
            {"nombre": clave, "url": sitio, "turno": turno, "veces": 1})

    def record_command(self, command: str) -> None:
        if not command:
            return
        cmd = " ".join(str(command).split())[:120]
        if cmd not in self.comandos_ok:
            self.comandos_ok.append(cmd)

    # Reinyección

    def render(self, todo_summary: str = "", turno: int = 0, limite: int = 0) -> str:
        """Bloque compacto para reinyectar tras compactar el historial."""
        lineas = ["=== ANCLA DE MISIÓN (hechos verificados, no resumen) ==="]

        if self.pedido_literal:
            lineas.append(f"Lo que pidió el usuario, en sus palabras (manda sobre el objetivo): «{self.pedido_literal}»")
        if self.objetivo:
            lineas.append(f"Objetivo: {self.objetivo}")
        for c in self.correcciones[-6:]:
            lineas.append(f"CORRECCIÓN DEL USUARIO (manda sobre todo lo anterior): «{c}»")
        if self.workspace:
            lineas.append(f"Workspace: {self.workspace}")
        if self.habilidades:
            lineas.append(
                f"Habilidades activas: {', '.join(sorted(self.habilidades))} "
                f"— sus directivas siguen vigentes; aplícalas."
            )
        if turno and limite:
            lineas.append(f"Turno {turno} de {limite}.")

        if todo_summary:
            lineas.append("")
            lineas.append(todo_summary)

        if self.archivos_creados:
            lineas.append("")
            lineas.append(
                f"Los {len(self.archivos_creados)} archivos siguientes YA EXISTEN en el disco. "
                f"NO los vuelvas a escribir; si necesitas cambiar uno, léelo primero:"
            )
            # No se recorta la lista de archivos creados: sin ella el agente reescribe
            # archivos que no ve, lo que cuesta más tokens que listar sus nombres.
            for f in sorted(self.archivos_creados)[: self._MAX_ARCHIVOS]:
                lineas.append(f"   • {f}")
            if len(self.archivos_creados) > self._MAX_ARCHIVOS:
                lineas.append(f"   • … y {len(self.archivos_creados) - self._MAX_ARCHIVOS} más")

        if self.archivos_modificados:
            lineas.append("")
            lineas.append("Archivos ya modificados en esta misión:")
            for f in sorted(self.archivos_modificados)[: self._MAX_LISTADO]:
                lineas.append(f"   • {f}")

        if self.comandos_ok:
            lineas.append("")
            lineas.append("Comandos ya ejecutados con éxito (no los repitas a ciegas):")
            for c in self.comandos_ok[-self._MAX_LISTADO:]:
                lineas.append(f"   • {c}")

        if self.fotos_miradas:
            lineas.append("")
            lineas.append(
                "Capturas que YA HAS MIRADO. Si alguna sigue en tu historial, sirve para "
                "comparar; las demás se retiraron porque pesan megas, y de esas queda lo que "
                "anotaste en tu respuesta de ese turno. NO vuelvas a fotografiar lo mismo si no "
                "has cambiado el fichero:"
            )
            for foto in self.fotos_miradas[-self._MAX_LISTADO:]:
                donde = f" de {foto['url']}" if foto.get("url") else ""
                veces = int(foto.get("veces", 1))
                repe = f" (ya la has mirado {veces} veces)" if veces > 1 else ""
                lineas.append(
                    f"   • {foto.get('nombre', '?')}{donde} — turno {foto.get('turno', '?')}{repe}"
                )

        lineas.append("")
        lineas.append(
            "Estos datos se comprobaron contra el disco y la salida real de los comandos. "
            "Si el resumen anterior los contradice, manda esta ancla."
        )
        lineas.append("=" * 55)
        return "\n".join(lineas)

    @property
    def is_empty(self) -> bool:
        return not (self.archivos_creados or self.archivos_modificados
                    or self.comandos_ok or self.fotos_miradas)

    def turno_de_archivo_propio(self, target: str) -> Optional[int]:
        """Turno de la primera escritura de `target` por la misión; None si el archivo vino de
        fuera.

        0 si se anotó sin turno.
        """
        if not target:
            return None
        nombre = str(target).replace("\\", "/")
        propios = self.archivos_creados | self.archivos_modificados
        if nombre not in propios:
            # Una ruta se compara con los archivos propios por nombre de fichero solo si el
            # nombre es único; si coincide con varios, no se considera propio.
            base = nombre.rsplit("/", 1)[-1]
            iguales = [p for p in propios if p.rsplit("/", 1)[-1] == base]
            if len(iguales) != 1:
                return None
            nombre = iguales[0]
        return int(self.turnos_archivo.get(nombre)
                   or self.ultimos_turnos_archivo.get(nombre) or 0)


def cola_de_lectura_parcial(anchor, target: str, leidas: int, total: int) -> str:
    """Aviso para una lectura por rango que no llega al final.

    Solo para archivos de fuera (especificaciones, rúbricas, guías), no los que escribió el
    agente.
    """
    restantes = total - leidas
    turno = anchor.turno_de_archivo_propio(target) if anchor is not None else None
    if turno is not None:
        cuando = f" en el turno {turno}" if turno else ""
        return (
            f"\n\n📝 [ESTE ARCHIVO LO ESCRIBISTE TÚ]: '{target}' es tuyo, lo escribiste{cuando} "
            f"en esta misión (has visto hasta la línea {leidas} de {total}). NO hace falta que lo "
            f"releas entero ni que reconstruyas de memoria lo que ya sabes: si necesitas cambiar "
            f"algo, aplica el parche directamente; si necesitas un fragmento exacto, pide sólo ese "
            f"rango."
        )
    return (
        f"\n\n🚨 [DOCUMENTO INCOMPLETO - LECTURA PARCIAL]: Has leído hasta la línea {leidas} de {total} (quedan {restantes} líneas pendientes). "
        f"Si este archivo es una especificación, guía académica, rúbrica o documento de requisitos, DEBES continuar leyendo "
        f"(start_line={leidas + 1}) hasta llegar al final antes de construir, para no omitir entregables obligatorios "
        "(informes técnicos en Word/PDF, evidencias visuales, capturas de pantalla, diagramas y matrices de evaluación)."
    )
