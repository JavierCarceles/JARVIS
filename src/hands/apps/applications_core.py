"""
Sistema de conocimiento de aplicaciones para planificacion jerarquica.

Responsabilidades principales:
- Conocimiento estructurado de aplicaciones.
- Capacidades basicas reutilizables.
- Integracion con calibracion especifica y global.
- Soporte para preflight y login.
- Compatibilidad con comandos legacy.

El conocimiento de una aplicacion se mantiene separado de su implementacion
concreta para que el planificador pueda trabajar con capacidades genericas.
"""

from __future__ import annotations

from src.core.log import get_logger
import ctypes
import difflib
import os
import platform
import shutil
import subprocess
import sys
import time
import webbrowser
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

from src.hands.calibration.calibration_manager import SW_RESTORE, USER32

from src.hands.actions.action_registry import ActionType, get_action_registry, register_action
from src.hands.apps.application_preflight import ApplicationPreflight, get_application_preflight
from src.hands.calibration.calibration_manager import get_calibration_manager
from src.memory.storage import Entity, get_memory_manager, valid_http_url
from src.desktop.screen_manager import get_screen_manager

logger = get_logger(__name__)

# Procesos auxiliares (powershell, tasklist...) sin consola visible: una
# consola nueva puede quitar el primer plano a la ventana de la aplicacion.
_SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


RESOLUTION_FUZZY_THRESHOLD = 0.7
_MAX_RESOLUTION_ALTERNATIVES = 3
RESOLUTION_AMBIGUITY_GAP = 0.05


@dataclass
class ApplicationResolutionResult:
    """Resultado de la resolucion de una aplicacion por nombre.

    Atributos:
        app: Aplicacion resuelta o ``None`` si no hubo coincidencia.
        confidence: Confianza de la coincidencia (1.0 exacto/alias, ratio
            difuso para nombres imperfectos, 0.0 sin coincidencia).
        method: Metodo usado: ``exact_normalized``, ``dynamic_alias``,
            ``fuzzy_name``, ``fuzzy_alias`` o ``none``.
        alternatives: Otras aplicaciones candidatas ordenadas por similitud
            (solo se rellena en resolucion difusa).
        is_ambiguous: ``True`` cuando la resolucion difusa tiene otra
            candidata dentro del umbral de proximidad
            (``RESOLUTION_AMBIGUITY_GAP``) del mejor resultado, por lo que no
            debe seleccionarse silenciosamente una aplicacion posiblemente
            incorrecta. El llamador debe pedir aclaracion al usuario.
        ambiguity_reason: Descripcion legible de la ambiguedad detectada o
            ``None`` si no hay ambiguedad.
    """

    app: Optional[ApplicationKnowledge]
    confidence: float
    method: str
    alternatives: List[ApplicationKnowledge]
    is_ambiguous: bool = False
    ambiguity_reason: Optional[str] = None


class ApplicationCapability(Enum):
    """Capacidades que puede ofrecer una aplicacion."""

    OPEN = "open"
    CLOSE = "close"
    NAVIGATE = "navigate"
    SEARCH = "search"
    TYPE = "type"
    CLICK = "click"
    WAIT = "wait"
    SCREENSHOT = "screenshot"
    LOGIN = "login"
    LOGOUT = "logout"
    REFRESH = "refresh"
    NEW_TAB = "new_tab"
    CLOSE_TAB = "close_tab"
    SWITCH_TAB = "switch_tab"
    ZOOM = "zoom"
    SCROLL = "scroll"
    BOOKMARK = "bookmark"
    DOWNLOAD = "download"
    UPLOAD = "upload"
    SHARE = "share"
    PRINT = "print"
    EXPORT = "export"
    IMPORT = "import"


class ApplicationState(Enum):
    """Estados posibles de una aplicacion."""

    CLOSED = "closed"
    OPEN = "open"
    ACTIVE = "active"
    INACTIVE = "inactive"
    LOADING = "loading"
    READY = "ready"
    ERROR = "error"
    BACKGROUND = "background"


@dataclass
class UIElement:
    """Elemento UI de una aplicacion - conocimiento declarativo con calibracion.

    Representa **que** elementos de interfaz conoce la aplicacion y **cual**
    capacidad requiere. Mantiene tanto el conocimiento estructurado (nombre,
    tipo, descripcion, capacidad asociada) como la informacion de calibracion
    necesaria para localizar el elemento en pantalla en tiempo de ejecucion
    (coordinates, screen, is_calibrated).
    """

    name: str
    type: str
    description: str = ""
    required_capability: Optional[ApplicationCapability] = None
    coordinates: Optional[Dict[str, Any]] = None
    screen: int = 0
    calibration_data: Optional[Dict[str, Any]] = None

    def is_calibrated(self) -> bool:
        """Indica si el elemento tiene coordenadas validas para hacer clic."""
        if self.coordinates is None:
            return False
        if isinstance(self.coordinates, dict):
            return "x" in self.coordinates and "y" in self.coordinates
        return bool(self.coordinates)


@dataclass
class ApplicationCapabilityDef:
    """Definicion de una capacidad de aplicacion."""

    capability: ApplicationCapability
    name: str
    description: str
    required_ui_elements: List[str]
    preconditions: List[str]
    effects: List[str]
    cost: float
    timeout: float = 30.0
    retry_count: int = 3
    alternatives: Optional[List[str]] = None

    def __post_init__(self) -> None:
        if self.alternatives is None:
            self.alternatives = []


@dataclass
class ApplicationKnowledge:
    """Conocimiento estructurado de una aplicacion."""

    name: str
    type: str
    executable: Optional[str] = None
    url: Optional[str] = None
    icon: Optional[str] = None
    capabilities: Optional[List[ApplicationCapabilityDef]] = None
    ui_elements: Optional[List[UIElement]] = None
    states: Optional[List[ApplicationState]] = None
    login_required: bool = False
    calibration_policy: Optional[List[str]] = None
    preflight_requirements: Optional[List[str]] = None
    default_state: ApplicationState = ApplicationState.CLOSED
    metadata: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.capabilities is None:
            self.capabilities = []
        if self.ui_elements is None:
            self.ui_elements = []
        if self.states is None:
            self.states = [ApplicationState.CLOSED]
        if self.calibration_policy is None:
            self.calibration_policy = []
        if self.preflight_requirements is None:
            self.preflight_requirements = []
        if self.metadata is None:
            self.metadata = {}

    def get_capability(self, capability_name: str) -> Optional[ApplicationCapabilityDef]:
        """Obtiene una capacidad por nombre."""
        target = str(capability_name).strip().lower()
        return next(
            (
                capability
                for capability in self.capabilities
                if capability.capability.value == target or capability.name.lower() == target
            ),
            None,
        )

    def get_observed_facts(self) -> Dict[str, Any]:
        """Devuelve los hechos observados durante el descubrimiento.

        Son datos reales obtenidos del sistema (ruta del ejecutable,
        ventana detectada, proceso activo, etc.). Devuelve dict vacio
        cuando no hay metadata o no se registraron hechos observados.
        """
        if not self.metadata:
            return {}
        return dict(self.metadata.get("observed_facts") or {})

    def get_inferred_data(self) -> Dict[str, Any]:
        """Devuelve los datos inferidos o no verificados.

        Son deducciones no verificadas (tipo por extension, suposicion
        de capacidad, etc.). Devuelve dict vacio cuando no hay metadata
        o no se registraron datos inferidos.
        """
        if not self.metadata:
            return {}
        return dict(self.metadata.get("inferred_data") or {})

    def get_unverified_capabilities(self) -> List["ApplicationCapabilityDef"]:
        """Devuelve las capacidades declaradas pero no verificadas en tiempo de ejecucion.

        Una capacidad esta verificada cuando esta declarada
        (``is_capable``) y la aplicacion esta disponible en runtime
        (``is_available``). Las no verificadas son las declaradas cuya
        disponibilidad no puede confirmarse. Esto permite al Planner
        distinguir capacidades reales de suposiciones.
        """
        result: List["ApplicationCapabilityDef"] = []
        for cap in (self.capabilities or []):
            if self.is_capable(cap.capability) and not self.is_capability_available(cap.capability):
                result.append(cap)
        return result

    def get_inferred_capabilities(self) -> List["ApplicationCapabilityDef"]:
        """Devuelve las capacidades inferidas (no confirmadas) almacenadas en
        ``inferred_data``.

        Estas capacidades NO estan en ``self.capabilities`` y por tanto
        ``is_capable`` retorna ``False`` para ellas: no se tratan como
        capacidades confirmadas de la aplicacion. Solo son deducciones no
        verificadas (tipo por extension, suposicion de capacidad, etc.).
        """
        inferred_data = self.get_inferred_data()
        caps_inferidas = inferred_data.get("capabilities_inferidas") if inferred_data else None
        if not caps_inferidas:
            return []
        result: List["ApplicationCapabilityDef"] = []
        for cap_dict in caps_inferidas:
            try:
                result.append(
                    ApplicationCapabilityDef(
                        capability=ApplicationCapability(str(cap_dict.get("capability", ""))),
                        name=str(cap_dict.get("name", "")),
                        description=str(cap_dict.get("description", "")),
                        required_ui_elements=list(cap_dict.get("required_ui_elements") or []),
                        preconditions=list(cap_dict.get("preconditions") or []),
                        effects=list(cap_dict.get("effects") or []),
                        cost=float(cap_dict.get("cost", 0.0)),
                        timeout=float(cap_dict.get("timeout", 30.0)),
                        retry_count=int(cap_dict.get("retry_count", 3)),
                        alternatives=list(cap_dict.get("alternatives") or []),
                    )
                )
            except (ValueError, KeyError, TypeError):
                # Capacidad inferida mal formada: se omite, no se asume como confirmada.
                continue
        return result

    def get_ui_element(self, element_name: str) -> Optional[UIElement]:
        """Obtiene un elemento UI por nombre."""
        target = str(element_name).strip().lower()
        return next(
            (element for element in self.ui_elements if element.name.lower() == target),
            None,
        )

    def is_capable(self, capability: ApplicationCapability) -> bool:
        """Comprueba si la aplicacion posee una capacidad especifica.

        Esta es una comprobacion **declarativa**: verifica unicamente que la
        capacidad esta registrada en el modelo de conocimiento, sin garantizar
        que la aplicacion este disponible en tiempo de ejecucion. Para esa
        distincion, usar :meth:`is_capability_available`.
        """
        wanted = getattr(capability, "value", capability)
        return any(
            getattr(definition.capability, "value", definition.capability) == wanted
            for definition in self.capabilities
        )

    def is_available(self) -> bool:
        """Comprueba si la aplicacion esta disponible en tiempo de ejecucion.

        Reune la logica de :func:`_check_application_available` como metodo de
        modelo: una aplicacion esta disponible si su ejecutable esta en el
        PATH o en una ruta de archivo valida, o si no tiene ejecutable pero si
        URL. No distingue mayusculas/minusculas del ejecutable ni resuelve
        aliases; la normalizacion de nombres recae sobre el gestor.
        """
        return _check_application_available(self)

    def is_capability_available(
        self, capability: ApplicationCapability
    ) -> bool:
        """Distingue una capacidad **disponible** de una sola **declarada**.

        Una capacidad esta disponible cuando esta declarada en el modelo
        (:meth:`is_capable`) **y** la aplicacion es disponible en tiempo de
        ejecucion (:meth:`is_available`). Devuelve ``False`` siempre que la
        aplicacion no pueda comprobarse o la capacidad no este declarada.
        """
        return self.is_capable(capability) and self.is_available()

    def get_calibrated_elements(self) -> List[UIElement]:
        """Obtiene los elementos UI conocidos que tienen coordenadas calibradas.

        El conocimiento declarativo (``UIElement``) no almacena coordenadas;
        la calibracion se consulta en tiempo de ejecucion al
        ``CoordinateManager``, que gestiona ``data/macros_coords.json``.
        Si el gestor no esta disponible, devuelve una lista vacia.
        """
        try:
            from src.hands.calibration.coordinate_manager import get_coordinate_manager
            coord_manager = get_coordinate_manager()
        except Exception:
            return []

        if coord_manager is None:
            return []

        app_key = self.metadata.get("entity_id", self.name).strip().lower() if self.metadata else self.name
        result: List[UIElement] = []
        for element in self.ui_elements:
            resource_id = f"{app_key}.{element.name.strip().lower()}"
            resource = coord_manager.get_ui_resource(resource_id)
            if resource is not None and resource.is_usable:
                result.append(element)
        return result


def _reconstruct_metadata(entity: Entity) -> Dict[str, Any]:
    """Construye el dict de metadata para una ApplicationKnowledge reconstruida.

    Almacena el ``entity.id`` original y los aliases para trazabilidad y
    uso futuro por el normalizador de nombres.
    """
    metadata: Dict[str, Any] = {}
    if entity.metadata and isinstance(entity.metadata, dict):
        metadata.update(entity.metadata)
    metadata["entity_id"] = entity.id
    if entity.aliases:
        metadata["aliases"] = list(entity.aliases)
    return metadata


def _serialize_ui_element(element: "UIElement") -> Dict[str, Any]:
    """Serializa un :class:`UIElement` a un dict JSON-friendly.

    Serializa conocimiento declarativo (name, type, description,
    required_capability) y datos de calibracion (coordinates, screen,
    calibration_data) para poder localizar el elemento en pantalla en tiempo
    de ejecucion.
    """
    result: Dict[str, Any] = {
        "name": element.name,
        "type": element.type,
        "description": element.description,
        "required_capability": (
            element.required_capability.value
            if element.required_capability is not None
            else None
        ),
    }
    if element.coordinates is not None:
        result["coordinates"] = element.coordinates
    if element.screen != 0:
        result["screen"] = element.screen
    if element.calibration_data is not None:
        result["calibration_data"] = element.calibration_data
    return result


def _declarative_ui_element(element: "UIElement") -> Dict[str, Any]:
    """Conocimiento del elemento sin sus datos de calibracion.

    Es lo que se guarda en el catalogo: las coordenadas son de un equipo y de
    una pantalla, y el catalogo es comun a todos.
    """
    return {
        key: value
        for key, value in _serialize_ui_element(element).items()
        if key not in ("coordinates", "screen", "calibration_data")
    }


def _ui_element_from_item(item: Any) -> Optional["UIElement"]:
    """``UIElement`` de un elemento guardado; None si no es un objeto con ``name`` y ``type``."""
    if not isinstance(item, dict) or not item.get("name") or not item.get("type"):
        return None
    required_capability: Optional[ApplicationCapability] = None
    cap_raw = item.get("required_capability")
    if cap_raw is not None:
        try:
            required_capability = ApplicationCapability(str(cap_raw).strip().lower())
        except ValueError:
            logger.info(f"Capability UI desconocida omitida: '{cap_raw}'")
    return UIElement(
        name=item["name"],
        type=item["type"],
        description=item.get("description", ""),
        required_capability=required_capability,
        coordinates=item.get("coordinates"),
        screen=item.get("screen", 0),
        calibration_data=item.get("calibration_data"),
    )


def _app_aliases(app: ApplicationKnowledge) -> List[str]:
    """Aliases dinamicos de ``metadata['aliases']`` como lista de cadenas."""
    if app.metadata and isinstance(app.metadata, dict):
        return [str(a) for a in (app.metadata.get("aliases") or [])]
    return []


# Listas de ApplicationKnowledge que solo se guardan cuando tienen contenido.
_OPTIONAL_LISTS = ("calibration_policy", "preflight_requirements")


def _text_list(value: Any) -> List[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _merged_aliases(first: Optional[List[str]], second: Optional[List[str]]) -> List[str]:
    """Aliases de las dos listas, sin repetidos (sin distinguir mayusculas) y en orden."""
    merged: Dict[str, str] = {}
    for alias in [*(first or []), *(second or [])]:
        merged.setdefault(str(alias).casefold(), str(alias))
    return list(merged.values())


def _same_persisted_content(entity: Entity, entity_data: Dict[str, Any]) -> bool:
    """True si la entidad guardada tiene el mismo contenido que ``entity_data``
    (se ignoran ``created_at``, ``updated_at`` y ``metadata``)."""
    return (
        entity.type == entity_data.get("type")
        and entity.name == entity_data.get("name")
        and (entity.properties or {}) == entity_data.get("properties")
        and list(entity.aliases or []) == list(entity_data.get("aliases") or [])
        and list(entity.tags or []) == list(entity_data.get("tags") or [])
        and float(entity.confidence) == float(entity_data.get("confidence", 1.0))
    )


class ApplicationManager:
    """Gestor del conocimiento estructurado de aplicaciones."""

    def __init__(self) -> None:
        self.applications: Dict[str, ApplicationKnowledge] = {}
        self.memory_manager = get_memory_manager()
        self._initialize_applications()

    @staticmethod
    def _normalize_name(app_name: str) -> str:
        """Normaliza nombres habituales de aplicaciones a una clave interna."""
        normalized = str(app_name or "").strip().lower()
        aliases = {
            "google chrome": "chrome",
            "chrome": "chrome",
            "microsoft edge": "edge",
            "edge": "edge",
            "mozilla firefox": "firefox",
            "firefox": "firefox",
            "bloc de notas": "notepad",
            "notepad": "notepad",
            "calculadora": "calculator",
            "calculator": "calculator",
            "paint": "paint",
            "microsoft paint": "paint",
            "explorador de archivos": "explorer",
            "explorer": "explorer",
            "file explorer": "explorer",
            "explorador": "explorer",
            "s\u00edmbolo del sistema": "cmd",
            "simbolo del sistema": "cmd",
            "command prompt": "cmd",
            "cmd": "cmd",
            "spotify": "spotify",
        }
        return aliases.get(normalized, normalized)

    def _initialize_applications(self) -> None:
        """Inicializa el conocimiento de las aplicaciones base."""
        chrome = ApplicationKnowledge(
            name="Chrome",
            type="browser",
            executable="chrome",
            url="https://chrome.google.com",
            capabilities=[
                ApplicationCapabilityDef(
                    capability=ApplicationCapability.OPEN,
                    name="open_chrome",
                    description="Abre Chrome",
                    required_ui_elements=[],
                    preconditions=["chrome_closed"],
                    effects=["chrome_open", "chrome_active"],
                    cost=10.0,
                ),
                ApplicationCapabilityDef(
                    capability=ApplicationCapability.NAVIGATE,
                    name="navigate_to_url",
                    description="Navega a una URL",
                    required_ui_elements=["address_bar"],
                    preconditions=["chrome_open", "chrome_active", "address_bar_focused"],
                    effects=["url_changed"],
                    cost=3.0,
                ),
                ApplicationCapabilityDef(
                    capability=ApplicationCapability.SEARCH,
                    name="search_in_google",
                    description="Busca en Google",
                    required_ui_elements=["search_bar"],
                    preconditions=["chrome_open", "chrome_active"],
                    effects=["search_performed"],
                    cost=2.0,
                ),
            ],
            ui_elements=[
                UIElement(
                    name="address_bar",
                    type="input",
                    required_capability=ApplicationCapability.NAVIGATE,
                ),
                UIElement(
                    name="search_bar",
                    type="input",
                    required_capability=ApplicationCapability.SEARCH,
                ),
                UIElement(
                    name="new_tab_button",
                    type="button",
                    required_capability=ApplicationCapability.NEW_TAB,
                ),
            ],
            states=[
                ApplicationState.CLOSED,
                ApplicationState.OPEN,
                ApplicationState.ACTIVE,
                ApplicationState.LOADING,
            ],
            login_required=False,
            calibration_policy=["address_bar", "search_bar"],
            preflight_requirements=["application_available"],
            default_state=ApplicationState.CLOSED,
        )

        spotify = ApplicationKnowledge(
            name="Spotify",
            type="media",
            executable="spotify",
            url="https://spotify.com",
            capabilities=[
                ApplicationCapabilityDef(
                    capability=ApplicationCapability.OPEN,
                    name="open_spotify",
                    description="Abre Spotify",
                    required_ui_elements=[],
                    preconditions=["spotify_closed"],
                    effects=["spotify_open", "spotify_active"],
                    cost=15.0,
                ),
                ApplicationCapabilityDef(
                    capability=ApplicationCapability.NAVIGATE,
                    name="play_song",
                    description="Reproduce una canci\u00f3n",
                    required_ui_elements=["search_bar", "play_button"],
                    preconditions=["spotify_open", "spotify_active"],
                    effects=["song_playing"],
                    cost=5.0,
                ),
            ],
            ui_elements=[
                UIElement(
                    name="search_bar",
                    type="input",
                    required_capability=ApplicationCapability.SEARCH,
                ),
                UIElement(
                    name="play_button",
                    type="button",
                    required_capability=ApplicationCapability.NAVIGATE,
                ),
            ],
            states=[
                ApplicationState.CLOSED,
                ApplicationState.OPEN,
                ApplicationState.ACTIVE,
            ],
            login_required=True,
            calibration_policy=["search_bar", "play_button"],
            preflight_requirements=["application_available", "login_required"],
            default_state=ApplicationState.CLOSED,
        )

        self.register_application(chrome)
        self.register_application(spotify)
        self._load_custom_applications()

    def register_application(self, app: ApplicationKnowledge) -> bool:
        """Registra una aplicacion en memoria y en el gestor.

        Evita duplicados: si la aplicacion ya esta registrada en el gestor
        (por nombre normalizado), no se sobrescribe y se devuelve ``False``,
        igual que ``_load_custom_applications``, que tambien omite las
        aplicaciones ya registradas. Si el duplicado trae aliases nuevos
        (``metadata['aliases']``), se anaden a la aplicacion ya registrada y se
        persiste la entidad de ESA aplicacion (no la del duplicado), para que
        ``_resolve_alias`` los vea en ejecuciones posteriores. Devuelve
        ``True`` cuando la aplicacion nueva queda registrada.

        Al persistir ``app_<clave>`` en ``entities.json`` se conserva el
        ``created_at`` de la entidad que ya estuviera guardada, y si su
        contenido no cambia no se reescribe el fichero: arrancar el gestor
        (que registra Chrome y Spotify) no modifica ``entities.json`` en cada
        inicio.
        """
        try:
            key = self._normalize_name(app.name)
            if key in self.applications:
                existing = self.applications[key]
                nuevos = self._aliases_nuevos(existing, _app_aliases(app))
                if not nuevos:
                    logger.info("Aplicacion '%s' ya registrada; se omite el duplicado", key)
                    return False
                if not isinstance(existing.metadata, dict):
                    existing.metadata = {}
                existing.metadata["aliases"] = _app_aliases(existing) + nuevos
                logger.info(
                    "Aplicacion '%s' ya registrada; se omite el duplicado y se anaden sus aliases %s",
                    key, nuevos,
                )
                self._persist_application(key, existing)
                return False

            self._persist_application(key, app)
            self.applications[key] = app
            return True
        except Exception as exc:
            logger.info(f"Error procesando solicitud: {str(exc)}")
            return False

    @staticmethod
    def _aliases_nuevos(existing: ApplicationKnowledge, aliases: List[str]) -> List[str]:
        """Aliases de ``aliases`` que la aplicacion registrada aun no tiene."""
        vistos = {a.casefold() for a in _app_aliases(existing)}
        nuevos: List[str] = []
        for alias in aliases:
            if alias.casefold() not in vistos:
                vistos.add(alias.casefold())
                nuevos.append(alias)
        return nuevos

    def _persist_aliases_of_existing_entity(self, key: str, app: ApplicationKnowledge) -> bool:
        """Una aplicacion cargada de una entidad con otro id (legacy ``youtube``,
        descubierta ``paquete:...``) guarda sus aliases en ESA entidad, sin
        cambiar su formato. Devuelve False si la aplicacion no viene de una.

        Guardarla como ``app_<clave>`` creaba un registro duplicado que el
        siguiente arranque descartaba, y el alias nuevo se perdia.
        """
        metadata = app.metadata if isinstance(app.metadata, dict) else {}
        entity_id = metadata.get("entity_id")
        previa = self._persisted_app_entity(entity_id) if entity_id and entity_id != f"app_{key}" else None
        if previa is None:
            return False
        aliases = _app_aliases(app)
        if list(previa.aliases or []) != aliases:
            previa.aliases = aliases
            self.memory_manager.save_entity(previa)
        return True

    def _persist_application(self, key: str, app: ApplicationKnowledge) -> None:
        """Guarda ``app_<clave>`` en memoria conservando ``created_at`` y sin
        reescribir ``entities.json`` si el contenido guardado ya es el mismo."""
        if self._persist_aliases_of_existing_entity(key, app):
            return
        entity_data = {
            "id": f"app_{key}",
            "type": "application",
            "name": app.name,
            "properties": {
                "type": app.type,
                "executable": app.executable,
                "url": app.url,
                "login_required": app.login_required,
                "capabilities": [cap.capability.value for cap in app.capabilities],
                "ui_elements": [_declarative_ui_element(e) for e in app.ui_elements],
                "states": [s.value for s in app.states],
            },
            "aliases": _app_aliases(app),
            "confidence": 1.0,
            "tags": [],
        }
        for name in _OPTIONAL_LISTS:
            if getattr(app, name):
                entity_data["properties"][name] = list(getattr(app, name))
        previa = self._persisted_app_entity(entity_data["id"])
        if previa is not None:
            # Chrome y Spotify se registran en cada arranque: lo que el usuario les
            # ha ensenado (aliases) y lo que otros modulos han anotado no se pisa.
            saved = previa.properties if isinstance(previa.properties, dict) else {}
            entity_data["properties"] = {**saved, **entity_data["properties"]}
            entity_data["aliases"] = _merged_aliases(previa.aliases, entity_data["aliases"])
        if previa is not None and _same_persisted_content(previa, entity_data):
            return
        if previa is not None and previa.created_at:
            entity_data["created_at"] = previa.created_at
        self.memory_manager.save_entity(Entity.from_dict(entity_data))

    def _persisted_app_entity(self, entity_id: str) -> Optional[Entity]:
        """Entidad ya guardada con ese id, o None (tambien si el gestor de
        memoria no permite consultarla)."""
        get_entity = getattr(self.memory_manager, "get_entity", None)
        if not callable(get_entity):
            return None
        try:
            previa = get_entity(entity_id)
        except Exception as exc:
            logger.debug("No se pudo leer la entidad previa %s: %s", entity_id, exc)
            return None
        return previa if isinstance(previa, Entity) else None

    def register_discovered_application(
        self,
        name: str,
        type: str = "application",
        executable: Optional[str] = None,
        url: Optional[str] = None,
        observed_facts: Optional[Dict[str, Any]] = None,
        inferred_data: Optional[Dict[str, Any]] = None,
        inferred_capabilities: Optional[List[ApplicationCapabilityDef]] = None,
        capabilities: Optional[List[ApplicationCapabilityDef]] = None,
        ui_elements: Optional[List[UIElement]] = None,
        states: Optional[List[ApplicationState]] = None,
        login_required: bool = False,
        calibration_policy: Optional[List[str]] = None,
        preflight_requirements: Optional[List[str]] = None,
        default_state: ApplicationState = ApplicationState.CLOSED,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ApplicationKnowledge:
        """Registra temporalmente una aplicacion descubierta en memoria sin
        persistir en entities.json.

        La aplicacion representa un descubrimiento en tiempo de ejecucion que
        no existe en el catalogo conocido. Se almacena solo en el diccionario
        en memoria ``self.applications`` y NO se guarda mediante
        ``memory_manager.save_entity``, por lo que no altera el esquema, las
        siete entidades originales ni el contenido de
        ``data/memory/entities.json``.

        Separacion conceptual de la informacion:
        - ``observed_facts``: datos reales del descubrimiento (ruta del
          ejecutable, ventana detectada, proceso activo, etc.).
        - ``inferred_data``: deducciones no verificadas (tipo por extension,
          suposicion de capacidad, capacidades inferidas, etc.).
        - ``capabilities``: capacidades declaradas/confirmadas del modelo de
          conocimiento (no son inferencias; solo capacidades observadas o
          confirmadas).
        - Las capacidades inferidas (``inferred_capabilities``) NO se
          persisten como capacidades confirmadas en
          ``ApplicationKnowledge.capabilities``: se guardan en
          ``inferred_data`` para mantener el contrato
          ``observed_facts`` / ``inferred_data`` /
          ``unverified_capabilities`` de :class:`ApplicationKnowledge`.

        Args:
            name: Nombre de la aplicacion descubierta.
            app_type: Tipo de aplicacion (default "application").
            executable: Ruta al ejecutable, si se observo.
            url: URL de la aplicacion, si se conocio.
            observed_facts: Hechos observados durante el descubrimiento.
            inferred_data: Datos inferidos / no verificados.
            inferred_capabilities: Capacidades inferidas (no confirmadas) que
              NO se anaden a ``capabilities``; se almacenan en
              ``inferred_data`` para no tratarlas como confirmadas.
            capabilities: Capacidades declaradas/confirmadas (no inferidas).
            ui_elements: Elementos UI conocidos (sin calibracion).
            states: Estados conocidos de la aplicacion.
            login_required: Si se requiere login.
            calibration_policy: Politicas de calibracion.
            preflight_requirements: Requisitos de preflight.
            default_state: Estado por defecto.
            metadata: Metadatos adicionales (se fusionan con discovered/temporary).

        Returns:
            El objeto ApplicationKnowledge creado y registrado en memoria.
        """
        discovered_metadata: Dict[str, Any] = {
            "discovered": True,
            "temporary": True,
            "source": "discovery",
        }
        if observed_facts:
            discovered_metadata["observed_facts"] = observed_facts
        if inferred_data:
            discovered_metadata["inferred_data"] = inferred_data
        # Las capacidades inferidas NO se anaden a capabilities (no son
        # confirmadas): se almacenan en inferred_data para mantener el
        # contrato observed_facts / inferred_data / unverified_capabilities.
        if inferred_capabilities:
            if "inferred_data" not in discovered_metadata:
                discovered_metadata["inferred_data"] = {}
            descuberta_inferida = dict(discovered_metadata["inferred_data"])
            descuberta_inferida["capabilities_inferidas"] = [
                {
                    "capability": cap.capability.value,
                    "name": cap.name,
                    "description": cap.description,
                    "required_ui_elements": list(cap.required_ui_elements),
                    "preconditions": list(cap.preconditions),
                    "effects": list(cap.effects),
                    "cost": cap.cost,
                    "timeout": cap.timeout,
                    "retry_count": cap.retry_count,
                    "alternatives": list(cap.alternatives or []),
                }
                for cap in inferred_capabilities
            ]
            discovered_metadata["inferred_data"] = descuberta_inferida
        if metadata:
            discovered_metadata.update(metadata)

        app = ApplicationKnowledge(
            name=name,
            type=type,
            executable=executable,
            url=url,
            capabilities=capabilities,
            ui_elements=ui_elements,
            states=states,
            login_required=login_required,
            calibration_policy=calibration_policy,
            preflight_requirements=preflight_requirements,
            default_state=default_state,
            metadata=discovered_metadata,
        )

        key = self._normalize_name(app.name)

        # 1. Si ya existe una app bajo la clave normalizada, no reemplazar:
        #    conservar siempre la entrada previa (nunca sobrescribir una app de
        #    catalogo con una descubierta homonima).
        if key in self.applications:
            existing = self.applications[key]
            logger.info(f"Aplicacion descubierta '{key}' ya existe en memoria por "
                f"nombre normalizado duplicado; se conserva la entrada previa "
                f"y no se reemplaza. "
                "")
            return existing

        # 2. Detectar conflictos por alias: el nombre normalizado de la nueva
        #    app no debe coincidir con un alias de ninguna app existente, ni los
        #    aliases de la nueva con nombres/aliases de apps existentes.
        new_aliases = []
        if app.metadata and isinstance(app.metadata, dict):
            new_aliases = [str(a).strip().lower() for a in (app.metadata.get("aliases") or [])]

        for existing_app in self.applications.values():
            existing_key = self._normalize_name(existing_app.name)
            existing_aliases = []
            if existing_app.metadata and isinstance(existing_app.metadata, dict):
                existing_aliases = [str(a).strip().lower() for a in (existing_app.metadata.get("aliases") or [])]

            # 2a. Nombre normalizado de la nueva == alias de una existente.
            if key in existing_aliases:
                logger.info(f"Aplicacion descubierta '{key}' colisiona con un alias de "
                    f"la aplicacion ya registrada '{existing_key}'; se conserva "
                    f"la entrada previa y no se reemplaza. "
                    "")
                return existing_app

            # 2b. Alias de la nueva == nombre normalizado de una existente.
            if existing_key in new_aliases:
                logger.info(f"Aplicacion descubierta '{key}' declara un alias que "
                    f"colisiona con el nombre normalizado de '{existing_key}'; "
                    f"se conserva la entrada previa y no se reemplaza. "
                    "")
                return existing_app

            # 2c. Alias de la nueva == alias de una existente.
            if any(a in existing_aliases for a in new_aliases):
                logger.info(f"Aplicacion descubierta '{key}' declara un alias que "
                    f"colisiona con un alias de '{existing_key}'; se conserva "
                    f"la entrada previa y no se reemplaza. "
                    "")
                return existing_app

        # 3. Sin conflictos: registrar y retornar la nueva app.
        self.applications[key] = app
        logger.info(f"Aplicacion descubierta registrada temporalmente en memoria: '{key}' "
            "")
        return app

    def get_application(self, app_name: str) -> Optional[ApplicationKnowledge]:
        """Obtiene una aplicacion por nombre o alias.

        Resuelve primero mediante ``_normalize_name`` (alias estaticos
        hardcodeados) y, si no encuentra nada, busca en los aliases
        dinamicos almacenados en ``metadata['aliases']`` de las
        aplicaciones ya registradas (provenientes de ``Entity.aliases``
        al materializar apps desde entities.json).
        """
        normalized = self._normalize_name(app_name)
        app = self.applications.get(normalized)
        if app is not None:
            return app
        return self._resolve_alias(normalized)

    def _resolve_alias(self, normalized_name: str) -> Optional[ApplicationKnowledge]:
        """Resuelve un alias dinamico contra las aplicaciones ya registradas.

        Busca ``normalized_name`` en ``metadata['aliases']`` de cada
        aplicacion registrada. Los aliases provienen de ``Entity.aliases``
        al materializar apps desde entities.json (ver
        ``_reconstruct_metadata``).
        """
        for existing_app in self.applications.values():
            if existing_app.metadata and isinstance(existing_app.metadata, dict):
                aliases = existing_app.metadata.get("aliases")
                if aliases:
                    alias_list = [str(a).lower() for a in aliases]
                    if normalized_name in alias_list:
                        return existing_app
        return None

    def resolve_application(self, app_name: str) -> ApplicationResolutionResult:
        """Resuelve una aplicacion a partir de un nombre ya normalizado.

        Orden de resolucion:
        1. nombre normalizado exacto (incluye los alias estaticos de
           ``_normalize_name``);
        2. alias dinamico (``metadata['aliases']`` de las aplicaciones
           registradas, via ``_resolve_alias``);
        3. nombre imperfecto (errores de escritura, variantes) mediante
           coincidencia difusa con ``difflib`` sobre el nombre y los aliases
           de cada aplicacion registrada.

        Devuelve la mejor coincidencia con su confianza, el metodo usado y las
        alternativas ordenadas por similitud. Si no hay coincidencia,
        devuelve ``app=None``, ``confidence=0.0`` y ``method="none"``.

        Cuando la resolucion es difusa y existe otra candidata dentro del
        umbral de proximidad (``RESOLUTION_AMBIGUITY_GAP``) del mejor
        resultado, el campo ``is_ambiguous`` se establece en ``True`` junto
        con una ``ambiguity_reason``, para que el llamador no seleccione
        silenciosamente una aplicacion posiblemente incorrecta y pueda pedir
        aclaracion al usuario.
        """
        normalized = self._normalize_name(app_name or "")

        # 1. Exacto: nombre normalizado (cubre alias estaticos hardcodeados).
        app = self.applications.get(normalized)
        if app is not None:
            return ApplicationResolutionResult(
                app=app, confidence=1.0, method="exact_normalized", alternatives=[]
            )

        # 2. Alias dinamico de aplicaciones ya registradas.
        app = self._resolve_alias(normalized)
        if app is not None:
            return ApplicationResolutionResult(
                app=app, confidence=1.0, method="dynamic_alias", alternatives=[]
            )

        # 3. Difuso: nombres imperfectos sobre nombre y aliases registrados.
        best_app: Optional[ApplicationKnowledge] = None
        best_ratio = 0.0
        best_method = "none"
        candidates: list = []
        for candidate in self.applications.values():
            ratios: list = []
            name_ratio = difflib.SequenceMatcher(None, normalized, candidate.name.lower()).ratio()
            ratios.append(("fuzzy_name", name_ratio))
            if candidate.metadata and isinstance(candidate.metadata, dict):
                for alias in candidate.metadata.get("aliases") or []:
                    alias_ratio = difflib.SequenceMatcher(
                        None, normalized, str(alias).lower()
                    ).ratio()
                    ratios.append(("fuzzy_alias", alias_ratio))
            method, ratio = max(ratios, key=lambda item: item[1])
            if ratio > best_ratio:
                best_ratio = ratio
                best_app = candidate
                best_method = method
            candidates.append((ratio, candidate))

        if best_app is not None and best_ratio >= RESOLUTION_FUZZY_THRESHOLD:
            sorted_candidates = sorted(
                candidates, key=lambda item: item[0], reverse=True
            )
            alternatives = [
                candidate_app
                for ratio, candidate_app in sorted_candidates
                if candidate_app is not best_app
            ][:_MAX_RESOLUTION_ALTERNATIVES]

            # Detectar coincidencias ambiguas: si otra candidata esta lo
            # suficientemente cerca del mejor resultado, no se selecciona
            # silenciosamente una aplicacion posiblemente incorrecta. Se marca
            # la ambiguedad para que el llamador pueda pedir aclaracion.
            is_ambiguous = False
            ambiguity_reason = None
            for ratio, candidate_app in sorted_candidates:
                if candidate_app is best_app:
                    continue
                if best_ratio - ratio < RESOLUTION_AMBIGUITY_GAP:
                    is_ambiguous = True
                    ambiguity_reason = (
                        f"Coincidencia ambigua entre '{best_app.name}' y "
                        f"'{candidate_app.name}' (diferencia de similitud "
                        f"{best_ratio - ratio:.2f} < umbral "
                        f"{RESOLUTION_AMBIGUITY_GAP})"
                    )
                    break

            return ApplicationResolutionResult(
                app=best_app,
                confidence=best_ratio,
                method=best_method,
                alternatives=alternatives,
                is_ambiguous=is_ambiguous,
                ambiguity_reason=ambiguity_reason,
            )

        return ApplicationResolutionResult(
            app=None, confidence=best_ratio, method="none", alternatives=[]
        )

    def calculate_resolution_evidence(self, app_name: str) -> dict:
        """Calcula y conserva la evidencia/confianza de una resolucion de aplicacion.

        Utiliza :meth:`resolve_application` para obtener el resultado y
        calcula una puntuacion de evidencia basada en la confianza, el metodo
        usado y la presencia de alternativas. La evidencia se conserva en el
        ``metadata`` de la aplicacion resuelta (mecanismo existente).

        La puntuacion de evidencia pondera el ``confidence`` por el metodo
        (exacto/alias = 1.0, difuso = 0.8) y aplica una penalizacion leve por
        cada alternativa candidata (maximo 0.2), de modo que una resolucion
        exacta sin alternativas puntua 1.0 y una resolucion difusa ambigua
        puntua menor.

        Argumentos:
            app_name: Nombre de la aplicacion a resolver (ya normalizado o no).

        Retorna:
            Diccionario con claves: ``app_name``, ``app_name_resolved`` (si hay
            coincidencia), ``confidence``, ``method``, ``evidence_score``,
            ``has_match``, ``alternatives_count``, ``is_ambiguous`` y
            ``ambiguity_reason`` (ambiguedad de la resolucion, si procede).
        """
        result = self.resolve_application(app_name)

        if result.app is None:
            return {
                "app_name": app_name,
                "app_name_resolved": None,
                "confidence": result.confidence,
                "method": result.method,
                "evidence_score": 0.0,
                "has_match": False,
                "alternatives_count": 0,
                "is_ambiguous": False,
                "ambiguity_reason": None,
            }

        confidence = result.confidence
        method_weight = {
            "exact_normalized": 1.0,
            "dynamic_alias": 1.0,
            "fuzzy_name": 0.8,
            "fuzzy_alias": 0.8,
            "none": 0.0,
        }.get(result.method, 0.5)

        alternatives_penalty = min(len(result.alternatives) * 0.05, 0.2)
        evidence_score = max(0.0, min(1.0, confidence * method_weight - alternatives_penalty))

        if result.app.metadata is None:
            result.app.metadata = {}
        result.app.metadata["resolution_evidence"] = {
            "confidence": confidence,
            "method": result.method,
            "evidence_score": evidence_score,
            "resolved_name": app_name,
            "is_ambiguous": result.is_ambiguous,
            "ambiguity_reason": result.ambiguity_reason,
        }

        return {
            "app_name": app_name,
            "app_name_resolved": result.app.name,
            "confidence": confidence,
            "method": result.method,
            "evidence_score": evidence_score,
            "has_match": True,
            "alternatives_count": len(result.alternatives),
            "is_ambiguous": result.is_ambiguous,
            "ambiguity_reason": result.ambiguity_reason,
        }

    def get_stored_resolution_evidence(self, app_name: str) -> Optional[dict]:
        """Recupera la evidencia de resolucion guardada para una aplicacion.

        Busca la aplicacion por nombre normalizado (clave de
        ``self.applications``) y devuelve el contenido de
        ``metadata["resolution_evidence"]`` si existe.

        Argumentos:
            app_name: Nombre de la aplicacion (se normaliza internamente).

        Retorna:
            Diccionario con la evidencia guardada o ``None`` si no hay nada
            registrado para esa aplicacion.
        """
        normalized = self._normalize_name(app_name or "")
        app = self.applications.get(normalized)
        if app is None or not app.metadata:
            return None
        return app.metadata.get("resolution_evidence")

    def get_applications_by_type(self, app_type: str) -> List[ApplicationKnowledge]:
        """Obtiene aplicaciones por tipo."""
        target = str(app_type).strip().lower()
        return [app for app in self.applications.values() if app.type.lower() == target]

    def get_applications_by_capability(self, capability: ApplicationCapability) -> List[ApplicationKnowledge]:
        """Obtiene aplicaciones con una capacidad determinada."""
        return [app for app in self.applications.values() if app.is_capable(capability)]

    @staticmethod
    def _reconstruct_capabilities(
        capability_strings: Any,
    ) -> List["ApplicationCapabilityDef"]:
        """Convierte una lista de strings de capacidad en ApplicationCapabilityDef.

        Cada string valido se normaliza (strip + lower) y se intenta convertir
        a ``ApplicationCapability``. Strings invalidos se omiten sin error.

        Los ApplicationCapabilityDef reconstruidos usan defaults minimos
        (cost=5.0, empty preconditions/effects/required_ui_elements) ya que
        la Entity no almacena esa informacion detallada.
        """
        result: List[ApplicationCapabilityDef] = []
        if not isinstance(capability_strings, list):
            return result

        for cap_str in capability_strings:
            if not isinstance(cap_str, str):
                continue
            normalized = cap_str.strip().lower()
            if not normalized:
                continue
            try:
                cap_enum = ApplicationCapability(normalized)
            except ValueError:
                logger.info(f"Capacidad desconocida omitida: '{normalized}' "
                    "")
                continue
            result.append(
                ApplicationCapabilityDef(
                    capability=cap_enum,
                    name=f"cap_{normalized}",
                    description=f"Capacidad: {normalized}",
                    required_ui_elements=[],
                    preconditions=[],
                    effects=[],
                    cost=5.0,
                )
            )
        return result

    @staticmethod
    def _reconstruct_ui_elements(elements_data: Any) -> List[UIElement]:
        """Reconstruye la lista de :class:`UIElement` desde ``properties``.

        Cada item debe ser un dict con al menos ``name`` y ``type``. Lo que
        no lo es se omite y queda un aviso en el log (otro formato, como el
        diccionario por nombre de ``applications.json``, se convierte con
        ``ui_elements_from_any``). El ``required_capability`` se resuelve a
        ``ApplicationCapability``; si el valor no es valido se deja a ``None``.
        """
        result: List[UIElement] = []
        if not isinstance(elements_data, list):
            if elements_data is not None:
                logger.warning(
                    "ui_elements con formato %s no admitido (se espera una lista): se ignoran",
                    type(elements_data).__name__,
                )
            return result

        for item in elements_data:
            element = _ui_element_from_item(item)
            if element is None:
                logger.warning(
                    "Elemento UI descartado: hace falta un objeto con name y type (llego %s)",
                    type(item).__name__,
                )
            else:
                result.append(element)
        return result

    @staticmethod
    def _reconstruct_states(states_data: Any) -> List[ApplicationState]:
        """Reconstruye la lista de :class:`ApplicationState` desde ``properties``.

        Cada item debe ser un string convertible a ``ApplicationState``.
        Items invalidos se omiten sin error. Si no se puede reconstruir
        ningun estado (entrada ausente o vacia), se devuelve el default
        ``[ApplicationState.CLOSED]`` manteniendo el contrato de
        ``ApplicationKnowledge.__post_init__``.
        """
        result: List[ApplicationState] = []
        if not isinstance(states_data, list):
            return [ApplicationState.CLOSED]

        for item in states_data:
            if not isinstance(item, str):
                continue
            try:
                result.append(ApplicationState(item.strip().lower()))
            except ValueError:
                logger.info(f"Estado desconocido omitido: '{item}' "
                    "")

        if not result:
            return [ApplicationState.CLOSED]
        return result

    def _reconstruct_application(self, entity: Entity) -> Optional[ApplicationKnowledge]:
        """Reconstruye un objeto ApplicationKnowledge desde una Entity.

        Lee entidades con dos formatos de ``properties``:

        - Formato ``register_application`` (applications_core.py:351):
          ``{type, executable, url, login_required, capabilities,
          ui_elements, states}``.
        - Formato legacy ``data/memory/entities.json``:
          ``{url, executable, category}``.

        El campo ``type`` del ApplicationKnowledge se resuelve con prioridad:
        ``properties.type`` -> ``properties.category`` -> ``"application"``.

        Las capability strings (``properties.capabilities``) se convierten a
        ``ApplicationCapabilityDef`` validos. Strings invalidos se omiten.

        Los ``properties.ui_elements`` (lista de dicts) y ``properties.states``
        (lista de strings) se reconstruyen a ``UIElement`` y ``ApplicationState``
        respectivamente. Si faltan, se usan los defaults de
        ``ApplicationKnowledge`` (``[]`` y ``[CLOSED]``).

        Devuelve ``None`` si la entidad carece de nombre usable (name+id
        ambos vacios), permitiendo al llamador omitirla sin crash.
        """
        try:
            name = entity.name or entity.id
            if not name or not isinstance(name, str):
                return None

            properties = entity.properties
            if not isinstance(properties, dict):
                properties = {}

            app_type = (
                properties.get("type")
                or properties.get("category")
                or "application"
            )

            capabilities = self._reconstruct_capabilities(
                properties.get("capabilities", []),
            )

            app = ApplicationKnowledge(
                name=name,
                type=str(app_type),
                executable=properties.get("executable"),
                url=properties.get("url"),
                capabilities=capabilities,
                ui_elements=self._reconstruct_ui_elements(properties.get("ui_elements")),
                states=self._reconstruct_states(properties.get("states")),
                login_required=bool(properties.get("login_required", False)),
                metadata=_reconstruct_metadata(entity),
                calibration_policy=_text_list(properties.get("calibration_policy")),
                preflight_requirements=_text_list(properties.get("preflight_requirements")),
            )
            return app
        except Exception as exc:
            logger.info(f"Error reconstruyendo aplicacion desde entidad "
                f"(id={getattr(entity, 'id', '?')}): {exc} "
                f"")
            return None

    def _load_custom_applications(self) -> None:
        """Carga aplicaciones personalizadas persistidas en memoria.

        Lee todas las entities de tipo ``"application"`` y materializa
        ``ApplicationKnowledge`` mediante :meth:`_reconstruct_application`.
        De las aplicaciones ya registradas (p.ej. Chrome, Spotify) solo se
        toman los aliases guardados, para no duplicarlas.
        """
        try:
            entities = self.memory_manager.get_entities_by_type("application")
            if not isinstance(entities, list):
                logger.info("Las entidades no son una lista "
                    "")
                return

            for entity in entities:
                app = self._reconstruct_application(entity)
                if app is None:
                    continue
                key = self._normalize_name(app.name)
                if key in self.applications:
                    existing = self.applications[key]
                    if not isinstance(existing.metadata, dict):
                        existing.metadata = {}
                    aliases = _merged_aliases(_app_aliases(existing), _app_aliases(app))
                    if aliases:
                        existing.metadata["aliases"] = aliases
                    logger.info(f"Aplicacion '{key}' ya registrada, se omite "
                        "")
                    continue
                self.applications[key] = app
                logger.info(f"Aplicacion '{key}' cargada desde entidad "
                    "")
        except Exception as exc:
            logger.info(f"Error cargando aplicaciones desde memoria: {exc} "
                f"")

    def get_application_capabilities(self, app_name: str) -> Dict[str, Any]:
        """Obtiene capacidades de una aplicacion en formato de planificacion."""
        app = self.get_application(app_name)
        if not app:
            return {}

        return {
            capability.name: {
                "description": capability.description,
                "required_ui_elements": list(capability.required_ui_elements),
                "preconditions": list(capability.preconditions),
                "effects": list(capability.effects),
                "cost": capability.cost,
                "alternatives": list(capability.alternatives or []),
                "capability": capability.capability.value,
                "timeout": capability.timeout,
                "retry_count": capability.retry_count,
            }
            for capability in app.capabilities
        }

    def get_application_ui_elements(self, app_name: str) -> Dict[str, Any]:
        """Obtiene los elementos UI conocidos de una aplicacion.

        Devuelve el **conocimiento declarativo** de cada elemento (type,
        description, required_capability). La informacion de coordenadas
        concretas se consulta por separado al ``CoordinateManager``.
        """
        app = self.get_application(app_name)
        if not app:
            return {}

        return {
            element.name: {
                "type": element.type,
                "description": element.description,
                "required_capability": (
                    element.required_capability.value
                    if element.required_capability
                    else None
                ),
            }
            for element in app.ui_elements
        }

    def get_calibration_status(
        self, app_name: str, window_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """Estado de calibracion que el catalogo puede exponer: solo ``calibration_required``.

        Consulta los perfiles locales (SQLite por ``machine_id``) a traves de
        ``CoordinateManager.calibration_required`` con la misma clave de
        almacenamiento que usa el pipeline de calibracion
        (``CalibrationManager._get_storage_application_key``). Nunca devuelve
        coordenadas, monitores, escala ni identificadores de ventana. Ante
        cualquier error se informa ``calibration_required=True``: no se asume
        calibrado sin evidencia.
        """
        app = self.get_application(app_name)
        name = app.name if app is not None else str(app_name or "").strip()
        status: Dict[str, Any] = {
            "application": name,
            "registered": app is not None,
            "calibration_required": True,
        }
        if not name:
            return status
        try:
            from src.hands.calibration.calibration_manager import CalibrationManager
            from src.hands.calibration.coordinate_manager import get_coordinate_manager

            app_key = CalibrationManager._get_storage_application_key(name) or name
            status["calibration_required"] = bool(
                get_coordinate_manager().calibration_required(app_key, window_id)
            )
        except Exception as exc:
            logger.warning("No se pudo consultar calibration_required de %s: %s", name, exc)
        return status

    def is_application_available(self, app_name: str) -> bool:
        """Comprueba disponibilidad en tiempo de ejecucion de una aplicacion.

        Distingue **disponible** (el ejecutable esta instalado o la app tiene
        URL) de **simplemente declarada** (existe en el modelo pero su
        ejecutable no esta disponible). Delega en ``ApplicationKnowledge.is_available``.
        """
        app = self.get_application(app_name)
        if not app:
            return False
        try:
            return bool(app.is_available())
        except Exception as exc:
            logger.info(f"Error comprobando disponibilidad de {app_name}: {exc} "
                "")
            return False

    def is_capability_available(
        self, app_name: str, capability: ApplicationCapability
    ) -> bool:
        """Distingue una capacidad **disponible** de una sola **declarada**.

        Una capacidad esta disponible si esta declarada en el modelo
        (``ApplicationKnowledge.is_capable``) y la aplicacion es disponible
        en tiempo de ejecucion (``ApplicationKnowledge.is_available``).
        """
        app = self.get_application(app_name)
        if not app:
            return False
        try:
            return bool(app.is_capability_available(capability))
        except (TypeError, ValueError):
            return False
        except Exception as exc:
            logger.info(f"Error comprobando capacidad disponible de {app_name}: {exc} "
                "")
            return False

    def is_application_open(self, app_name: str) -> bool:
        """Comprueba si la aplicacion ya tiene un proceso en ejecucion en el SO.

        Operacion de inspeccion de lectura sola: consulta el sistema operativo
        (tasklist en Windows, pgrep en Unix) sobre el ejecutable de la
        aplicacion registrada. Nunca lanza, instala ni modifica ninguna
        aplicacion. Devuelve False si la app no esta registrada o no se puede
        consultar el sistema.
        """
        app = self.get_application(app_name)
        if app is None:
            return False
        try:
            return _proceso_de_aplicacion_activo(app, app_name)
        except Exception as exc:
            logger.info(f"Error comprobando si {app_name} esta abierta: {exc} "
                "")
            return False

    def get_application_observed_facts(self, app_name: str) -> Dict[str, Any]:
        """Devuelve los hechos observados de una aplicacion, o dict vacio si no existe."""
        app = self.get_application(app_name)
        if not app:
            return {}
        return app.get_observed_facts()

    def get_application_inferred_data(self, app_name: str) -> Dict[str, Any]:
        """Devuelve los datos inferidos de una aplicacion, o dict vacio si no existe."""
        app = self.get_application(app_name)
        if not app:
            return {}
        return app.get_inferred_data()

    def get_application_unverified_capabilities(self, app_name: str) -> List["ApplicationCapabilityDef"]:
        """Devuelve las capacidades declaradas pero no verificadas de una aplicacion.

        Devuelve lista vacia si la aplicacion no existe o no tiene
        capacidades no verificadas.
        """
        app = self.get_application(app_name)
        if not app:
            return []
        return app.get_unverified_capabilities()


# Instancia global del gestor de aplicaciones.
_app_manager: Optional[ApplicationManager] = None


def get_application_manager() -> ApplicationManager:
    """Obtiene la instancia global del gestor de aplicaciones."""
    global _app_manager
    if _app_manager is None:
        _app_manager = ApplicationManager()
    return _app_manager


# ============================================================================
# CAPACIDADES REUTILIZABLES
# ============================================================================

def _app_knowledge_to_preflight_dict(app: ApplicationKnowledge) -> Dict[str, Any]:
    """Convierte un ApplicationKnowledge a un dict compatible con ApplicationPreflight.check().

    Incluye los campos que el preflight evalua: nombre, app_id, login_required,
    logged_in, resources_available, url y executable. Los campos app_id, logged_in y
    resources_available se leen de metadata cuando existen; de lo contrario se
    dejan en sus valores por defecto (cadena vacia / None).
    """
    metadata = app.metadata or {}
    return {
        "name": app.name,
        "app_id": str(metadata.get("app_id", "") or ""),
        "login_required": app.login_required,
        "logged_in": metadata.get("logged_in", None),
        "resources_available": metadata.get("resources_available", None),
        "url": app.url,
        "executable": app.executable,
    }


def _spawn_application_process(argv: List[str]) -> Any:
    """Crea el proceso de una aplicacion con argv estructurado (nunca por shell).

    Punto unico de creacion de procesos de ``open_application``; se pasa como
    ``process_spawner`` al servicio de lanzamiento.
    """
    return subprocess.Popen(list(argv))


def _open_application_url(url: str) -> bool:
    """Abre una URL de aplicacion web con el navegador predeterminado."""
    return bool(webbrowser.open(url))


# Servicio de apertura vigente, con el catalogo y el preflight con los que se creo.
_launch_service_cache: Any = None


def _launch_service_for_open() -> Any:
    """Servicio unico de apertura con las dependencias de este modulo.

    Se conserva mientras el catalogo y el preflight sean los mismos: asi el
    destino local de cada aplicacion se resuelve una vez por sesion y no en
    cada consulta de sus ventanas, y el servicio recuerda lo que ha abierto.
    """
    global _launch_service_cache
    from src.hands.apps.platform_launch import ApplicationLaunchService

    app_manager = get_application_manager()
    preflight = get_application_preflight()
    cached = _launch_service_cache
    if cached is not None and cached[1] is app_manager and cached[2] is preflight:
        return cached[0]

    # Las funciones de este modulo se buscan al usarlas, no al crear el servicio.
    def spawn(argv: List[str]) -> Any:
        return _spawn_application_process(argv)

    def open_url(url: str) -> bool:
        return _open_application_url(url)

    def available(app: Any) -> bool:
        return _check_application_available(app)

    service = ApplicationLaunchService(
        app_manager=app_manager,
        preflight=preflight,
        process_spawner=spawn,
        url_opener=open_url,
        availability_checker=available,
        is_open_checker=lambda name, _app: app_manager.is_application_open(name),
    )
    _launch_service_cache = (service, app_manager, preflight)
    return service


def has_application_window(app_name: str) -> bool:
    """True si el servicio de lanzamiento identifica alguna ventana visible de la aplicacion.

    Para las aplicaciones cuyo proceso no se encuentra por el ejecutable del
    catalogo (paquetes de Windows, aplicaciones descubiertas en el equipo).
    Solo lectura: no abre nada.
    """
    try:
        return bool(_launch_service_for_open().windows_of(app_name))
    except Exception as exc:
        logger.debug("No se pudieron consultar las ventanas de %s: %s", app_name, exc)
        return False


@register_action(
    name="open_application",
    description="Abre una aplicaci\u00f3n gen\u00e9rica",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    tags=["aplicacion", "open", "reusable"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicaci\u00f3n a abrir",
        }
    },
    # Sin precondicion de estado: la propia accion resuelve si la aplicacion
    # existe y devuelve not_found. "application_exists" no lo escribia nadie y
    # la hoja HTN se rechazaba antes de ejecutar.
    preconditions=[],
    effects=["application_open"],
    cost=10.0,
    capability="open_application",
    planner_enabled=True,
)
def open_application(app_name: str) -> str:
    """Abre una aplicacion por el flujo unico de lanzamiento y valida el resultado.

    Delega en ``ApplicationLaunchService.open`` (``platform_launch``):
    catalogo global -> (si no esta o no tiene destino) resolucion local por
    ``machine_id`` y fuentes de descubrimiento con auto-registro ->
    ``ApplicationPreflight`` obligatorio -> si ya tiene una ventana, se trae al
    frente -> si no, lanzamiento con argv estructurado -> verificacion de
    proceso/ventana. Una apertura con exito no se repite mientras el proceso
    siga vivo.

    Errores: ``ValueError`` si la aplicacion no existe en el catalogo ni en
    este equipo (codigo ``not_found``); ``RuntimeError`` con el mensaje estructurado (preflight,
    disponibilidad, ambiguedad, lanzamiento o verificacion) en otro caso. El
    error estructurado completo queda en el atributo ``operation_error`` de la
    excepcion.
    """
    from src.core.operation_errors import ErrorCode

    service = _launch_service_for_open()
    outcome = service.open(app_name)
    display = outcome.app_name or str(app_name)
    if outcome.success:
        if outcome.reused_existing:
            _bring_to_front(service, outcome.window)
            return f"Aplicacion {display} ya esta abierta; se reutilizo la instancia existente"
        if outcome.window_verified:
            return f"Aplicaci\u00f3n {display} abierta exitosamente (ventana verificada)"
        return f"Aplicaci\u00f3n {display} abierta exitosamente"

    error = outcome.error
    if error is not None and error.code == ErrorCode.NOT_FOUND:
        exc: Exception = ValueError(f"Aplicacion no encontrada: {app_name}")
    else:
        message = error.user_message() if error is not None else f"No se pudo abrir {display}"
        exc = RuntimeError(message)
    setattr(exc, "operation_error", error)
    setattr(exc, "launch_outcome", outcome)
    logger.info("open_application(%s) fallo: %s", display, error)
    raise exc


def _bring_to_front(service: Any, window: Any) -> None:
    """Trae al frente la ventana que se reutiliza, aunque este minimizada. Si el sistema no deja, sigue abierta."""
    try:
        desktop = service.adapter._get_desktop() if window is not None else None
        result = desktop.activate_window(int(window.window_id)) if desktop is not None else None
        if result is not None and not result.ok:
            logger.info("La ventana reutilizada no quedo en primer plano: %s", result.error)
    except Exception as exc:
        logger.debug("No se pudo traer al frente la ventana reutilizada: %s", exc)


# Procesos que son el propio escritorio: siempre estan en marcha, y terminarlos lo quita.
_SHELL_PROCESSES = frozenset({"explorer", "finder"})


def _process_key(name: Any) -> str:
    """Nombre de un proceso sin carpeta ni ``.exe``, en minusculas."""
    return os.path.basename(str(name or "").replace("\\", "/")).strip().lower().removesuffix(".exe")


def _never_terminated(process_name: str) -> bool:
    """True si terminar ese proceso quitaria el escritorio o apagaria al propio JARVIS."""
    key = _process_key(process_name)
    return key in _SHELL_PROCESSES or key.startswith("python") or key == _process_key(sys.executable)


def _is_process_running(process_name: str) -> bool:
    """Comprueba si un proceso con el nombre dado sigue en ejecucion.

    Usa ``tasklist`` en Windows y ``pgrep`` en sistemas Unix para verificar
    la presencia del proceso por nombre de imagen/ejecutable. Devuelve ``False``
    ante cualquier error de consulta, para no bloquear el cierre por problemas
    de introspeccion del sistema.
    """
    name = os.path.basename(str(process_name or "").replace("\\", "/")).strip()
    if not name:
        return False
    try:
        if platform.system() == "Windows":
            # tasklist filtra por el nombre de imagen completo: "chrome" no casa con chrome.exe.
            if "." not in name:
                name += ".exe"
            result = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {name}"],
                capture_output=True,
                text=True,
                errors="replace",  # contesta en cp850: una tilde no deja sin leer el nombre
                check=False,
                timeout=_PROCESS_QUERY_SECONDS,
                creationflags=_SIN_VENTANA,
            )
            output = result.stdout or ""
            return name.lower() in output.lower()
        return any(
            subprocess.run(["pgrep", *query], capture_output=True, check=False,
                           timeout=_PROCESS_QUERY_SECONDS).returncode == 0
            for query in _unix_process_queries(name)
        )
    except (OSError, subprocess.SubprocessError):
        return False


_PROCESS_QUERY_SECONDS = 10.0


def _unix_process_queries(process_name: str) -> List[List[str]]:
    """Argumentos de ``pgrep``/``pkill`` para un programa: por su nombre y, en macOS, por su bundle.

    Sin distinguir mayusculas. En macOS el proceso de ``chrome`` se llama
    "Google Chrome" y solo se reconoce por la ruta ``.../Google Chrome.app/Contents/MacOS/``.
    """
    name = process_name[:-4] if process_name.lower().endswith(".exe") else process_name
    queries = [["-ix", name]]
    if platform.system() == "Darwin":
        literal = "".join("\\" + char if char in ".^$*+?()[]{}|\\" else char for char in name)
        queries.append(["-if", rf"[/ ]{literal}\.app/Contents/MacOS/"])
    return queries


# Segundos que se espera a que las ventanas desaparezcan tras pedirles el cierre.
_CLOSE_WAIT_SECONDS = 3.0


def _wait_until(condition: Any) -> bool:
    """Sondea ``condition`` hasta ``_CLOSE_WAIT_SECONDS``; True en cuanto se cumple."""
    deadline = time.monotonic() + _CLOSE_WAIT_SECONDS
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def _close_windows_orderly(target: str) -> Optional[bool]:
    """Cierre ordenado de las ventanas de la aplicacion por el contrato de escritorio.

    True: tenia ventanas y ya no queda ninguna. False: alguna sigue abierta
    (la aplicacion puede estar preguntando si guarda). None: no se le
    identifico ninguna ventana y no se ha tocado nada.
    """
    service = _launch_service_for_open()
    # Tambien las que no se ven: sin ellas, el proceso se terminaria con su documento sin guardar.
    if not service.windows_of(target, include_hidden=True):
        return None
    service.close(target, only_owned=False)
    deadline = time.monotonic() + _CLOSE_WAIT_SECONDS
    while service.windows_of(target, include_hidden=True):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


@register_action(
    name="close_application",
    description="Cerrar una aplicaci\u00f3n",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    # "destructive": se puede perder lo que no este guardado, asi que el flujo
    # de voz pide confirmacion antes.
    tags=["aplicacion", "close", "reusable", "destructive"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicaci\u00f3n a cerrar",
        }
    },
    # Sin "application_open": ninguna accion escribe ese hecho generico y, con
    # estado, la accion quedaba bloqueada siempre. Cada paso del plan lleva
    # la precondicion de su aplicacion ("<app>_open").
    preconditions=[],
    effects=["application_closed"],
    cost=5.0,
    capability="close_application",
    planner_enabled=True,
)
def close_application(app_name: str) -> str:
    """Cierra una aplicacion sin tocar otras aplicaciones.

    Primero pide a sus ventanas que se cierren, como haria el usuario: si
    alguna sigue abierta (la aplicacion pregunta si guarda) no se fuerza nada
    y la accion falla. Su proceso se termina por nombre cuando no se le
    identifica ninguna ventana o cuando, cerradas sus ventanas, sigue vivo
    (se queda en la bandeja; en macOS cerrar la ventana no sale de la
    aplicacion). Una pagina del catalogo que vive en el navegador nunca
    termina el proceso del navegador, y el del escritorio (Explorador, Finder)
    y el de JARVIS no se terminan nunca.
    """
    target = str(app_name or "").strip()
    if not target:
        raise ValueError("El nombre de la aplicacion no puede estar vacio")

    orderly = _close_windows_orderly(target)
    if orderly is False:
        # Alguna ventana sigue abierta (la aplicacion pregunta si guarda): no se fuerza nada.
        raise RuntimeError(f"Aplicaci\u00f3n {target} no pudo confirmarse cerrada: alguna ventana sigue abierta")
    # Tras cerrar sus ventanas se le da un momento para salir sola antes de mirar su proceso.
    if orderly and _wait_until(lambda: not is_application_open(target)):
        return f"Aplicaci\u00f3n {target} cerrada exitosamente"

    # Sin ventana identificada, o con sus ventanas ya cerradas y el proceso
    # todavia vivo (aplicaciones que se quedan en la bandeja; en macOS, casi
    # todas): se termina su proceso. Se identifica por el ejecutable declarado,
    # sin asumir que el nombre comercial coincide con el del proceso; si no
    # hay aplicacion registrada o no declara ejecutable, por el nombre indicado.
    process_name = target
    try:
        app = get_application_manager().get_application(target)
    except Exception:
        app = None
    from src.hands.apps.platform_launch import hosted_in_browser

    if hosted_in_browser(app):
        if orderly:
            return f"Aplicaci\u00f3n {target} cerrada exitosamente"
        # Su proceso es el del navegador entero: terminarlo cerraria todo lo demas.
        raise RuntimeError(
            f"{target} es una p\u00e1gina del navegador y no encuentro su ventana: cierra la pesta\u00f1a o el navegador"
        )
    if app is not None and getattr(app, "executable", None):
        process_name = str(app.executable).strip()
    process_name = os.path.basename(process_name.replace("\\", "/"))
    if not process_name:
        process_name = target
    if _never_terminated(process_name):
        if orderly:
            return f"Aplicaci\u00f3n {target} cerrada exitosamente"
        raise RuntimeError(
            f"{target} no tiene ninguna ventana que cerrar, y su proceso no lo termino: es del sistema o del propio JARVIS"
        )
    if not process_name.lower().endswith(".exe"):
        process_name = f"{process_name}.exe"

    try:
        if platform.system() == "Windows":
            subprocess.run(
                ["taskkill", "/f", "/im", process_name],
                check=False,
                capture_output=True,
                creationflags=_SIN_VENTANA,
            )
        else:
            for query in _unix_process_queries(process_name):
                subprocess.run(["pkill", *query], check=False)

        # Verificacion de estado posterior: confirmar que el proceso ya no esta
        # en ejecucion tras enviarle la senal de cierre. Si persiste, la accion
        # falla: un texto devuelto contaria como exito.
        # Una aplicacion que cierra con orden tarda un momento en desaparecer.
        if not _wait_until(lambda: not _is_process_running(process_name)):
            raise RuntimeError(f"Aplicaci\u00f3n {target} no pudo confirmarse cerrada")
        return f"Aplicaci\u00f3n {target} cerrada exitosamente"
    except Exception as exc:
        logger.info(f"Error cerrando aplicacion: {str(exc)}")
        raise


@register_action(
    name="wait_for_application_state",
    description="Espera a que una aplicaci\u00f3n alcance un estado espec\u00edfico",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    tags=["aplicacion", "wait", "reusable"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicaci\u00f3n",
        },
        "target_state": {
            "type": "str",
            "required": True,
            "description": "Estado objetivo: open, closed, ready (con ventana) o active (en primer plano)",
        },
        "timeout": {
            "type": "int",
            "required": False,
            "default": 30,
            "description": "Tiempo m\u00e1ximo de espera en segundos",
        },
    },
    # Sin "application_open": ninguna accion escribe ese hecho generico y, con
    # estado, la accion quedaba bloqueada siempre. Cada paso del plan lleva
    # la precondicion de su aplicacion ("<app>_open").
    preconditions=[],
    effects=["application_state_changed"],
    cost=2.0,
    capability="wait_for_state",
    planner_enabled=True,
)
def wait_for_application_state(
    app_name: str,
    target_state: str,
    timeout: int = 30,
    poll: float = 0.25,
    sleep: Any = time.sleep,
    clock: Any = time.monotonic,
) -> str:
    """Espera hasta que la aplicacion este en ``target_state``, mirando el sistema.

    Estados: ``open`` (tiene un proceso), ``closed`` (no lo tiene), ``ready``
    (tiene una ventana) y ``active`` (su ventana esta en primer plano). Se
    comprueba antes de esperar: si ya lo esta, no se duerme. Antes daba por
    bueno ``active``/``ready`` tras un segundo sin mirar nada. ``poll``,
    ``sleep`` y ``clock`` solo se cambian en las pruebas.
    """
    limit = max(0, int(timeout))
    target = str(target_state or "").strip().lower()
    if not target:
        raise ValueError("El estado objetivo no puede estar vacio")

    started = clock()
    if limit > 0 and target not in _WAITABLE_STATES:
        raise RuntimeError(f"Estado no reconocido para {app_name}: {target}")
    service = _launch_service_for_open() if limit > 0 else None
    while service is not None:
        if _application_in_state(service, app_name, target):
            return f"Aplicaci\u00f3n {app_name} est\u00e1 en estado {target}"
        if clock() - started >= limit:
            break
        sleep(max(0.01, float(poll)))

    raise RuntimeError(
        f"Tiempo de espera agotado para {app_name} alcanzar estado {target}"
    )


_WAITABLE_STATES = ("open", "closed", "ready", "active")


def _application_in_state(service: Any, app_name: str, state: str) -> bool:
    """True si el sistema muestra ahora la aplicacion en ``state``."""
    if state in ("open", "closed"):
        # Proceso del ejecutable del catalogo o, si no lo declara, alguna ventana suya.
        is_open = is_application_open(app_name) or bool(service.windows_of(app_name))
        return is_open if state == "open" else not is_open
    window = service.window_of(app_name)
    if window is None or state == "ready":
        return window is not None
    desktop = service.adapter._get_desktop()
    return bool(desktop is not None and desktop.is_foreground(int(window.window_id)))


@register_action(
    name="activate_application",
    description="Trae al frente la ventana de una aplicaci\u00f3n abierta",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    tags=["aplicacion", "activate", "reusable"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicaci\u00f3n que se trae al frente",
        }
    },
    preconditions=[],
    effects=["application_active"],
    cost=2.0,
    capability="activate_window",
    planner_enabled=True,
)
def activate_application(app_name: str) -> str:
    """Trae al frente la ventana de una aplicacion ya abierta y comprueba que quedo delante.

    No abre nada: si no se identifica ninguna ventana suya falla sin tocar el
    escritorio (nunca se activa otra ventana por parecerse el titulo).
    """
    target = str(app_name or "").strip()
    if not target:
        raise ValueError("El nombre de la aplicacion no puede estar vacio")
    service = _launch_service_for_open()
    window = service.window_of(target)
    desktop = service.adapter._get_desktop()
    if window is None or desktop is None:
        raise RuntimeError(f"No se encontr\u00f3 ninguna ventana de {target}")
    result = desktop.activate_window(int(window.window_id))
    if not result.ok:
        raise RuntimeError(f"No se pudo traer {target} al frente: {result.error}")
    return f"Aplicaci\u00f3n {target} en primer plano"


@register_action(
    name="calibrate_application_ui",
    description="Calibra elementos UI de una aplicaci\u00f3n espec\u00edfica",
    action_type=ActionType.CALIBRATION,
    category="calibracion",
    tags=["aplicacion", "calibracion", "ui", "reusable"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicaci\u00f3n",
        },
        "elements": {
            "type": "list",
            "required": False,
            "default": None,
            "description": "Elementos a calibrar (si None, calibra todos)",
        },
        "screen": {
            "type": "int",
            "required": False,
            "default": None,
            "description": "Monitor destino (monitor_id). Sin indicarlo lo decide la pol\u00edtica: la aplicaci\u00f3n abierta se queda en su monitor",
        },
    },
    # Sin "application_open": ninguna accion escribe ese hecho generico y, con
    # estado, la accion quedaba bloqueada siempre. Cada paso del plan lleva
    # la precondicion de su aplicacion ("<app>_open").
    preconditions=[],
    effects=["ui_calibrated"],
    cost=15.0,
    capability="calibrate_ui",
    planner_enabled=True,
)
def calibrate_application_ui(
    app_name: str,
    elements: Optional[List[str]] = None,
    screen: Optional[int] = None,
) -> str:
    """Calibra una aplicacion especifica mediante CalibrationManager.

    Devuelve el texto de exito solo si la calibracion se hizo; cualquier otro
    caso lanza, porque quien ejecuta la accion da por bueno un texto devuelto.
    """
    app_manager = get_application_manager()
    app = app_manager.get_application(app_name)
    if not app:
        raise ValueError(f"Aplicacion no encontrada: {app_name}")

    # Sin elementos declarados (casi todas las aplicaciones) se calibra lo que se vea en ella.
    requested_elements = list(elements) if elements is not None else list(app.calibration_policy or [])
    valid_elements = []
    for element_name in requested_elements:
        element = app.get_ui_element(element_name)
        if element is None:
            continue
        if element.type not in {
            "button",
            "input",
            "menu",
            "link",
            "checkbox",
            "radio",
            "select",
            "toolbar",
        }:
            continue
        valid_elements.append(element_name)

    if requested_elements and not valid_elements:
        # Antes se devolvia este texto y contaba como calibracion hecha.
        raise RuntimeError(f"No se encontraron elementos calibrables en {app.name}")

    calibration_manager = get_calibration_manager()

    # La version actual de CalibrationManager trabaja a nivel de aplicacion y
    # monitor, no a nivel de elemento. No inventamos una API inexistente: se
    # ejecuta el calibrador especifico de la aplicacion y se informa de los
    # elementos conocidos solicitados.
    if not hasattr(calibration_manager, "calibrate_application"):
        raise RuntimeError("CalibrationManager no expone calibrate_application()")

    # Sin monitor indicado no se impone el 1: moveria la ventana del usuario.
    result = calibration_manager.calibrate_application(app.name, None if screen is None else int(screen))
    success = bool(getattr(result, "success", False))
    count = int(getattr(result, "elements_count", 0) or 0)

    if not success:
        # ``CalibrationResult`` guarda el motivo en ``error``.
        error_message = getattr(result, "error", None) or "Error desconocido"
        raise RuntimeError(f"Error calibrando {app.name}: {error_message}")

    effective_count = min(count, len(valid_elements)) if count > 0 and valid_elements else count or len(valid_elements)
    logger.info(f"Calibrados {effective_count} elementos ({len(valid_elements)} solicitados)")
    used_screen = screen if screen is not None else getattr(result, "screen_number", None)
    where = f" en pantalla {used_screen}" if isinstance(used_screen, int) and not isinstance(used_screen, bool) else ""
    return f"Calibraci\u00f3n de {app.name} completada{where}: {effective_count} elementos"


@register_action(
    name="calibrar_aplicaciones",
    description="Inicia la calibraci\u00f3n global de las aplicaciones soportadas",
    action_type=ActionType.CALIBRATION,
    category="calibracion",
    tags=["calibracion", "global", "aplicaciones", "multi-monitor"],
    parameters={
        "force": {
            "type": "bool",
            "required": False,
            "default": False,
            "description": "Fuerza la recalibraci\u00f3n de aplicaciones ya calibradas",
        }
    },
    preconditions=[],
    effects=["applications_ui_calibrated"],
    cost=30.0,
    capability="calibrate_applications",
    planner_enabled=True,
)
def calibrar_aplicaciones(force: bool = False) -> Dict[str, Any]:
    """
    Ejecuta la accion global de calibracion.

    El orquestador real vive en CalibrationManager. Este punto de entrada no
    exige app_name, evitando que el comando "calibre aplicaciones" se confunda
    con la calibracion de una sola aplicacion.
    """
    calibration_manager = get_calibration_manager()

    if not hasattr(calibration_manager, "calibrate_all_applications"):
        raise RuntimeError("CalibrationManager no expone calibrate_all_applications()")

    logger.info(r"[GLOBAL] Inicio calibracion de aplicaciones")
    raw_results = _call_calibrate_all_applications(
        calibration_manager,
        force=bool(force),
    )
    report = _build_global_calibration_report(raw_results)
    return report


# Alias ingles para compatibilidad programatica; el comando LLM recomendado
# sigue siendo `calibrar_aplicaciones`.
@register_action(
    name="calibrate_applications",
    description="Inicia la calibraci\u00f3n global de las aplicaciones soportadas",
    action_type=ActionType.CALIBRATION,
    category="calibracion",
    tags=["calibracion", "global", "applications", "multi-monitor"],
    parameters={
        "force": {
            "type": "bool",
            "required": False,
            "default": False,
            "description": "Fuerza la recalibraci\u00f3n de aplicaciones ya calibradas",
        }
    },
    preconditions=[],
    effects=["applications_ui_calibrated"],
    cost=30.0,
    capability="calibrate_applications",
    planner_enabled=True,
)
def calibrate_applications(force: bool = False) -> Dict[str, Any]:
    """Alias programatico de calibrar_aplicaciones()."""
    return calibrar_aplicaciones(force=force)


@register_action(
    name="calibrar_aplicacion_profunda",
    description="Calibracion en profundidad de una aplicacion: exploracion completa dentro del presupuesto ('calibra X a fondo') o solo la rama necesaria para un elemento objetivo del Planner.",
    action_type=ActionType.CALIBRATION,
    category="calibracion",
    tags=["calibracion", "profundidad", "exploracion", "aplicacion"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicacion a calibrar en profundidad.",
        },
        "branch_ref": {
            "type": "str",
            "required": False,
            "default": None,
            "description": "Referencia logica del elemento objetivo. Si se indica, solo se explora la rama necesaria para hacerlo visible (peticion del Planner).",
        },
        "screen_number": {
            "type": "int",
            "required": False,
            "default": None,
            "description": "Monitor destino (monitor_id de ScreenManager).",
        },
        "level": {
            "type": "str",
            "required": False,
            "default": None,
            "description": "Hasta donde explora: 'segura' (menus y pestanas, por defecto), 'navegacion' (y listas de navegacion) o 'amplia' (y botones y enlaces). Solo si el usuario lo pide.",
        },
    },
    preconditions=[],
    effects=["aplicacion_explorada_profundamente"],
    cost=60.0,
    capability="calibrate_application_deep",
    planner_enabled=True,
)
def calibrar_aplicacion_profunda(
    app_name: str,
    branch_ref: Optional[str] = None,
    screen_number: Optional[int] = None,
    level: Optional[str] = None,
) -> Dict[str, Any]:
    """Calibracion en profundidad de una aplicacion.

    Ejecuta ``CalibrationManager.calibrate_application_deep``: exploracion
    completa dentro del presupuesto cuando no se indica ``branch_ref``
    ("calibra X a fondo"), o solo la rama necesaria para hacer visible el
    elemento de referencia cuando el Planner lo solicita.
    """
    calibration_manager = get_calibration_manager()
    result = calibration_manager.calibrate_application_deep(
        application={"name": app_name},
        screen_number=screen_number,
        branch_ref=branch_ref,
        exploration_level=level,
    )
    return {
        "success": bool(result.success),
        "error": result.error,
        "application": result.application_name,
        "screen": result.screen_number,
        "elements_count": result.elements_count,
        "depth": "branch" if branch_ref else "deep",
        "calibration_data": result.calibration_data,
    }


@register_action(
    name="activar_elemento_aplicacion",
    description="Pulsa un elemento (pestana, boton, enlace, elemento de una lista) de una aplicacion calibrada a fondo: abre la aplicacion si hace falta, lo localiza en la interfaz actual o navegando por el mapa y hace clic verificado. No pulsa acciones con efecto (enviar, borrar, pagar) ni escribe sin permiso.",
    action_type=ActionType.APPLICATION,
    category="aplicaciones",
    tags=["aplicacion", "interfaz", "navegacion", "clic"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicacion.",
        },
        "element": {
            "type": "str",
            "required": True,
            "description": "Texto del elemento que hay que pulsar, como lo dice el usuario.",
        },
        "choice": {
            "type": "int",
            "required": False,
            "default": None,
            "description": "Numero (desde 1) del candidato elegido cuando la accion pregunto cual.",
        },
        "allow_text": {
            "type": "bool",
            "required": False,
            "default": False,
            "description": "Permiso del usuario para escribir el texto en el buscador de la aplicacion si el elemento no esta a la vista.",
        },
    },
    preconditions=[],
    effects=["elemento_de_aplicacion_activado"],
    cost=8.0,
    capability="activate_element",
    planner_enabled=True,
)
def activar_elemento_aplicacion(
    app_name: str,
    element: str,
    choice: Optional[int] = None,
    allow_text: bool = False,
) -> Dict[str, Any]:
    """Pulsa ``element`` en ``app_name`` con el mapa de la calibracion a fondo.

    Ejecuta ``CalibrationManager.activate_application_element``. El resultado
    dice si hace falta aclarar (``question``), calibrar (``needs_calibration``)
    o dar permiso para escribir (``needs_text_permission``).
    """
    result = get_calibration_manager().activate_application_element(
        {"name": app_name}, element, choice=choice, allow_text=allow_text,
    )
    data = result.to_dict()
    data["error"] = None if result.success else (result.reason or result.status)
    return data


# ============================================================================
# FUNCIONES AUXILIARES
# ============================================================================

def _call_calibrate_all_applications(manager: Any, force: bool = False) -> Any:
    """
    Invoca la calibracion global compatible con managers antiguos y nuevos.

    El manager actual acepta ``force`` en las versiones nuevas y algunas
    versiones legacy no lo exponen. Nunca se propaga un argumento que el
    metodo no soporte.
    """
    method = getattr(manager, "calibrate_all_applications", None)
    if not callable(method):
        raise RuntimeError(
            "CalibrationManager no expone calibrate_all_applications()"
        )

    try:
        import inspect

        parameters = inspect.signature(method).parameters
        if "force" in parameters:
            return method(force=force)
    except (TypeError, ValueError):
        pass

    return method()


def is_web_page(app: Any) -> bool:
    """True si la entrada del catalogo (o la que tenga ese nombre) es una pagina web, como YouTube."""
    from src.hands.apps.platform_launch import hosted_in_browser

    return hosted_in_browser(get_application_manager().get_application(app) if isinstance(app, str) else app)


def _proceso_de_aplicacion_activo(app: ApplicationKnowledge, app_name: str) -> bool:
    """Devuelve True si el proceso de la aplicacion esta en ejecucion en el SO.

    Consulta el nombre del ejecutable de la aplicacion registrada mediante
    ``_is_process_running`` (lectura sola del sistema operativo). Si la app no
    declara ejecutable, consulta por el nombre de la aplicacion. Una pagina web
    no tiene proceso propio (el del navegador no dice nada de ella): False.
    Nunca lanza nada.
    """
    if is_web_page(app):
        return False
    ejecutable = str(getattr(app, "executable", None) or "").strip()
    if _process_key(ejecutable) in _SHELL_PROCESSES:
        # El Explorador es el escritorio y siempre esta en marcha: abierto es que haya una carpeta a la vista.
        return has_application_window(app_name)
    if ejecutable:
        nombre = os.path.basename(ejecutable.replace("\\", "/"))
        if _is_process_running(nombre):
            return True
    nombre_app = str(app_name or "").strip()
    if nombre_app:
        return _is_process_running(nombre_app)
    return False


def _check_application_available(app: ApplicationKnowledge) -> bool:
    """Comprueba si el ejecutable configurado esta disponible."""
    executable = str(app.executable or "").strip()
    if not executable:
        return bool(app.url)

    try:
        if os.path.isabs(executable) or any(sep in executable for sep in ("/", "\\")):
            return os.path.isfile(executable)
        return shutil.which(executable) is not None or _installed_outside_path(executable)
    except OSError:
        return False


def _installed_outside_path(command: str) -> bool:
    """Programa instalado que no esta en PATH: App Paths en Windows, bundles .app en macOS.

    Es lo normal en los navegadores: mirando solo PATH, Chrome nunca constaba
    como instalado.
    """
    if platform.system() == "Windows":
        return ApplicationPreflight._resolve_from_app_paths(command) is not None
    if platform.system() != "Darwin":
        return False
    from src.hands.apps.launch_macos import MacLaunchBoundary

    wanted = command.casefold()
    names = [os.path.basename(path)[:-len(".app")].casefold() for path in MacLaunchBoundary().list_application_bundles()]
    # "chrome" es "Google Chrome.app".
    return any(name == wanted or name.endswith(" " + wanted) for name in names)


def _executable_target_is_localizable(app: Optional[ApplicationKnowledge]) -> bool:
    """Indica si se puede localizar un ejecutable/local concreto para la app.

    Solo cuenta un destino local ejecutable (ruta absoluta valida a un archivo
    existente, o nombre de ejecutable resuelto en PATH mediante
    ``shutil.which``). Una URL sola hace que la app sea lanzable
    (``installed``) pero no proporciona un ejecutable local localizable, asi
    no se confunde "esta instalada" con "se sabe donde esta el ejecutable".
    """
    if app is None:
        return False
    executable = str(getattr(app, "executable", None) or "").strip()
    if not executable:
        return False
    if os.path.isabs(executable) or any(sep in executable for sep in ("/", "\\")):
        return os.path.isfile(executable)
    return shutil.which(executable) is not None


def _check_application_login(app: ApplicationKnowledge) -> bool:
    """Comprueba el estado de login cuando exista un backend para ello."""
    # La verificacion real pertenece a la integracion especifica de cada app.
    # Se mantiene True por compatibilidad mientras no exista ese adaptador.
    return True


def _looks_like_global_report(value: Dict[str, Any]) -> bool:
    """Identifica el contrato agregado del orquestador global."""
    return all(
        key in value
        for key in ("calibrated", "skipped", "failed", "total_elements")
    )


def _build_global_calibration_report(raw_results: Any) -> Dict[str, Any]:
    """Convierte resultados del CalibrationManager en un informe estable."""
    report: Dict[str, Any] = {
        "success": True,
        "monitors_detected": 0,
        "applications_requested": 0,
        "calibrated": [],
        "skipped": [],
        "failed": [],
        "total_elements": 0,
    }

    try:
        from src.desktop.screen_manager import get_screen_manager

        screen_manager = get_screen_manager()
        refresh = getattr(screen_manager, "refresh_monitors", None)
        if callable(refresh):
            refresh()
        report["monitors_detected"] = len(getattr(screen_manager, "monitors", []) or [])
    except Exception as exc:
        logger.debug("_build_global_calibration_report: %s", exc)

    if not isinstance(raw_results, dict):
        report["success"] = False
        report["failed"].append(
            {"application": "global", "error": "Resultado del gestor de calibraci\u00f3n inv\u00e1lido"}
        )
        return report

    # Compatibilidad con el orquestador nuevo, que puede devolver ya un
    # informe global en lugar de ``application -> results``.
    if _looks_like_global_report(raw_results):
        normalized = dict(report)
        normalized["success"] = bool(raw_results.get("success", True))
        normalized["monitors_detected"] = int(
            raw_results.get("monitors_detected", report["monitors_detected"]) or 0
        )
        normalized["applications_requested"] = int(
            raw_results.get("applications_requested", 0) or 0
        )
        normalized["calibrated"] = list(raw_results.get("calibrated", []) or [])
        normalized["skipped"] = list(raw_results.get("skipped", []) or [])
        normalized["failed"] = list(raw_results.get("failed", []) or [])
        normalized["total_elements"] = int(
            raw_results.get("total_elements", 0) or 0
        )
        if "results" in raw_results:
            normalized["results"] = raw_results["results"]
        if "errors" in raw_results:
            normalized["errors"] = list(raw_results.get("errors", []) or [])
        return normalized

    report["applications_requested"] = len(raw_results)

    for app_key, results in raw_results.items():
        app_label = str(app_key)
        normalized_results = results if isinstance(results, list) else [results]
        app_success = False
        app_elements = 0
        app_errors: List[str] = []

        for result in normalized_results:
            if hasattr(result, "success"):
                success = bool(result.success)
                elements_count = int(result.elements_count or 0)
                error_message = result.error_message
                application_name = result.application_name
                screen_number = result.screen_number
            elif isinstance(result, dict):
                success = bool(result.get("success", False))
                elements_count = int(result.get("elements_count", result.get("total_elements", 0)) or 0)
                error_message = result.get("error_message") or result.get("error")
                application_name = result.get("application_name", app_label)
                screen_number = result.get("screen_number", result.get("monitor", 0))
            else:
                success = False
                elements_count = 0
                error_message = "Resultado de calibraci\u00f3n no reconocido"
                application_name = app_label
                screen_number = 0

            app_elements += elements_count
            if success:
                app_success = True
                logger.info(f"Procesando solicitud: {elements_count} elementos")
            elif error_message:
                app_errors.append(str(error_message))

        report["total_elements"] += app_elements

        if app_success:
            report["calibrated"].append(app_label)
        elif app_errors:
            report["failed"].append(
                {
                    "application": app_label,
                    "error": "; ".join(dict.fromkeys(app_errors)),
                }
            )
        else:
            report["skipped"].append(app_label)

    report["success"] = not report["failed"]
    return report


# ============================================================================
# COMPATIBILIDAD LEGACY
# ============================================================================

def get_available_commands() -> List[str]:
    """Obtiene los comandos registrados."""
    return get_action_registry().list_actions()


@register_action(
    name="navigate_to_url",
    description="Abre una direcci\u00f3n web en el navegador predeterminado",
    action_type=ActionType.NAVIGATION,
    category="navegacion",
    tags=["navegador", "url", "reusable"],
    parameters={
        "url": {
            "type": "str",
            "required": True,
            "description": "Direcci\u00f3n http o https que se abre",
        }
    },
    preconditions=[],
    effects=["url_changed"],
    cost=3.0,
    # "open_url" y no "navigate": con "navigate" quedaria atada a la capacidad
    # NAVIGATE de las aplicaciones, que exige la barra de direcciones calibrada.
    capability="open_url",
    planner_enabled=True,
)
def navigate_to_url(url: str) -> str:
    """Abre una URL http o https en el navegador predeterminado.

    Solo pide la apertura: no comprueba que la pagina haya cargado (nadie
    observa todavia la direccion del navegador). Cualquier otro esquema
    (``file:``, ``javascript:``...) se rechaza sin abrir nada.
    """
    target_url = str(url or "").strip()
    if not target_url:
        raise ValueError("La URL no puede estar vacia")
    if valid_http_url(target_url) is None:
        raise ValueError(f"URL no admitida (solo http o https con dominio): {target_url}")

    try:
        opened = webbrowser.open(target_url)
    except Exception as exc:
        logger.debug("navigate_to_url: %s", exc)
        raise

    if not opened:
        raise RuntimeError(f"No se pudo solicitar la apertura de la URL: {target_url}")

    return f"Navegaci\u00f3n solicitada a {target_url}"


def abrir_youtube() -> str:
    try:
        return navigate_to_url("https://youtube.com")
    except Exception as exc:
        return f"Error al abrir YouTube: {exc}"


def abrir_gmail() -> str:
    try:
        return navigate_to_url("https://mail.google.com")
    except Exception as exc:
        return f"Error al abrir Gmail: {exc}"


# ============================================================================
# INTERFACES PUBLICAS
# ============================================================================

def get_application_knowledge(app_name: str) -> Dict[str, Any]:
    """Obtiene conocimiento estructurado de una aplicacion."""
    app_manager = get_application_manager()
    app = app_manager.get_application(app_name)
    if app is None:
        return {}

    return {
        "name": app.name,
        "type": app.type,
        "executable": app.executable,
        "url": app.url,
        "login_required": app.login_required,
        "capabilities": app_manager.get_application_capabilities(app.name),
        "ui_elements": app_manager.get_application_ui_elements(app.name),
        "states": [state.value for state in app.states],
        "calibration_policy": list(app.calibration_policy),
        "preflight_requirements": list(app.preflight_requirements),
        "default_state": app.default_state.value,
        "available": bool(app.is_available()),
        "declared_capabilities": [cap.capability.value for cap in app.capabilities],
        "metadata": dict(app.metadata),
    }


@dataclass
class ApplicationClassification:
    """Resultado de la clasificacion de una aplicacion en estados de descubrimiento.

    Distingue ejes independientes y no excluyentes entre si, de modo que el
    llamador puede decidir que hacer en cada caso sin mezclar estados:

    - ``unknown``: la aplicacion no se conoce (no esta registrada en
      ``ApplicationManager`` ni es resoluble como coincidencia sobre aplicaciones
      conocidas). Es una aplicacion realmente desconocida.
    - ``installed``: el ejecutable esta en disco (PATH o ruta absoluta) o la app
      tiene URL configurada, por lo que se puede intentar lanzar.
    - ``localizable``: se pudo determinar una ruta o ejecutable local concreto
      para la aplicacion (ejecutable en PATH, ruta absoluta valida). Una app
      puede estar instalada (lancable por URL) y sin embargo no tener un
      ejecutable local localizable.
    - ``running``: un proceso con el nombre del ejecutable esta activo en el
      sistema (comprobado via tasklist/psutil).
    - ``registered``: la app esta registrada en ``ApplicationManager``
      (conocimiento de aplicacion, ya sea hardcodeado o cargado de memoria).
    - ``automatable``: la app pasa el preflight (no bloqueada, confidence
      disponible) y esta disponible en tiempo de ejecucion, por lo que JARVIS
      puede intentar automatizarla.
    """

    app_name: str
    installed: bool
    running: bool
    registered: bool
    automatable: bool
    details: Dict[str, Any]
    unknown: bool = False
    localizable: bool = False


def classify_application(app_name: str) -> ApplicationClassification:
    """Clasifica una aplicacion en los cuatro estados de descubrimiento.

    Para un nombre de aplicacion dado, determina si esta:
    1. Instalada (ejecutable en disco o URL),
    2. En ejecucion (proceso activo),
    3. Registrada en ApplicationManager (conocimiento estructurado),
    4. Disponible para automatizacion (preflight aprobado y disponible).

    Los cuatro ejes son independientes: una aplicacion puede estar instalada
    pero no registrada, registrada pero no instalada, en ejecucion sin estar
    registrada, etc.

    No lanza, instala ni modifica ninguna aplicacion: es una operacion de
    inspeccion de lectura sola.
    """
    target = str(app_name or "").strip()
    app_manager = get_application_manager()
    app = app_manager.get_application(target) if target else None

    # 1. Registrada en ApplicationManager
    registered = app is not None

    # Eje desconocida: la app no es conocida ni resoluble como coincidencia
    # sobre aplicaciones registradas (reusa el contrato de resolucion 3.8.2).
    resolution = app_manager.resolve_application(target)
    unknown = resolution.app is None

    # 2. Instalada (ejecutable en disco o URL, o disponible por preflight)
    installed = bool(app.is_available()) if app else False

    # Eje localizable: instalada y se determina un ejecutable/local concreto.
    localizable = installed and (app is not None) and _executable_target_is_localizable(app)

    # 3. En ejecucion (proceso activo por nombre de ejecutable de la app
    # registrada). Para apps no registradas no asumimos ejecucion solo por
    # coincidencia de nombre: sin conocimiento estructurado no podemos
    # confirmar que el proceso corresponde a la aplicacion consultada.
    running = False
    if app is not None:
        exe = getattr(app, "executable", None)
        if exe:
            running = _is_process_running(str(exe))
        if not running and target:
            running = _is_process_running(target)

    # 4. Disponible para automatizacion (preflight aprobado y disponible).
    # Si el preflight falla (excepcion), no se puede confirmar:
    # automatable queda False.
    automatable = False
    preflight_result = None
    if app is not None and installed:
        try:
            preflight = get_application_preflight()
            preflight_result = preflight.check_application(_app_knowledge_to_preflight_dict(app))
            automatable = bool(
                preflight_result.allowed
                and preflight_result.confidence != "unknown"
                and installed
            )
        except Exception as exc:
            logger.warning("classify_application: preflight de %s no concluyente: %s", target, exc)

    details: Dict[str, Any] = {
        "app_name": target,
        "normalized_name": app_manager._normalize_name(target) if target else "",
        "unknown": unknown,
        "registered": registered,
        "installed": installed,
        "localizable": localizable,
        "running": running,
        "automatable": automatable,
    }
    if app is not None:
        details["executable"] = app.executable
        details["url"] = app.url
        details["type"] = app.type
        details["login_required"] = app.login_required
    if preflight_result is not None:
        details["preflight"] = preflight_result.to_dict()

    return ApplicationClassification(
        app_name=target,
        installed=installed,
        running=running,
        registered=registered,
        automatable=automatable,
        details=details,
        unknown=unknown,
        localizable=localizable,
    )


def get_applications_by_capability(capability_name: str) -> List[str]:
    """Obtiene aplicaciones que tienen una capacidad especifica."""
    try:
        capability = ApplicationCapability(str(capability_name).strip().lower())
    except ValueError:
        return []

    app_manager = get_application_manager()
    return [app.name for app in app_manager.get_applications_by_capability(capability)]


def register_custom_application(app_config: Dict[str, Any]) -> bool:
    """Registra una aplicacion personalizada."""
    try:
        data = dict(app_config or {})
        if "name" not in data or "type" not in data:
            raise ValueError("Una aplicacion personalizada necesita 'name' y 'type'")

        # Reconstruccion tolerante de enums al recibir configuracion JSON.
        capabilities = []
        for capability_data in data.get("capabilities", []) or []:
            capability_data = dict(capability_data)
            capability_value = capability_data.get("capability")
            if isinstance(capability_value, str):
                capability_data["capability"] = ApplicationCapability(capability_value)
            capabilities.append(ApplicationCapabilityDef(**capability_data))
        data["capabilities"] = capabilities

        ui_elements = []
        for element_data in data.get("ui_elements", []) or []:
            element_data = dict(element_data)
            required = element_data.get("required_capability")
            if isinstance(required, str):
                element_data["required_capability"] = ApplicationCapability(required)
            # UIElement solo conserva conocimiento declarativo (name, type,
            # description, required_capability). Los campos de coordenadas
            # concretas (coordinates, screen, calibration_data) son ignorados
            # aqui: pertenecen al CoordinateManager en tiempo de ejecucion.
            element_kwargs = {
                key: value
                for key, value in element_data.items()
                if key in ("name", "type", "description", "required_capability")
            }
            ui_elements.append(UIElement(**element_kwargs))
        data["ui_elements"] = ui_elements

        states = []
        for state in data.get("states", []) or []:
            if isinstance(state, str):
                try:
                    states.append(ApplicationState(state))
                except ValueError:
                    # Un estado desconocido NO se convierte en un estado valido
                    # por defecto. Se omite y se registra para evitar creencias
                    # falsas. No se fuerza ningun estado por defecto en este bucle.
                    logger.info(f"Estado desconocido omitido en register_custom_application: '{state}' "
                        "")
            else:
                states.append(state)
        data["states"] = states

        default_state = data.get("default_state", ApplicationState.CLOSED)
        if isinstance(default_state, str):
            try:
                data["default_state"] = ApplicationState(default_state)
            except ValueError:
                # Un estado desconocido para default_state NO se convierte en
                # un estado valido por defecto. Se elimina la clave del dict para
                # que ApplicationKnowledge use su valor por defecto (CLOSED),
                # y se registra el estado desconocido.
                logger.info(f"default_state desconocido omitido en register_custom_application: '{default_state}' "
                    "")
                data.pop("default_state", None)

        app = ApplicationKnowledge(**data)
        manager = get_application_manager()
        # False: ya habia una aplicacion con ese nombre y se queda la que estaba.
        return manager.register_application(app)
    except Exception as exc:
        logger.debug("register_custom_application: %s", exc)
        return False


def is_application_available(app_name: str) -> bool:
    """Comprueba disponibilidad en tiempo de ejecucion de una aplicacion.

    Distingue **disponible** (ejecutable instalado / app con URL) de
    **simplemente declarada** (registrada en el modelo).
    """
    try:
        return bool(get_application_manager().is_application_available(app_name))
    except Exception:
        return False


def is_application_open(app_name: str) -> bool:
    """Comprueba si la aplicacion ya tiene un proceso en ejecucion en el SO.

    Operacion de inspeccion de lectura sola sobre el gestionador de
    aplicaciones: consulta si el proceso de la app registrada esta activo.
    Nunca lanza, instala ni modifica ninguna aplicacion.
    """
    try:
        return bool(get_application_manager().is_application_open(app_name))
    except Exception:
        return False


def is_capability_available(app_name: str, capability: Any) -> bool:
    """Distingue una capacidad **disponible** de una sola **declarada**.

    Una capacidad esta disponible cuando esta declarada en el modelo y la
    aplicacion es disponible en tiempo de ejecucion.
    """
    try:
        enum_capability = capability
        if isinstance(enum_capability, str):
            enum_capability = ApplicationCapability(enum_capability.strip().lower())
        return bool(
            get_application_manager().is_capability_available(app_name, enum_capability)
        )
    except (TypeError, ValueError):
        return False
    except Exception:
        return False


@register_action(
    name="verify_target_monitor",
    description="Verifica que un monitor objetivo exista antes de operar sobre el",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    tags=["aplicacion", "monitor", "verificacion", "reusable"],
    parameters={
        "monitor_num": {
            "type": "int",
            "required": True,
            "description": "Numero de monitor a verificar (a partir de 1)",
        }
    },
    preconditions=[],
    effects=["monitor_verified"],
    cost=2.0,
    capability="verify_target_monitor",
    planner_enabled=True,
)
def verify_target_monitor(monitor_num: int) -> Dict[str, Any]:
    """
    Verifica que un monitor objetivo exista y sea valido antes de cualquier
    operacion de aplicacion que lo utilice.

    Refresca la topologia de monitores desde Windows (o fallback de config)
    y valida que el numero de monitor solicitado corresponda a un monitor
    real detectado. No mueve ni altera ninguna ventana.

    Args:
        monitor_num: Numero de monitor a verificar (a partir de 1).

    Returns:
        Dict con claves: verified (bool), monitor (dict o None),
        error (str o None).

    Raises:
        ValueError: Si monitor_num no es un entero positivo.
    """
    try:
        monitor_num = int(monitor_num)
    except (TypeError, ValueError):
        raise ValueError(f"Numero de monitor invalido: {monitor_num!r}")

    if monitor_num < 1:
        raise ValueError(f"Numero de monitor invalido: {monitor_num} (debe ser >= 1)")

    try:
        screen_manager = get_screen_manager()
        refresh = getattr(screen_manager, "refresh_monitors", None)
        if callable(refresh):
            refresh()

        monitor = screen_manager.get_monitor(monitor_num)
    except Exception as exc:
        return {
            "verified": False,
            "monitor": None,
            "error": f"Error verificando monitor {monitor_num}: {exc}",
        }

    if monitor is None:
        return {
            "verified": False,
            "monitor": None,
            "error": f"Monitor {monitor_num} no encontrado",
        }

    return {
        "verified": True,
        "monitor": monitor.to_dict(),
        "error": None,
    }


def _window_actions_by_contract() -> bool:
    """True si mover y maximizar van por el contrato de escritorio (todo sistema salvo Windows).

    shortcut: en Windows siguen por ``CalibrationManager`` (Win32), que es lo
    que fijan sus tests; unificar las dos ramas en el contrato cuando esos
    tests se migren.
    """
    return platform.system() != "Windows"


def _contract_window(target: str) -> Any:
    """(adaptador de escritorio, ventana de la aplicacion) por el servicio de lanzamiento."""
    service = _launch_service_for_open()
    return service.adapter._get_desktop(), service.window_of(target)


def _move_by_contract(target: str, monitor_num: Any) -> Dict[str, Any]:
    """``move_application_to_monitor`` por el contrato de escritorio.

    El monitor N es el N-esimo en orden visual (de izquierda a derecha), como
    en el resto del contrato.
    """
    desktop, window = _contract_window(target)
    result: Dict[str, Any] = {
        "moved": False, "verified": False, "monitor": None,
        "window_identified": window is not None and desktop is not None, "error": None,
    }
    if not result["window_identified"]:
        result["error"] = f"No se encontro ventana identificable para {target}"
        return result
    try:
        from src.desktop.monitor_topology import get_current_topology, resolve_monitor_reference

        number = int(monitor_num)
        if number < 1:
            # "pantalla -1" se leeria como "pantalla 1".
            raise ValueError(f"Numero de monitor invalido: {number} (debe ser >= 1)")
        reference = resolve_monitor_reference(f"pantalla {number}", get_current_topology(desktop))
    except Exception as exc:
        result["error"] = f"Error verificando monitor {monitor_num}: {exc}"
        return result
    display = reference.display if reference.resolved else None
    if display is None:
        result["error"] = f"Monitor {monitor_num} no encontrado: {reference.reason}"
        return result
    result["monitor"] = display.to_dict()
    moved = desktop.move_window_to_display(int(window.window_id), display.display_id)
    result["moved"] = bool(moved.ok)
    result["verified"] = bool(moved.ok and getattr(moved.value, "display_id", None) == display.display_id)
    if not moved.ok:
        result["error"] = f"No se pudo mover {target} al monitor {monitor_num}: {moved.error}"
    return result


def _maximize_by_contract(target: str, maximize: bool) -> Dict[str, Any]:
    """``maximize_or_restore_application`` por el contrato de escritorio."""
    desktop, window = _contract_window(target)
    result: Dict[str, Any] = {
        "maximized": False, "restored": False, "verified": False,
        "window_identified": window is not None and desktop is not None,
        "already_in_target_state": False, "error": None,
    }
    if not result["window_identified"]:
        result["error"] = f"No se encontro ventana identificable para {target}"
        return result
    wanted = bool(maximize)
    if bool(getattr(window, "is_maximized", False)) == wanted:
        result.update(maximized=wanted, restored=not wanted, verified=True, already_in_target_state=True)
        return result
    window_id = int(window.window_id)
    changed = desktop.maximize_window(window_id) if wanted else desktop.restore_window(window_id)
    if not changed.ok:
        result["error"] = f"No se pudo {'maximizar' if wanted else 'restaurar'} la ventana de {target}: {changed.error}"
        return result
    # Lo que dice el sistema, no lo que se pidio: una ventana de tamano fijo
    # (la Calculadora en macOS) se da por atendida sin quedar maximizada.
    is_maximized = bool(getattr(changed.value, "is_maximized", False))
    if wanted and (changed.details or {}).get("resizable") is False:
        result["error"] = f"La ventana de {target} es de tama\u00f1o fijo y no se puede maximizar"
        return result
    result.update(maximized=is_maximized, restored=not is_maximized, verified=is_maximized == wanted)
    return result


@register_action(
    name="move_application_to_monitor",
    description="Mueve una aplicacion al monitor objetivo de forma segura",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    tags=["aplicacion", "monitor", "movimiento", "seguro", "reusable"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicacion cuya ventana debe moverse",
        },
        "monitor_num": {
            "type": "int",
            "required": True,
            "description": "Numero de monitor destino (a partir de 1)",
        },
    },
    preconditions=[],
    effects=["application_moved_to_monitor"],
    cost=8.0,
    capability="move_application_to_monitor",
    planner_enabled=True,
)
def move_application_to_monitor(app_name: str, monitor_num: int) -> Dict[str, Any]:
    """
    Mueve una aplicacion al monitor objetivo verificando el movimiento seguro.

    Flujo seguro:
    1. Valida entradas y verifica que el monitor destino exista.
    2. Identifica la ventana correcta de la aplicacion (sin mover ventanas a ciegas).
    3. Mueve la ventana usando las comprobaciones de seguridad del gestor de
       calibracion (ventana GUI valida, no elevada, posicion verificada).
    4. Verifica que la ventana quedo en el monitor destino.

    Args:
        app_name: Nombre de la aplicacion cuya ventana debe moverse.
        monitor_num: Numero de monitor destino (a partir de 1).

    Returns:
        Dict con claves: moved (bool), verified (bool), monitor (dict o None),
        window_identified (bool), error (str o None).

    Raises:
        ValueError: Si app_name esta vacio o monitor_num no es valido.
    """
    target = str(app_name or "").strip()
    if not target:
        raise ValueError("El nombre de la aplicacion no puede estar vacio")
    if _window_actions_by_contract():
        return _move_by_contract(target, monitor_num)

    monitor_check = verify_target_monitor(monitor_num)
    if not monitor_check.get("verified"):
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": False,
            "error": monitor_check.get("error") or f"Monitor {monitor_num} no verificado",
        }

    try:
        monitor_num = int(monitor_num)
    except (TypeError, ValueError):
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": False,
            "error": f"Numero de monitor invalido: {monitor_num!r}",
        }

    try:
        calibration_manager = get_calibration_manager()
    except Exception as exc:
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": False,
            "error": f"Error obteniendo CalibrationManager: {exc}",
        }

    find_window = getattr(calibration_manager, "_find_existing_application_window", None)
    if not callable(find_window):
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": False,
            "error": "CalibrationManager no permite identificar ventanas de aplicacion",
        }

    try:
        window = find_window(target)
    except Exception as exc:
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": False,
            "error": f"Error identificando ventana de {target}: {exc}",
        }

    if window is None:
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": False,
            "error": f"No se encontro ventana identificable para {target}",
        }

    move_window = getattr(calibration_manager, "move_window_to_monitor", None)
    if not callable(move_window):
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": True,
            "error": "CalibrationManager no expone movimiento seguro de ventanas",
        }

    try:
        moved = bool(move_window(window, monitor_num, target))
    except Exception as exc:
        return {
            "moved": False,
            "verified": False,
            "monitor": monitor_check.get("monitor"),
            "window_identified": True,
            "error": f"Error moviendo {target} al monitor {monitor_num}: {exc}",
        }

    verified = False
    if moved:
        try:
            screen_manager = get_screen_manager()
            get_window_monitor = getattr(screen_manager, "get_monitor_for_window", None)
            if callable(get_window_monitor):
                actual_monitor = get_window_monitor(window)
                if actual_monitor is not None:
                    actual_id = getattr(actual_monitor, "monitor_id", None)
                    verified = int(actual_id) == int(monitor_num) if actual_id is not None else False
                else:
                    verified = False
            else:
                verified = True
        except Exception:
            verified = False

    return {
        "moved": moved,
        "verified": bool(moved and verified),
        "monitor": monitor_check.get("monitor"),
        "window_identified": True,
        "error": None if moved else f"No se pudo mover {target} al monitor {monitor_num}",
    }


@register_action(
    name="maximize_or_restore_application",
    description="Maximiza o restaura la ventana de una aplicacion cuando corresponda",
    action_type=ActionType.APPLICATION,
    category="aplicacion",
    tags=["aplicacion", "ventana", "maximizar", "restaurar", "reusable"],
    parameters={
        "app_name": {
            "type": "str",
            "required": True,
            "description": "Nombre de la aplicacion cuya ventana se maximizara o restaurara",
        },
        "maximize": {
            "type": "bool",
            "required": False,
            "default": True,
            "description": "Si True, maximiza la ventana; si False, la restaura a tamano normal",
        },
    },
    preconditions=[],
    effects=["application_window_maximized", "application_window_restored"],
    cost=5.0,
    capability="maximize_or_restore_application",
    planner_enabled=True,
)
def maximize_or_restore_application(app_name: str, maximize: bool = True) -> Dict[str, Any]:
    """
    Maximiza o restaura la ventana de una aplicacion verificando el estado real.

    Flujo seguro:
    1. Valida que el nombre de la aplicacion no este vacio.
    2. Identifica la ventana de la aplicacion sin mover ventanas a ciegas.
    3. Captura el estado actual de la ventana (maximizada/restaurada/minimizada).
    4. Si se solicita maximizar y la ventana no esta maximizada, la maximiza.
    5. Si se solicita restaurar y la ventana esta maximizada, la restaura.
    6. Verifica el estado final tras la operacion.

    Args:
        app_name: Nombre de la aplicacion cuya ventana se gestionara.
        maximize: Si True se maximiza; si False se restaura a tamano normal.

    Returns:
        Dict con claves: maximized (bool), restored (bool), verified (bool),
        window_identified (bool), already_in_target_state (bool), error (str o None).

    Raises:
        ValueError: Si app_name esta vacio.
    """
    target = str(app_name or "").strip()
    if not target:
        raise ValueError("El nombre de la aplicacion no puede estar vacio")
    if _window_actions_by_contract():
        return _maximize_by_contract(target, maximize)

    try:
        calibration_manager = get_calibration_manager()
    except Exception as exc:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": False,
            "already_in_target_state": False,
            "error": f"Error obteniendo CalibrationManager: {exc}",
        }

    find_window = getattr(calibration_manager, "_find_existing_application_window", None)
    if not callable(find_window):
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": False,
            "already_in_target_state": False,
            "error": "CalibrationManager no permite identificar ventanas de aplicacion",
        }

    try:
        window = find_window(target)
    except Exception as exc:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": False,
            "already_in_target_state": False,
            "error": f"Error identificando ventana de {target}: {exc}",
        }

    if window is None:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": False,
            "already_in_target_state": False,
            "error": f"No se encontro ventana identificable para {target}",
        }

    get_hwnd = getattr(calibration_manager, "_get_window_handle", None)
    if not callable(get_hwnd):
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": "CalibrationManager no permite obtener el identificador de ventana",
        }

    try:
        hwnd = get_hwnd(window)
    except Exception as exc:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": f"Error obteniendo HWND de {target}: {exc}",
        }

    if not hwnd:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": f"No se pudo obtener el HWND de la ventana de {target}",
        }

    capture_state = getattr(calibration_manager, "_capture_window_state", None)
    if not callable(capture_state):
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": "CalibrationManager no permite capturar el estado de la ventana",
        }

    try:
        snapshot = capture_state(hwnd)
    except Exception as exc:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": f"Error capturando estado de ventana de {target}: {exc}",
        }

    if snapshot is None:
        return {
            "maximized": False,
            "restored": False,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": f"No se pudo capturar el estado de la ventana de {target}",
        }

    # SW_SHOWMAXIMIZED = 3 (ventana maximizada); cualquier otro valor (1=normal) no lo esta
    is_maximized = int(snapshot.show_cmd) == 3
    want_maximized = bool(maximize)

    already_in_target_state = (is_maximized == want_maximized)
    if already_in_target_state:
        return {
            "maximized": is_maximized,
            "restored": not is_maximized,
            "verified": True,
            "window_identified": True,
            "already_in_target_state": True,
            "error": None,
        }

    # Ejecutar la operacion solicitada
    if want_maximized:
        maximize_window = getattr(calibration_manager, "_maximize_window", None)
        if not callable(maximize_window):
            return {
                "maximized": False,
                "restored": False,
                "verified": False,
                "window_identified": True,
                "already_in_target_state": False,
                "error": "CalibrationManager no permite maximizar ventanas",
            }
        try:
            success = bool(maximize_window(hwnd))
        except Exception as exc:
            return {
                "maximized": False,
                "restored": False,
                "verified": False,
                "window_identified": True,
                "already_in_target_state": False,
                "error": f"Error maximizando {target}: {exc}",
            }
        if not success:
            return {
                "maximized": False,
                "restored": False,
                "verified": False,
                "window_identified": True,
                "already_in_target_state": False,
                "error": f"No se pudo maximizar la ventana de {target}",
            }
    else:
        # Restaurar: usar SW_RESTORE para volver al tamano normal desde maximizada
        try:
            success = bool(
                USER32.ShowWindow(wintypes.HWND(hwnd), int(SW_RESTORE))
            )
        except Exception as exc:
            return {
                "maximized": False,
                "restored": False,
                "verified": False,
                "window_identified": True,
                "already_in_target_state": False,
                "error": f"Error restaurando {target}: {exc}",
            }
        if not success:
            return {
                "maximized": False,
                "restored": False,
                "verified": False,
                "window_identified": True,
                "already_in_target_state": False,
                "error": f"No se pudo restaurar la ventana de {target}",
            }

    # Pequena pausa para que el SO aplique el cambio de estado
    time.sleep(0.5)

    # Verificar estado final
    try:
        final_snapshot = capture_state(hwnd)
    except Exception as exc:
        return {
            "maximized": want_maximized,
            "restored": not want_maximized,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": f"Operacion ejecutada pero no se pudo verificar estado final: {exc}",
        }

    if final_snapshot is None:
        return {
            "maximized": want_maximized,
            "restored": not want_maximized,
            "verified": False,
            "window_identified": True,
            "already_in_target_state": False,
            "error": "Operacion ejecutada pero no se pudo capturar el estado final",
        }

    final_is_maximized = int(final_snapshot.show_cmd) == 3
    verified = (final_is_maximized == want_maximized)

    return {
        "maximized": bool(want_maximized and final_is_maximized),
        "restored": bool(not want_maximized and not final_is_maximized),
        "verified": verified,
        "window_identified": True,
        "already_in_target_state": False,
        "error": None if verified else f"El estado final no coincide con el solicitado para {target}",
    }
