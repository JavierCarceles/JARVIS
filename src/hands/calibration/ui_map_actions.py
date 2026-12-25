# -*- coding: ascii -*-
"""
Uso del mapa navegable de una aplicacion por orden del usuario (3.8.7.3, 3.8.10.1.2).

"En <aplicacion> pulsa <elemento>": abre la aplicacion por el lanzador de
produccion (o reutiliza su ventana), comprueba que el mapa guardado sigue
valiendo, localiza el elemento en vivo con ``LiveElementResolver`` (navegando por
el mapa si hace falta) y lo pulsa con clic verificado.

Lo que no hace nunca: pulsar lo que la politica de exploracion prohibe (enviar,
borrar, pagar, cerrar sesion...), tocar controles de valor, escribir sin permiso
explicito ni elegir entre varios candidatos. Cada salida lleva un ``status``
estable para que quien la reciba (Brain, Planner) sepa que pedir:

- ``activated``: se pulso y la interfaz cambio.
- ``no_change``: se pulso y la interfaz no cambio (no se da por hecho).
- ``ambiguous``: varios candidatos; ``question`` y ``candidates`` para aclarar.
- ``not_found``: no esta; ``needs_text_permission`` si hay buscador sin permiso.
- ``forbidden``: la politica de seguridad no deja pulsarlo.
- ``not_verified``: el clic no se pudo verificar y no se hizo.
- ``app_unavailable``: la aplicacion no se pudo abrir o no tiene ventana.
- ``map_missing`` / ``map_obsolete``: hace falta calibrar a fondo
  (``needs_calibration``).
- ``map_visual``: la aplicacion no dice que controles tiene; su mapa se hizo
  mirando la pantalla y no sirve para pulsar por nombre.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.core.log import get_logger
from src.hands.calibration.ui_element_resolver import STATUS_AMBIGUOUS, LiveElementResolver
from src.hands.calibration.ui_exploration import (
    INTERACTION_CLICK,
    LEVEL_BROAD,
    DeepUIExplorer,
    ExplorationAbort,
    ExplorationSafetyPolicy,
)
from src.hands.calibration.ui_map_validity import assess_map_validity
from src.hands.calibration.ui_navigation_map import UINavigator, load_navigation_map, save_navigation_map

logger = get_logger(__name__)

STATUS_ACTIVATED = "activated"
STATUS_NO_CHANGE = "no_change"
STATUS_NOT_FOUND = "not_found"
STATUS_FORBIDDEN = "forbidden"
STATUS_NOT_VERIFIED = "not_verified"
STATUS_APP_UNAVAILABLE = "app_unavailable"
STATUS_MAP_MISSING = "map_missing"
STATUS_MAP_OBSOLETE = "map_obsolete"
STATUS_MAP_VISUAL = "map_visual"


@dataclass
class MapActionResult:
    """Que paso al pedir un elemento de una aplicacion."""

    success: bool
    status: str
    application: str
    element: str
    reason: str = ""
    question: str = ""
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    # Pasos de navegacion y el clic final, con su evidencia.
    steps: List[Dict[str, Any]] = field(default_factory=list)
    element_ref: Dict[str, Any] = field(default_factory=dict)
    click_point: Optional[List[float]] = None
    needs_calibration: bool = False
    needs_text_permission: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


def _app_names(app: Any) -> Tuple[str, str]:
    """Nombre de lanzamiento y clave del mapa (la de la calibracion)."""
    from src.hands.calibration.calibration_pipeline import _app_key

    if isinstance(app, dict):
        name = str(app.get("name") or "").strip()
        return name, _app_key(app.get("app_key") or name)
    name = str(app or "").strip()
    return name, _app_key(name)


class MapInteraction:
    """Pulsa elementos de una aplicacion calibrada a fondo.

    Argumentos (todos inyectables; por defecto, los de produccion):
        launcher: servicio con ``open(nombre, timeout=...)`` (``ApplicationLaunchService``).
        adapter: adaptador de escritorio del SO actual.
        maps_dir: carpeta de los mapas (por defecto ``data/ui_maps``).
        machine_id: equipo del que es el mapa.
        navigation_containers: contenedores donde se permite navegar. Por defecto,
            en cualquiera: explorar solo mira en los conocidos, pero aqui es el
            usuario quien dice que elemento de que lista quiere.
    """

    def __init__(
        self,
        launcher: Any = None,
        adapter: Any = None,
        maps_dir: Optional[Path] = None,
        machine_id: str = "",
        navigation_containers: Optional[Sequence[str]] = None,
        launch_timeout: float = 15.0,
    ) -> None:
        self._launcher = launcher
        self._adapter = adapter
        self.maps_dir = maps_dir
        self._machine_id = str(machine_id or "")
        self.navigation_containers = navigation_containers
        self.launch_timeout = float(launch_timeout)

    @property
    def adapter(self) -> Any:
        if self._adapter is None:
            from src.desktop.platform_contract import get_desktop_platform

            self._adapter = get_desktop_platform()
        return self._adapter

    @property
    def launcher(self) -> Any:
        if self._launcher is None:
            from src.hands.apps.platform_launch import ApplicationLaunchService

            self._launcher = ApplicationLaunchService(desktop=self.adapter)
        return self._launcher

    def _machine(self) -> str:
        if not self._machine_id:
            from src.hands.inventory.system_inventory import generate_machine_id

            self._machine_id = str(generate_machine_id())
        return self._machine_id

    # ------------------------------------------------------------------ API

    def activate(
        self, app: Any, element: str, choice: Optional[int] = None, allow_text: bool = False
    ) -> MapActionResult:
        """Localiza ``element`` en ``app`` y lo pulsa.

        ``choice`` (desde 1) responde a una pregunta de aclaracion anterior;
        ``allow_text`` es el permiso del usuario para escribir en el buscador de
        la aplicacion.
        """
        name, app_key = _app_names(app)
        result = MapActionResult(False, STATUS_NOT_FOUND, name, str(element or ""))
        if not name or not app_key:
            result.status, result.reason = STATUS_APP_UNAVAILABLE, "no se ha dicho en que aplicacion"
            return result
        navigator = self._open(name, app_key, result)
        if navigator is None:
            return result
        data = navigator.data
        broken_before = len(data.get("invalid_edges") or [])
        try:
            self._resolve_and_press(navigator, result, choice, allow_text)
        finally:
            # Un camino que dejo de reproducirse queda anotado para no repetirlo.
            if len(data.get("invalid_edges") or []) != broken_before:
                self._save(data)
        return result

    # -------------------------------------------------------------- apertura

    def _open(self, name: str, app_key: str, result: MapActionResult) -> Optional[UINavigator]:
        """Ventana de la aplicacion y su mapa vigente, o ``None`` con el motivo en ``result``."""
        window, version = self._window_of(name, result)
        if window is None:
            return None
        data = load_navigation_map(app_key, self._machine(), self.maps_dir)
        if data is None:
            result.status, result.needs_calibration = STATUS_MAP_MISSING, True
            result.reason = "%s no esta calibrada a fondo en este equipo" % name
            return None
        if data.get("visual"):
            result.status = STATUS_MAP_VISUAL
            result.reason = "%s no dice que controles tiene: todavia no puedo pulsar en ella por el nombre" % name
            return None
        validity = assess_map_validity(data, window, app_version=version)
        if validity.needs_exploration:
            result.status, result.needs_calibration = STATUS_MAP_OBSOLETE, True
            result.reason = "el mapa de %s ya no vale: %s" % (name, "; ".join(validity.changes))
            return None
        explorer = DeepUIExplorer(
            adapter=self.adapter,
            policy=ExplorationSafetyPolicy.for_level(LEVEL_BROAD, navigation_containers=self.navigation_containers),
            app_id=app_key,
            interaction=INTERACTION_CLICK,
        )
        return UINavigator(explorer, data, int(window.window_id), int(window.pid) if window.pid else None)

    def _window_of(self, name: str, result: MapActionResult) -> Tuple[Any, str]:
        """Ventana actual de la aplicacion, en primer plano, y su version."""
        try:
            outcome = self.launcher.open(name, timeout=self.launch_timeout)
        except Exception as exc:
            result.status, result.reason = STATUS_APP_UNAVAILABLE, "no se pudo abrir %s: %s" % (name, exc)
            return None, ""
        window = getattr(outcome, "window", None)
        if not getattr(outcome, "success", False) or window is None:
            error = getattr(outcome, "error", None)
            result.status = STATUS_APP_UNAVAILABLE
            result.reason = str(
                getattr(error, "message", None) or error or "%s no se pudo abrir o no tiene ventana" % name
            )
            return None, ""
        adapter = self.adapter
        if not adapter.is_foreground(int(window.window_id)):
            activated = adapter.activate_window(int(window.window_id))
            if not activated.ok:
                result.status = STATUS_APP_UNAVAILABLE
                result.reason = "no se pudo traer %s al frente: %s" % (name, activated.error)
                return None, ""
        from src.hands.apps.platform_launch import version_of

        current = adapter.get_window(int(window.window_id))
        return (current.value if current.ok and current.value is not None else window), version_of(outcome)

    def _save(self, data: Dict[str, Any]) -> None:
        try:
            save_navigation_map(data, base_dir=self.maps_dir)
        except OSError as exc:
            logger.warning("[MAPA] no se pudo guardar el mapa de %s: %s", data.get("app_key"), exc)

    # ---------------------------------------------------------------- pulsar

    def _resolve_and_press(
        self, navigator: UINavigator, result: MapActionResult, choice: Optional[int], allow_text: bool
    ) -> None:
        resolver = LiveElementResolver(navigator, allow_search_text=allow_text)
        resolution = resolver.resolve(result.element, choice)
        result.steps = list(resolution.steps)
        if not resolution.found:
            result.status = STATUS_AMBIGUOUS if resolution.status == STATUS_AMBIGUOUS else STATUS_NOT_FOUND
            result.reason, result.question = resolution.reason, resolution.question
            result.candidates = list(resolution.candidates)
            result.needs_text_permission = resolution.needs_text_permission
            return
        result.element_ref = dict(resolution.element_ref)
        self._press(navigator.explorer, resolver.last_node, resolver.last_observed, result)

    @staticmethod
    def _press(explorer: Any, node: Any, observed: Any, result: MapActionResult) -> None:
        """Pulsa ``node`` si la politica lo permite y comprueba que algo cambio."""
        label = node.name or node.identifier
        action = explorer.policy.candidate_action(node)
        if action is None:
            result.status = STATUS_FORBIDDEN
            result.reason = "%r no es un control que se pueda pulsar (%s)" % (label, node.control_type)
            return
        allowed, why = explorer._allowed_here(node, action, observed.tree_for(node))
        if not allowed:
            result.status, result.reason = STATUS_FORBIDDEN, "no pulso %r: %s" % (label, why)
            return
        try:
            explorer._perform(node, action)
        except ExplorationAbort as exc:
            result.status, result.reason = STATUS_NOT_VERIFIED, str(exc)
            return
        evidence = dict(explorer._last_evidence or {})
        result.click_point = evidence.get("click_point")
        result.steps.append({"action": action, "element": label, **evidence})
        if explorer._observe().state_id == observed.state_id:
            result.status = STATUS_NO_CHANGE
            result.reason = "pulse %r y la interfaz no cambio" % label
            return
        result.success, result.status = True, STATUS_ACTIVATED


__all__ = [
    "STATUS_ACTIVATED",
    "STATUS_NO_CHANGE",
    "STATUS_NOT_FOUND",
    "STATUS_AMBIGUOUS",
    "STATUS_FORBIDDEN",
    "STATUS_NOT_VERIFIED",
    "STATUS_APP_UNAVAILABLE",
    "STATUS_MAP_MISSING",
    "STATUS_MAP_OBSOLETE",
    "STATUS_MAP_VISUAL",
    "MapActionResult",
    "MapInteraction",
]
