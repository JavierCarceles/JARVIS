"""
Captura de pantalla y analisis visual como acciones registradas (14.4).

Las capturas van por el contrato de escritorio, igual en Windows y en macOS:
un monitor entero, la ventana de una aplicacion o una region. Cada una
guarda la imagen en la carpeta ``JARVIS`` de Imagenes y lo dice; si el
sistema no deja capturar (ventana minimizada o protegida, sin permiso de
grabacion de pantalla, region vacia) la accion falla y no queda ningun
fichero.

El analisis (``detect_screen_elements``) y la verificacion
(``verify_screen_state``) usan el modelo de vision. No las ve el planificador:
nadie consume todavia su resultado en un plan.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from src.core.log import get_logger
from src.hands.actions.action_registry import ActionType, register_action

logger = get_logger(__name__)


def _desktop() -> Any:
    """Adaptador de escritorio del sistema; ``RuntimeError`` si no lo hay."""
    from src.desktop.platform_contract import get_desktop_platform

    try:
        return get_desktop_platform()
    except Exception as exc:
        raise RuntimeError(f"No hay captura de pantalla en este sistema: {exc}") from exc


def _keep(temporary: str) -> Tuple[str, str]:
    """Lleva la captura a Imagenes/JARVIS. Devuelve su ruta y como decir donde esta.

    shortcut: si Imagenes no esta en la carpeta del usuario (redirigida a
    OneDrive) se queda en la temporal; leer la carpeta real si se echa en falta.
    """
    pictures = Path.home() / "Pictures"
    target = pictures / "JARVIS" / datetime.now().strftime("captura_%Y-%m-%d_%H-%M-%S-%f.png")
    if pictures.is_dir():
        try:
            target.parent.mkdir(exist_ok=True)
            shutil.move(temporary, target)
            return str(target), "en tu carpeta de Im\u00e1genes, dentro de JARVIS"
        except OSError as exc:
            logger.warning("La captura no se pudo llevar a %s: %s", target.parent, exc)
    return temporary, "en la carpeta temporal del sistema"


def _saved(result: Any, what: str) -> Dict[str, Any]:
    """Guarda la captura en un PNG y devuelve su ruta y su tamano."""
    capture = result.value if getattr(result, "ok", False) else None
    if capture is None or getattr(capture, "image", None) is None:
        error = getattr(result, "error", None)
        raise RuntimeError(f"No se pudo capturar {what}: {error.for_user() if error is not None else 'captura vacia'}")
    # La misma conversion a PNG que usa la calibracion.
    from src.hands.calibration.calibration_pipeline import UICalibrationPipeline, _RunContext

    path = UICalibrationPipeline._save_temp_png(capture, _RunContext())
    if not path:
        raise RuntimeError(f"No se pudo guardar la captura de {what}")
    path, where = _keep(path)
    return {
        "success": True,
        "path": path,
        "width": int(capture.pixel_width),
        "height": int(capture.pixel_height),
        "message": f"Captura de {what} guardada {where}",
    }


@register_action(
    name="capture_screen",
    description="Captura un monitor completo y guarda la imagen",
    action_type=ActionType.SYSTEM,
    category="captura",
    tags=["captura", "pantalla"],
    parameters={
        "monitor_num": {
            "type": "int",
            "required": False,
            "default": None,
            "description": "N\u00famero de pantalla; sin decirlo, la de la ventana activa",
        }
    },
    effects=["screen_captured"],
    cost=1.0,
    capability="screenshot",
    planner_enabled=False,
)
def capture_screen(monitor_num: Optional[int] = None) -> Dict[str, Any]:
    """Captura el monitor ``monitor_num`` o, sin numero, el de la ventana activa."""
    desktop = _desktop()
    display = _active_display(desktop) if monitor_num is None else _numbered_display(desktop, int(monitor_num))
    what = "la pantalla" if monitor_num is None else f"la pantalla {monitor_num}"
    return _saved(desktop.capture_display(display.display_id), what)


def _active_display(desktop: Any) -> Any:
    """El monitor de la ventana que esta delante; si no se sabe, el principal."""
    from src.desktop.monitor_topology import get_current_topology

    displays = list(get_current_topology(desktop).displays)
    front = desktop.get_foreground_window()
    here = getattr(front.value, "display_id", None) if front.ok else None
    chosen = [d for d in displays if d.display_id == here] or [d for d in displays if d.is_primary] or displays
    if not chosen:
        raise RuntimeError("El sistema no dice qu\u00e9 pantallas hay")
    return chosen[0]


def _numbered_display(desktop: Any, number: int) -> Any:
    """El monitor ``number``, con la misma numeracion que "abre X en la pantalla 2"."""
    from src.desktop.monitor_topology import get_current_topology
    from src.desktop.screen_manager import get_screen_manager

    manager = get_screen_manager()
    manager.refresh_monitors()
    monitor = manager.get_monitor(number)
    displays = list(get_current_topology(desktop).displays)
    for display in displays:
        x, y = display.bounds.center
        if monitor is not None and monitor.contains_point(int(x), int(y)):
            return display
    raise ValueError(f"No existe la pantalla {number} (hay {len(displays)})")


@register_action(
    name="capture_application_window",
    description="Captura la ventana de una aplicaci\u00f3n abierta y guarda la imagen",
    action_type=ActionType.SYSTEM,
    category="captura",
    tags=["captura", "ventana"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Aplicaci\u00f3n cuya ventana se captura",
        }
    },
    effects=["window_captured"],
    cost=1.0,
    capability="screenshot",
    planner_enabled=False,
)
def capture_application_window(app_name: str) -> Dict[str, Any]:
    """Captura el area visible de la ventana de ``app_name``.

    No la trae al frente: el contrato solo captura una ventana que ya esta
    visible, y falla si esta minimizada, tapada o protegida.
    """
    target = str(app_name or "").strip()
    if not target:
        raise ValueError("El nombre de la aplicacion no puede estar vacio")
    # Import diferido: applications_core registra sus acciones al importarse.
    from src.hands.apps.applications_core import _launch_service_for_open

    service = _launch_service_for_open()
    window = service.window_of(target)
    desktop = service.adapter._get_desktop()
    if window is None or desktop is None:
        raise RuntimeError(f"No se encontr\u00f3 ninguna ventana de {target}")
    return _saved(desktop.capture_window(int(window.window_id)), f"la ventana de {target}")


@register_action(
    name="capture_region",
    description="Captura una regi\u00f3n rectangular del escritorio y guarda la imagen",
    action_type=ActionType.SYSTEM,
    category="captura",
    tags=["captura", "region"],
    effects=["region_captured"],
    cost=1.0,
    capability="screenshot",
    planner_enabled=False,
)
def capture_region(x: float, y: float, width: float, height: float) -> Dict[str, Any]:
    """Captura el rectangulo con esquina (x, y) y tamano ``width`` x ``height`` del escritorio."""
    from src.desktop.platform_contract import Rect

    values = (x, y, width, height)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
        raise ValueError(f"Regi\u00f3n no v\u00e1lida: {values}")
    if width <= 0 or height <= 0:
        raise ValueError(f"La regi\u00f3n no tiene \u00e1rea: {width} x {height}")
    region = Rect(float(x), float(y), float(x) + float(width), float(y) + float(height))
    return _saved(_desktop().capture_region(region), "la regi\u00f3n")


@register_action(
    name="detect_screen_elements",
    description="Detecta los elementos interactivos de una imagen con el modelo de visi\u00f3n",
    action_type=ActionType.SYSTEM,
    category="vision",
    tags=["vision", "analisis"],
    effects=["elements_detected"],
    cost=10.0,
    capability="analyze_screen",
    planner_enabled=False,
)
def detect_screen_elements(image_path: str, application: Optional[str] = None) -> Dict[str, Any]:
    """Elementos interactivos de ``image_path`` (cajas y centros en pixeles de la imagen)."""
    from src.eyes.vision.vision import Vision

    response = Vision().detect_ui_elements(str(image_path), application=application)
    if response.error:
        raise RuntimeError(f"No se pudo analizar la imagen: {response.error}")
    elements = [element.model_dump() for element in response.elements]
    return {"success": True, "elements": elements, "count": len(elements), "image_size": response.image_size}


@register_action(
    name="verify_screen_state",
    description="Comprueba con el modelo de visi\u00f3n si la pantalla muestra el estado esperado",
    action_type=ActionType.SYSTEM,
    category="vision",
    tags=["vision", "verificacion"],
    effects=["screen_verified"],
    cost=10.0,
    capability="verify_screen",
    planner_enabled=False,
)
def verify_screen_state(expected_state: Dict[str, Any], application: Optional[str] = None) -> Dict[str, Any]:
    """Resultado de ``Vision.verify_action_result`` para ``expected_state``."""
    from src.eyes.vision.vision import Vision

    if not isinstance(expected_state, dict) or not expected_state:
        raise ValueError("El estado esperado tiene que ser un objeto con lo que se espera ver")
    result = Vision().verify_action_result(expected_state, application=application)
    return result if isinstance(result, dict) else {"success": False, "error": "La visi\u00f3n no devolvi\u00f3 un resultado"}


__all__ = [
    "capture_screen",
    "capture_application_window",
    "capture_region",
    "detect_screen_elements",
    "verify_screen_state",
]
