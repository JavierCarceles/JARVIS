"""
Registro de acciones: el unico es ``src.hands.actions.action_registry``.

Este modulo conserva los nombres que exporta ``src.tools`` y los toma de alli.
Antes habia aqui una segunda implementacion completa del registro, con su
propio despacho y su propia instancia global: una accion registrada en uno no
existia en el otro.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.hands.actions.action_registry import (
    ActionInfo,
    ActionRegistry,
    ActionType,
    get_action_registry,
    register_action,
)


def get_available_actions(action_type: Optional[ActionType] = None) -> List[Dict[str, Any]]:
    """Acciones registradas (sus metadatos), todas o solo las de ``action_type``."""
    actions = get_action_registry().get_all_actions().values()
    return [info.to_dict() for info in actions if action_type is None or info.action_type == action_type]


def get_action(name: str) -> Optional[ActionInfo]:
    """Accion registrada con ese nombre, o None."""
    return get_action_registry().get_action(name)


__all__ = [
    "ActionInfo",
    "ActionRegistry",
    "ActionType",
    "get_action",
    "get_action_registry",
    "get_available_actions",
    "register_action",
]
