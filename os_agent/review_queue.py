"""Cola de acciones que necesitan un humano y no lo tuvieron en el momento.

Nada de lo que entra aquí se ejecuta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass(frozen=True)
class ParkedAction:
    """Una acción que necesitaba un sí y no lo obtuvo por ausencia."""
    turn: int
    tool: str
    description: str


@dataclass(frozen=True)
class Assumption:
    """Una pregunta que el agente tuvo que responderse solo."""
    turn: int
    question: str


@dataclass
class ReviewQueue:
    """Registro de lo que quedó a la espera de un humano.

    Se consulta al cerrar la misión; vacío si no hizo falta nadie.
    """

    parked: List[ParkedAction] = field(default_factory=list)
    assumptions: List[Assumption] = field(default_factory=list)

    def reset(self) -> None:
        """Vacía el registro al empezar una misión nueva. Lo pendiente de la anterior ya se informó.
        """
        self.parked.clear()
        self.assumptions.clear()

    @property
    def is_empty(self) -> bool:
        return not (self.parked or self.assumptions)

    # Registro

    def aparcada(self, tool: str, description: str) -> Optional[ParkedAction]:
        """La misma acción si ya quedó aparcada en esta misión; `None` si no.

        La coincidencia exige misma herramienta y misma descripción: es lo que el usuario lee y
        autoriza.
        """
        return next((a for a in self.parked if a.tool == tool and a.description == description), None)

    def park(self, turn: int, tool: str, description: str, sin_respuesta: bool = False) -> str:
        """Aparca una acción y devuelve el mensaje para el agente: que siga con el resto.

        Una misma acción no se anota dos veces. Con `sin_respuesta`, el mensaje no asegura que la
        respuesta no llegue.
        """
        previa = self.aparcada(tool, description)
        if previa is not None:
            return (
                f"[APARCADO] Esta misma acción ya quedó aparcada en el turno {previa.turn}, pendiente "
                "de que el usuario la revise al volver. NO se ha ejecutado, y tampoco se ha vuelto a "
                "preguntar: mientras no haya nadie respondiendo, repetirla da siempre esto.\n\n"
                "👉 No la repitas más, ni con esta herramienta ni con otra.\n"
                "👉 CONTINÚA con las demás partes de la tarea que no dependan de esto. Si al final "
                "algo quedó incompleto por esta causa, dilo con claridad en el resumen en vez de "
                "darlo por hecho."
            )
        self.parked.append(ParkedAction(turn=turn, tool=tool, description=description))
        if sin_respuesta:
            return (
                "[APARCADO] Esta acción necesita la autorización del usuario y no ha contestado "
                "(se le avisó y se le recordó una vez). Ha quedado anotada como pendiente de su "
                "revisión; NO se ha ejecutado.\n\n"
                "👉 No la reintentes ni con esta herramienta ni con otra mientras no conteste: "
                "volvería a quedar aparcada.\n"
                "👉 No te quedes esperando: CONTINÚA con las demás partes de la tarea que no "
                "dependan de esto. Si el usuario vuelve y te la autoriza, podrás repetirla.\n"
                "👉 Si al final algo quedó incompleto por esta causa, dilo con claridad en el "
                "resumen en vez de darlo por hecho."
            )
        return (
            "[APARCADO] Esta acción necesita una autorización humana y no hay nadie "
            "respondiendo ahora mismo. Ha quedado anotada para que el usuario la revise "
            "al volver; NO se ha ejecutado.\n\n"
            "👉 No la reintentes ni con esta herramienta ni con otra: el resultado sería "
            "el mismo.\n"
            "👉 No esperes una respuesta: no va a llegar durante esta misión.\n"
            "👉 CONTINÚA con las demás partes de la tarea que no dependan de esto. Si al "
            "final algo quedó incompleto por esta causa, dilo con claridad en el resumen "
            "en vez de darlo por hecho."
        )

    def retirar(self, tool: str, description: str) -> None:
        """Quita de lo pendiente una acción aparcada que después se autorizó.

        Sin esto, el informe diría que ninguna se ejecutó.
        """
        self.parked[:] = [a for a in self.parked if not (a.tool == tool and a.description == description)]

    def assume(self, turn: int, question: str) -> str:
        """Anota una pregunta sin respuesta y devuelve la instrucción a seguir."""
        self.assumptions.append(Assumption(turn=turn, question=question))
        return (
            "[SIN RESPUESTA] No hay nadie disponible para contestar. No vuelvas a preguntar.\n\n"
            "👉 Decide tú con el criterio más razonable y sigue adelante.\n"
            "👉 Di explícitamente qué has supuesto, para que el usuario pueda corregirlo "
            "al volver si no era lo que quería."
        )

    # Informe

    def report(self) -> Optional[str]:
        """Resumen para el usuario al terminar, o `None` si no hizo falta nadie."""
        if self.is_empty:
            return None

        lineas: List[str] = []
        if self.parked:
            lineas.append(f"Acciones que necesitan tu autorización ({len(self.parked)}):")
            lineas.extend(f"  {i}. [turno {a.turn}] {a.description}" for i, a in enumerate(self.parked, 1))
            lineas.append("")
            # El mensaje final pide preguntar al usuario en vez de reintentar: solo él puede
            # autorizar estas acciones.
            lineas.append("Ninguna se ejecutó. Pregúntale al usuario si las autoriza; si dice que sí, se retoma la "
                          "misión en modo rápido para que no vuelvan a pedir permiso.")
        if self.assumptions:
            if lineas:
                lineas.append("")
            lineas.append(f"Preguntas que el agente respondió por su cuenta ({len(self.assumptions)}):")
            lineas.extend(f"  {i}. [turno {a.turn}] {a.question}" for i, a in enumerate(self.assumptions, 1))
        return "\n".join(lineas)
