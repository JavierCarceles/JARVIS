"""Que sabe hacer JARVIS, para cuando se le pregunta "que puedes hacer"."""

from __future__ import annotations

from src.hands.actions.action_registry import ActionType, register_action


@register_action(
    name="get_available_commands",
    description="Decir que sabe hacer JARVIS",
    action_type=ActionType.SYSTEM,
    category="ayuda",
    tags=["ayuda"],
    planner_enabled=False,
)
def get_available_commands() -> str:
    """Resumen hablado de lo que se le puede pedir."""
    return (
        "Puedo abrir y cerrar aplicaciones y p\u00e1ginas web, mover y maximizar ventanas, escribir y pulsar "
        "teclas, hacer capturas de pantalla y calibrar aplicaciones para manejarlas. Dime, por ejemplo: abre YouTube, "
        "cierra Spotify o maximiza la ventana."
    )
