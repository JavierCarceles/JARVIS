"""
Gestor unificado de coordenadas para JARVIS - FASE 13.

Responsabilidades:
- Administrar recursos UI calibrados.
- Proporcionar capacidades de UI al planificador.
- Gestionar estado de calibracion.
- Convertir y validar sistemas de coordenadas.
- Leer datos existentes de ``macros_coords.json``.
- Mantener compatibilidad con APIs legacy.

Principios:
- Las coordenadas proceden de calibracion/deteccion real; no se fabrican.
- ``sN`` identifica el monitor N, no una esquina ni un offset.
- La calibracion universal no depende de Chrome ni de otra aplicacion concreta.
- La deteccion/movimiento de ventanas corresponde a ScreenManager /
  CalibrationManager; aqui solo se exponen utilidades de coordenadas y recursos.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import sys as _sys

from src.desktop.native_imports import lazy_module as _lazy_module

if _sys.platform == "win32":
    import pygetwindow as gw
else:
    gw = _lazy_module("pygetwindow")  # import nativo perezoso fuera de Windows

from src.core.config import get_macros_coords_path
from src.core.log import get_logger
from src.desktop.screen_manager import get_monitor_info, get_screen_manager

logger = get_logger(__name__)

# Formato de ``macros_coords.json``: secciones de la raiz y campos de cada elemento conocido.
_MACROS_SECTIONS = ("ui_knowledge", "calibraciones", "calibration_policies", "legacy_data", "macros")
_KNOWLEDGE_FIELDS = (
    "type", "description", "calibration_strategy", "alternatives", "confidence",
    "fallback_strategies", "requirements", "last_calibration_time",
)
_POLICY_FIELDS = {"blocked_applications": list, "allowed_strategies": list, "auto_calibration_rules": dict}
_NOT_AN_OBJECT = "no es un objeto"

# Lo que se sabe de un elemento de interfaz (``CoordinateManager.element_status``).
ELEMENT_CALIBRATED = "calibrated"  # tiene coordenadas utilizables
ELEMENT_KNOWN = "known"            # se conoce, pero no esta calibrado
ELEMENT_UNKNOWN = "unknown"        # no consta en ningun sitio


def _coordinate_numbers(value: Any) -> Optional[Tuple[int, ...]]:
    """``[x, y]`` o ``[x, y, ancho, alto]`` como enteros; None si no lo es."""
    if not isinstance(value, (list, tuple)) or len(value) not in (2, 4):
        return None
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        return None
    if not all(math.isfinite(item) for item in value):
        return None
    return tuple(int(item) for item in value)


def _has_type(element: Dict[str, Any]) -> bool:
    """True si el elemento conocido dice que es (``type`` con texto)."""
    kind = element.get("type")
    return isinstance(kind, str) and bool(kind.strip())


def _knowledge_element_problems(where: str, element: Any) -> List[str]:
    if not isinstance(element, dict):
        return [f"{where} {_NOT_AN_OBJECT}"]
    problems: List[str] = []
    if not _has_type(element):
        problems.append(f"{where}: falta type")
    problems.extend(f"{where}: campo desconocido {key}" for key in element if key not in _KNOWLEDGE_FIELDS)
    return problems


def _knowledge_problems(section: Any) -> List[str]:
    if section is None:
        return []
    if not isinstance(section, dict):
        return [f"ui_knowledge {_NOT_AN_OBJECT}"]
    problems: List[str] = []
    for app, elements in section.items():
        if not isinstance(elements, dict):
            problems.append(f"ui_knowledge.{app} {_NOT_AN_OBJECT}")
            continue
        for name, element in elements.items():
            problems.extend(_knowledge_element_problems(f"ui_knowledge.{app}.{name}", element))
    return problems


def _screens_problems(where: str, screens: Any) -> List[str]:
    if not isinstance(screens, dict):
        return [f"{where} {_NOT_AN_OBJECT}"]
    problems: List[str] = []
    for key, value in screens.items():
        if CoordinateManager.screen_number_from_key(str(key)) is None:
            problems.append(f"{where}.{key}: clave de pantalla no valida")
        elif _coordinate_numbers(value) is None:
            problems.append(f"{where}.{key}: coordenada no valida")
    return problems


def _calibration_problems(name: str, section: Any) -> List[str]:
    if section is None:
        return []
    if not isinstance(section, dict):
        return [f"{name} {_NOT_AN_OBJECT}"]
    problems: List[str] = []
    for app, elements in section.items():
        if not isinstance(elements, dict):
            problems.append(f"{name}.{app} {_NOT_AN_OBJECT}")
            continue
        for element, screens in elements.items():
            problems.extend(_screens_problems(f"{name}.{app}.{element}", screens))
    return problems


def _policy_problems(section: Any) -> List[str]:
    if section is None:
        return []
    if not isinstance(section, dict):
        return [f"calibration_policies {_NOT_AN_OBJECT}"]
    problems = [f"calibration_policies: campo desconocido {key}" for key in section if key not in _POLICY_FIELDS]
    problems.extend(
        f"calibration_policies.{key}: tipo no valido"
        for key, expected in _POLICY_FIELDS.items()
        if key in section and not isinstance(section[key], expected)
    )
    return problems


def validate_macros_coords(data: Any) -> List[str]:
    """Problemas del contenido de ``macros_coords.json``; lista vacia si cumple el formato.

    Cada problema dice donde esta (``calibraciones.chrome.address_bar.s0``) y
    que le pasa. No modifica ``data`` ni lee ni escribe ningun fichero.
    """
    if not isinstance(data, dict):
        return [f"la raiz {_NOT_AN_OBJECT}"]
    problems = [f"seccion desconocida: {key}" for key in data if key not in _MACROS_SECTIONS]
    problems.extend(_knowledge_problems(data.get("ui_knowledge")))
    problems.extend(_calibration_problems("calibraciones", data.get("calibraciones")))
    problems.extend(_policy_problems(data.get("calibration_policies")))
    legacy = data.get("legacy_data")
    if isinstance(legacy, dict):
        problems.extend(_calibration_problems("legacy_data.macros", legacy.get("macros")))
    elif legacy is not None:
        problems.append(f"legacy_data {_NOT_AN_OBJECT}")
    problems.extend(_calibration_problems("macros", data.get("macros")))
    return problems


class ResourceType(Enum):
    """Tipos de recursos UI gestionados por el coordinate manager."""

    ELEMENT = "element"
    REGION = "region"
    APPLICATION = "application"
    WINDOW = "window"
    MONITOR = "monitor"


class CalibrationStrategy(Enum):
    """Estrategias de calibracion disponibles."""

    VISUAL_DETECTION = "visual_detection"
    WINDOW_DETECTION = "window_detection"
    SCREEN_CAPTURE = "screen_capture"
    KEYBOARD_SHORTCUT = "keyboard_shortcut"
    HOTKEY = "hotkey"


@dataclass
class UIResource:
    """Recurso UI calibrado utilizable por acciones del planificador."""

    id: str
    name: str
    resource_type: ResourceType
    application: str
    element_type: str
    calibration_strategy: CalibrationStrategy
    calibrated_coordinates: Dict[int, Tuple[int, int]]
    calibrated_regions: Dict[int, Tuple[int, int, int, int]]
    confidence: float
    is_available: bool
    is_calibrated: bool
    last_calibration_time: Optional[float] = None
    alternatives: List[str] = field(default_factory=list)
    fallback_strategies: List[str] = field(default_factory=list)
    description: str = ""
    requirements: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.requirements = list(self.requirements or [])
        self.alternatives = list(self.alternatives or [])
        self.fallback_strategies = list(self.fallback_strategies or [])
        self.calibrated_coordinates = dict(self.calibrated_coordinates or {})
        self.calibrated_regions = dict(self.calibrated_regions or {})
        self.metadata = dict(self.metadata or {})
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        if self.calibrated_coordinates or self.calibrated_regions:
            self.is_calibrated = True
            self.is_available = True

    @property
    def is_usable(self) -> bool:
        return bool(self.is_available and self.is_calibrated)

    def get_coordinates_for_screen(
        self, screen_number: int
    ) -> Optional[Tuple[int, int]]:
        try:
            return self.calibrated_coordinates.get(int(screen_number))
        except (TypeError, ValueError):
            return None

    def get_region_for_screen(
        self,
        screen_number: int,
    ) -> Optional[Tuple[int, int, int, int]]:
        try:
            return self.calibrated_regions.get(int(screen_number))
        except (TypeError, ValueError):
            return None

    def get_best_coordinates(self) -> Optional[Tuple[int, int]]:
        """Devuelve coordenadas del monitor activo o, en su defecto, de cualquier monitor calibrado."""
        screen_manager = get_screen_manager()

        try:
            active_monitor = screen_manager.get_active_monitor()
            active_number = CoordinateManager.monitor_number_from_object(active_monitor)
            if active_number is not None:
                coords = self.get_coordinates_for_screen(active_number)
                if coords is not None:
                    return coords
        except Exception as exc:
            logger.debug(r"[COORDINATE-MANAGER] No se pudo determinar el monitor activo: %s", exc)

        for screen_number in sorted(self.calibrated_coordinates):
            coords = self.get_coordinates_for_screen(screen_number)
            if coords is not None:
                return coords

        return None

    def get_alternatives(self) -> List["UIResource"]:
        manager = get_coordinate_manager()
        return [
            resource
            for resource_id in self.alternatives
            for resource in [manager.get_ui_resource(resource_id)]
            if resource is not None and resource.is_usable
        ]

    def can_use_fallback_strategy(self, strategy_name: str) -> bool:
        return str(strategy_name or "").strip().lower() in {
            str(item).strip().lower() for item in self.fallback_strategies
        }


class UICapability:
    """Capacidad UI que puede ser utilizada por una accion."""

    def __init__(self, name: str, description: str, required_resources: List[str]):
        self.name = name
        self.description = description
        self.required_resources = list(required_resources or [])
        self.preconditions: List[str] = []
        self.effects: List[str] = []
        self.alternative_strategies: List[str] = []

    def can_execute_with_resources(self, available_resources: Set[str]) -> bool:
        return all(
            resource_id in available_resources
            for resource_id in self.required_resources
        )


class CoordinateSystem(Enum):
    """Sistemas de coordenadas soportados por JARVIS."""

    RELATIVE_SCREEN = "relative_screen"
    ABSOLUTE_DESKTOP = "absolute_desktop"
    WINDOW_RELATIVE = "window_relative"


@dataclass
class BoundingBox:
    """Rectangulo delimitador de un elemento."""

    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def center_x(self) -> int:
        return self.x + self.width // 2

    @property
    def center_y(self) -> int:
        return self.y + self.height // 2

    @property
    def center(self) -> Tuple[int, int]:
        return self.center_x, self.center_y

    def to_dict(self) -> Dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "center_x": self.center_x,
            "center_y": self.center_y,
        }


@dataclass
class ElementInfo:
    """Informacion de un elemento calibrado (compatibilidad)."""

    name: str
    element_type: str
    bounding_box: BoundingBox
    confidence: float
    coordinate_system: CoordinateSystem
    screen_number: int
    window_rect: Optional[BoundingBox] = None
    description: str = ""

    def get_absolute_coordinates(self) -> Tuple[int, int]:
        if self.coordinate_system == CoordinateSystem.ABSOLUTE_DESKTOP:
            return self.bounding_box.center

        if self.coordinate_system == CoordinateSystem.RELATIVE_SCREEN:
            monitor = get_monitor_info(self.screen_number)
            if monitor is None:
                logger.error(r"[COORDINATE-MANAGER] Monitor %s no encontrado", self.screen_number)
                return self.bounding_box.center
            return (
                int(monitor.left) + self.bounding_box.center_x,
                int(monitor.top) + self.bounding_box.center_y,
            )

        if self.coordinate_system == CoordinateSystem.WINDOW_RELATIVE:
            if self.window_rect is None:
                logger.error(r"[COORDINATE-MANAGER] WINDOW_RELATIVE requiere window_rect")
                return self.bounding_box.center
            return (
                self.window_rect.x + self.bounding_box.center_x,
                self.window_rect.y + self.bounding_box.center_y,
            )

        logger.error(r"[COORDINATE-MANAGER] Sistema no soportado: %s", self.coordinate_system)
        return self.bounding_box.center


class CoordinateManager:
    """Gestor centralizado de conocimiento UI y coordenadas calibradas."""

    def __init__(self) -> None:
        self.screen_manager = get_screen_manager()
        self.ui_resources: Dict[str, UIResource] = {}
        self.ui_capabilities: Dict[str, UICapability] = {}
        self.ui_knowledge: Dict[str, Any] = {}
        self.calibration_policies: Dict[str, Any] = {}

        logger.info(r"[COORDINATE-MANAGER] Gestor FASE 13 inicializado")
        self._initialize_base_capabilities()
        self._load_ui_knowledge()

    # ------------------------------------------------------------------
    # CAPACIDADES
    # ------------------------------------------------------------------

    def _initialize_base_capabilities(self) -> None:
        focus = UICapability(
            "focus_element",
            "Enfocar un elemento de UI",
            ["element_id"],
        )
        focus.preconditions = ["element_visible", "element_enabled"]
        focus.effects = ["element_focused"]
        focus.alternative_strategies = ["keyboard_shortcut", "hotkey"]
        self.ui_capabilities[focus.name] = focus

        click = UICapability(
            "click_element",
            "Hacer clic en un elemento de UI",
            ["element_id"],
        )
        click.preconditions = [
            "element_visible",
            "element_enabled",
            "element_focused",
        ]
        click.effects = ["element_clicked", "action_executed"]
        click.alternative_strategies = ["keyboard_shortcut", "hotkey"]
        self.ui_capabilities[click.name] = click

        type_cap = UICapability(
            "type_in_element",
            "Escribir texto en un elemento de UI",
            ["element_id"],
        )
        type_cap.preconditions = ["element_focused", "element_editable"]
        type_cap.effects = ["text_typed", "element_updated"]
        type_cap.alternative_strategies = ["keyboard_shortcut", "paste"]
        self.ui_capabilities[type_cap.name] = type_cap

    # ------------------------------------------------------------------
    # CARGA DE CONOCIMIENTO
    # ------------------------------------------------------------------

    @property
    def macros_coords_path(self) -> Path:
        return get_macros_coords_path()

    def _load_ui_knowledge(self) -> None:
        path = self.macros_coords_path
        if not path.exists():
            return

        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)

            if not isinstance(data, dict):
                logger.warning(r"[COORDINATE-MANAGER] macros_coords.json no contiene un objeto")
                return
            for problem in validate_macros_coords(data):
                logger.warning(r"[COORDINATE-MANAGER] macros_coords.json: %s", problem)

            knowledge = data.get("ui_knowledge")
            policies = data.get("calibration_policies")
            self.ui_knowledge = knowledge if isinstance(knowledge, dict) else {}
            self.calibration_policies = policies if isinstance(policies, dict) else {}
            self._process_ui_knowledge()

            # El formato oficial conserva las calibraciones bajo "calibraciones".
            # Se carga ademas el formato legacy cuando esta presente.
            self.load_from_macros_coords(data)

        except (OSError, json.JSONDecodeError) as exc:
            logger.error(r"[COORDINATE-MANAGER] Error cargando %s: %s", path, exc)

    def _process_ui_knowledge(self) -> None:
        for app_name, app_data in self.ui_knowledge.items():
            if not isinstance(app_data, dict):
                continue
            for element_name, element_data in app_data.items():
                # Un elemento sin tipo no se registra: no se sabe que es.
                if not isinstance(element_data, dict) or not _has_type(element_data):
                    continue
                resource = self._create_resource_from_knowledge(
                    f"{app_name}.{element_name}",
                    str(app_name),
                    str(element_name),
                    element_data,
                )
                if resource is not None:
                    self.register_ui_resource(resource)

    def _create_resource_from_knowledge(
        self,
        resource_id: str,
        app_name: str,
        element_name: str,
        element_data: Dict[str, Any],
    ) -> Optional[UIResource]:
        try:
            element_type = str(element_data.get("type", "element"))
            description = str(element_data.get("description", ""))
            strategy_name = str(
                element_data.get(
                    "calibration_strategy", CalibrationStrategy.VISUAL_DETECTION.value
                )
            )
            confidence = element_data.get("confidence", 0.8)

            try:
                strategy = CalibrationStrategy(strategy_name)
            except ValueError:
                strategy = CalibrationStrategy.VISUAL_DETECTION

            # Las coordenadas concretas NO se leen del conocimiento: residen
            # en la seccion ``calibraciones`` de macros_coords.json y se
            # fusionan posteriormente mediante load_from_macros_coords.
            # Un recurso de conocimiento sin calibracion no esta disponible
            # hasta que se carguen sus coordenadas.
            return UIResource(
                id=resource_id,
                name=element_name,
                resource_type=self._resource_type_for_element(element_type),
                application=app_name,
                element_type=element_type,
                calibration_strategy=strategy,
                calibrated_coordinates={},
                calibrated_regions={},
                confidence=float(confidence),
                is_available=False,
                is_calibrated=False,
                last_calibration_time=element_data.get("last_calibration_time"),
                description=description,
                alternatives=list(element_data.get("alternatives", []) or []),
                fallback_strategies=list(
                    element_data.get("fallback_strategies", []) or []
                ),
                requirements=list(element_data.get("requirements", []) or []),
                metadata=dict(element_data),
            )
        except (TypeError, ValueError) as exc:
            logger.error(r"[COORDINATE-MANAGER] Error creando recurso %s: %s", resource_id, exc)
            return None

    @staticmethod
    def _resource_type_for_element(element_type: str) -> ResourceType:
        return (
            ResourceType.REGION
            if element_type.lower() == "region"
            else ResourceType.ELEMENT
        )

    # ------------------------------------------------------------------
    # RECURSOS UI
    # ------------------------------------------------------------------

    def register_ui_resource(self, resource: UIResource) -> bool:
        try:
            self.ui_resources[resource.id] = resource
            return True
        except Exception as exc:
            logger.error(r"[COORDINATE-MANAGER] Error registrando recurso %s: %s", resource, exc)
            return False

    def get_ui_resource(self, resource_id: str) -> Optional[UIResource]:
        """Recurso por su clave ``<aplicacion>.<elemento>``.

        Si la clave exacta no esta, se busca con la aplicacion normalizada:
        "Chrome.address_bar", "Google Chrome.address_bar" y
        "app_chrome.address_bar" son el recurso "chrome.address_bar".
        """
        if not resource_id:
            return None
        key = str(resource_id).strip()
        resource = self.ui_resources.get(key)
        if resource is None:
            resource = self.ui_resources.get(self._canonical_resource_id(key))
        return resource

    @staticmethod
    def _canonical_resource_id(resource_id: str) -> str:
        """Clave con la aplicacion como la guarda la calibracion y el elemento en minusculas."""
        application, separator, element = resource_id.rpartition(".")
        if not separator or not application.strip():
            return resource_id
        try:
            from src.hands.calibration.calibration_manager import CalibrationManager

            name = application.strip()
            # Los identificadores del catalogo llevan el prefijo "app_".
            name = name[4:] if name.lower().startswith("app_") else name
            app_key = CalibrationManager._get_storage_application_key(name)
        except Exception as exc:
            logger.debug(r"[COORDINATE-MANAGER] No se pudo normalizar %s: %s", resource_id, exc)
            return resource_id
        return f"{app_key}.{element.strip().lower()}" if app_key else resource_id

    def element_status(self, application: str, element: str) -> str:
        """``calibrated`` (con coordenadas), ``known`` (conocido sin calibrar) o ``unknown``."""
        resource = self.get_ui_resource(f"{application}.{element}")
        if resource is None:
            return ELEMENT_UNKNOWN
        return ELEMENT_CALIBRATED if resource.is_usable else ELEMENT_KNOWN

    def get_available_resources(
        self, application: Optional[str] = None
    ) -> List[UIResource]:
        app_filter = str(application).strip().lower() if application else None
        return [
            resource
            for resource in self.ui_resources.values()
            if resource.is_usable
            and (app_filter is None or resource.application.lower() == app_filter)
        ]

    def find_resources_by_type(
        self,
        resource_type: ResourceType,
        application: Optional[str] = None,
    ) -> List[UIResource]:
        app_filter = str(application).strip().lower() if application else None
        return [
            resource
            for resource in self.ui_resources.values()
            if resource.resource_type == resource_type
            and resource.is_usable
            and (app_filter is None or resource.application.lower() == app_filter)
        ]

    def has_resource(self, resource_id: str) -> bool:
        resource = self.get_ui_resource(resource_id)
        return bool(resource and resource.is_usable)

    def get_resource_alternatives(self, resource_id: str) -> List[UIResource]:
        resource = self.get_ui_resource(resource_id)
        if resource is None:
            return []
        return [
            alt
            for alt_id in resource.alternatives
            for alt in [self.get_ui_resource(alt_id)]
            if alt is not None and alt.is_usable
        ]

    def get_fallback_strategies(self, resource_id: str) -> List[str]:
        resource = self.get_ui_resource(resource_id)
        return list(resource.fallback_strategies) if resource else []

    # ------------------------------------------------------------------
    # CAPACIDADES
    # ------------------------------------------------------------------

    def get_capabilities_for_resources(
        self, resource_ids: List[str]
    ) -> List[UICapability]:
        available = set(resource_ids or [])
        return [
            capability
            for capability in self.ui_capabilities.values()
            if capability.can_execute_with_resources(available)
        ]

    def can_execute_capability(
        self, capability_name: str, resource_ids: List[str]
    ) -> bool:
        capability = self.ui_capabilities.get(str(capability_name).strip())
        return bool(
            capability
            and capability.can_execute_with_resources(set(resource_ids or []))
        )

    def get_capability_alternatives(self, capability_name: str) -> List[UICapability]:
        capability = self.ui_capabilities.get(str(capability_name).strip())
        if capability is None:
            return []
        return [
            alt
            for alt_name in capability.alternative_strategies
            for alt in [self.ui_capabilities.get(alt_name)]
            if alt is not None
        ]

    # ------------------------------------------------------------------
    # POLITICA DE CALIBRACION
    # ------------------------------------------------------------------

    def get_calibration_strategy(
        self,
        application: str,
        element_type: str,
    ) -> Optional[CalibrationStrategy]:
        """
        Devuelve la estrategia permitida para una aplicacion/elemento.

        La politica es allow-by-default: una aplicacion solo queda bloqueada
        aqui cuando la configuracion la bloquea explicitamente. Esto permite
        que el sistema universal trabaje con aplicaciones nuevas sin anadirlas
        a una lista fija. Las restricciones de seguridad mas amplias pertenecen
        al preflight de CalibrationManager.
        """
        app_lower = str(application or "").strip().lower()
        element_lower = str(element_type or "").strip().lower()
        if not app_lower:
            return None

        blocked = self.calibration_policies.get("blocked_applications", []) or []
        if any(str(item).strip().lower() in app_lower for item in blocked):
            logger.warning(r"[COORDINATE-MANAGER] Aplicacion bloqueada para calibracion: %s", application)
            return None

        rules = self.calibration_policies.get("auto_calibration_rules", {}) or {}
        if isinstance(rules, dict) and app_lower in {
            str(k).lower(): v for k, v in rules.items()
        }:
            normalized_rules = {
                str(k).strip().lower(): bool(v) for k, v in rules.items()
            }
            if not normalized_rules.get(app_lower, True):
                return None

        mapping = {
            "button": CalibrationStrategy.VISUAL_DETECTION,
            "input": CalibrationStrategy.VISUAL_DETECTION,
            "field": CalibrationStrategy.VISUAL_DETECTION,
            "menu": CalibrationStrategy.VISUAL_DETECTION,
            "link": CalibrationStrategy.VISUAL_DETECTION,
            "checkbox": CalibrationStrategy.VISUAL_DETECTION,
            "radio": CalibrationStrategy.VISUAL_DETECTION,
            "select": CalibrationStrategy.VISUAL_DETECTION,
            "toolbar": CalibrationStrategy.VISUAL_DETECTION,
            "address_bar": CalibrationStrategy.VISUAL_DETECTION,
            "window": CalibrationStrategy.WINDOW_DETECTION,
            "region": CalibrationStrategy.SCREEN_CAPTURE,
        }
        return mapping.get(element_lower, CalibrationStrategy.VISUAL_DETECTION)

    def is_application_calibrable(self, application: str) -> bool:
        return self.get_calibration_strategy(application, "general") is not None

    def can_calibrate_element(self, application: str, element_type: str) -> bool:
        return self.get_calibration_strategy(application, element_type) is not None

    # ------------------------------------------------------------------
    # CALIBRACION: GET / SAVE
    # ------------------------------------------------------------------

    def get_calibration(self, element_name: str) -> Optional[Dict[str, Any]]:
        """Devuelve los datos de calibracion de un elemento UI por nombre.

        Delegado a la funcion de nivel modulo para que los parches sobre
        ``src.hands.calibration.coordinate_manager.get_calibration`` surtan efecto sobre
        las llamadas de instancia.
        """
        return get_calibration(element_name)

    def save_calibration(
        self, element_name: str, coordinates: Dict[str, Any]
    ) -> bool:
        """Guarda o actualiza los datos de calibracion de un elemento UI.

        Delegado a la funcion de nivel modulo para que los parches sobre
        ``src.hands.calibration.coordinate_manager.save_calibration`` surtan efecto sobre
        las llamadas de instancia.
        """
        return save_calibration(element_name, coordinates)

    # ------------------------------------------------------------------
    # PLANIFICADOR / EJECUCION
    # ------------------------------------------------------------------

    def get_execution_strategy_for_action(
        self,
        action_id: str,
        resource_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        strategy: Dict[str, Any] = {
            "action_id": action_id,
            "resource_id": resource_id,
            "primary_strategy": "direct_execution",
            "fallback_strategies": [],
            "resource_available": False,
            "alternative_resources": [],
            "alternative_methods": [],
        }

        if resource_id:
            resource = self.get_ui_resource(resource_id)
            if resource and resource.is_usable:
                strategy["resource_available"] = True
                strategy["primary_strategy"] = "ui_element"
                strategy["alternative_resources"] = [
                    alt.id for alt in self.get_resource_alternatives(resource_id)
                ]
                strategy["alternative_methods"] = self.get_fallback_strategies(
                    resource_id
                )
            return strategy

        action_lower = str(action_id or "").lower()
        if action_lower.startswith(("focus_", "click_", "type_")):
            for resource in self.find_resources_by_type(ResourceType.ELEMENT):
                if action_lower in {
                    str(item).lower() for item in resource.fallback_strategies
                }:
                    strategy["alternative_resources"].append(resource.id)
                    strategy["resource_available"] = True
                    strategy["primary_strategy"] = "ui_element"
                    continue
                if (
                    resource.element_type
                    and resource.element_type.lower() in action_lower
                ):
                    strategy["alternative_resources"].append(resource.id)
                    strategy["resource_available"] = True
                    strategy["primary_strategy"] = "ui_element"

        return strategy

    def get_resource_coordinates(
        self,
        resource_id: str,
        screen_number: Optional[int] = None,
    ) -> Optional[Tuple[int, int]]:
        resource = self.get_ui_resource(resource_id)
        if resource is None or not resource.is_usable:
            return None

        if screen_number is not None:
            # Con un monitor pedido no vale el punto de otro: antes se devolvia
            # el de cualquier monitor calibrado y el clic caia en otra pantalla.
            return resource.get_coordinates_for_screen(screen_number)

        return resource.get_best_coordinates()

    def validate_resource_for_action(self, action_id: str, resource_id: str) -> bool:
        resource = self.get_ui_resource(resource_id)
        if resource is None or not resource.is_usable:
            return False

        action_lower = str(action_id or "").lower()
        element_type = resource.element_type.lower()

        if action_lower.startswith("focus_"):
            return element_type in {"input", "address_bar", "field", "text", "element"}

        if action_lower.startswith("click_"):
            return element_type in {
                "button",
                "element",
                "link",
                "menu",
                "checkbox",
                "radio",
                "select",
                "toolbar",
            }

        if action_lower.startswith("type_"):
            return element_type in {"input", "address_bar", "field", "text"}

        return True

    # ------------------------------------------------------------------
    # PERFILES LOCALES VIGENTES (SQLite por machine_id y topologia)
    # ------------------------------------------------------------------

    STORE_RESOURCE_SOURCE = "calibration_profile_store"

    def set_validity_service(self, service: Any) -> None:
        """Inyecta el ``CalibrationValidityService`` (tests o adaptador propio)."""
        self._validity_service = service

    def _get_validity_service(self, validity_service: Any = None) -> Any:
        if validity_service is not None:
            return validity_service
        service = getattr(self, "_validity_service", None)
        if service is None:
            # Import perezoso: evita ciclos al cargar src.hands.
            from src.hands.calibration.calibration_validity import CalibrationValidityService

            service = CalibrationValidityService()
            self._validity_service = service
        return service

    def get_planner_resources(
        self,
        app_id: str,
        window_id: int,
        validity_service: Any = None,
    ) -> List[Dict[str, Any]]:
        """Recursos vigentes con accion real para la ventana y monitor actuales.

        Fuente unica: perfiles VALIDADO del almacen SQLite local
        (``CalibrationValidityService.resources_for_planner``), filtrados por
        ``machine_id``, huella de ventana/escala y vigencia. No lee ni escribe
        ``macros_coords.json``.
        """
        try:
            return list(self._get_validity_service(validity_service).resources_for_planner(app_id, window_id))
        except Exception as exc:
            logger.warning(r"[COORDINATE-MANAGER] No se pudieron obtener recursos vigentes de %s: %s", app_id, exc)
            return []

    def calibration_required(
        self,
        app_id: str,
        window_id: Optional[int] = None,
        validity_service: Any = None,
    ) -> bool:
        """Unico dato de calibracion que puede exponerse al catalogo global.

        Sin errores de lectura devuelve si hace falta calibrar; ante un error
        devuelve True (nunca se asume calibrado sin evidencia).
        """
        try:
            return bool(self._get_validity_service(validity_service).calibration_required(app_id, window_id))
        except Exception as exc:
            logger.warning(r"[COORDINATE-MANAGER] No se pudo evaluar calibration_required de %s: %s", app_id, exc)
            return True

    def publish_validated_resources(
        self,
        app_id: str,
        window_id: int,
        application_name: Optional[str] = None,
        validity_service: Any = None,
    ) -> List[UIResource]:
        """Publica como ``UIResource`` solo los controles vigentes de la ventana actual.

        * Sustituye los recursos publicados antes desde el almacen para esa
          aplicacion (nunca acumula coordenadas de otra ventana o monitor).
        * Los recursos legacy de ``macros_coords.json`` de la misma aplicacion
          quedan no disponibles (``superseded_by_local_profile``): no tienen
          evidencia de pertenencia a este equipo ni a esta pantalla.
        * Un control con accion de accesibilidad sin geometria validada se
          publica sin coordenadas (solo accion por accesibilidad).
        """
        app_key = str(application_name or app_id).strip().lower()
        self.withdraw_validated_resources(app_id, reason="republicacion", application_name=application_name)
        published: List[UIResource] = []
        for item in self.get_planner_resources(app_id, window_id, validity_service):
            point = item.get("point")
            box = item.get("box")
            coordinates: Dict[int, Tuple[int, int]] = {}
            regions: Dict[int, Tuple[int, int, int, int]] = {}
            if point is not None:
                x, y = int(round(point[0])), int(round(point[1]))
                screen = 0
                try:
                    monitor = self.screen_manager.get_monitor_by_point(x, y)
                    number = self.monitor_number_from_object(monitor)
                    screen = int(number) if number is not None else 0
                except Exception as exc:
                    logger.debug(r"[COORDINATE-MANAGER] Monitor del punto no determinado: %s", exc)
                coordinates[screen] = (x, y)
                if box is not None:
                    regions[screen] = tuple(int(round(v)) for v in box)  # type: ignore[assignment]
            try:
                from src.core.ui_element_model import normalize_element_type

                element_type = normalize_element_type(item.get("control_type"))
            except Exception:
                element_type = "element"
            resource = UIResource(
                id=str(item.get("resource_id")),
                name=str(item.get("name") or item.get("control_id")),
                resource_type=ResourceType.ELEMENT,
                application=app_key,
                element_type=element_type,
                calibration_strategy=CalibrationStrategy.VISUAL_DETECTION,
                calibrated_coordinates=coordinates,
                calibrated_regions=regions,
                confidence=min(
                    [float(v) for v in (item.get("confidences") or {}).values()] or [1.0]
                ),
                is_available=True,
                is_calibrated=True,
                metadata={
                    "source": self.STORE_RESOURCE_SOURCE,
                    "app_id": app_id,
                    "control_id": item.get("control_id"),
                    "profile_id": item.get("profile_id"),
                    "window_id": item.get("window_id"),
                    "display_id": item.get("display_id"),
                    "coordinate_space": item.get("coordinate_space"),
                    "interaction_method": item.get("interaction_method"),
                    "validity_action": item.get("validity_action"),
                    "provenance": list(item.get("provenance") or []),
                },
            )
            self.register_ui_resource(resource)
            published.append(resource)

        if published:
            for resource in self.ui_resources.values():
                if resource.metadata.get("source") == self.STORE_RESOURCE_SOURCE:
                    continue
                if str(resource.application or "").strip().lower() != app_key:
                    continue
                resource.is_available = False
                resource.metadata["superseded_by_local_profile"] = True
        logger.info(
            r"[COORDINATE-MANAGER] %d recurso(s) vigente(s) publicados para %s (ventana %s)",
            len(published),
            app_id,
            window_id,
        )
        return published

    def withdraw_validated_resources(
        self,
        app_id: str,
        reason: str = "",
        application_name: Optional[str] = None,
    ) -> int:
        """Retira los recursos publicados desde el almacen para una aplicacion."""
        removed = 0
        for resource_id in list(self.ui_resources):
            resource = self.ui_resources[resource_id]
            if resource.metadata.get("source") != self.STORE_RESOURCE_SOURCE:
                continue
            if resource.metadata.get("app_id") != app_id:
                continue
            del self.ui_resources[resource_id]
            removed += 1
        if removed:
            logger.info(r"[COORDINATE-MANAGER] %d recurso(s) de %s retirados: %s", removed, app_id, reason)
        return removed

    # ------------------------------------------------------------------
    # MACROS_COORDS.JSON
    # ------------------------------------------------------------------

    def load_from_macros_coords(self, calibration_data: Dict[str, Any]) -> int:
        """Carga coordenadas desde ``calibraciones`` y las fusiona con los
        recursos de conocimiento ya registrados (por ``resource_id``).

        Admite ``legacy_data.macros`` como respaldo para entradas que no
        esten cubiertas por ``calibraciones`` (p. ej. entradas de
        ``supercomplete``), preservando el comportamiento previo.
        """
        if not isinstance(calibration_data, dict):
            return 0

        calibraciones = calibration_data.get("calibraciones")
        if not isinstance(calibraciones, dict):
            calibraciones = {}

        loaded_count = 0
        # --- 1. Seccion oficial "calibraciones" (solo coordenadas) ---
        for app_name, app_data in calibraciones.items():
            if not isinstance(app_data, dict):
                continue
            for element_name, element_data in app_data.items():
                if not isinstance(element_data, dict):
                    continue
                resource_id = f"{app_name}.{element_name}"
                coordinates, regions = self._extract_coordinates_from_calibration(
                    element_data
                )
                existing = self.get_ui_resource(resource_id)
                if existing is not None:
                    # Fusionar: conservar campos de conocimiento (type,
                    # description, alternatives, ...) y anadir coordenadas.
                    existing.calibrated_coordinates = coordinates
                    existing.calibrated_regions = regions
                    existing.is_calibrated = bool(coordinates or regions)
                    existing.is_available = bool(coordinates or regions)
                    self.register_ui_resource(existing)
                else:
                    resource = self._create_legacy_resource(
                        resource_id,
                        str(app_name),
                        str(element_name),
                        element_data,
                    )
                    if resource is None:
                        continue
                    self.register_ui_resource(resource)
                loaded_count += 1

        # --- 2. Respaldo para entradas no cubiertas: "legacy_data.macros" y la
        # seccion "macros" de la raiz, que es la que escribe el calibrador manual.
        legacy_data = calibration_data.get("legacy_data")
        legacy_macros = legacy_data.get("macros") if isinstance(legacy_data, dict) else None
        loaded_count += self._load_uncovered_macros(legacy_macros)
        loaded_count += self._load_uncovered_macros(calibration_data.get("macros"))

        logger.info(r"[COORDINATE-MANAGER] Cargados %s recursos desde calibraciones", loaded_count)
        return loaded_count

    # ------------------------------------------------------------------
    # AUDITORIA DE LO HEREDADO
    # ------------------------------------------------------------------

    def audit_legacy_calibrations(self) -> List[Dict[str, str]]:
        """Incoherencias entre lo conocido y lo calibrado en ``macros_coords.json``. Solo lectura.

        Cada hallazgo lleva ``resource_id``, ``problem`` y ``detail``:

        * ``uncalibrated``: elemento conocido sin coordenadas;
        * ``unknown_element``: coordenadas de algo que no consta en ``ui_knowledge``;
        * ``monitor_missing``: coordenada de un monitor que este equipo no tiene;
        * ``point_outside_monitor``: el punto no cae dentro de ese monitor.

        No borra ni corrige nada. Los recursos publicados desde los perfiles
        locales no entran: tienen su propia vigencia.
        """
        monitors = self._monitors_by_number()
        findings: List[Dict[str, str]] = []
        for resource in self.ui_resources.values():
            if resource.metadata.get("source") != self.STORE_RESOURCE_SOURCE:
                findings.extend(self._legacy_findings(resource, monitors))
        return findings

    def _monitors_by_number(self) -> Dict[int, Any]:
        """Monitores de este equipo por su numero; vacio si no se pueden enumerar."""
        manager = getattr(self, "screen_manager", None)
        monitors: Dict[int, Any] = {}
        for monitor in getattr(manager, "monitors", None) or []:
            number = self.monitor_number_from_object(monitor)
            if number is not None:
                monitors[number] = monitor
        return monitors

    @staticmethod
    def _legacy_findings(resource: UIResource, monitors: Dict[int, Any]) -> List[Dict[str, str]]:
        def finding(problem: str, detail: str) -> Dict[str, str]:
            return {"resource_id": resource.id, "problem": problem, "detail": detail}

        findings: List[Dict[str, str]] = []
        if resource.metadata.get("source") == "macros_coords.json":
            findings.append(finding("unknown_element", "tiene coordenadas y no consta en ui_knowledge"))
        if not resource.calibrated_coordinates and not resource.calibrated_regions:
            findings.append(finding("uncalibrated", "se conoce y no tiene coordenadas"))
        if not monitors:
            return findings  # sin monitores enumerados no se puede juzgar la posicion
        for screen, (x, y) in sorted(resource.calibrated_coordinates.items()):
            monitor = monitors.get(screen)
            if monitor is None:
                findings.append(finding("monitor_missing", f"s{screen} no existe en este equipo"))
            elif not monitor.contains_point(x, y):
                findings.append(finding("point_outside_monitor", f"({x}, {y}) queda fuera de s{screen}"))
        return findings

    def _load_uncovered_macros(self, macros: Any) -> int:
        """Registra las entradas de ``macros`` que no tienen ya un recurso; devuelve cuantas."""
        if not isinstance(macros, dict):
            return 0
        loaded = 0
        for app_name, app_data in macros.items():
            if not isinstance(app_data, dict):
                continue
            for element_name, element_data in app_data.items():
                resource_id = f"{app_name}.{element_name}"
                # Lo ya cubierto por calibraciones o conocimiento no se pisa.
                if not isinstance(element_data, dict) or self.get_ui_resource(resource_id) is not None:
                    continue
                resource = self._create_legacy_resource(resource_id, str(app_name), str(element_name), element_data)
                if resource is not None:
                    self.register_ui_resource(resource)
                    loaded += 1
        return loaded

    def _extract_coordinates_from_calibration(
        self,
        element_data: Dict[str, Any],
    ) -> Tuple[Dict[int, Tuple[int, int]], Dict[int, Tuple[int, int, int, int]]]:
        """Extrae coordenadas/regiones de una entrada de ``calibraciones``.

        Formato esperado: ``{<screen_key>: [x, y] o [x, y, w, h], ...}``
        donde las claves son identificadores de pantalla (``s1``, ``s2``, ...).
        """
        coordinates: Dict[int, Tuple[int, int]] = {}
        regions: Dict[int, Tuple[int, int, int, int]] = {}
        for screen_key, value in element_data.items():
            screen_number = self.screen_number_from_key(str(screen_key))
            numbers = _coordinate_numbers(value)
            if screen_number is None or numbers is None:
                continue  # validate_macros_coords ya lo ha avisado
            coordinates[screen_number] = (numbers[0], numbers[1])
            if len(numbers) == 4:
                # [x, y, ancho, alto] -> region (izquierda, arriba, derecha, abajo).
                regions[screen_number] = (numbers[0], numbers[1], numbers[0] + numbers[2], numbers[1] + numbers[3])
        return coordinates, regions

    def _create_legacy_resource(
        self,
        resource_id: str,
        app_name: str,
        element_name: str,
        element_data: Dict[str, Any],
    ) -> Optional[UIResource]:
        coordinates, regions = self._extract_coordinates_from_calibration(element_data)
        is_calibrated = bool(coordinates or regions)
        return UIResource(
            id=resource_id,
            name=element_name,
            resource_type=ResourceType.ELEMENT,
            application=app_name,
            element_type=self._infer_element_type(element_name),
            calibration_strategy=CalibrationStrategy.VISUAL_DETECTION,
            calibrated_coordinates=coordinates,
            calibrated_regions=regions,
            confidence=0.8,
            is_available=is_calibrated,
            is_calibrated=is_calibrated,
            description=f"Elemento {element_name} de {app_name}",
            metadata={"source": "macros_coords.json"},
        )

    def _infer_element_type(self, element_name: str) -> str:
        name_lower = str(element_name or "").lower()
        if any(keyword in name_lower for keyword in ("button", "btn", "bot\u00f3n")):
            return "button"
        if any(
            keyword in name_lower
            for keyword in ("input", "field", "campo", "text", "address", "bar")
        ):
            return "input"
        if any(keyword in name_lower for keyword in ("menu", "men\u00fa")):
            return "menu"
        if any(keyword in name_lower for keyword in ("login", "inicio", "acceso")):
            return "login"
        return "element"

    # ------------------------------------------------------------------
    # COMPATIBILIDAD
    # ------------------------------------------------------------------

    def get_calibrated_coordinate(
        self,
        calibration_data: Dict[str, Any],
        application_name: str,
        element_name: str,
        screen_number: Optional[int] = None,
    ) -> Optional[Tuple[int, int]]:
        resource_id = f"{application_name}.{element_name}"
        resource = self.get_ui_resource(resource_id)
        if resource is not None:
            if screen_number is not None:
                return resource.get_coordinates_for_screen(screen_number)
            return resource.get_best_coordinates()

        return self._get_legacy_calibrated_coordinate(
            calibration_data,
            application_name,
            element_name,
            screen_number,
        )

    def _get_legacy_calibrated_coordinate(
        self,
        calibration_data: Dict[str, Any],
        application_name: str,
        element_name: str,
        screen_number: Optional[int] = None,
    ) -> Optional[Tuple[int, int]]:
        if not isinstance(calibration_data, dict):
            return None

        calibraciones = calibration_data.get("calibraciones", {})
        if not isinstance(calibraciones, dict):
            return None

        app_data = self._case_insensitive_dict_get(calibraciones, application_name)
        if not isinstance(app_data, dict):
            return None

        element_data = self._case_insensitive_dict_get(app_data, element_name)
        if not isinstance(element_data, dict):
            return None

        if screen_number is not None:
            screen_key = self.get_screen_key(screen_number)
            value = self._case_insensitive_dict_get(element_data, screen_key)
            return self._read_coordinate_value(value)

        for key in sorted(element_data, key=str):
            parsed = self._read_coordinate_value(element_data[key])
            if parsed is not None:
                return parsed

        return None

    @staticmethod
    def _case_insensitive_dict_get(data: Dict[str, Any], key: str) -> Any:
        target = str(key or "").strip().lower()
        for current_key, value in data.items():
            if str(current_key).strip().lower() == target:
                return value
        return None

    @staticmethod
    def monitor_number_from_object(monitor: Any) -> Optional[int]:
        """Extrae un numero de monitor sin asumir un atributo concreto."""
        if monitor is None:
            return None

        screen_key = getattr(monitor, "screen_key", None)
        if isinstance(screen_key, str) and screen_key.lower().startswith("s"):
            number = CoordinateManager.screen_number_from_key(screen_key)
            if number is not None:
                return number

        for attr in ("screen_number", "number", "monitor_number"):
            value = getattr(monitor, attr, None)
            if isinstance(value, int) and value > 0:
                return value

        index = getattr(monitor, "index", None)
        if isinstance(index, int):
            # Los objetos MonitorInfo de JARVIS pueden exponer indice 1-based.
            if index > 0:
                return index
            if index == 0:
                return 1

        monitor_id = getattr(monitor, "monitor_id", None)
        if isinstance(monitor_id, str):
            number = CoordinateManager.screen_number_from_key(monitor_id)
            if number is not None:
                return number

        return None

    def get_screen_key(self, screen_number: int) -> str:
        return f"s{int(screen_number)}"

    @staticmethod
    def screen_number_from_key(screen_key: str) -> Optional[int]:
        if not isinstance(screen_key, str):
            return None
        value = screen_key.strip().lower()
        if not value.startswith("s") or not value[1:].isdigit():
            return None
        number = int(value[1:])
        return number if number > 0 else None

    def get_screen_number_from_key(self, screen_key: str) -> Optional[int]:
        return self.screen_number_from_key(screen_key)

    @staticmethod
    def _read_coordinate_value(value: Any) -> Optional[Tuple[int, int]]:
        if not isinstance(value, (list, tuple)) or len(value) < 2:
            return None
        try:
            x = int(value[0])
            y = int(value[1])
        except (TypeError, ValueError):
            return None
        return x, y

    # ------------------------------------------------------------------
    # VALIDACION Y VENTANAS
    # ------------------------------------------------------------------

    def validate_coordinates(
        self,
        x: int,
        y: int,
        screen_width: int,
        screen_height: int,
    ) -> bool:
        try:
            return 0 <= int(x) < int(screen_width) and 0 <= int(y) < int(screen_height)
        except (TypeError, ValueError):
            return False

    def validate_bounding_box(
        self,
        bbox: BoundingBox,
        screen_width: int,
        screen_height: int,
    ) -> bool:
        try:
            return (
                bbox.width > 0
                and bbox.height > 0
                and bbox.x >= 0
                and bbox.y >= 0
                and bbox.right <= int(screen_width)
                and bbox.bottom <= int(screen_height)
            )
        except (TypeError, ValueError, AttributeError):
            return False

    def get_window_bounding_box(self, window_title: str) -> Optional[BoundingBox]:
        """Compatibilidad legacy: obtiene una ventana por titulo.

        Cuando la ventana esta minimizada, intenta obtener su posicion normal
        mediante Win32 en vez de confiar exclusivamente en ``pygetwindow``.
        """
        try:
            windows = gw.getWindowsWithTitle(str(window_title or ""))
        except Exception as exc:
            logger.error(r"[COORDINATE-MANAGER] Error buscando ventana %s: %s", window_title, exc)
            return None

        for window in windows or []:
            try:
                visible = getattr(window, "is_visible", True)
                if callable(visible):
                    visible = visible()
                # No descartamos una ventana minimizada: es precisamente uno
                # de los casos donde pygetwindow puede devolver geometria mala.
                if visible is False and not bool(getattr(window, "isMinimized", False)):
                    continue

                rect = self._get_window_rect(window)
                if rect is not None:
                    return rect
            except Exception:
                continue

        if windows:
            logger.warning(r"[COORDINATE-MANAGER] No se pudo obtener geometria valida para %s", window_title)
        else:
            logger.warning(r"[COORDINATE-MANAGER] Ventana no encontrada: %s", window_title)
        return None

    @staticmethod
    def _get_window_rect(window: Any) -> Optional[BoundingBox]:
        """Obtiene geometria de ventana priorizando el rectangulo normal de Win32."""
        hwnd = getattr(window, "_hWnd", None)
        if hwnd is None:
            hwnd = getattr(window, "hwnd", None)

        if isinstance(hwnd, int) and hwnd > 0 and os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                class RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", wintypes.LONG),
                        ("top", wintypes.LONG),
                        ("right", wintypes.LONG),
                        ("bottom", wintypes.LONG),
                    ]

                class POINT(ctypes.Structure):
                    _fields_ = [
                        ("x", wintypes.LONG),
                        ("y", wintypes.LONG),
                    ]

                class WINDOWPLACEMENT(ctypes.Structure):
                    _fields_ = [
                        ("length", wintypes.UINT),
                        ("flags", wintypes.UINT),
                        ("showCmd", wintypes.UINT),
                        ("ptMinPosition", POINT),
                        ("ptMaxPosition", POINT),
                        ("rcNormalPosition", RECT),
                    ]

                user32 = ctypes.windll.user32
                user32.GetWindowPlacement.argtypes = [
                    wintypes.HWND,
                    ctypes.POINTER(WINDOWPLACEMENT),
                ]
                user32.GetWindowPlacement.restype = wintypes.BOOL

                placement = WINDOWPLACEMENT()
                placement.length = ctypes.sizeof(WINDOWPLACEMENT)

                if user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
                    rect = placement.rcNormalPosition
                    width = int(rect.right - rect.left)
                    height = int(rect.bottom - rect.top)
                    if width > 0 and height > 0:
                        return BoundingBox(
                            x=int(rect.left),
                            y=int(rect.top),
                            width=width,
                            height=height,
                        )
            except Exception:
                pass

        try:
            left = int(getattr(window, "left", 0))
            top = int(getattr(window, "top", 0))
            width = int(getattr(window, "width", 0))
            height = int(getattr(window, "height", 0))
            if width > 0 and height > 0:
                return BoundingBox(left, top, width, height)
        except (TypeError, ValueError):
            return None

        return None


_coordinate_manager: Optional[CoordinateManager] = None


def get_coordinate_manager() -> CoordinateManager:
    """Obtiene la instancia global del gestor de coordenadas."""
    global _coordinate_manager
    if _coordinate_manager is None:
        _coordinate_manager = CoordinateManager()
    return _coordinate_manager


def get_calibration(element_name: str) -> Optional[Dict[str, Any]]:
    """Devuelve los datos de calibracion de un elemento UI por nombre (nivel modulo)."""
    mgr = get_coordinate_manager()
    for resource in mgr.ui_resources.values():
        if str(resource.name or "").strip().lower() == str(element_name or "").strip().lower():
            coords = resource.get_best_coordinates()
            if coords is not None:
                x, y = coords
                return {
                    "x": x,
                    "y": y,
                    "application": resource.application,
                    "element": resource.name,
                }
            regions = resource.calibrated_regions
            if regions:
                screen = next(iter(regions))
                region = regions[screen]
                return {
                    "x": region[0],
                    "y": region[1],
                    "width": region[2] - region[0],
                    "height": region[3] - region[1],
                    "application": resource.application,
                    "element": resource.name,
                }
    return None


def save_calibration(element_name: str, coordinates: Dict[str, Any]) -> bool:
    """Guarda o actualiza los datos de calibracion de un elemento UI (nivel modulo)."""
    if not isinstance(coordinates, dict) or "x" not in coordinates or "y" not in coordinates:
        # Sin punto no hay calibracion: antes se guardaba (0, 0).
        logger.error(r"[COORDINATE-MANAGER] Calibracion de %s sin coordenadas x/y", element_name)
        return False
    try:
        mgr = get_coordinate_manager()
        app_name = str(coordinates.get("application", "unknown")).strip()
        resource_id = f"{app_name}.{str(element_name).strip()}"
        existing = mgr.get_ui_resource(resource_id)
        x = int(coordinates["x"])
        y = int(coordinates["y"])
        if existing is not None:
            existing.calibrated_coordinates = {1: (x, y)}
            existing.is_calibrated = True
            existing.is_available = True
            mgr.register_ui_resource(existing)
        else:
            resource = UIResource(
                id=resource_id,
                name=str(element_name).strip(),
                resource_type=ResourceType.ELEMENT,
                application=app_name,
                element_type="element",
                calibration_strategy=CalibrationStrategy.VISUAL_DETECTION,
                calibrated_coordinates={1: (x, y)},
                calibrated_regions={},
                confidence=1.0,
                is_available=True,
                is_calibrated=True,
            )
            mgr.register_ui_resource(resource)
        return True
    except (TypeError, ValueError) as exc:
        logger.error(r"[COORDINATE-MANAGER] Error guardando calibracion %s: %s", element_name, exc)
        return False


__all__ = [
    "ResourceType",
    "CalibrationStrategy",
    "UIResource",
    "UICapability",
    "CoordinateSystem",
    "BoundingBox",
    "ElementInfo",
    "CoordinateManager",
    "get_coordinate_manager",
    "get_calibration",
    "save_calibration",
]
