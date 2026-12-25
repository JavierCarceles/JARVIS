"""
Pestanas del navegador: abrir, cerrar la que abrio JARVIS y cambiar de pestana.

Las tres acciones envian el atajo del navegador por el contrato de escritorio
(``primary_modifier`` es Ctrl en Windows y Cmd en macOS) y solo a la ventana
identificada de ese navegador, cuando esta en primer plano: si no se la puede
traer al frente no se envia nada, porque el atajo iria a otra aplicacion.

``browser_close_tab`` solo cierra si JARVIS abrio antes una pestana en esa
ventana (se cuentan por ventana): nunca cierra una pestana del usuario por
iniciativa propia.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, List, Tuple

from src.core.log import get_logger
from src.hands.actions.action_registry import ActionType, register_action

logger = get_logger(__name__)

# Navegadores reconocidos por su nombre (los mismos que usa la calibracion).
BROWSER_KEYS = ("chrome", "edge", "firefox", "brave", "opera", "vivaldi", "safari", "chromium")
# Como se llama el programa de Edge en Windows y en macOS.
_EDGE_PROGRAMS = ("msedge", "edgemac")

# Pestanas abiertas por JARVIS y aun no cerradas, por identificador de ventana.
_opened_tabs: Dict[int, int] = {}
_lock = threading.Lock()

_APP_PARAMETER = {
    "app_name": {
        "type": "str",
        "required": False,
        "default": "",
        "description": "Navegador (Chrome, Edge, Firefox, Safari...); sin decirlo, el que este delante",
    }
}


def _front_browser(desktop: Any) -> Any:
    """La ventana que esta delante, si es de un navegador; si no, None."""
    front = desktop.get_foreground_window() if desktop is not None else None
    window = front.value if front is not None and front.ok else None
    # "chrome.exe", "com.google.Chrome": por palabras, como el nombre.
    program = set(re.split(r"[^a-z]+", str(getattr(window, "app_identity", "") or "").lower()))
    return window if program & {*BROWSER_KEYS, *_EDGE_PROGRAMS} else None


def _browser_window(app_name: str) -> Tuple[Any, int, str]:
    """(adaptador de escritorio, ventana del navegador, como llamarlo) lista para recibir un atajo.

    Sin nombre, el navegador que este delante. ``ValueError`` si no es un
    navegador o no se sabe cual; ``RuntimeError`` si no se identifica su ventana
    o no se la puede traer al frente.
    """
    name = str(app_name or "").strip()
    # Por palabras completas: "Knowledge Base" no es Edge.
    if name and not set(name.lower().replace("_", " ").split()) & set(BROWSER_KEYS):
        raise ValueError(f"{name} no es un navegador conocido")
    # Import diferido: applications_core registra sus acciones al importarse.
    from src.hands.apps.applications_core import _launch_service_for_open

    service = _launch_service_for_open()
    desktop = service.adapter._get_desktop()
    if not name:
        window = _front_browser(desktop)
        if window is None:
            raise ValueError("Dime en qu\u00e9 navegador: delante no hay ninguno")
        return desktop, int(window.window_id), "el navegador"
    if desktop is None:
        raise RuntimeError("No hay control del escritorio en este sistema")
    # Con varias ventanas abiertas, la que el usuario tiene delante.
    window = next((w for w in service.windows_of(name) if desktop.is_foreground(int(w.window_id))), None)
    window = window or service.window_of(name)
    if window is None:
        raise RuntimeError(f"No se encontr\u00f3 ninguna ventana de {name}")
    window_id = int(window.window_id)
    if not desktop.is_foreground(window_id):
        activated = desktop.activate_window(window_id)
        if not activated.ok or not desktop.is_foreground(window_id):
            raise RuntimeError(f"No se pudo traer {name} al frente: no se env\u00eda ning\u00fan atajo")
    return desktop, window_id, name


def _send(desktop: Any, keys: List[str], what: str) -> None:
    """Envia el atajo; ``RuntimeError`` si el sistema no lo acepta."""
    result = desktop.press_keys(keys)
    if not result.ok:
        raise RuntimeError(f"No se pudo {what}: {result.error.for_user()}")


@register_action(
    name="browser_new_tab",
    description="Abre una pesta\u00f1a nueva en el navegador indicado",
    action_type=ActionType.NAVIGATION,
    category="navegacion",
    tags=["navegador", "pestana"],
    parameters=_APP_PARAMETER,
    effects=["tab_opened"],
    cost=1.0,
    capability="browser_new_tab",
)
def browser_new_tab(app_name: str = "") -> str:
    """Abre una pestana nueva en la ventana del navegador."""
    desktop, window_id, name = _browser_window(app_name)
    _send(desktop, ["primary_modifier", "t"], "abrir la pesta\u00f1a")
    with _lock:
        _opened_tabs[window_id] = _opened_tabs.get(window_id, 0) + 1
    return f"Pesta\u00f1a nueva abierta en {name}"


@register_action(
    name="browser_close_tab",
    description="Cierra la pesta\u00f1a que JARVIS abri\u00f3 en el navegador indicado",
    action_type=ActionType.NAVIGATION,
    category="navegacion",
    tags=["navegador", "pestana"],
    parameters=_APP_PARAMETER,
    effects=["tab_closed"],
    cost=1.0,
    capability="browser_close_tab",
)
def browser_close_tab(app_name: str = "") -> str:
    """Cierra la pestana activa, solo si JARVIS abrio una en esa ventana.

    shortcut: se cierra la pestana activa, que es la que abrio JARVIS salvo
    que el usuario haya cambiado de pestana despues; para saber cual es
    haria falta leer las pestanas del navegador por accesibilidad.
    """
    desktop, window_id, name = _browser_window(app_name)
    with _lock:
        if _opened_tabs.get(window_id, 0) < 1:
            raise RuntimeError(f"JARVIS no ha abierto ninguna pesta\u00f1a en {name}: no se cierra nada")
    _send(desktop, ["primary_modifier", "w"], "cerrar la pesta\u00f1a")
    with _lock:
        remaining = _opened_tabs.get(window_id, 1) - 1
        if remaining > 0:
            _opened_tabs[window_id] = remaining
        else:
            _opened_tabs.pop(window_id, None)
    return f"Pesta\u00f1a cerrada en {name}"


@register_action(
    name="browser_switch_tab",
    description="Pasa a la pesta\u00f1a siguiente o a la anterior del navegador indicado",
    action_type=ActionType.NAVIGATION,
    category="navegacion",
    tags=["navegador", "pestana"],
    parameters={
        **_APP_PARAMETER,
        "forward": {
            "type": "bool",
            "required": False,
            "default": True,
            "description": "True: pesta\u00f1a siguiente; False: la anterior",
        },
    },
    effects=["tab_switched"],
    cost=1.0,
    capability="browser_switch_tab",
)
def browser_switch_tab(app_name: str = "", forward: bool = True) -> str:
    """Cambia a la pestana siguiente (Ctrl+Tab) o a la anterior (Ctrl+Mayus+Tab)."""
    desktop, _, name = _browser_window(app_name)
    _send(desktop, ["ctrl", "tab"] if forward else ["ctrl", "shift", "tab"], "cambiar de pesta\u00f1a")
    return f"Pesta\u00f1a {'siguiente' if forward else 'anterior'} en {name}"


__all__ = ["BROWSER_KEYS", "browser_new_tab", "browser_close_tab", "browser_switch_tab"]
