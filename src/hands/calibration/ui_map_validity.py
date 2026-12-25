# -*- coding: ascii -*-
"""
Vigencia del mapa navegable de una aplicacion (3.8.6.16.4).

Un mapa se guarda con la version de la aplicacion, el monitor, la escala, el DPI,
el tamano del area cliente y la huella del estado raiz. Al usarlo,
``assess_map_validity`` dice que parte ya no vale:

- ``coordinates``: cambio la escala, el DPI o el tamano de la ventana. La
  estructura sigue sirviendo; las cajas guardadas no. El navegador localiza cada
  elemento en vivo (no necesita las cajas viejas) y ``refresh_coordinates`` las
  vuelve a tomar en los estados por los que se pasa.
- ``structure``: cambio la version mayor de la aplicacion (de la 143 a la 144) o
  el estado raiz. El mapa no describe la aplicacion actual y hay que explorarla
  de nuevo. Una actualizacion menor solo se anota: los navegadores tienen una
  casi cada semana y lo que se pulsa se localiza en vivo.

Cambiar solo de monitor no caduca nada: las cajas son relativas a la ventana.
``revalidate_paths`` repite unicamente los caminos invalidados, dentro de un
presupuesto. Cada mapa es de un equipo (``machine_id``).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from src.core.log import get_logger
from src.hands.calibration.ui_navigation_map import (
    COORDS_LIVE,
    RootStateMismatch,
    UINavigator,
    map_environment,
    same_geometry,
    same_value,
)

logger = get_logger(__name__)

PART_COORDINATES = "coordinates"
PART_STRUCTURE = "structure"

_COORDINATE_KEYS = ("scale_factor", "dpi", "client_size")


@dataclass
class MapValidity:
    """Que parte de un mapa esta obsoleta y por que."""

    obsolete: List[str] = field(default_factory=list)
    changes: List[str] = field(default_factory=list)
    invalid_edges: int = 0

    @property
    def valid(self) -> bool:
        return not self.obsolete and not self.invalid_edges

    @property
    def needs_exploration(self) -> bool:
        return PART_STRUCTURE in self.obsolete

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid": self.valid, "obsolete": list(self.obsolete), "changes": list(self.changes),
            "invalid_edges": self.invalid_edges,
        }


def _major(version: Any) -> Optional[str]:
    """Version mayor (el primer numero); ``None`` si no se sabe la version."""
    number = re.match(r"v?(\d+)", str(version or "").strip())
    return number.group(1) if number else (str(version) if version else None)


def assess_map_validity(
    data: Dict[str, Any],
    window: Any,
    display: Any = None,
    app_version: str = "",
    root_matches: Optional[bool] = None,
) -> MapValidity:
    """Compara el entorno guardado en ``data`` con el actual.

    ``root_matches``: resultado de ``UINavigator.matches_state`` con el estado raiz
    (``None`` si la aplicacion no esta en su estado inicial y no se puede saber).
    """
    saved = data.get("environment") or {}
    current = map_environment(window, display, app_version)
    validity = MapValidity(invalid_edges=len(data.get("invalid_edges") or []))
    if not same_geometry(saved, current):
        validity.obsolete.append(PART_COORDINATES)
        validity.changes.extend(
            "%s: %s -> %s" % (key, saved.get(key), current[key])
            for key in _COORDINATE_KEYS if not same_value(saved.get(key), current[key])
        )
    if not same_value(saved.get("display_id"), current["display_id"]):
        validity.changes.append("display_id: %s -> %s (no caduca nada)" % (saved["display_id"], current["display_id"]))
    structure = []
    if not same_value(saved.get("app_version"), current["app_version"]):
        change = "app_version: %s -> %s" % (saved["app_version"], current["app_version"])
        if same_value(_major(saved["app_version"]), _major(current["app_version"])):
            validity.changes.append("%s (no caduca nada)" % change)
        else:
            structure.append(change)
    if root_matches is False:
        structure.append("root_state: el estado inicial ya no es el del mapa")
    if structure:
        validity.obsolete.append(PART_STRUCTURE)
        validity.changes.extend(structure)
    return validity


def _broken_keys(data: Dict[str, Any]) -> set:
    return {(edge["from_state"], edge["element_key"]) for edge in data.get("invalid_edges") or []}


def revalidate_paths(navigator: UINavigator, max_seconds: float = 60.0) -> Dict[str, Any]:
    """Repite solo los caminos que pasan por un tramo invalidado.

    Los que vuelven a llegar quedan verificados; los demas siguen sin usarse.
    Necesita poder volver a la raiz (``reset_root`` del explorador).
    """
    data = navigator.data
    report: Dict[str, Any] = {"checked": 0, "recovered": 0, "pending": 0}
    deadline = time.monotonic() + float(max_seconds)
    for state_id, state in (data.get("states") or {}).items():
        path = state.get("path_from_root") or []
        if not _broken_keys(data).intersection((e["from_state"], e["element_key"]) for e in path):
            continue  # camino sano, o recuperado al repetir otro mas largo
        if time.monotonic() >= deadline:
            report["pending"] += 1
            continue
        report["checked"] += 1
        report["recovered"] += int(navigator.go_to(state_id, revalidate=True).ok)
    report["still_invalid"] = len(data.get("invalid_edges") or [])
    return report


def refresh_coordinates(navigator: UINavigator, state_id: str, observed: Any) -> bool:
    """Vuelve a tomar las cajas de un estado en el que la aplicacion esta ahora.

    Solo se hace si lo observado es ese estado. Devuelve si se actualizo.
    """
    if not navigator.matches_state(observed, state_id)[0]:
        return False
    explorer = navigator.explorer
    state = navigator.data["states"][state_id]
    snapshot = explorer._physical_snapshot(observed, int(state.get("depth") or 0))
    window = explorer.adapter.get_window(int(explorer._main_window_id))
    state["elements"] = snapshot["elements"]
    state["window_client"] = snapshot["window_client"]
    state["geometry"] = map_environment(window.value)
    return True


def _root_observation(navigator: UINavigator) -> Tuple[Any, Optional[bool]]:
    """Aplicacion en su estado inicial: (lo observado, si coincide con el mapa).

    Sin reinicio se mira tal como esta: si no esta en la raiz no se sabe nada
    (``None``), que no es lo mismo que una raiz distinta (``False``).
    """
    try:
        return navigator.reset_to_root(), True
    except RootStateMismatch:
        return None, False
    except RuntimeError as exc:
        logger.info("[MAPA] sin reinicio, se mira la aplicacion tal como esta: %s", exc)
    observed = navigator.observe()
    at_root = navigator.matches_state(observed, navigator.data["root_state_id"])[0]
    return (observed, True) if at_root else (None, None)


def _refresh_reachable_states(navigator: UINavigator, deadline: float) -> bool:
    """Retoma las cajas obsoletas de cada estado alcanzable; True si no queda ninguna."""
    data = navigator.data
    complete = True
    for state_id, state in data["states"].items():
        if state_id == data["root_state_id"] or state.get("path_from_root") is None:
            continue
        if navigator.stored_boxes_valid(state_id):
            continue
        reached = time.monotonic() < deadline and navigator.go_to(state_id).ok
        complete = reached and refresh_coordinates(navigator, state_id, navigator.observe()) and complete
    return complete


def refresh_map(
    navigator: UINavigator, display: Any = None, app_version: str = "", max_seconds: float = 60.0
) -> MapValidity:
    """Pone al dia lo que se pueda de un mapa obsoleto, dentro del presupuesto.

    Coordenadas: recorre cada estado alcanzable (con el elemento localizado en
    vivo) y guarda sus cajas nuevas. Caminos invalidados: los repite. La
    estructura obsoleta no se arregla aqui: hay que volver a explorar.
    Devuelve la vigencia que queda.
    """
    data, explorer = navigator.data, navigator.explorer
    root, root_matches = _root_observation(navigator)
    window = explorer.adapter.get_window(int(explorer._main_window_id)).value
    validity = assess_map_validity(data, window, display, app_version, root_matches)
    if validity.needs_exploration or root is None:
        return validity
    deadline = time.monotonic() + float(max_seconds)
    previous, navigator.coordinates = navigator.coordinates, COORDS_LIVE
    try:
        refresh_coordinates(navigator, data["root_state_id"], root)
        if _refresh_reachable_states(navigator, deadline):
            data["environment"] = map_environment(window, display, app_version)
        revalidate_paths(navigator, max(0.0, deadline - time.monotonic()))
    finally:
        navigator.coordinates = previous
    return assess_map_validity(data, window, display, app_version, root_matches)


__all__ = [
    "PART_COORDINATES",
    "PART_STRUCTURE",
    "MapValidity",
    "assess_map_validity",
    "refresh_coordinates",
    "refresh_map",
    "revalidate_paths",
]
