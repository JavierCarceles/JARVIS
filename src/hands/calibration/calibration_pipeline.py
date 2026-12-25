"""
Pipeline unico de calibracion de interfaces (Windows y macOS).

Es la UNICA via de calibracion de JARVIS: ``CalibrationManager``,
``EnhancedCalibrator`` y los calibradores heredados de navegadores delegan aqui
una sola vez (cubre 3.8.6.13.1, 3.8.6.13.4, el codigo de 3.8.6.13.5 y
3.8.6.14.1-3.8.6.14.4). Todo el acceso al SO pasa por el contrato de escritorio
(``src.desktop.platform_contract``), por lo que el mismo flujo sirve en ambos SO.

Flujo de ``UICalibrationPipeline.calibrate``:

    politica de calibracion (apps bloqueadas: IDE, consolas, juegos, admin)
    -> capacidades del adaptador del SO (monitores, ventanas, captura, accesibilidad)
    -> abrir instancia propia por la ruta de produccion
       (``ApplicationLaunchService``: descubrimiento -> resolucion -> ApplicationPreflight
       -> lanzamiento -> verificacion proceso/ventana) o reutilizar la existente
    -> elegir monitor (politica de producto o de pruebas, sin indices fijos)
    -> mover -> maximizar -> activar y VERIFICAR geometria/primer plano reales
    -> esperar estabilidad visual (sondeo con limite, nunca sleep fijo)
    -> entorno de interaccion (sesion bloqueada, elevacion, contenido protegido,
       overlays, permisos) -> si algo bloquea, se detiene con motivo
    -> instantanea de deteccion (PID/ventana/foco/monitor/escala)
    -> arbol de accesibilidad + captura de la ventana
    -> deteccion: accesibilidad, Qwen3-VL (via UniversalVisualCalibrator) y,
       si el manifiesto los da DISPONIBLES, OmniParser y PaddleOCR
    -> fusion (VisualUIDetectorFusion) -> puerta de calidad
    -> transformar captura -> escritorio -> cliente -> normalizado
    -> punto seguro y verificacion del puntero SIN click (abortar si cambia algo
       entre deteccion y accion)
    -> persistir perfil local por machine_id (SQLite) -> exploracion opcional
    -> cerrar solo lo abierto por JARVIS o restaurar la ventana reutilizada

Se mantienen separados cuatro resultados: elemento descrito, candidato
visual, control con accion demostrada (patron/accion de accesibilidad) y
coordenada fisica vigente (puntero verificado). Una caja visual o una
descripcion del LLM nunca habilita una accion: solo llegan al Planner los
controles con accion real y geometria validada (``resources_for_planner``).

Dependencias entre bloques (se importan de forma perezosa):
``src.desktop.monitor_topology``, ``src.hands.calibration.coordinate_spaces``,
``src.hands.detection.calibration_quality_gate``,
``src.hands.calibration.dynamic_ui``,
``src.hands.calibration.calibration_profile_storage``,
``src.hands.calibration.calibration_validity``,
``src.hands.apps.platform_launch`` y ``src.core.operation_errors``.
"""

from __future__ import annotations

import dataclasses
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.core.log import get_logger
from src.desktop.monitor_topology import TopologyWatcher
from src.desktop.platform_contract import (
    Capability,
    CapabilityStatus,
    DisplayInfo,
    PermissionKind,
    Rect,
    WindowInfo,
)

logger = get_logger(__name__)


# ============================================================================
# CONSTANTES
# ============================================================================

STAGE_PREFLIGHT = "preflight"
STAGE_CAPABILITIES = "capabilities"
STAGE_LAUNCH = "launch"
STAGE_MONITOR = "monitor"
STAGE_WINDOW = "window"
STAGE_STABILITY = "stability"
STAGE_ENVIRONMENT = "environment"
STAGE_ACCESSIBILITY = "accessibility"
STAGE_CAPTURE = "capture"
STAGE_DETECTION = "detection"
STAGE_FUSION = "fusion"
STAGE_QUALITY_GATE = "quality_gate"
STAGE_TRANSFORM = "transform"
STAGE_POINTER = "pointer_verification"
STAGE_PERSISTENCE = "persistence"
STAGE_EXPLORATION = "exploration"

DEPTH_SURFACE = "surface"
DEPTH_DEEP = "deep"
DEPTH_BRANCH = "branch"

POLICY_PRODUCT = "product"
POLICY_TEST = "test"

# Metodos de interaccion persistidos en el perfil.
INTERACTION_ACCESSIBILITY = "accessibility_action"
INTERACTION_POINTER = "pointer"
INTERACTION_NONE = "none"

# Nombres normalizados de navegadores: si se reutiliza una ventana ya abierta
# por el usuario se calibra en una pestana temporal.
BROWSER_KEYS = ("chrome", "edge", "firefox", "brave", "opera", "vivaldi", "safari", "chromium")
# Titulo de la ventana (normalizado con ``_app_key``) cuando delante hay una pestana en blanco.
BLANK_TAB_PREFIXES = ("nueva_pestana", "pestana_nueva", "new_tab", "about_blank")
BLANK_TAB_TITLES = frozenset({
    "mozilla_firefox", "pagina_de_inicio", "start_page", "favoritos", "favorites", "sin_titulo", "untitled",
    "inicio_rapido_opera", "speed_dial_opera",
})

# Mirando la captura, reconocer los controles de cada vista tarda decenas de segundos.
VISUAL_EXPLORATION_SECONDS = 600.0
# Comprobar los caminos del mapa reinicia la aplicacion por cada uno.
PATH_VERIFICATION_SECONDS = 180.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _app_key(name: Any) -> str:
    """Clave estable de aplicacion: minusculas, sin acentos, ``_`` como separador."""
    text = unicodedata.normalize("NFKD", str(name or "").strip().casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text)).strip("_")


def _is_blank_tab(title: str) -> bool:
    """El titulo de la ventana del navegador es el de una pestana recien abierta.

    Solo una asi se cierra: que el titulo haya cambiado no basta, porque el de
    una pagina del usuario cambia solo ("(1) WhatsApp" pasa a "(2) WhatsApp").
    """
    key = _app_key(title)
    # Por palabras: "New tablet deals" no es una pestana nueva.
    return key in BLANK_TAB_TITLES or any((key + "_").startswith(prefix + "_") for prefix in BLANK_TAB_PREFIXES)


def _actionable_controls(tree: Any) -> int:
    """Controles que se pueden accionar, sin los del marco de la ventana.

    El marco de una ventana de Windows ya da seis (cerrar, minimizar, menu
    Sistema...): contandolos, una aplicacion que no dice que controles tiene
    pasaba por accesible y ni se miraba su captura.
    """
    from src.hands.calibration.ui_exploration import title_bar_nodes

    frame = title_bar_nodes(tree)
    # Enfocar y desplazar los admite casi cualquier panel: no hacen de el un control.
    return sum(
        1 for node in tree.nodes
        if node.enabled and set(node.actions) - {"focus", "scroll"} and node.node_id not in frame
    )


def _to_plain(value: Any) -> Any:
    """Convierte dataclasses/enums/objetos con to_dict en datos planos."""
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "to_dict") and callable(getattr(value, "to_dict")):
        try:
            return value.to_dict()
        except Exception as exc:
            logger.debug("_to_plain: to_dict fallo: %s", exc)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        try:
            return {k: _to_plain(v) for k, v in dataclasses.asdict(value).items()}
        except Exception as exc:
            logger.debug("_to_plain: asdict fallo: %s", exc)
    if isinstance(value, dict):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_plain(v) for v in value]
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, (str, int, float)):
        return enum_value
    return str(value)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _int_rect(rect: Optional[Rect]) -> Optional[Tuple[int, int, int, int]]:
    return rect.to_int_tuple() if rect is not None and rect.is_valid() else None


# ============================================================================
# INFORMES
# ============================================================================


@dataclass
class ElementReport:
    """Informe de calibracion por elemento (3.8.6.14.3)."""

    control_id: str
    name: str
    sources: List[str] = field(default_factory=list)
    identity: Dict[str, Any] = field(default_factory=dict)
    control_type: str = ""
    interaction_capability: str = ""
    coordinate_space: str = ""
    display_id: Optional[str] = None
    scale_factor: Optional[float] = None
    precision: Dict[str, Any] = field(default_factory=dict)
    allowed_action: str = INTERACTION_NONE
    validity: str = ""
    failure_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "control_id": self.control_id,
            "name": self.name,
            "sources": list(self.sources),
            "identity": dict(self.identity),
            "control_type": self.control_type,
            "interaction_capability": self.interaction_capability,
            "coordinate_space": self.coordinate_space,
            "display_id": self.display_id,
            "scale_factor": self.scale_factor,
            "precision": dict(self.precision),
            "allowed_action": self.allowed_action,
            "validity": self.validity,
            "failure_reason": self.failure_reason,
        }


@dataclass
class CalibrationReport:
    """Informe de calibracion por aplicacion (3.8.6.14.3)."""

    app_id: str
    app_name: str
    success: bool = False
    platform: str = ""
    display: Optional[Dict[str, Any]] = None
    topology_fingerprint: str = ""
    window: Optional[Dict[str, Any]] = None
    elements: List[ElementReport] = field(default_factory=list)
    profile_id: Optional[str] = None
    stage_failed: Optional[str] = None
    error: Optional[str] = None
    metrics: Dict[str, Any] = field(default_factory=dict)
    exploration: Optional[Dict[str, Any]] = None
    launched_by_jarvis: bool = False
    reused_window: bool = False
    warnings: List[str] = field(default_factory=list)
    evidence: Dict[str, Any] = field(default_factory=dict)
    legacy_elements: List[Dict[str, Any]] = field(default_factory=list)

    def validated_elements(self) -> List[ElementReport]:
        return [e for e in self.elements if e.validity == "VALIDADO"]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "app_id": self.app_id,
            "app_name": self.app_name,
            "success": self.success,
            "platform": self.platform,
            "display": self.display,
            "topology_fingerprint": self.topology_fingerprint,
            "window": self.window,
            "elements": [e.to_dict() for e in self.elements],
            "profile_id": self.profile_id,
            "stage_failed": self.stage_failed,
            "error": self.error,
            "metrics": dict(self.metrics),
            "exploration": self.exploration,
            "launched_by_jarvis": self.launched_by_jarvis,
            "reused_window": self.reused_window,
            "warnings": list(self.warnings),
            "evidence": dict(self.evidence),
        }


class _StageFailure(Exception):
    """Fallo de una etapa del pipeline con motivo concreto."""

    def __init__(self, stage: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.stage = stage
        self.message = message
        self.details = details


@dataclass
class _RunContext:
    """Recursos de una ejecucion para la limpieza garantizada."""

    window: Optional[WindowInfo] = None
    owned: bool = False
    original_window: Optional[WindowInfo] = None
    original_display_id: Optional[str] = None
    temp_files: List[str] = field(default_factory=list)
    browser_tab_open: bool = False
    # Titulo de la ventana del navegador antes de abrir la pestana temporal: el de la pestana del usuario.
    user_tab_title: str = ""
    initial_pointer: Optional[Tuple[float, float]] = None
    pointer_moved: bool = False
    # Version de la aplicacion abierta ("" si no se sabe): va en el mapa.
    app_version: str = ""
    topology_watcher: Any = None
    # Ventana que el usuario tenia delante antes de abrir la aplicacion.
    previous_foreground: Optional[WindowInfo] = None


# ============================================================================
# PIPELINE
# ============================================================================


class UICalibrationPipeline:
    """Pipeline unico de calibracion sobre el contrato de escritorio.

    Todas las dependencias son inyectables; por defecto se crean de forma
    perezosa con las implementaciones de produccion.

    Argumentos:
        adapter: ``DesktopPlatformAdapter`` (por defecto ``get_desktop_platform()``).
        launcher: servicio con ``open(app_name, timeout=...)`` que devuelve un
            ``LaunchOutcome`` (por defecto ``ApplicationLaunchService``).
        store: ``CalibrationProfileStore`` (persistencia SQLite por machine_id).
        gate: ``CalibrationQualityGate``.
        thresholds: ``DetectionThresholds`` para la puerta de calidad.
        monitor_policy: objeto con ``select(topology, ...)``; si no se da, se usa
            ``TargetMonitorPolicy`` (producto) o ``TestMonitorPolicy`` (pruebas).
        vision: ``UniversalVisualCalibrator`` (o compatible) para Qwen3-VL.
        calibration_policy_checker: ``callable(app_info) -> resultado`` con
            ``allowed``/``reason`` (filtros de calibracion del CalibrationManager).
        use_optional_detectors: consulta el manifiesto para OmniParser/PaddleOCR.
        max_pointer_checks: maximo de controles cuyo punto seguro se verifica
            moviendo el puntero (nunca se hace click).
        stability_timeout: limite de espera de estabilidad visual (segundos).
        hosted_content_timeout: espera maxima (segundos) a que una ventana de
            ApplicationFrameHost pase de la pantalla de carga al contenido real.
        vision_timeout: espera maxima de la llamada a Qwen3-VL (segundos).
        vision_max_side: lado mayor (px) de la copia de la captura que se
            envia a Qwen3-VL.
        vision_max_elements: elementos que se piden a Qwen3-VL.
    """

    def __init__(
        self,
        adapter: Any = None,
        launcher: Any = None,
        store: Any = None,
        gate: Any = None,
        thresholds: Any = None,
        monitor_policy: Any = None,
        vision: Any = None,
        calibration_policy_checker: Optional[Callable[[Dict[str, Any]], Any]] = None,
        use_optional_detectors: bool = True,
        max_pointer_checks: int = 40,
        stability_timeout: float = 8.0,
        hosted_content_timeout: float = 20.0,
        launch_timeout: float = 15.0,
        explorer_budget: Any = None,
        explorer_policy: Any = None,
        manifest: Any = None,
        fusion: Any = None,
        pointer_verifier: Any = None,
        validity_service: Any = None,
        vision_timeout: float = 300.0,
        vision_max_side: int = 1600,
        vision_max_elements: int = 40,
        visual_detectors: str = "auto",
        min_accessible_controls: int = 5,
        explore_navigation: bool = False,
        navigation_containers: Optional[Sequence[str]] = None,
    ) -> None:
        self._adapter = adapter
        self._launcher = launcher
        self._store = store
        self._gate = gate
        self._thresholds = thresholds
        self._monitor_policy = monitor_policy
        self._vision = vision
        self.calibration_policy_checker = calibration_policy_checker
        self.use_optional_detectors = bool(use_optional_detectors)
        self.max_pointer_checks = int(max_pointer_checks)
        self.stability_timeout = float(stability_timeout)
        self.hosted_content_timeout = float(hosted_content_timeout)
        self.launch_timeout = float(launch_timeout)
        self.explorer_budget = explorer_budget
        self.explorer_policy = explorer_policy
        self._manifest = manifest
        self._fusion = fusion
        self._pointer_verifier = pointer_verifier
        self._validity_service = validity_service
        # Qwen3-VL: espera maxima de la llamada a Ollama (un servidor colgado
        # no debe bloquear la calibracion) y lado mayor de la imagen enviada
        # (acota los tokens de imagen para que quepan prompt y respuesta en
        # num_ctx). Las cajas vuelven normalizadas 0..1000, asi que reducir la
        # imagen no cambia su conversion a pixeles de la captura original.
        self.vision_timeout = float(vision_timeout)
        self.vision_max_side = int(vision_max_side)
        # Elementos pedidos a Qwen3-VL (complementa a la accesibilidad, que
        # aporta la mayoria de controles) y salida maxima acorde (~60 tokens
        # por elemento): acota el tiempo de generacion, sobre todo sin GPU.
        self.vision_max_elements = int(vision_max_elements)
        # Deteccion visual (Qwen3-VL, OmniParser, PaddleOCR): "auto" solo
        # cuando la accesibilidad no basta (menos de min_accessible_controls
        # controles accionables o sin arbol); "always" siempre; "never" nunca.
        if visual_detectors not in ("auto", "always", "never"):
            raise ValueError("visual_detectors debe ser 'auto', 'always' o 'never'")
        self.visual_detectors = visual_detectors
        self.min_accessible_controls = int(min_accessible_controls)
        # Exploracion profunda: seleccionar elementos de listas de navegacion
        # (panel de Ajustes, lista de conversaciones) solo si se pide; ante la
        # duda no se pulsa (regla de exploracion segura).
        self.explore_navigation = bool(explore_navigation)
        # Solo se navega dentro de estos contenedores (por defecto el panel de
        # navegacion de WinUI): fuera, una lista puede ser de valores.
        self.navigation_containers = navigation_containers
        self._lock = threading.Lock()
        self._wait_event = threading.Event()
        # Cancelacion de la calibracion en curso (12.2.5).
        self._cancel_event = threading.Event()
        self._active_explorer: Any = None

    def cancel(self) -> None:
        """Pide detener la calibracion en curso.

        La etapa en marcha termina y la siguiente no empieza; la exploracion en
        profundidad se detiene en su siguiente paso. Despues se hace la limpieza
        de siempre (cerrar la ventana que abrio JARVIS, restaurar la que
        reutilizo). Si aun no se habia guardado, no queda perfil. Sin
        calibracion en curso no hace nada: la siguiente empieza limpia.
        """
        self._cancel_event.set()
        explorer = self._active_explorer
        if explorer is not None:
            explorer.request_stop()

    # ------------------------------------------------------------------
    # Dependencias perezosas
    # ------------------------------------------------------------------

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

    @property
    def store(self) -> Any:
        if self._store is None:
            from src.hands.calibration.calibration_profile_storage import CalibrationProfileStore

            self._store = CalibrationProfileStore()
            self._store.initialize()
        return self._store

    @property
    def gate(self) -> Any:
        if self._gate is None:
            from src.hands.detection.calibration_quality_gate import CalibrationQualityGate

            self._gate = CalibrationQualityGate(thresholds=self._thresholds, adapter=self.adapter)
        return self._gate

    @property
    def fusion(self) -> Any:
        if self._fusion is None:
            from src.eyes.detection.visual_ui_detector_fusion import VisualUIDetectorFusion

            self._fusion = VisualUIDetectorFusion()
        return self._fusion

    @property
    def pointer_verifier(self) -> Any:
        if self._pointer_verifier is None:
            from src.hands.calibration.coordinate_spaces import PointerVerifier

            self._pointer_verifier = PointerVerifier(adapter=self.adapter)
        return self._pointer_verifier

    @property
    def validity_service(self) -> Any:
        if self._validity_service is None:
            from src.hands.calibration.calibration_validity import CalibrationValidityService

            self._validity_service = CalibrationValidityService(store=self.store, adapter=self.adapter)
        return self._validity_service

    def _vision_calibrator(self) -> Any:
        if self._vision is None:
            from src.hands.calibration.universal_visual_calibrator import UniversalVisualCalibrator

            self._vision = UniversalVisualCalibrator()
        return self._vision

    def _detector_manifest(self) -> Any:
        if self._manifest is None:
            # Compartido en el proceso: comprobar la disponibilidad carga los
            # modelos y no debe repetirse en cada calibracion.
            from src.hands.detection.detector_manifest import obtener_manifiesto

            self._manifest = obtener_manifiesto()
        return self._manifest

    def _select_policy(self, policy: str) -> Any:
        if self._monitor_policy is not None:
            return self._monitor_policy
        from src.desktop.monitor_topology import TargetMonitorPolicy, TestMonitorPolicy

        if policy == POLICY_TEST:
            return TestMonitorPolicy()
        return TargetMonitorPolicy()

    # ------------------------------------------------------------------
    # API publica
    # ------------------------------------------------------------------

    def calibrate(
        self,
        app: Any,
        monitor_reference: Any = None,
        policy: str = POLICY_PRODUCT,
        depth: str = DEPTH_SURFACE,
        branch_ref: Any = None,
        reuse_window: bool = True,
        exploration_level: Optional[str] = None,
    ) -> CalibrationReport:
        """Calibra una aplicacion por el flujo unico y devuelve el informe.

        Argumentos:
            app: nombre o dict ``{"name", "app_key"?}``. ``app_key`` es la clave
                estable de almacenamiento (por defecto el nombre normalizado).
            monitor_reference: ``None`` (politica), texto del usuario ("la de la
                izquierda"), ``DisplayInfo``, ``"display:<id>"`` o entero de
                compatibilidad (``monitor_id`` de ScreenManager, resuelto por
                geometria real, nunca por indice).
            policy: ``"product"`` (regla 4) o ``"test"`` (regla 5).
            depth: ``"surface"``, ``"deep"`` (exploracion completa dentro del
                presupuesto) o ``"branch"`` (solo la rama de ``branch_ref``).
            reuse_window: reutiliza una ventana ya abierta (y la restaura al
                terminar) en lugar de exigir una instancia nueva.
            exploration_level: hasta donde explora en profundidad: "segura"
                (menus y pestanas), "navegacion" (y listas de navegacion) o
                "amplia" (y botones y enlaces). Por defecto, el del pipeline.
        """
        if policy not in (POLICY_PRODUCT, POLICY_TEST):
            raise ValueError("policy debe ser 'product' o 'test'")
        if depth not in (DEPTH_SURFACE, DEPTH_DEEP, DEPTH_BRANCH):
            raise ValueError("depth debe ser 'surface', 'deep' o 'branch'")
        if depth == DEPTH_BRANCH and not branch_ref:
            raise ValueError("depth='branch' requiere branch_ref")
        from src.hands.calibration.ui_exploration import EXPLORATION_LEVELS, LEVEL_NAVIGATION, LEVEL_SAFE

        level = exploration_level or (LEVEL_NAVIGATION if self.explore_navigation else LEVEL_SAFE)
        if level not in EXPLORATION_LEVELS:
            raise ValueError("exploration_level debe ser uno de: %s" % ", ".join(EXPLORATION_LEVELS))

        app_info = self._app_info(app)
        report = CalibrationReport(app_id=app_info["app_key"], app_name=app_info["name"])
        report.metrics["timings"] = {}
        report.metrics["policy"] = policy
        report.metrics["depth"] = depth
        report.metrics["exploration_level"] = level
        ctx = _RunContext()
        started = time.monotonic()

        with self._lock:
            # Una cancelacion pedida antes de empezar no era de esta calibracion.
            self._cancel_event.clear()
            try:
                self._run(app_info, report, ctx, monitor_reference, policy, depth, branch_ref, reuse_window)
            except _StageFailure as failure:
                report.success = False
                report.stage_failed = failure.stage
                report.error = failure.message
                if failure.details:
                    report.evidence[failure.stage] = self._redact(_to_plain(failure.details))
                logger.warning(
                    "[CALIBRATION-PIPELINE] %s: fallo en etapa %s: %s",
                    report.app_name, failure.stage, failure.message,
                )
            except Exception as exc:  # error inesperado: nunca exito falso
                logger.exception("[CALIBRATION-PIPELINE] error inesperado calibrando %s", report.app_name)
                report.success = False
                report.stage_failed = report.stage_failed or "unexpected"
                report.error = "error inesperado: %s" % exc
            finally:
                self._cleanup(ctx, report)
                report.metrics["total_seconds"] = round(time.monotonic() - started, 3)
        logger.info(
            "[CALIBRATION-PIPELINE] %s: exito=%s validados=%d etapa_fallida=%s",
            report.app_name, report.success, len(report.validated_elements()), report.stage_failed,
        )
        return report

    def resources_for_planner(self, app_id: str, window_id: int) -> List[Dict[str, Any]]:
        """Recursos vigentes con accion real para la ventana actual (3.8.6.14.4).

        Delega en ``CalibrationValidityService`` (solo controles VALIDADO con
        punto recalculado para la ventana actual) y descarta cualquier recurso
        sin metodo de interaccion real.
        """
        try:
            resources = self.validity_service.resources_for_planner(_app_key(app_id), int(window_id)) or []
        except Exception as exc:
            logger.warning("[CALIBRATION-PIPELINE] recursos para el Planner no disponibles: %s", exc)
            return []
        result = []
        for resource in resources:
            method = _get(resource, "interaction_method", INTERACTION_NONE)
            if method and method != INTERACTION_NONE:
                result.append(_to_plain(resource))
        return result

    def recover_profile(self, app_id: str, window_id: int) -> Dict[str, Any]:
        """Recupera el perfil tras reiniciar SOLO si el fingerprint coincide (3.8.6.13.4)."""
        info: Dict[str, Any] = {"app_id": _app_key(app_id), "window_id": int(window_id), "recovered": False}
        try:
            profile, validity = self.validity_service.load_valid_profile(_app_key(app_id), int(window_id))
        except Exception as exc:
            info["error"] = str(exc)
            return info
        info["validity"] = _to_plain(validity)
        action = _get(validity, "action", "reject")
        info["recovered"] = bool(profile is not None and _get(validity, "valid", False) and action in ("use", "recompute"))
        if profile is not None:
            info["profile"] = {
                "profile_id": _get(profile, "profile_id"),
                "topology_fingerprint": _get(profile, "topology_fingerprint"),
                "window_fingerprint": _get(profile, "window_fingerprint"),
                "display_id": _get(profile, "display_id"),
                "scale_factor": _get(profile, "scale_factor"),
                "dpi": _get(profile, "dpi"),
                "status": _to_plain(_get(profile, "status")),
                "controls": len(_get(profile, "controls", []) or []),
            }
        try:
            window = self.adapter.get_window(int(window_id))
            if window.ok and window.value is not None:
                info["window"] = self._window_summary(window.value)
        except Exception as exc:
            info.setdefault("warnings", []).append("ventana no disponible: %s" % exc)
        return info

    # ------------------------------------------------------------------
    # Ejecucion
    # ------------------------------------------------------------------

    def _timed(self, report: CalibrationReport, stage: str, started: float) -> None:
        report.metrics["timings"][stage] = round(time.monotonic() - started, 3)
        # Cancelada: la etapa siguiente no empieza. Una vez guardado el perfil
        # ya no se da por cancelada: lo guardado se habia verificado.
        if self._cancel_event.is_set() and stage not in (STAGE_PERSISTENCE, STAGE_EXPLORATION):
            raise _StageFailure(stage, "calibracion cancelada")

    @staticmethod
    def _require_same_topology(ctx: _RunContext, topology: Any, stage: str, action: str) -> None:
        """Detiene la calibracion si los monitores han cambiado antes de ``action``."""
        watcher = ctx.topology_watcher
        if watcher is not None and not watcher.assert_unchanged(topology.fingerprint):
            raise _StageFailure(stage, "la topologia de monitores cambio antes de %s" % action)

    def _run(
        self,
        app_info: Dict[str, Any],
        report: CalibrationReport,
        ctx: _RunContext,
        monitor_reference: Any,
        policy: str,
        depth: str,
        branch_ref: Any,
        reuse_window: bool,
    ) -> None:
        t = time.monotonic()
        self._stage_policy(app_info)
        self._timed(report, STAGE_PREFLIGHT, t)

        adapter = self.adapter
        report.platform = str(getattr(adapter, "platform_name", "") or "")

        t = time.monotonic()
        caps = self._stage_capabilities(adapter, report)
        self._timed(report, STAGE_CAPABILITIES, t)

        t = time.monotonic()
        window = self._stage_launch(app_info, ctx, report, reuse_window)
        self._timed(report, STAGE_LAUNCH, t)

        t = time.monotonic()
        topology, display = self._stage_monitor(adapter, window, monitor_reference, policy, report, ctx)
        self._timed(report, STAGE_MONITOR, t)

        t = time.monotonic()
        self._require_same_topology(ctx, topology, STAGE_WINDOW, "preparar la ventana")
        window = self._stage_prepare_window(adapter, window, display, topology)
        ctx.window = window
        report.window = self._window_summary(window)
        self._timed(report, STAGE_WINDOW, t)

        if not ctx.owned and self._is_browser(app_info["name"]):
            ctx.user_tab_title = self._window_title(adapter, window)
            if not self._open_temporary_tab(adapter, window):
                raise _StageFailure(STAGE_WINDOW, "no se pudo abrir la pestana temporal de calibracion")
            # Solo si el titulo cambia consta que hay una pestana nueva que cerrar al acabar.
            ctx.browser_tab_open = self._title_changed(adapter, window, ctx.user_tab_title)
            if not ctx.browser_tab_open:
                report.warnings.append("no consta que se abriera la pestana temporal: no se cerrara ninguna")

        capture_ok = caps.get(Capability.SCREEN_CAPTURE) == CapabilityStatus.DISPONIBLE
        access_ok = caps.get(Capability.ACCESSIBILITY_TREE) == CapabilityStatus.DISPONIBLE

        t = time.monotonic()
        self._stage_stability(adapter, window, capture_ok, report)
        self._timed(report, STAGE_STABILITY, t)

        t = time.monotonic()
        self._stage_environment(adapter, window, access_ok, report)
        self._timed(report, STAGE_ENVIRONMENT, t)

        from src.hands.detection.calibration_quality_gate import take_detection_snapshot

        snapshot = take_detection_snapshot(adapter, window.window_id, topology=topology)

        t = time.monotonic()
        tree = self._stage_accessibility(adapter, window, access_ok, report)
        self._timed(report, STAGE_ACCESSIBILITY, t)

        t = time.monotonic()
        self._require_same_topology(ctx, topology, STAGE_CAPTURE, "capturar")
        capture, image_path = self._stage_capture(adapter, window, capture_ok, ctx, report)
        self._timed(report, STAGE_CAPTURE, t)

        if tree is None and capture is None:
            raise _StageFailure(STAGE_DETECTION, "sin accesibilidad ni captura: nada que calibrar")

        from src.hands.calibration.coordinate_spaces import CoordinateTransformer, TransformContext

        transformer = CoordinateTransformer(
            TransformContext(platform=report.platform, display=display, window=window, capture=capture)
        )

        t = time.monotonic()
        candidates, work_space = self._stage_detection(
            app_info, tree, capture, image_path, window, transformer, report
        )
        self._timed(report, STAGE_DETECTION, t)

        t = time.monotonic()
        fused = self._stage_fusion(candidates, image_path, window, report)
        self._timed(report, STAGE_FUSION, t)

        t = time.monotonic()
        try:
            gate_result, _ = self._stage_quality_gate(fused, window, transformer, work_space, capture, report)
        except _StageFailure:
            if depth == DEPTH_SURFACE or not self._explores_visually(access_ok, report):
                raise
            self._calibrate_by_visual_exploration(
                app_info, window, depth, branch_ref, access_ok, report, ctx, display, topology)
            return
        self._timed(report, STAGE_QUALITY_GATE, t)

        t = time.monotonic()
        self._require_same_topology(ctx, topology, STAGE_POINTER, "verificar el puntero")
        records = self._stage_transform_and_verify(
            app_info, gate_result, transformer, work_space, window, display, snapshot, ctx, report
        )
        self._timed(report, STAGE_POINTER, t)

        t = time.monotonic()
        self._stage_persist(app_info, records, window, display, topology, report)
        self._timed(report, STAGE_PERSISTENCE, t)

        validated = report.validated_elements()
        report.success = bool(validated)
        if not validated:
            report.stage_failed = STAGE_POINTER
            report.error = "ningun control supero la verificacion geometrica"

        if depth in (DEPTH_DEEP, DEPTH_BRANCH) and self._cancel_event.is_set():
            report.exploration = {"aborted": True, "abort_reason": "calibracion cancelada"}
            report.warnings.append("exploracion omitida: calibracion cancelada")
        elif depth in (DEPTH_DEEP, DEPTH_BRANCH):
            t = time.monotonic()
            self._stage_exploration(
                app_info, window, depth, branch_ref, access_ok, report,
                ctx=ctx, display=display, topology=topology,
            )
            self._timed(report, STAGE_EXPLORATION, t)

    # ------------------------------------------------------------------
    # Etapas
    # ------------------------------------------------------------------

    def _app_info(self, app: Any) -> Dict[str, Any]:
        if isinstance(app, dict):
            name = str(app.get("name") or app.get("display_name") or "").strip()
            key = str(app.get("app_key") or "").strip() or _app_key(name)
            info = dict(app)
            info["name"] = name
            info["app_key"] = _app_key(key)
        else:
            name = str(app or "").strip()
            info = {"name": name, "app_key": _app_key(name)}
        if not info["name"] or not info["app_key"]:
            raise ValueError("Nombre de aplicacion vacio")
        return info

    def _stage_policy(self, app_info: Dict[str, Any]) -> None:
        """Politica de calibracion (no sustituye a ApplicationPreflight, que
        ejecuta el lanzador antes de abrir)."""
        try:
            policy = getattr(self._vision, "policy", None)
            if policy is None:
                from src.hands.calibration.universal_visual_calibrator import CalibrationPolicy

                policy = CalibrationPolicy()
            allowed, reason = policy.can_calibrate_application(app_info["name"])
        except Exception as exc:
            raise _StageFailure(STAGE_PREFLIGHT, "politica de calibracion no disponible: %s" % exc)
        if not allowed:
            raise _StageFailure(STAGE_PREFLIGHT, str(reason or "aplicacion bloqueada para calibracion"))
        if self.calibration_policy_checker is not None:
            try:
                result = self.calibration_policy_checker(app_info)
            except Exception as exc:
                raise _StageFailure(STAGE_PREFLIGHT, "error en el filtro de calibracion: %s" % exc)
            allowed = _get(result, "allowed", None)
            if allowed is None and isinstance(result, bool):
                allowed = result
            if not allowed:
                raise _StageFailure(
                    STAGE_PREFLIGHT,
                    str(_get(result, "reason", None) or "aplicacion rechazada por el filtro de calibracion"),
                )

    def _stage_capabilities(self, adapter: Any, report: CalibrationReport) -> Dict[Any, Any]:
        try:
            reports = adapter.capabilities()
        except Exception as exc:
            raise _StageFailure(STAGE_CAPABILITIES, "no se pudieron leer las capacidades del SO: %s" % exc)
        statuses = {cap: _get(rep, "status") for cap, rep in reports.items()}
        report.metrics["capabilities"] = {
            getattr(cap, "value", str(cap)): _to_plain(status) for cap, status in statuses.items()
        }
        missing = [
            cap for cap in (Capability.DISPLAY_ENUM, Capability.WINDOW_CONTROL, Capability.WINDOW_VERIFY)
            if statuses.get(cap) != CapabilityStatus.DISPONIBLE
        ]
        if missing:
            details = {
                getattr(c, "value", str(c)): {
                    "status": _to_plain(statuses.get(c)),
                    "instructions": _get(reports.get(c), "instructions", ""),
                }
                for c in missing
            }
            raise _StageFailure(
                STAGE_CAPABILITIES,
                "capacidades del SO no disponibles: %s" % ", ".join(getattr(c, "value", str(c)) for c in missing),
                capabilities=details,
            )
        for cap in (Capability.SCREEN_CAPTURE, Capability.ACCESSIBILITY_TREE, Capability.INPUT_CONTROL):
            if statuses.get(cap) != CapabilityStatus.DISPONIBLE:
                report.warnings.append(
                    "capacidad %s no disponible (%s): %s"
                    % (cap.value, _to_plain(statuses.get(cap)), _get(reports.get(cap), "instructions", ""))
                )
        return statuses

    def _stage_launch(
        self, app_info: Dict[str, Any], ctx: _RunContext, report: CalibrationReport, reuse_window: bool
    ) -> WindowInfo:
        ctx.previous_foreground = self._foreground_before_launch()
        try:
            outcome = self.launcher.open(app_info["name"], timeout=self.launch_timeout)
        except Exception as exc:
            raise _StageFailure(STAGE_LAUNCH, "el lanzador fallo: %s" % exc)
        if not _get(outcome, "success", False):
            error = _get(outcome, "error")
            raise _StageFailure(
                STAGE_LAUNCH,
                str(_get(error, "message", None) or error or "no se pudo abrir la aplicacion"),
                error=self._redact(_to_plain(error)),
            )
        window = _get(outcome, "window")
        if window is None:
            raise _StageFailure(STAGE_LAUNCH, "la aplicacion se abrio pero no se verifico ninguna ventana GUI")
        reused = bool(_get(outcome, "reused_existing", False))
        if reused and not reuse_window:
            raise _StageFailure(STAGE_LAUNCH, "la aplicacion ya estaba abierta y no se permite reutilizarla")
        from src.hands.apps.platform_launch import version_of

        ctx.app_version = version_of(outcome)
        ctx.window = window
        ctx.owned = not reused
        report.launched_by_jarvis = not reused
        report.reused_window = reused
        if reused:
            # Estado original de la ventana del usuario para restaurarlo.
            current = self.adapter.get_window(window.window_id)
            ctx.original_window = current.value if current.ok and current.value is not None else window
            ctx.original_display_id = _get(ctx.original_window, "display_id")
        report.evidence["launch"] = self._redact(_to_plain(_get(outcome, "evidence", {}) or {}))
        return window

    def _foreground_before_launch(self) -> Optional[WindowInfo]:
        """Ventana en primer plano antes de abrir nada, para devolversela al usuario al acabar."""
        try:
            result = self.adapter.get_foreground_window()
        except Exception as exc:
            logger.debug("[CALIBRATION-PIPELINE] no se pudo leer la ventana en primer plano: %s", exc)
            return None
        return result.value if _get(result, "ok", False) else None

    def _stage_monitor(
        self,
        adapter: Any,
        window: WindowInfo,
        monitor_reference: Any,
        policy: str,
        report: CalibrationReport,
        ctx: Any = None,
    ) -> Tuple[Any, DisplayInfo]:
        from src.desktop.monitor_topology import get_current_topology, resolve_monitor_reference

        try:
            topology = get_current_topology(adapter)
        except Exception as exc:
            raise _StageFailure(STAGE_MONITOR, "no se pudo enumerar la topologia de monitores: %s" % exc)
        report.topology_fingerprint = str(getattr(topology, "fingerprint", "") or "")
        report.metrics["displays"] = len(getattr(topology, "displays", []) or [])
        # Establecer la topologia de referencia para detectar cambios antes de
        # cada accion espacial (mover ventana, capturar, mover puntero).
        try:
            watcher = TopologyWatcher(adapter)
            watcher.baseline()
            ctx.topology_watcher = watcher
        except Exception as exc:
            logger.warning("[CALIBRATION-PIPELINE] no se pudo establecer el baseline de topologia: %s", exc)

        display: Optional[DisplayInfo] = None
        source = ""
        if isinstance(monitor_reference, DisplayInfo):
            display = topology.get(monitor_reference.display_id)
            source = "display_info"
        elif isinstance(monitor_reference, bool):
            raise _StageFailure(STAGE_MONITOR, "referencia de monitor invalida")
        elif isinstance(monitor_reference, int):
            display = self._display_for_legacy_screen(int(monitor_reference), topology)
            source = "legacy_screen_number"
            if display is None:
                raise _StageFailure(STAGE_MONITOR, "monitor %s no encontrado en la topologia actual" % monitor_reference)
        elif isinstance(monitor_reference, str) and monitor_reference.startswith("display:"):
            display = topology.get(monitor_reference[len("display:"):])
            source = "display_id"
        elif isinstance(monitor_reference, str) and monitor_reference.strip():
            resolved = resolve_monitor_reference(monitor_reference, topology, current_display_id=window.display_id)
            status = _get(resolved, "status")
            if status == "ambiguous":
                raise _StageFailure(
                    STAGE_MONITOR,
                    "referencia de monitor ambigua: %s" % _get(resolved, "reason", ""),
                    candidates=[_get(c, "display_id") for c in _get(resolved, "candidates", []) or []],
                )
            display = _get(resolved, "display")
            source = "user_reference"
        if monitor_reference is not None and display is None:
            raise _StageFailure(STAGE_MONITOR, "monitor solicitado no encontrado: %s" % monitor_reference)

        if display is None:
            selector = self._select_policy(policy)
            try:
                if policy == POLICY_TEST and self._monitor_policy is None:
                    selection = selector.select(topology)
                else:
                    try:
                        # Regla 4: si la app ya esta abierta y no se pide otro
                        # monitor, se queda donde esta.
                        selection = selector.select(topology, window=window)
                    except TypeError:
                        selection = selector.select(topology)
            except Exception as exc:
                raise _StageFailure(STAGE_MONITOR, "la politica de monitor fallo: %s" % exc)
            if _get(selection, "ambiguous", False):
                raise _StageFailure(
                    STAGE_MONITOR,
                    "seleccion de monitor ambigua: %s" % _get(selection, "reason", ""),
                    candidates=[_get(c, "display_id") for c in _get(selection, "candidates", []) or []],
                )
            display = _get(selection, "display")
            source = "policy:%s:%s" % (policy, _get(selection, "source", ""))
        if display is None:
            raise _StageFailure(STAGE_MONITOR, "no se pudo determinar el monitor destino")
        report.display = _to_plain(display)
        report.metrics["display_source"] = source
        return topology, display

    def _display_for_legacy_screen(self, screen_number: int, topology: Any) -> Optional[DisplayInfo]:
        """Resuelve un ``monitor_id`` de ScreenManager por geometria real (sin indices)."""
        try:
            from src.desktop.screen_manager import get_screen_manager

            manager = get_screen_manager()
            manager.refresh_monitors()
            monitor = manager.get_monitor(int(screen_number))
        except Exception as exc:
            logger.debug("[CALIBRATION-PIPELINE] ScreenManager no disponible: %s", exc)
            return None
        if monitor is None:
            return None
        target = (int(monitor.left), int(monitor.top), int(monitor.right), int(monitor.bottom))
        for display in getattr(topology, "displays", []) or []:
            if display.bounds.to_int_tuple() == target:
                return display
        return None

    def legacy_screen_number(self, display: Any) -> int:
        """``monitor_id`` de ScreenManager del monitor dado (0 si no coincide)."""
        bounds = _get(display, "bounds")
        if isinstance(bounds, dict):
            rect = Rect.from_any(bounds)
        else:
            rect = bounds if isinstance(bounds, Rect) else None
        if rect is None:
            return 0
        try:
            from src.desktop.screen_manager import get_screen_manager

            manager = get_screen_manager()
            target = rect.to_int_tuple()
            for monitor in getattr(manager, "monitors", []) or []:
                if (int(monitor.left), int(monitor.top), int(monitor.right), int(monitor.bottom)) == target:
                    return int(monitor.monitor_id)
        except Exception as exc:
            logger.debug("[CALIBRATION-PIPELINE] legacy_screen_number: %s", exc)
        return 0

    def _stage_prepare_window(
        self, adapter: Any, window: WindowInfo, display: DisplayInfo, topology: Any
    ) -> WindowInfo:
        wid = int(window.window_id)
        if window.is_minimized:
            res = adapter.restore_window(wid)
            if not res.ok:
                raise _StageFailure(STAGE_WINDOW, "no se pudo restaurar la ventana: %s" % res.error)
        current = self._read_window(adapter, wid)
        current_display = self._display_of(current, topology)
        if current_display is None or current_display.display_id != display.display_id:
            res = adapter.move_window_to_display(wid, display.display_id)
            if not res.ok:
                raise _StageFailure(STAGE_WINDOW, "no se pudo mover la ventana al monitor destino: %s" % res.error)
        res = adapter.maximize_window(wid)
        if not res.ok:
            raise _StageFailure(STAGE_WINDOW, "no se pudo maximizar la ventana: %s" % res.error)
        # Una ventana de tamano fijo (Calculadora de macOS) no se maximiza: el
        # adaptador la deja entera dentro del area util y se calibra asi.
        resizable = bool((_get(res, "details", None) or {}).get("resizable", True))
        res = adapter.activate_window(wid)
        if not res.ok:
            raise _StageFailure(STAGE_WINDOW, "la ventana no quedo en primer plano: %s" % res.error)

        prepared = self._read_window(adapter, wid)
        if prepared.is_minimized or not prepared.is_visible:
            raise _StageFailure(STAGE_WINDOW, "la ventana no esta visible tras prepararla")
        if not (prepared.is_foreground or adapter.is_foreground(wid)):
            raise _StageFailure(STAGE_WINDOW, "la ventana no esta en primer plano tras activarla")
        prepared_display = self._display_of(prepared, topology)
        if prepared_display is None or prepared_display.display_id != display.display_id:
            raise _StageFailure(
                STAGE_WINDOW,
                "la ventana no quedo en el monitor destino",
                expected=display.display_id,
                actual=_get(prepared_display, "display_id"),
            )
        frame = prepared.frame_bounds or prepared.bounds
        coverage = 0.0
        if frame is not None and display.work_area.area > 0:
            coverage = frame.intersection_area(display.work_area) / display.work_area.area
        if resizable and not prepared.is_maximized and coverage < 0.9:
            raise _StageFailure(
                STAGE_WINDOW,
                "la ventana no quedo maximizada (cobertura del area util %.2f)" % coverage,
            )
        return prepared

    @staticmethod
    def _read_window(adapter: Any, window_id: int) -> WindowInfo:
        res = adapter.get_window(int(window_id))
        if not res.ok or res.value is None:
            raise _StageFailure(STAGE_WINDOW, "la ventana %s ya no existe: %s" % (window_id, res.error))
        return res.value

    @staticmethod
    def _display_of(window: WindowInfo, topology: Any) -> Optional[DisplayInfo]:
        rect = window.frame_bounds or window.bounds
        if rect is None:
            return topology.get(window.display_id) if window.display_id else None
        return topology.display_for_rect(rect)

    def _stage_stability(self, adapter: Any, window: WindowInfo, capture_ok: bool, report: CalibrationReport) -> None:
        """Espera a que la interfaz deje de cambiar (sondeo con limite, sin sleep fijo)."""
        wid = int(window.window_id)
        stable = False
        method = ""
        if capture_ok:
            from src.hands.calibration.dynamic_ui import UIChangeDetector

            def _capture_frame() -> Any:
                res = adapter.capture_window(wid)
                return res.value.image if res.ok and res.value is not None else None

            try:
                result = UIChangeDetector().wait_until_stable(
                    _capture_frame, timeout=self.stability_timeout, stable_frames=3
                )
                stable = bool(_get(result, "stable", result if isinstance(result, bool) else False))
                method = "frames"
                report.metrics["stability"] = _to_plain(result)
            except Exception as exc:
                report.warnings.append("estabilidad visual no evaluable: %s" % exc)
        if not stable:
            stable = self._wait_tree_stable(adapter, window)
            method = method + "+tree" if method else "tree"
        report.metrics["stability_method"] = method
        if not stable:
            raise _StageFailure(STAGE_STABILITY, "la interfaz no se estabilizo en %.1f s" % self.stability_timeout)
        if self._wait_hosted_content(adapter, window, report) and capture_ok:
            # El contenido real acaba de aparecer: se vuelve a esperar a que
            # la imagen deje de cambiar antes de capturar.
            try:
                from src.hands.calibration.dynamic_ui import UIChangeDetector

                def _capture_frame_again() -> Any:
                    res = adapter.capture_window(wid)
                    return res.value.image if res.ok and res.value is not None else None

                UIChangeDetector().wait_until_stable(
                    _capture_frame_again, timeout=self.stability_timeout, stable_frames=3
                )
            except Exception as exc:
                report.warnings.append("estabilidad visual tras el contenido no evaluable: %s" % exc)

    # Proceso que aloja las ventanas de las aplicaciones empaquetadas (UWP /
    # WinUI) en Windows: al abrirse muestra primero una pantalla de carga
    # estable (logo sobre fondo liso) y el contenido real llega despues.
    _PACKAGED_HOST_PROCESSES = frozenset({"applicationframehost.exe"})

    def _wait_hosted_content(self, adapter: Any, window: WindowInfo, report: CalibrationReport) -> bool:
        """Espera (con limite) a que una ventana alojada por ApplicationFrameHost
        muestre su contenido real y no la pantalla de carga.

        La pantalla de carga es visualmente estable, asi que la estabilidad de
        frames no basta: se sondea el arbol de accesibilidad hasta que tenga
        al menos ``min_accessible_controls`` controles accionables o se agote
        ``hosted_content_timeout``. Devuelve True si espero y el contenido
        aparecio. No hace nada para otras ventanas.
        """
        identidad = str(getattr(window, "app_identity", "") or "").strip().casefold()
        if identidad not in self._PACKAGED_HOST_PROCESSES:
            return False
        limite = time.monotonic() + max(0.0, float(self.hosted_content_timeout))
        inicio = time.monotonic()
        accionables, nodos = 0, []
        while True:
            res = adapter.get_accessibility_tree(int(window.window_id), pid=window.pid)
            if res.ok and res.value is not None:
                accionables, nodos = _actionable_controls(res.value), res.value.nodes
            if accionables >= self.min_accessible_controls or time.monotonic() >= limite:
                break
            self._wait_event.wait(0.25)
        listo = accionables >= self.min_accessible_controls
        report.metrics["hosted_content"] = {
            "waited_seconds": round(time.monotonic() - inicio, 3),
            "actionable": accionables,
            "ready": listo,
        }
        if not listo:
            # Que se vio en vez del contenido: tipos y clases, nunca textos.
            report.metrics["hosted_content"]["seen"] = [
                "%s/%s/%s" % (n.native_role, n.identifier, (n.raw or {}).get("class_name", "")) for n in nodos[:20]]
            report.warnings.append(
                "la aplicacion empaquetada no mostro contenido accesible en %.0f s (%d controles accionables)"
                % (float(self.hosted_content_timeout), accionables)
            )
        return listo

    def _wait_tree_stable(self, adapter: Any, window: WindowInfo, required: int = 3, poll: float = 0.2) -> bool:
        deadline = time.monotonic() + self.stability_timeout
        last = None
        same = 0
        while time.monotonic() < deadline:
            res = adapter.get_accessibility_tree(int(window.window_id), pid=window.pid)
            if not res.ok or res.value is None:
                return False
            current = res.value.structure_hash()
            same = same + 1 if current == last else 1
            last = current
            if same >= required:
                return True
            self._wait_event.wait(poll)
        return False

    # Motivos que solo impiden capturar: con accesibilidad se calibra igual.
    _CAPTURE_ONLY_REASONS = frozenset({
        "permission_missing:%s" % PermissionKind.SCREEN_RECORDING.value,
        "check_unknown:%s_permission" % PermissionKind.SCREEN_RECORDING.value,
    })

    def _stage_environment(
        self, adapter: Any, window: WindowInfo, access_ok: bool, report: CalibrationReport
    ) -> None:
        from src.hands.detection.calibration_quality_gate import check_interaction_environment

        check = check_interaction_environment(adapter, int(window.window_id))
        report.evidence["environment"] = _to_plain(_get(check, "environment"))
        reasons = list(_get(check, "reasons", []) or [])
        blocking = [r for r in reasons if not (access_ok and r in self._CAPTURE_ONLY_REASONS)]
        if blocking or not (reasons or _get(check, "allowed", False)):
            raise _StageFailure(
                STAGE_ENVIRONMENT,
                "el entorno no permite capturar ni interactuar: %s" % ", ".join(blocking),
                reasons=blocking,
            )
        if reasons:
            report.warnings.append("sin captura de pantalla: se calibra solo con accesibilidad")

    def _stage_accessibility(self, adapter: Any, window: WindowInfo, access_ok: bool, report: CalibrationReport) -> Any:
        if not access_ok:
            report.metrics["tree_nodes"] = 0
            return None
        res = adapter.get_accessibility_tree(int(window.window_id), pid=window.pid)
        if not res.ok or res.value is None:
            report.warnings.append("arbol de accesibilidad no disponible: %s" % res.error)
            report.metrics["tree_nodes"] = 0
            return None
        tree = res.value
        report.metrics["tree_nodes"] = len(tree.nodes)
        report.metrics["tree_truncated"] = bool(tree.truncated)
        report.metrics["tree_source"] = tree.source
        report.metrics["tree_hash"] = tree.structure_hash()
        if tree.error:
            report.warnings.append("arbol de accesibilidad parcial: %s" % tree.error)
        return tree

    def _stage_capture(
        self, adapter: Any, window: WindowInfo, capture_ok: bool, ctx: _RunContext, report: CalibrationReport
    ) -> Tuple[Any, Optional[str]]:
        if not capture_ok:
            return None, None
        res = adapter.capture_window(int(window.window_id))
        if not res.ok or res.value is None:
            report.warnings.append("captura de la ventana no disponible: %s" % res.error)
            return None, None
        capture = res.value
        report.metrics["capture"] = {
            "backend": capture.backend,
            "pixel_width": capture.pixel_width,
            "pixel_height": capture.pixel_height,
            "pixels_per_unit_x": capture.pixels_per_unit_x,
            "pixels_per_unit_y": capture.pixels_per_unit_y,
        }
        path = capture.path if capture.path and os.path.exists(capture.path) else None
        if path is None and capture.image is not None:
            path = self._save_temp_png(capture, ctx)
        return capture, path

    @staticmethod
    def _save_temp_png(capture: Any, ctx: _RunContext) -> Optional[str]:
        """Guarda la captura en un PNG temporal que se borra en la limpieza."""
        path: Optional[str] = None
        try:
            import numpy as np
            from PIL import Image

            image = np.asarray(capture.image)
            channels = str(capture.channels or "").upper()
            if image.ndim == 3 and image.shape[2] >= 3:
                rgb = image[:, :, :3]
                if channels.startswith("BGR"):
                    rgb = rgb[:, :, ::-1]
                pil = Image.fromarray(np.ascontiguousarray(rgb))
            else:
                pil = Image.fromarray(image)
            fd, path = tempfile.mkstemp(prefix="jarvis_calib_", suffix=".png")
            os.close(fd)
            pil.save(path)
            ctx.temp_files.append(path)
            return path
        except Exception as exc:
            logger.warning("[CALIBRATION-PIPELINE] no se pudo guardar la captura temporal: %s", exc)
            if path is not None:
                try:
                    os.remove(path)
                except OSError as cleanup_error:
                    logger.debug("[CALIBRATION-PIPELINE] no se pudo borrar %s: %s", path, cleanup_error)
            return None

    # ------------------------------------------------------------------
    # Deteccion y fusion
    # ------------------------------------------------------------------

    def _stage_detection(
        self,
        app_info: Dict[str, Any],
        tree: Any,
        capture: Any,
        image_path: Optional[str],
        window: WindowInfo,
        transformer: Any,
        report: CalibrationReport,
    ) -> Tuple[List[Any], Any]:
        from src.eyes.detection.visual_ui_detector_fusion import SOURCE_UIA
        from src.hands.calibration.coordinate_spaces import CoordinateSpace

        work_space = CoordinateSpace["FRAME_PIXELS"] if capture is not None else CoordinateSpace[
            str(getattr(self.adapter, "desktop_space", "DESKTOP_PIXELS"))
        ]
        candidates: List[Any] = []
        counts: Dict[str, int] = {}
        detectors: Dict[str, Any] = {}

        if tree is not None:
            access = self._accessibility_candidates(tree, window, transformer, work_space)
            candidates.extend(access)
            counts[SOURCE_UIA] = len(access)
            detectors[SOURCE_UIA] = {"source": tree.source, "status": "used"}

        accessible_actionable = _actionable_controls(tree) if tree is not None else 0
        if self.visual_detectors == "never":
            run_visual, visual_reason = False, "desactivada (visual_detectors=never)"
        elif self.visual_detectors == "always":
            run_visual, visual_reason = True, "siempre (visual_detectors=always)"
        elif tree is None:
            run_visual, visual_reason = True, "sin arbol de accesibilidad"
        elif accessible_actionable < self.min_accessible_controls:
            run_visual, visual_reason = True, "accesibilidad insuficiente (%d controles accionables < %d)" % (
                accessible_actionable, self.min_accessible_controls)
        else:
            run_visual, visual_reason = False, "accesibilidad suficiente (%d controles accionables)" % accessible_actionable
        report.metrics["visual_detection"] = {
            "mode": self.visual_detectors,
            "used": bool(run_visual and capture is not None and image_path),
            "reason": visual_reason,
            "accessible_actionable": accessible_actionable,
        }

        if run_visual and capture is not None and image_path:
            visual, visual_status = self._visual_candidates(app_info["name"], capture, image_path, window, report)
            detectors.update(visual_status)
            for source, found in visual.items():
                candidates.extend(found)
                counts[source] = len(found)

        report.metrics["candidates_by_source"] = counts
        report.metrics["detectors"] = detectors
        report.metrics["work_space"] = getattr(work_space, "name", str(work_space))
        if not candidates:
            raise _StageFailure(STAGE_DETECTION, "ningun detector produjo candidatos")
        return candidates, work_space

    def _visual_candidates(
        self, app_name: str, capture: Any, image_path: str, window: WindowInfo, report: CalibrationReport
    ) -> Tuple[Dict[str, List[Any]], Dict[str, Any]]:
        """Candidatos de cada detector visual disponible y estado de todos ellos."""
        from src.eyes.detection.visual_ui_detector_fusion import (
            SOURCE_OMNIPARSER,
            SOURCE_PADDLEOCR,
            SOURCE_QWEN3VL,
        )

        manifest = None
        if self.use_optional_detectors:
            try:
                manifest = self._detector_manifest()
            except Exception as exc:
                report.warnings.append("manifiesto de detectores no disponible: %s" % exc)
        available = set(manifest.available_sources()) if manifest is not None else set()
        status: Dict[str, Any] = {}
        for source in ("qwen3vl", "omniparser", "paddleocr"):
            entry = self._manifest_entry(manifest, source)
            status[source] = {
                "status": _get(entry, "status", "no_comprobado"),
                "version": _get(entry, "version", ""),
                "model": _get(entry, "model", ""),
            }
        found: Dict[str, List[Any]] = {}
        if self._manifest_has(available, "qwen3vl"):
            found[SOURCE_QWEN3VL] = self._qwen_candidates(app_name, capture, image_path, window, report)
        if self._manifest_has(available, "omniparser"):
            found[SOURCE_OMNIPARSER] = self._omniparser_candidates(manifest, image_path, window, report)
        if self._manifest_has(available, "paddleocr"):
            found[SOURCE_PADDLEOCR] = self._paddleocr_candidates(manifest, image_path, window, report)
        return found, status

    @staticmethod
    def _manifest_has(available: set, prefix: str) -> bool:
        return any(str(s).startswith(prefix) for s in available)

    @staticmethod
    def _manifest_entry(manifest: Any, prefix: str) -> Any:
        if manifest is None:
            return None
        for source, entry in (getattr(manifest, "entries", {}) or {}).items():
            if str(source).startswith(prefix):
                return entry
        return None

    def _accessibility_candidates(self, tree: Any, window: WindowInfo, transformer: Any, work_space: Any) -> List[Any]:
        from src.core.ui_element_model import UIElementData
        from src.eyes.detection.visual_ui_detector_fusion import SOURCE_UIA, DetectedCandidate
        from src.hands.calibration.coordinate_spaces import CoordinateSpace, SpaceBox

        desktop_space = CoordinateSpace[str(tree.coordinate_space or self.adapter.desktop_space)]
        window_rect = window.client_bounds or window.frame_bounds or window.bounds
        result = []
        for node in tree.nodes:
            if node.depth == 0 or node.bbox is None or not node.bbox.is_valid():
                continue
            # Contenedores que cubren casi toda la ventana no son controles.
            if window_rect is not None and window_rect.area > 0 and node.bbox.area >= 0.9 * window_rect.area:
                continue
            try:
                box = transformer.transform_box(SpaceBox.from_rect(node.bbox, desktop_space), work_space)
            except Exception as exc:
                logger.debug("[CALIBRATION-PIPELINE] nodo %s sin transformacion: %s", node.node_id, exc)
                continue
            bbox = [int(round(box.left)), int(round(box.top)), int(round(box.right)), int(round(box.bottom))]
            if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
                continue
            center = [int(round((bbox[0] + bbox[2]) / 2.0)), int(round((bbox[1] + bbox[3]) / 2.0))]
            element = UIElementData(
                name=node.name or node.identifier or node.native_role,
                type=node.control_type,
                text=node.value,
                bbox=bbox,
                center=center,
                # La fusion usa ``interactive`` del candidato UIA como "habilitado".
                interactive=bool(node.enabled),
                confidence=1.0,
            )
            result.append(DetectedCandidate(
                source=SOURCE_UIA,
                element=element,
                confidence=1.0,
                bbox=bbox,
                center=center,
                screen=0,
                window_handle=int(window.window_id),
                process_id=int(window.pid),
                raw={
                    "patterns": node.equivalent_patterns,
                    "is_enabled": node.enabled,
                    "visible": node.visible,
                    "is_offscreen": node.offscreen,
                    "name": node.name,
                    "automation_id": node.identifier,
                    "native_role": node.native_role,
                    "node_id": node.node_id,
                    "actions": list(node.actions),
                    "accessibility_source": node.source,
                    "framework": node.framework,
                },
            ))
        return result

    def _qwen_candidates(
        self, app_name: str, capture: Any, image_path: str, window: WindowInfo, report: CalibrationReport
    ) -> List[Any]:
        """Candidatos visuales de Qwen3-VL reutilizando el contrato del calibrador universal
        (prompt, parseo y caja normalizada 0..1000 -> pixeles de la captura)."""
        from src.core.ui_element_model import UIElementData, normalize_element_type
        from src.eyes.detection.visual_ui_detector_fusion import SOURCE_QWEN3VL, DetectedCandidate

        started = time.monotonic()
        qwen_metrics: Dict[str, Any] = {}
        report.metrics["qwen3vl"] = qwen_metrics
        try:
            calibrator = self._vision_calibrator()
            try:
                prompt = calibrator._build_prompt(app_name, max_elements=self.vision_max_elements)
            except TypeError:
                prompt = calibrator._build_prompt(app_name)
            qwen_path = self._downscaled_copy(image_path, self.vision_max_side, qwen_metrics)
            try:
                raw = calibrator.vision.analyze_image(
                    str(qwen_path), prompt,
                    timeout=self.vision_timeout,
                    num_predict=max(1024, 60 * self.vision_max_elements + 400),
                )
            except TypeError:
                # Implementaciones de vision sin parametro de espera.
                raw = calibrator.vision.analyze_image(str(qwen_path), prompt)
            parsed = calibrator._parse_response(str(raw or "")) if raw else None
        except Exception as exc:
            qwen_metrics["seconds"] = round(time.monotonic() - started, 3)
            report.warnings.append("Qwen3-VL no disponible: %s" % exc)
            return []
        finally:
            if "qwen_path" in locals() and qwen_path != image_path:
                try:
                    os.unlink(str(qwen_path))
                except OSError as exc:
                    logger.debug("[CALIBRATION-PIPELINE] copia para Qwen3-VL no borrada: %s", exc)
        qwen_metrics["seconds"] = round(time.monotonic() - started, 3)
        if isinstance(raw, str) and raw.startswith("ERROR:"):
            report.warnings.append("Qwen3-VL no disponible: %s" % raw[len("ERROR:"):].strip()[:300])
            return []
        if not isinstance(parsed, dict) or not isinstance(parsed.get("elements"), list):
            report.warnings.append("Qwen3-VL devolvio una respuesta no interpretable")
            return []
        qwen_metrics["elements"] = len(parsed["elements"])
        if parsed.get("truncated"):
            qwen_metrics["truncated"] = True
            report.warnings.append(
                "Qwen3-VL corto la respuesta; se usan los %d elementos completos" % len(parsed["elements"])
            )
        width, height = int(capture.pixel_width), int(capture.pixel_height)
        result = []
        for raw_element in parsed["elements"]:
            if not isinstance(raw_element, dict) or raw_element.get("interactive", True) is False:
                continue
            confidence = calibrator._normalize_confidence(raw_element.get("confidence"))
            ok, _ = calibrator.policy.can_calibrate_element(str(raw_element.get("type", "other") or "other"), confidence)
            if not ok:
                continue
            image_bbox = calibrator._extract_image_bbox(raw_element, width, height)
            if image_bbox is None:
                continue
            bbox = [int(round(v)) for v in image_bbox]
            name = calibrator._normalize_element_name(
                raw_element.get("name") or raw_element.get("text") or raw_element.get("description")
            )
            if not name:
                continue
            center = [int(round((bbox[0] + bbox[2]) / 2.0)), int(round((bbox[1] + bbox[3]) / 2.0))]
            element = UIElementData(
                name=name,
                type=normalize_element_type(raw_element.get("type")),
                text=str(raw_element.get("text", "") or ""),
                description=str(raw_element.get("description", "") or ""),
                bbox=bbox,
                center=center,
                interactive=True,
                confidence=confidence,
            )
            result.append(DetectedCandidate(
                source=SOURCE_QWEN3VL,
                element=element,
                confidence=confidence,
                bbox=bbox,
                center=center,
                screen=0,
                window_handle=int(window.window_id),
                process_id=int(window.pid),
                raw={"name": name, "type": raw_element.get("type"), "model": getattr(calibrator, "MODEL", "")},
            ))
        return result

    @staticmethod
    def _downscaled_copy(image_path: str, max_side: int, metrics: Dict[str, Any]) -> str:
        """Copia temporal de la captura con el lado mayor <= ``max_side``.

        Devuelve la ruta original si ya cabe o si no se puede reducir. La
        copia la borra quien la pide.
        """
        try:
            from PIL import Image

            with Image.open(image_path) as image:
                width, height = image.size
                metrics["source_size"] = [int(width), int(height)]
                longest = max(width, height)
                if max_side <= 0 or longest <= max_side:
                    metrics["sent_size"] = [int(width), int(height)]
                    return image_path
                scale = float(max_side) / float(longest)
                size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
                reduced = image.convert("RGB").resize(size, Image.LANCZOS)
            fd, path = tempfile.mkstemp(prefix="jarvis_calib_qwen_", suffix=".png")
            os.close(fd)
            reduced.save(path)
            metrics["sent_size"] = [size[0], size[1]]
            return path
        except Exception as exc:
            logger.warning("[CALIBRATION-PIPELINE] no se pudo reducir la captura para Qwen3-VL: %s", exc)
            return image_path

    def _omniparser_candidates(self, manifest: Any, image_path: str, window: WindowInfo, report: CalibrationReport) -> List[Any]:
        from src.eyes.detection.visual_ui_detector_fusion import SOURCE_OMNIPARSER, DetectedCandidate

        entry = self._manifest_entry(manifest, "omniparser")
        try:
            from src.hands.detection.detector_manifest import obtener_adaptador_omniparser

            adapter = obtener_adaptador_omniparser(
                model_path=_get(entry, "weight_path"), device=_get(entry, "device", None)
            )
            regions = adapter.detect(image_path, screen=0)
        except Exception as exc:
            report.warnings.append("OmniParser no disponible: %s" % exc)
            return []
        result = []
        for region in regions:
            bbox = [int(v) for v in region.bbox]
            result.append(DetectedCandidate(
                source=SOURCE_OMNIPARSER,
                element=region.to_ui_element_data(),
                confidence=float(region.confidence),
                bbox=bbox,
                center=[(bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2],
                screen=0,
                window_handle=int(window.window_id),
                process_id=int(window.pid),
                raw=region.to_dict(),
            ))
        return result

    def _paddleocr_candidates(self, manifest: Any, image_path: str, window: WindowInfo, report: CalibrationReport) -> List[Any]:
        from src.core.ui_element_model import UIElementData
        from src.eyes.detection.visual_ui_detector_fusion import SOURCE_PADDLEOCR, DetectedCandidate

        entry = self._manifest_entry(manifest, "paddleocr")
        params = _get(entry, "parameters", {}) or {}
        try:
            from src.hands.detection.detector_manifest import obtener_adaptador_paddleocr

            device = _get(entry, "device", None)
            adapter = obtener_adaptador_paddleocr(
                model_dir=_get(entry, "weight_path"),
                rec_model_dir=params.get("rec_model_dir") if isinstance(params, dict) else None,
                device=device,
                use_gpu=(device == "cuda"),
            )
            regions = adapter.detect(image_path, screen=0)
        except Exception as exc:
            report.warnings.append("PaddleOCR no disponible: %s" % exc)
            return []
        result = []
        for region in regions:
            bbox = [int(v) for v in region.bbox]
            if bbox[2] <= bbox[0] or bbox[3] <= bbox[1] or not str(region.text or "").strip():
                continue
            center = [(bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2]
            result.append(DetectedCandidate(
                source=SOURCE_PADDLEOCR,
                element=UIElementData(
                    name=str(region.text), type="text", text=str(region.text), bbox=bbox,
                    center=center, interactive=False, confidence=float(region.confidence),
                ),
                confidence=float(region.confidence),
                bbox=bbox,
                center=center,
                screen=0,
                window_handle=int(window.window_id),
                process_id=int(window.pid),
                raw={"text": str(region.text)},
            ))
        return result

    def _stage_fusion(self, candidates: List[Any], image_path: Optional[str], window: WindowInfo, report: CalibrationReport) -> Any:
        try:
            fused = self.fusion.fuse(
                candidates,
                image_path=image_path,
                window_handle=int(window.window_id),
                process_id=int(window.pid),
                screen=0,
            )
        except Exception as exc:
            raise _StageFailure(STAGE_FUSION, "la fusion de detectores fallo: %s" % exc)
        if getattr(fused, "error", None):
            raise _StageFailure(STAGE_FUSION, "la fusion de detectores informo error: %s" % fused.error)
        report.metrics["fused"] = int(getattr(fused, "candidate_count", 0) or 0)
        report.metrics["duplicates_removed"] = int(getattr(fused, "duplicates_removed", 0) or 0)
        report.metrics["disagreements"] = int(getattr(fused, "disagreements_total", 0) or 0)
        report.metrics["sources_used"] = list(getattr(fused, "sources_used", []) or [])
        if not getattr(fused, "candidates", None):
            raise _StageFailure(STAGE_FUSION, "la fusion no produjo candidatos")
        return fused

    def _stage_quality_gate(
        self, fused: Any, window: WindowInfo, transformer: Any, work_space: Any, capture: Any, report: CalibrationReport
    ) -> Tuple[Any, Optional[Tuple[int, int, int, int]]]:
        from src.hands.calibration.coordinate_spaces import CoordinateSpace, SpaceBox

        desktop_space = CoordinateSpace[str(self.adapter.desktop_space)]
        window_rect_desktop = window.client_bounds or window.frame_bounds or window.bounds
        window_rect_work = None
        if window_rect_desktop is not None:
            try:
                box = transformer.transform_box(SpaceBox.from_rect(window_rect_desktop, desktop_space), work_space)
                window_rect_work = (
                    int(round(box.left)), int(round(box.top)), int(round(box.right)), int(round(box.bottom))
                )
            except Exception as exc:
                raise _StageFailure(STAGE_QUALITY_GATE, "no se pudo expresar la ventana en el espacio de trabajo: %s" % exc)
        image_rect = (0, 0, int(capture.pixel_width), int(capture.pixel_height)) if capture is not None else None
        try:
            result = self.gate.evaluate(list(fused.candidates), window_rect_work, image_rect=image_rect)
        except Exception as exc:
            raise _StageFailure(STAGE_QUALITY_GATE, "la puerta de calidad fallo: %s" % exc)
        accepted = list(_get(result, "accepted", []) or [])
        rejected = list(_get(result, "rejected", []) or [])
        detected_only = list(_get(result, "detected_not_actionable", []) or [])
        detected_ids = {id(c) for c in detected_only}
        report.metrics["gate_accepted"] = len(accepted)
        report.metrics["gate_rejected"] = len(rejected)
        report.metrics["gate_detected_not_actionable"] = len(detected_only)
        report.metrics["thresholds_fingerprint"] = str(_get(result, "thresholds_fingerprint", "") or "")
        for item in rejected:
            cand, reasons = (item[0], item[1]) if isinstance(item, (list, tuple)) and len(item) >= 2 else (item, [])
            if id(cand) in detected_ids:
                # Se conserva como definicion logica (CANDIDATO) en la etapa siguiente.
                continue
            report.elements.append(ElementReport(
                control_id=self._control_id(cand),
                name=str(_get(cand, "name", "") or ""),
                sources=[ev.source for ev in (_get(cand, "sources", []) or [])],
                identity=self._identity(cand),
                control_type=str(_get(cand, "type", "") or ""),
                interaction_capability=str(_to_plain(_get(cand, "classification", "")) or ""),
                coordinate_space=getattr(work_space, "name", str(work_space)),
                validity="BLOQUEADO",
                failure_reason="; ".join(str(r) for r in (reasons or [])) or "rechazado por la puerta de calidad",
            ))
        if not accepted:
            raise _StageFailure(
                STAGE_QUALITY_GATE,
                "ningun control accionable supero la puerta de calidad (%d detectados sin accion demostrada)"
                % len(detected_only),
            )
        return result, window_rect_work

    # ------------------------------------------------------------------
    # Transformacion, punto seguro y verificacion del puntero
    # ------------------------------------------------------------------

    @staticmethod
    def _identity(candidate: Any) -> Dict[str, Any]:
        identity: Dict[str, Any] = {"canonical_id": _get(candidate, "canonical_id", "")}
        for ev in _get(candidate, "sources", []) or []:
            raw = getattr(ev, "raw", {}) or {}
            if getattr(ev, "source", "") == "uia":
                identity["identifier"] = raw.get("automation_id", "")
                identity["native_role"] = raw.get("native_role", "")
                identity["accessibility_source"] = raw.get("accessibility_source", "")
                identity["actions"] = list(raw.get("actions", []) or [])
        return identity

    @staticmethod
    def _control_id(candidate: Any) -> str:
        identity = UICalibrationPipeline._identity(candidate)
        if identity.get("identifier"):
            base = "id:%s" % identity["identifier"]
        else:
            base = "%s:%s" % (_get(candidate, "type", "element"), _app_key(_get(candidate, "name", "")) or "sin_nombre")
        role = identity.get("native_role") or ""
        return "%s@%s" % (base, role) if role else base

    @classmethod
    def _unique_control_ids(cls, transformed: List[Tuple[Any, Any, Any, Any]]) -> List[str]:
        """``control_id`` unico por control del perfil.

        Dos controles distintos pueden dar el mismo id base: textos de OCR
        repetidos ("0" en la pantalla y en el boton de la Calculadora),
        controles sin nombre o sin identificador de accesibilidad. El perfil
        exige ids unicos (son la clave de puntos y cajas). Los repetidos
        reciben ``#1``, ``#2``... en orden de lectura (arriba-abajo,
        izquierda-derecha), estable mientras la disposicion de la ventana no
        cambie. Un id que no se repite se conserva tal cual.
        """
        bases = [cls._control_id(item[0]) for item in transformed]
        groups: Dict[str, List[int]] = {}
        for index, base in enumerate(bases):
            groups.setdefault(base, []).append(index)
        result = list(bases)
        taken = set(bases)
        for base, indexes in groups.items():
            if len(indexes) < 2:
                continue
            ordered = sorted(
                indexes,
                key=lambda i: (round(float(transformed[i][1].top)), round(float(transformed[i][1].left)), i),
            )
            ordinal = 0
            for i in ordered:
                ordinal += 1
                candidate_id = "%s#%d" % (base, ordinal)
                while candidate_id in taken:
                    ordinal += 1
                    candidate_id = "%s#%d" % (base, ordinal)
                taken.add(candidate_id)
                result[i] = candidate_id
        return result

    @staticmethod
    def _gate_key(candidate: Any) -> str:
        return str(
            _get(candidate, "canonical_id", None)
            or _get(candidate, "node_id", None)
            or _get(candidate, "name", None)
            or "desconocido"
        )

    def _assessment_for(self, gate_result: Any, candidate: Any) -> Any:
        assessments = _get(gate_result, "assessments")
        if isinstance(assessments, dict):
            return assessments.get(self._gate_key(candidate))
        return None

    def _decision_for(self, gate_result: Any, candidate: Any) -> Any:
        decisions = _get(gate_result, "decisions")
        if isinstance(decisions, dict):
            return decisions.get(self._gate_key(candidate))
        return None

    def _stage_transform_and_verify(
        self,
        app_info: Dict[str, Any],
        gate_result: Any,
        transformer: Any,
        work_space: Any,
        window: WindowInfo,
        display: DisplayInfo,
        snapshot: Any,
        ctx: _RunContext,
        report: CalibrationReport,
    ) -> List[Any]:
        from src.core.ui_element_model import ElementClassification
        from src.hands.calibration.calibration_profile_storage import CalibratedControlRecord, CalibrationState
        from src.hands.calibration.coordinate_spaces import CoordinateSpace, SpaceBox, compute_safe_point
        from src.hands.detection.calibration_quality_gate import decide_actionability, verify_before_action

        adapter = self.adapter
        desktop_space = CoordinateSpace[str(adapter.desktop_space)]
        accepted = list(_get(gate_result, "accepted", []) or [])
        detected_only = list(_get(gate_result, "detected_not_actionable", []) or [])
        accepted_ids = {id(c) for c in accepted}

        # Puntero inicial para restaurarlo al terminar.
        try:
            pos = adapter.get_pointer_position()
            if pos.ok and pos.value is not None:
                ctx.initial_pointer = (float(pos.value.x), float(pos.value.y))
        except Exception as exc:
            logger.debug("[CALIBRATION-PIPELINE] posicion inicial del puntero no disponible: %s", exc)

        transformed: List[Tuple[Any, Any, Any, Any]] = []
        for cand in accepted + detected_only:
            bbox = _get(cand, "bbox")
            try:
                work_box = SpaceBox(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]), work_space)
                desktop_box = transformer.transform_box(work_box, desktop_space)
                client_box = transformer.transform_box(work_box, CoordinateSpace["WINDOW_CLIENT"])
                norm_box = transformer.transform_box(work_box, CoordinateSpace["CLIENT_NORMALIZED"])
            except Exception as exc:
                report.elements.append(ElementReport(
                    control_id=self._control_id(cand), name=str(_get(cand, "name", "") or ""),
                    identity=self._identity(cand), validity="BLOQUEADO",
                    failure_reason="transformacion de coordenadas no verificable: %s" % exc,
                ))
                continue
            transformed.append((cand, work_box, desktop_box, (client_box, norm_box)))

        records: List[Any] = []
        checks_done = 0
        pointer_ok_count = 0
        all_desktop_boxes = [t[2] for t in transformed]
        detector_versions = {
            str(k): str(_get(v, "version", "") or "")
            for k, v in (report.metrics.get("detectors") or {}).items()
        }
        unique_ids = self._unique_control_ids(transformed)
        for index, (cand, work_box, desktop_box, (client_box, norm_box)) in enumerate(transformed):
            control_id = unique_ids[index]
            sources = [ev.source for ev in (_get(cand, "sources", []) or [])]
            assessment = self._assessment_for(gate_result, cand)
            decision = self._decision_for(gate_result, cand)
            if decision is None and assessment is not None:
                try:
                    decision = decide_actionability(cand, assessment)
                except Exception as exc:
                    logger.debug("[CALIBRATION-PIPELINE] decide_actionability fallo para %s: %s", control_id, exc)
            is_accepted = id(cand) in accepted_ids
            classification = _get(cand, "classification")
            accessibility_actionable = (
                is_accepted
                and "uia" in sources
                and classification == ElementClassification.UIA_ACTIONABLE
                and bool(_get(decision, "actionable", True))
            )

            reasons: List[str] = []
            pointer_result = None
            neighbors = [b for b in all_desktop_boxes if b is not desktop_box]
            safe_point = None
            try:
                safe_point = compute_safe_point(desktop_box, None, neighbors)
            except Exception as exc:
                reasons.append("punto seguro no calculable: %s" % exc)
            if safe_point is None and not reasons:
                reasons.append("sin punto seguro dentro del control")

            if not is_accepted:
                # Detectado sin accion demostrada: definicion logica (CANDIDATO),
                # sin verificar puntero ni habilitar acciones.
                safe_point_check = False
            else:
                safe_point_check = True
            if safe_point is not None and safe_point_check and checks_done < self.max_pointer_checks:
                # Entre la deteccion y aqui pasan etapas lentas (Qwen3-VL) en
                # las que otra ventana (consola, IDE) puede tomar el primer
                # plano. Antes de mover el puntero la ventana de prueba debe
                # tener el foco (regla de entrada sobre la ventana verificada):
                # si lo perdio se reactiva UNA vez y se deja constancia de que
                # ventana lo tenia; despues `verify_before_action` sigue
                # comprobando foco, geometria, monitor e identidad, de modo que
                # un cambio real (ventana movida, escala, PID) sigue bloqueando.
                if not adapter.is_foreground(int(window.window_id)):
                    fg_res = adapter.get_foreground_window()
                    fg_info = fg_res.value if (fg_res.ok and fg_res.value is not None) else None
                    quien = (
                        "%s (pid %s)" % (fg_info.app_identity or fg_info.title or "?", fg_info.pid)
                        if fg_info is not None else "desconocida"
                    )
                    report.warnings.append(
                        "la ventana de prueba perdio el foco antes de verificar el puntero; "
                        "lo tenia: %s; se reactiva" % quien
                    )
                    focus_log = report.metrics.setdefault("focus_restored", [])
                    focus_log.append({
                        "stage": STAGE_POINTER,
                        "foreground_app": fg_info.app_identity if fg_info is not None else None,
                        "foreground_pid": fg_info.pid if fg_info is not None else None,
                    })
                    res_act = adapter.activate_window(int(window.window_id))
                    if not res_act.ok:
                        raise _StageFailure(
                            STAGE_POINTER,
                            "no se pudo reactivar la ventana antes de verificar el puntero "
                            "(foco en %s): %s" % (quien, res_act.error),
                        )
                    if not adapter.is_foreground(int(window.window_id)):
                        raise _StageFailure(
                            STAGE_POINTER,
                            "la ventana de prueba no recupero el primer plano (foco en %s)" % quien,
                        )
                drift = verify_before_action(snapshot, adapter)
                if _get(drift, "action", "proceed") != "proceed":
                    raise _StageFailure(
                        STAGE_POINTER,
                        "cambio entre deteccion y accion: %s" % ", ".join(_get(drift, "changes", []) or []),
                        action=_get(drift, "action"),
                    )
                try:
                    input_point = transformer.to_input_point(safe_point)
                    pointer_result = self.pointer_verifier.move_and_verify(
                        input_point,
                        int(window.window_id),
                        expected_pid=int(window.pid),
                        expected_box=desktop_box,
                    )
                    ctx.pointer_moved = True
                except Exception as exc:
                    reasons.append("verificacion del puntero fallo: %s" % exc)
                checks_done += 1
                if pointer_result is not None and not _get(pointer_result, "ok", False):
                    reasons.append(str(_get(pointer_result, "reason", "") or "puntero fuera de tolerancia"))
            elif safe_point is not None and safe_point_check:
                reasons.append("verificacion del puntero pendiente (limite de comprobaciones alcanzado)")

            pointer_verified = bool(pointer_result is not None and _get(pointer_result, "ok", False))
            if pointer_verified:
                pointer_ok_count += 1
            geometric_state = CalibrationState.VALIDADO if pointer_verified else CalibrationState.DETECTADO
            semantic_state = (
                CalibrationState.VALIDADO
                if ("uia" in sources or len(set(sources)) >= 2)
                else CalibrationState.CANDIDATO
            )
            action_state = CalibrationState.VALIDADO if accessibility_actionable else CalibrationState.CANDIDATO
            interaction_method = INTERACTION_ACCESSIBILITY if accessibility_actionable else INTERACTION_NONE
            if not accessibility_actionable:
                reasons.append("sin accion demostrada: candidato visual o control no accionable")

            safe_norm = None
            safe_input = None
            if safe_point is not None:
                try:
                    norm_point = transformer.transform_point(safe_point, CoordinateSpace["CLIENT_NORMALIZED"])
                    safe_norm = (float(norm_point.x), float(norm_point.y))
                    input_point = transformer.to_input_point(safe_point)
                    safe_input = (float(input_point.x), float(input_point.y))
                except Exception as exc:
                    reasons.append("punto seguro sin normalizar: %s" % exc)

            confidences = {"detection": float(_get(cand, "merged_confidence", 0.0) or 0.0)}
            dims = _get(assessment, "dimensions", {}) or {}
            if isinstance(dims, dict):
                for name, dim in dims.items():
                    value = _get(dim, "value")
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        confidences[str(name)] = float(value)
            original_box = None
            for ev in _get(cand, "sources", []) or []:
                if getattr(ev, "bbox", None):
                    original_box = tuple(int(v) for v in ev.bbox)
                    break

            record = CalibratedControlRecord(
                control_id=control_id,
                app_id=app_info["app_key"],
                name=str(_get(cand, "name", "") or ""),
                control_type=str(_get(cand, "type", "") or ""),
                semantic_state=semantic_state,
                geometric_state=geometric_state,
                action_state=action_state,
                client_box_normalized=(
                    float(norm_box.left), float(norm_box.top), float(norm_box.right), float(norm_box.bottom)
                ),
                client_box_px=(
                    int(round(client_box.left)), int(round(client_box.top)),
                    int(round(client_box.right)), int(round(client_box.bottom)),
                ),
                safe_point_normalized=safe_norm,
                interaction_method=interaction_method,
                provenance=sources,
                detector_versions={k: v for k, v in detector_versions.items() if any(s.startswith(k[:4]) for s in sources)},
                original_box=original_box,
                refined_box=tuple(int(round(v)) for v in (work_box.left, work_box.top, work_box.right, work_box.bottom)),
                confidences=confidences,
                reasons=list(reasons),
                calibrated_at=_now_iso(),
            )
            records.append(record)

            precision: Dict[str, Any] = {}
            if pointer_result is not None:
                precision = {
                    "error_px": _get(pointer_result, "error_px"),
                    "error_ratio": _get(pointer_result, "error_ratio"),
                    "window_ok": _get(pointer_result, "window_ok"),
                    "element_ok": _get(pointer_result, "element_ok"),
                }
            validity = "VALIDADO" if pointer_verified else "DETECTADO"
            report.elements.append(ElementReport(
                control_id=control_id,
                name=record.name,
                sources=sources,
                identity=self._identity(cand),
                control_type=record.control_type,
                interaction_capability=str(_to_plain(classification) or ""),
                coordinate_space=getattr(desktop_space, "name", str(desktop_space)),
                display_id=display.display_id,
                scale_factor=display.scale_factor,
                precision=precision,
                allowed_action=interaction_method if pointer_verified else INTERACTION_NONE,
                validity=validity,
                failure_reason="; ".join(reasons),
            ))
            if pointer_verified and safe_input is not None:
                report.legacy_elements.append({
                    "name": record.name,
                    "type": record.control_type,
                    "center": [int(round(safe_input[0])), int(round(safe_input[1]))],
                    "bbox": [int(round(v)) for v in (desktop_box.left, desktop_box.top, desktop_box.right, desktop_box.bottom)],
                    "confidence": confidences["detection"],
                    "control_id": control_id,
                    "interaction_method": interaction_method,
                    "action_state": _to_plain(action_state),
                    "coordinate_space": getattr(desktop_space, "name", str(desktop_space)),
                    "display_id": display.display_id,
                })
        report.metrics["pointer_checks"] = checks_done
        report.metrics["pointer_verified"] = pointer_ok_count
        report.metrics["actionable"] = sum(
            1 for r in records if _to_plain(r.action_state) == _to_plain(CalibrationState.VALIDADO)
        )
        return records

    # ------------------------------------------------------------------
    # Persistencia y exploracion
    # ------------------------------------------------------------------

    def _stage_persist(
        self,
        app_info: Dict[str, Any],
        records: List[Any],
        window: WindowInfo,
        display: DisplayInfo,
        topology: Any,
        report: CalibrationReport,
    ) -> None:
        if not records:
            raise _StageFailure(STAGE_PERSISTENCE, "no hay controles que persistir")
        from src.hands.calibration.calibration_profile_storage import CalibrationProfile, CalibrationState
        from src.hands.calibration.calibration_validity import EnvironmentFingerprint, build_absolute_cache

        try:
            env = EnvironmentFingerprint.capture(
                self.adapter,
                int(window.window_id),
                machine_id=getattr(self.store, "machine_id", None),
                topology=topology,
            )
        except Exception as exc:
            raise _StageFailure(STAGE_PERSISTENCE, "no se pudo capturar la huella del entorno: %s" % exc)
        client = window.client_bounds or window.frame_bounds or window.bounds
        client_size = (int(round(client.width)), int(round(client.height))) if client is not None else (0, 0)
        any_validated = any(
            _to_plain(r.geometric_state) == _to_plain(CalibrationState.VALIDADO) for r in records
        )
        now = _now_iso()
        profile = CalibrationProfile(
            profile_id=uuid.uuid4().hex,
            machine_id=str(_get(env, "machine_id", "") or getattr(self.store, "machine_id", "") or ""),
            app_id=app_info["app_key"],
            topology_fingerprint=str(getattr(topology, "fingerprint", "") or ""),
            window_fingerprint=str(env.window_fingerprint()),
            display_id=display.display_id,
            # Las de la ventana, que son las que compara la vigencia: una aplicacion que no
            # se adapta a la escala del monitor tiene otras y su perfil nacia caducado.
            scale_factor=float(display.scale_factor if env.scale_factor is None else env.scale_factor),
            dpi=int(display.dpi if env.dpi is None else env.dpi),
            display_pixel_size=(int(display.pixel_width), int(display.pixel_height)),
            orientation=display.orientation,
            window_state="maximized" if window.is_maximized else "normal",
            client_size=client_size,
            platform=report.platform,
            status=CalibrationState.VALIDADO if any_validated else CalibrationState.NO_VERIFICADO,
            created_at=now,
            updated_at=now,
            controls=records,
        )
        try:
            # Cache absoluta invalidable (puntos/cajas en el espacio del escritorio)
            # recalculada desde la geometria relativa del area cliente.
            profile.absolute_cache = build_absolute_cache(profile, window, env)
        except Exception as exc:
            report.warnings.append("cache absoluta no calculada: %s" % exc)
        try:
            report.profile_id = self.store.save_profile(profile)
        except Exception as exc:
            raise _StageFailure(STAGE_PERSISTENCE, "no se pudo guardar el perfil de calibracion: %s" % exc)
        report.metrics["profile_status"] = _to_plain(profile.status)

    def _reset_owned_app(self, app_info: Dict[str, Any], ctx: Any, display: Any, topology: Any) -> Any:
        """Callable de reinicio para la exploracion: SOLO para la app abierta
        por JARVIS. Cierra su ventana, la vuelve a abrir por el lanzador y la
        prepara igual (monitor, maximizada, primer plano)."""

        def _reset() -> Optional[Tuple[int, int]]:
            adapter = self.adapter
            current = ctx.window
            if current is not None:
                adapter.close_window(int(current.window_id))
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    res = adapter.get_window(int(current.window_id))
                    if not res.ok or res.value is None or not res.value.is_visible:
                        ctx.window = None
                        break
                    self._wait_event.wait(0.2)
                self._quit_own_app(app_info["name"])
            outcome = self.launcher.open(app_info["name"], timeout=self.launch_timeout)
            window = _get(outcome, "window")
            if not _get(outcome, "success", False) or window is None or _get(outcome, "reused_existing", False):
                # Una ventana reutilizada es del usuario (la abrio mientras tanto): ni se prepara ni se cierra.
                return None
            ctx.window = window
            prepared = self._stage_prepare_window(adapter, window, display, topology)
            ctx.window = prepared
            # Como al abrirla la primera vez: una empaquetada ensena antes una pantalla de carga.
            self._wait_hosted_content(adapter, prepared, CalibrationReport(app_info["app_key"], app_info["name"]))
            return int(prepared.window_id), int(prepared.pid)

        return _reset

    def _quit_own_app(self, name: str) -> None:
        """Sale del programa que abrio JARVIS si no le quedan ventanas (en macOS seguiria en el Dock)."""
        quit_own = getattr(self.launcher, "quit_own", None)
        if callable(quit_own):
            quit_own(name)

    def _exploration_policy(self, level: str, in_user_browser: bool) -> Any:
        """Politica de seguridad de la exploracion para el nivel pedido."""
        from src.hands.calibration.ui_exploration import DEFAULT_NAVIGATION_CONTAINERS, ExplorationSafetyPolicy

        if self.explorer_policy is not None:
            return self.explorer_policy
        containers = self.navigation_containers
        policy = ExplorationSafetyPolicy.for_level(
            level, navigation_containers=DEFAULT_NAVIGATION_CONTAINERS if containers is None else containers)
        # Las pestanas del navegador del usuario son suyas.
        policy.allow_tabs = not in_user_browser
        return policy

    def _stage_exploration(
        self,
        app_info: Dict[str, Any],
        window: WindowInfo,
        depth: str,
        branch_ref: Any,
        access_ok: bool,
        report: CalibrationReport,
        ctx: Any = None,
        display: Any = None,
        topology: Any = None,
    ) -> None:
        """Exploracion en profundidad con clics verificados y mapa JSON.

        Pestanas, menus y elementos de navegacion se pulsan con el raton en el
        punto de su caja verificado antes del clic; cada transicion guarda la
        evidencia. Si la app la abrio JARVIS, las transiciones sin vuelta se
        resuelven reiniciandola. El mapa (estados con profundidad, elementos
        con coordenadas y transiciones) se guarda en
        ``data/ui_maps/<machine_id>/<app>.json`` y, en profundidad completa,
        se reproduce cada camino desde la raiz con las coordenadas guardadas.
        """
        from src.hands.calibration.ui_exploration import (
            INTERACTION_CLICK,
            LEVEL_BROAD,
            DeepUIExplorer,
            persist_state_map_logically,
        )

        level = report.metrics["exploration_level"]
        visual = self._explores_visually(access_ok, report)
        if visual and access_ok and level != LEVEL_BROAD and report.validated_elements():
            # Tiene pocos controles, pero los dice: sus menus se exploran sin mirar la captura.
            visual = False
        reason = self._exploration_blocked(access_ok, visual, report)
        if reason:
            report.exploration = {"aborted": True, "abort_reason": reason}
            report.warnings.append("exploracion omitida: %s" % reason)
            return
        adapter, budget = self._exploration_means(visual, app_info, window, ctx, report)
        target_ref = None
        if depth == DEPTH_BRANCH:
            target_ref = dict(branch_ref) if isinstance(branch_ref, dict) else {"name": str(branch_ref)}
        owned = bool(getattr(ctx, "owned", False))
        reset = self._reset_owned_app(app_info, ctx, display, topology) if (owned and ctx is not None) else None
        explorer = DeepUIExplorer(
            adapter=adapter,
            policy=self._exploration_policy(level, not owned and self._is_browser(app_info["name"])),
            budget=budget,
            store=self._store,
            app_id=app_info["app_key"],
            interaction=INTERACTION_CLICK,
            reset_root=reset,
        )
        # ``cancel()`` detiene la exploracion por este explorador.
        self._active_explorer = explorer
        try:
            result = explorer.explore(
                int(window.window_id),
                int(window.pid),
                mode="full" if depth == DEPTH_DEEP else "branch",
                target_ref=target_ref,
            )
        except Exception as exc:
            report.exploration = {"aborted": True, "abort_reason": str(exc)}
            report.warnings.append("exploracion fallida: %s" % exc)
            return
        finally:
            self._active_explorer = None
        report.exploration = result.to_dict()
        report.exploration["visual"] = visual
        if result.aborted:
            report.warnings.append("exploracion detenida: %s" % result.abort_reason)
        kept = False
        try:
            kept = self._save_ui_map(app_info, result, explorer, ctx, display, depth, report)
        except Exception as exc:
            report.warnings.append("mapa de navegacion no guardado: %s" % exc)
        if result.state_map.states and not kept:
            saved, reason = persist_state_map_logically(app_info["app_key"], result.state_map)
            report.exploration["catalog_saved"] = saved
            if not saved:
                report.warnings.append("mapa de estados no guardado en el catalogo: %s" % reason)

    def _calibrate_by_visual_exploration(
        self, app_info: Dict[str, Any], window: WindowInfo, depth: str, branch_ref: Any, access_ok: bool,
        report: CalibrationReport, ctx: _RunContext, display: DisplayInfo, topology: Any,
    ) -> None:
        """Aplicacion sin controles accesibles: el resultado es su mapa de navegacion.

        Una caja vista en la captura no demuestra que se pueda pulsar, asi que no
        hay perfil de controles. Lo que la demuestra es un clic de la exploracion
        con un cambio visible.
        """
        started = time.monotonic()
        self._stage_exploration(
            app_info, window, depth, branch_ref, access_ok, report, ctx=ctx, display=display, topology=topology)
        self._timed(report, STAGE_EXPLORATION, started)
        exploration = report.exploration or {}
        transitions = (exploration.get("state_map") or {}).get("transitions") or []
        if not any(transition["evidence"].get("changed") for transition in transitions):
            raise _StageFailure(
                STAGE_EXPLORATION,
                exploration.get("abort_reason") or exploration.get("budget_exhausted")
                or "ningun clic produjo un cambio visible")
        report.success = True
        report.warnings.append("sin controles accesibles: hay mapa de navegacion, no perfil de controles")

    def _explores_visually(self, access_ok: bool, report: CalibrationReport) -> bool:
        """True si la accesibilidad no da controles bastantes y se puede mirar la captura."""
        detection = report.metrics.get("visual_detection") or {}
        poor_tree = int(detection.get("accessible_actionable", 0) or 0) < self.min_accessible_controls
        return self.visual_detectors != "never" and "capture" in report.metrics and (not access_ok or poor_tree)

    @staticmethod
    def _exploration_blocked(access_ok: bool, visual: bool, report: CalibrationReport) -> str:
        """Motivo por el que no se puede explorar, o cadena vacia."""
        from src.hands.calibration.ui_exploration import LEVEL_BROAD

        if not visual:
            return "" if access_ok else "la exploracion requiere accesibilidad"
        if report.metrics["exploration_level"] != LEVEL_BROAD:
            return (
                "sus controles solo se ven en la captura: hay que pedir la exploracion %s "
                "(\"calibra %s a fondo en modo amplio\")" % (LEVEL_BROAD, report.app_name)
            )
        return ""

    def _exploration_means(
        self, visual: bool, app_info: Dict[str, Any], window: WindowInfo, ctx: _RunContext, report: CalibrationReport
    ) -> Tuple[Any, Any]:
        """Adaptador y presupuesto de la exploracion; ``visual``: por la captura (3.8.6.16.3)."""
        if not visual:
            return self.adapter, self.explorer_budget
        from src.core.ui_element_model import ElementClassification
        from src.hands.calibration.ui_exploration import ExplorationBudget
        from src.hands.calibration.visual_exploration import CLICKABLE_TYPES, VisualControl, VisualTreeAdapter

        clickable = (ElementClassification.VISUAL_INTERACTABLE_CANDIDATE, ElementClassification.UIA_ACTIONABLE)

        def detect(capture: Any) -> List[Any]:
            image_path = self._save_temp_png(capture, ctx)
            if image_path is None:
                return []
            # Informe aparte: las metricas de la calibracion no se pisan.
            notes = CalibrationReport(app_id=report.app_id, app_name=report.app_name)
            found, _ = self._visual_candidates(app_info["name"], capture, image_path, window, notes)
            report.warnings.extend(w for w in notes.warnings if w not in report.warnings)
            candidates = [candidate for batch in found.values() for candidate in batch]
            fused = self.fusion.fuse(
                candidates, image_path=image_path, window_handle=int(window.window_id),
                process_id=int(window.pid), screen=0,
            )
            return [
                VisualControl(c.name, (int(c.bbox[0]), int(c.bbox[1]), int(c.bbox[2]), int(c.bbox[3])), c.type)
                for c in fused.candidates if (c.classification in clickable or c.type in CLICKABLE_TYPES) and c.bbox
            ]

        # El estado se reconoce por la imagen: vale o no vale, sin parecidos.
        budget = dataclasses.replace(
            self.explorer_budget or ExplorationBudget(max_seconds=VISUAL_EXPLORATION_SECONDS), return_similarity=1.0)
        return VisualTreeAdapter(self.adapter, detect), budget

    def _save_ui_map(
        self, app_info: Dict[str, Any], result: Any, explorer: Any, ctx: Any, display: Any, depth: str,
        report: CalibrationReport,
    ) -> bool:
        """Guarda el mapa; True si se queda el que habia, con lo nuevo, porque este esta a medias."""
        from src.hands.calibration.ui_map_validity import assess_map_validity
        from src.hands.calibration.ui_navigation_map import (
            UINavigator,
            build_navigation_map,
            load_navigation_map,
            merge_navigation_map,
            save_navigation_map,
            verify_all_paths,
        )

        machine_id = str(getattr(self.store, "machine_id", "") or "")
        if not machine_id:
            from src.hands.inventory.system_inventory import generate_machine_id

            machine_id = generate_machine_id()
        current = getattr(ctx, "window", None) if ctx is not None else None
        version = str(getattr(ctx, "app_version", "") or "")
        data = build_navigation_map(
            result, app_info["app_key"], machine_id, window=current, display=display, app_version=version,
            extra={"visual": True} if report.exploration["visual"] else None,
        )
        if not data["states"]:
            return False  # no llego a ver la aplicacion: un mapa vacio pasaria por uno bueno
        partial = result.aborted or depth != DEPTH_DEEP or self._cancel_event.is_set()
        previous = load_navigation_map(app_info["app_key"], machine_id) if partial else None
        if (
            previous is not None
            and len(previous.get("states") or {}) > len(data["states"])
            and not assess_map_validity(previous, current, display, version).needs_exploration
        ):
            added = merge_navigation_map(previous, data)
            if added:
                save_navigation_map(previous)
            report.warnings.append(
                "esta exploracion no ha visto la aplicacion entera: se conserva el mapa anterior, mas completo "
                "(%d pantallas nuevas anadidas)" % added)
            report.exploration["ui_map_states"] = len(previous["states"])
            return True
        if (
            depth == DEPTH_DEEP
            and not result.aborted
            and explorer.reset_root is not None
            and current is not None
            and len(data["states"]) > 1
        ):
            # Prueba del mapa: cada camino desde la raiz con coordenadas guardadas.
            navigator = UINavigator(explorer, data, int(current.window_id), int(current.pid))
            deadline = time.monotonic() + PATH_VERIFICATION_SECONDS
            verification = verify_all_paths(
                navigator, keep_going=lambda: time.monotonic() < deadline and not self._cancel_event.is_set())
            report.exploration["path_verification"] = {
                "ok": verification["ok"], "failed": verification["failed"], "pending": verification["pending"],
            }
            if verification["failed"]:
                report.warnings.append(
                    "%d caminos del mapa no se pudieron reproducir con las coordenadas guardadas"
                    % verification["failed"]
                )
        path = save_navigation_map(data)
        report.exploration["ui_map_path"] = str(path)
        report.exploration["ui_map_states"] = len(data["states"])
        return False

    # ------------------------------------------------------------------
    # Navegadores y limpieza
    # ------------------------------------------------------------------

    @staticmethod
    def _is_browser(name: str) -> bool:
        # Por palabras: "edge" tambien esta dentro de "knowledge".
        return not set(_app_key(name).split("_")).isdisjoint(BROWSER_KEYS)

    @staticmethod
    def _window_title(adapter: Any, window: WindowInfo) -> str:
        current = adapter.get_window(int(window.window_id))
        return str(current.value.title or "") if current.ok and current.value is not None else ""

    def _title_changed(self, adapter: Any, window: WindowInfo, before: str, timeout: float = 2.0) -> bool:
        """True en cuanto el titulo de la ventana deja de ser ``before``."""
        deadline = time.monotonic() + timeout
        while self._window_title(adapter, window) == before:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)
        return True

    @staticmethod
    def _open_temporary_tab(adapter: Any, window: WindowInfo) -> bool:
        """Pestana temporal en un navegador del usuario (nunca toca sus pestanas)."""
        if not adapter.is_foreground(int(window.window_id)):
            return False
        res = adapter.press_keys(["primary_modifier", "t"])
        return bool(res.ok)

    def _cleanup(self, ctx: _RunContext, report: CalibrationReport) -> None:
        adapter = self._adapter
        for path in ctx.temp_files:
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except Exception as exc:
                logger.warning("[CALIBRATION-PIPELINE] no se pudo borrar la captura temporal: %s", exc)
        if adapter is None:
            return
        if ctx.pointer_moved and ctx.initial_pointer is not None:
            try:
                adapter.move_pointer(ctx.initial_pointer[0], ctx.initial_pointer[1])
            except Exception as exc:
                report.warnings.append("no se pudo restaurar el puntero: %s" % exc)
        self._release_window(adapter, ctx, report)
        self._return_foreground(adapter, ctx, report)

    def _return_foreground(self, adapter: Any, ctx: _RunContext, report: CalibrationReport) -> None:
        """Devuelve el primer plano a la ventana que el usuario tenia delante (12.6.5).

        Solo si era otra ventana y sigue existiendo; si no se puede, queda un
        aviso y la calibracion no cambia de resultado.
        """
        previous = ctx.previous_foreground
        calibrated = ctx.window
        if previous is None or (calibrated is not None and int(previous.window_id) == int(calibrated.window_id)):
            return
        try:
            current = adapter.get_window(int(previous.window_id))
            if not current.ok or current.value is None:
                report.warnings.append("la ventana que estaba en primer plano ya no existe")
                return
            result = adapter.activate_window(int(previous.window_id))
            if not result.ok:
                report.warnings.append("no se pudo devolver el primer plano a la ventana anterior: %s" % result.error)
        except Exception as exc:
            report.warnings.append("error devolviendo el primer plano a la ventana anterior: %s" % exc)

    def _release_window(self, adapter: Any, ctx: _RunContext, report: CalibrationReport) -> None:
        """Cierra la ventana que abrio JARVIS o deja la del usuario como estaba."""
        window = ctx.window
        if window is None:
            return
        wid = int(window.window_id)
        if ctx.browser_tab_open:
            try:
                title = self._window_title(adapter, window)
                if not adapter.is_foreground(wid):
                    report.warnings.append("la pestana temporal no se cerro: la ventana no estaba en primer plano")
                elif title == ctx.user_tab_title or not _is_blank_tab(title):
                    report.warnings.append(
                        "la pestana temporal no se cerro: delante no estaba ella, sino una pestana del usuario u otra pagina")
                else:
                    adapter.press_keys(["primary_modifier", "w"])
            except Exception as exc:
                report.warnings.append("error cerrando la pestana temporal: %s" % exc)
        if ctx.owned:
            try:
                res = adapter.close_window(wid)
                if res.ok:
                    self._quit_own_app(report.app_name)
                else:
                    report.warnings.append("no se pudo cerrar la ventana abierta por JARVIS: %s" % res.error)
            except Exception as exc:
                report.warnings.append("error cerrando la ventana abierta por JARVIS: %s" % exc)
            return
        original = ctx.original_window
        if original is None:
            return
        try:
            if ctx.original_display_id:
                current = adapter.get_window(wid)
                if current.ok and current.value is not None and current.value.display_id != ctx.original_display_id:
                    adapter.move_window_to_display(wid, ctx.original_display_id)
            if original.is_maximized:
                adapter.maximize_window(wid)
            else:
                adapter.restore_window(wid)
                # Minimizada, Windows da como posicion (-32000, -32000): quedaria fuera de la pantalla.
                if original.bounds is not None and not original.is_minimized:
                    adapter.set_window_bounds(wid, original.bounds)
            if original.is_minimized:
                report.warnings.append(
                    "la ventana del usuario estaba minimizada; el contrato no expone minimizar y queda restaurada"
                )
        except Exception as exc:
            report.warnings.append("no se pudo restaurar el estado original de la ventana: %s" % exc)

    # ------------------------------------------------------------------
    # Utilidades
    # ------------------------------------------------------------------

    @staticmethod
    def _window_summary(window: WindowInfo) -> Dict[str, Any]:
        # Sin titulo: puede contener nombres de documentos del usuario.
        return {
            "window_id": int(window.window_id),
            "pid": int(window.pid),
            "app_identity": window.app_identity,
            "bounds": window.bounds.to_dict() if window.bounds else None,
            "client_bounds": window.client_bounds.to_dict() if window.client_bounds else None,
            "is_maximized": window.is_maximized,
            "is_foreground": window.is_foreground,
            "display_id": window.display_id,
            "scale_factor": window.scale_factor,
            "dpi": window.dpi,
        }

    @staticmethod
    def _redact(value: Any) -> Any:
        try:
            from src.core.operation_errors import redact_evidence

            return redact_evidence(value)
        except Exception as exc:
            logger.debug("[CALIBRATION-PIPELINE] redact_evidence no disponible: %s", exc)
            # Sin redactor no se publica evidencia que pueda contener rutas.
            return {"redacted": True}


# ============================================================================
# DELEGACION UNICA PARA CALIBRADORES HEREDADOS
# ============================================================================


def delegate_legacy_calibration(
    application_name: str,
    screen_number: Optional[int] = None,
    manager: Any = None,
) -> Dict[str, Any]:
    """Delega UNA sola vez en ``CalibrationManager.calibrate_application`` y
    devuelve un diccionario honesto (``success`` = resultado real).

    La usan los calibradores heredados (Edge, Firefox, ``apps/windows``) para no
    repetir calibraciones ni informar exito cuando la calibracion falla.
    """
    name = str(application_name or "").strip()
    if not name:
        return {"success": False, "application": "", "error": "nombre de aplicacion vacio"}
    try:
        if manager is None:
            from src.hands.calibration.calibration_manager import get_calibration_manager

            manager = get_calibration_manager()
        result = manager.calibrate_application(name, screen_number)
    except Exception as exc:
        logger.warning("[CALIBRATION-PIPELINE] calibracion heredada de %s fallo: %s", name, exc)
        return {"success": False, "application": name, "error": str(exc)}
    data = result.to_dict() if hasattr(result, "to_dict") else (dict(result) if isinstance(result, dict) else {})
    calibration_data = data.get("calibration_data") if isinstance(data.get("calibration_data"), dict) else {}
    elements = calibration_data.get("elements", []) if isinstance(calibration_data, dict) else []
    return {
        "success": bool(data.get("success", False)),
        "application": name,
        "monitor": int(data.get("screen_number", 0) or 0),
        "total_elements": int(data.get("elements_count", 0) or 0),
        "elements": list(elements) if isinstance(elements, list) else [],
        "error": data.get("error"),
        "calibration_data": calibration_data,
    }


__all__ = [
    "ElementReport",
    "CalibrationReport",
    "UICalibrationPipeline",
    "delegate_legacy_calibration",
    "INTERACTION_ACCESSIBILITY",
    "INTERACTION_POINTER",
    "INTERACTION_NONE",
    "DEPTH_SURFACE",
    "DEPTH_DEEP",
    "DEPTH_BRANCH",
    "POLICY_PRODUCT",
    "POLICY_TEST",
]
