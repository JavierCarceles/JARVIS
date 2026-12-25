"""
Planificador principal de JARVIS.

Responsabilidades:
- Recibir Goal, estado actual y nodos disponibles.
- Construir/usar el StateGraph para obtener rutas.
- Mantener compatibilidad con HTN, conocimiento de aplicaciones,
  optimizacion, aprendizaje y CoordinateManager.
- Devolver un PlanningResult estructurado.

La planificacion no ejecuta acciones fisicas. La ejecucion, cuando se solicita
explicitamente por compatibilidad, se delega a un executor externo.
"""

from __future__ import annotations

import copy
import inspect
import math
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.hands.planner.node import (
    Goal,
    Node,
    NodeType,
    _serialize_value,
    application_state_key,
    apply_declared_effects,
    constraint_values,
    validate_goal,
)
from src.hands.planner.preconditions_effects_types import (
    as_condition,
    evaluate_condition,
    unmet_conditions,
)
from src.hands.planner.graph import (
    GraphBuilder,
    SearchStrategy,
    StateGraph,
)
from src.hands.planner.heuristic import Heuristic, HeuristicType
from src.hands.planner.application_integration import (
    get_application_knowledge_integrator,
)
from src.hands.calibration.coordinate_manager import get_coordinate_manager
from src.core.log import get_logger

logger = get_logger(__name__)

MAX_PLANNING_HISTORY = 200

# Accion registrada que calibra la interfaz de una aplicacion.
CALIBRATION_ACTION = "calibrate_application_ui"


class PlannerStatus(Enum):
    IDLE = "idle"
    PLANNING = "planning"
    EXECUTING = "executing"
    COMPLETED = "completed"
    FAILED = "failed"
    REPLANNING = "replanning"


class PlanQuality(Enum):
    OPTIMAL = "optimal"
    SUBOPTIMAL = "suboptimal"
    MINIMAL = "minimal"
    UNCERTAIN = "uncertain"


@dataclass
class PlanningResult:
    """Resultado estructurado de una solicitud de planificacion."""

    status: PlannerStatus
    plan: List[Dict[str, Any]] = field(default_factory=list)
    plan_id: Optional[str] = None
    goal: Optional[Goal] = None
    current_state: Optional[Dict[str, Any]] = None
    execution_time: float = 0.0
    quality: PlanQuality = PlanQuality.UNCERTAIN
    alternatives: List[List[Dict[str, Any]]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.status, PlannerStatus):
            value = getattr(self.status, "value", self.status)
            try:
                self.status = PlannerStatus(str(value).lower())
            except ValueError:
                self.status = PlannerStatus.FAILED
        if not isinstance(self.quality, PlanQuality):
            value = getattr(self.quality, "value", self.quality)
            try:
                self.quality = PlanQuality(str(value).lower())
            except ValueError:
                self.quality = PlanQuality.UNCERTAIN
        if not isinstance(self.plan, list):
            self.plan = []
        if not isinstance(self.alternatives, list):
            self.alternatives = []
        if not isinstance(self.warnings, list):
            self.warnings = [str(self.warnings)] if self.warnings else []
        if not isinstance(self.metadata, dict):
            self.metadata = {}
        if not isinstance(self.current_state, dict) and self.current_state is not None:
            self.current_state = {}
        self.execution_time = _finite_nonnegative(self.execution_time, 0.0)

    def to_dict(self) -> Dict[str, Any]:
        """Resultado en tipos de JSON (funciones y objetos pasan a texto)."""
        goal_to_dict = getattr(self.goal, "to_dict", None)
        return _serialize_value({
            "status": self.status.value,
            "plan": self.plan,
            "plan_id": self.plan_id,
            "goal": goal_to_dict() if callable(goal_to_dict) else None,
            "current_state": self.current_state,
            "execution_time": self.execution_time,
            "quality": self.quality.value,
            "alternatives": self.alternatives,
            "warnings": self.warnings,
            "metadata": self.metadata,
        })


class Planner:
    """Planificador central de JARVIS; no ejecuta fisicamente sus planes."""

    def __init__(self, executor: Any = None) -> None:
        self.executor = executor
        self.available_nodes: Dict[str, Node] = {}
        self.planning_history: List[Dict[str, Any]] = []
        self.state_graph: Optional[StateGraph] = None
        self.heuristic: Optional[Heuristic] = None
        self.use_astar = False
        # Lo que se dejo fuera del ultimo grafo construido y por que.
        self.graph_diagnostics: Dict[str, Any] = {}

        try:
            self.coordinate_manager = get_coordinate_manager()
        except Exception as exc:
            logger.warning("[PLANNER] CoordinateManager no disponible: %s", exc)
            self.coordinate_manager = None
        self.optimization_manager: Optional[Any] = None
        self.learning_system: Optional[Any] = None
        try:
            self.application_integrator = get_application_knowledge_integrator()
        except Exception as exc:
            logger.warning(
                "[PLANNER] Integrador de aplicaciones no disponible: %s", exc
            )
            self.application_integrator = None
        self.htn_manager: Optional[Any] = None
        try:
            from src.hands.calibration.calibrator import get_enhanced_calibrator

            self.calibrator = get_enhanced_calibrator()
        except Exception as exc:
            logger.warning("[PLANNER] Calibrador no disponible: %s", exc)
            self.calibrator = None
        self.calibration_manager = (
            getattr(self.calibrator, "calibration_manager", None)
            if self.calibrator is not None
            else None
        )
        logger.info("[PLANNER] Planificador inicializado")

    # ==================================================================
    # APRENDIZAJE
    # ==================================================================

    def get_learning_insights(self) -> Dict[str, Any]:
        if not self.learning_system:
            return {"error": "Sistema de aprendizaje no disponible"}
        try:
            value = self.learning_system.get_system_insights()
            return value if isinstance(value, dict) else {"insights": value}
        except Exception as exc:
            logger.warning("[PLANNER] Error obteniendo insights: %s", exc)
            return {"error": str(exc)}

    def get_action_learning_insights(self, action_name: str) -> Dict[str, Any]:
        if not self.learning_system:
            return {"error": "Sistema de aprendizaje no disponible"}
        try:
            value = self.learning_system.get_action_insights(action_name)
            return value if isinstance(value, dict) else {"insights": value}
        except Exception as exc:
            logger.warning(
                "[PLANNER] Error obteniendo insights de %s: %s", action_name, exc
            )
            return {"error": str(exc)}

    def get_cost_adjustments(self) -> Dict[str, float]:
        """Lo que se ha aprendido de mas o de menos en el coste de cada ``accion|aplicacion``."""
        self._ensure_learning_system()
        if not self.learning_system:
            return {}
        try:
            raw = self.learning_system.get_cost_adjustments() or {}
            if not isinstance(raw, dict):
                return {}
            return {str(key): _finite_float(value, 0.0) for key, value in raw.items()}
        except Exception as exc:
            logger.warning("[PLANNER] Error obteniendo ajustes de coste: %s", exc)
            return {}

    def export_learning_data(self, filepath: str) -> None:
        if not self.learning_system:
            logger.info("[PLANNER] Sistema de aprendizaje no disponible para exportar")
            return
        try:
            self.learning_system.export_learning_data(filepath)
        except Exception:
            logger.exception(
                "[PLANNER] No se pudieron exportar los datos de aprendizaje"
            )
            raise

    def import_learning_data(self, filepath: str) -> None:
        if not self.learning_system:
            logger.info("[PLANNER] Sistema de aprendizaje no disponible para importar")
            return
        try:
            self.learning_system.import_learning_data(filepath)
        except Exception:
            logger.exception(
                "[PLANNER] No se pudieron importar los datos de aprendizaje"
            )
            raise

    def clear_learning_data(self) -> None:
        if not self.learning_system:
            logger.info("[PLANNER] Sistema de aprendizaje no disponible para limpiar")
            return
        self.learning_system.clear_learning_data()

    def enable_learning(self, enabled: bool = True) -> None:
        if not self.learning_system:
            logger.info("[PLANNER] Sistema de aprendizaje no disponible")
            return
        self.learning_system.enable_learning(bool(enabled))

    # ==================================================================
    # HTN (solo descomposicion/planificacion, nunca ejecucion fisica)
    # ==================================================================

    def initialize_htn_manager(self) -> None:
        if self.htn_manager is not None:
            return
        try:
            try:
                from src.hands.planner.htn_manager import HTNManager
            except ImportError:
                from src.hands.planner.htn_manager import HTNManager
            self.htn_manager = HTNManager(self)
            setter = getattr(self.htn_manager, "set_state_graph", None)
            if self.state_graph is not None and callable(setter):
                setter(self.state_graph)
            logger.info("[PLANNER] HTN Manager inicializado")
        except Exception as exc:
            logger.warning("[PLANNER] No se pudo inicializar HTN Manager: %s", exc)
            self.htn_manager = None

    def set_htn_manager(self, htn_manager: Any) -> None:
        self.htn_manager = htn_manager
        setter = getattr(htn_manager, "set_state_graph", None) if htn_manager else None
        if self.state_graph is not None and callable(setter):
            setter(self.state_graph)

    def plan_with_htn_integration(
        self,
        goal: Goal,
        current_state: Optional[Dict[str, Any]] = None,
        available_nodes: Optional[Dict[str, Node]] = None,
        max_planning_time: float = 30.0,
        use_graph_optimization: bool = True,
        htn_decomposition_threshold: int = 3,
    ) -> PlanningResult:
        started = time.perf_counter()
        state = (
            self._normalize_state(current_state)
            if current_state is not None
            else self._get_default_state()
        )
        nodes = (
            dict(available_nodes)
            if available_nodes is not None
            else self._get_available_nodes()
        )
        invalid = self._validate_goal_request(goal, max_planning_time)
        if invalid:
            return self._failure_result(invalid, goal, state, started)
        try:
            if use_graph_optimization and self.state_graph is not None:
                result = self._plan_with_graph_optimized(
                    goal, state, nodes, max_planning_time, htn_decomposition_threshold
                )
            elif self.htn_manager is not None:
                result = self._plan_with_htn_traditional(
                    goal, state, nodes, max_planning_time
                )
            else:
                result = self._create_plan(goal, state, nodes, max_planning_time)
            if result.status == PlannerStatus.COMPLETED:
                result = self._optimize_integrated_plan(result, state, goal)
            result.execution_time = time.perf_counter() - started
            result.plan_id = result.plan_id or self._new_plan_id()
            self._record_planning_history(goal, state, result, "htn_graph_integration")
            return result
        except Exception as exc:
            logger.exception("[PLANNER] Error en planificacion HTN + grafo")
            return self._failure_result(
                f"Error en planificaci\u00f3n integrada: {exc}", goal, state, started
            )

    def _plan_with_graph_optimized(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
        htn_threshold: int,
    ) -> PlanningResult:
        complexity = self._calculate_goal_complexity(goal, current_state)
        if complexity <= max(0, int(htn_threshold)):
            return self._create_plan_astar(
                goal, current_state, available_nodes, max_planning_time
            )
        return self._plan_complex_htn_graph(
            goal, current_state, available_nodes, max_planning_time
        )

    def _plan_with_htn_traditional(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> PlanningResult:
        if self.htn_manager is None:
            return self._create_plan(
                goal, current_state, available_nodes, max_planning_time
            )
        # Solo se invocan APIs de descomposicion o planificacion. Los metodos cuyo
        # nombre indica ejecucion se excluyen para mantener este modulo no ejecutor.
        for method_name in (
            "plan_goal",
            "decompose_and_plan",
            "decompose_goal",
            "build_plan",
            "plan",
        ):
            method = getattr(self.htn_manager, method_name, None)
            if not callable(method):
                continue
            try:
                raw = self._invoke_planner_method(
                    method, goal, current_state, available_nodes, max_planning_time
                )
                result = self._coerce_htn_result(raw, goal, current_state)
                if result is not None:
                    return result
            except Exception as exc:
                logger.warning("[PLANNER] HTN %s fallo: %s", method_name, exc)
        return self._create_plan(
            goal, current_state, available_nodes, max_planning_time
        )

    def _plan_complex_htn_graph(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> PlanningResult:
        if self.htn_manager is not None:
            for method_name in (
                "decompose_and_plan",
                "decompose_goal",
                "plan_goal",
                "build_plan",
                "plan",
            ):
                method = getattr(self.htn_manager, method_name, None)
                if not callable(method):
                    continue
                try:
                    raw = self._invoke_planner_method(
                        method, goal, current_state, available_nodes, max_planning_time
                    )
                    result = self._coerce_htn_result(raw, goal, current_state)
                    if result is not None and result.status == PlannerStatus.COMPLETED:
                        result.metadata["htn_graph_optimized"] = (
                            self.state_graph is not None
                        )
                        return result
                except Exception as exc:
                    logger.warning(
                        "[PLANNER] Descomposicion HTN %s fallo: %s", method_name, exc
                    )
        if self.state_graph is not None:
            result = self._create_plan_astar(
                goal, current_state, available_nodes, max_planning_time
            )
            if result.status == PlannerStatus.COMPLETED:
                result.metadata["htn_fallback"] = True
            return result
        return self._create_plan(
            goal, current_state, available_nodes, max_planning_time
        )

    @staticmethod
    def _invoke_planner_method(
        method: Any,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> Any:
        """Invoca una API HTN legacy sin repetirla si falla dentro de su cuerpo."""
        full_args = (goal, current_state, available_nodes, max_planning_time)
        try:
            signature = inspect.signature(method)
            parameters = list(signature.parameters.values())
            accepts_varargs = any(
                item.kind == inspect.Parameter.VAR_POSITIONAL for item in parameters
            )
            positional = [
                item
                for item in parameters
                if item.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
            required_count = sum(
                1 for item in positional if item.default is inspect.Parameter.empty
            )
            maximum_count = len(full_args) if accepts_varargs else len(positional)
            count = min(len(full_args), maximum_count)
            if count < required_count:
                raise TypeError(
                    f"La API HTN requiere {required_count} argumentos posicionales; solo hay {len(full_args)} disponibles"
                )
            return method(*full_args[:count])
        except (ValueError, AttributeError):
            # Algunos callables C/extension no exponen firma introspectable. Solo
            # en ese caso se usa una llamada conservadora y unica.
            return method(goal, current_state)

    def _coerce_htn_result(
        self, raw: Any, goal: Goal, current_state: Dict[str, Any]
    ) -> Optional[PlanningResult]:
        if isinstance(raw, PlanningResult):
            raw.goal = raw.goal or goal
            raw.current_state = raw.current_state or dict(current_state)
            return raw
        if isinstance(raw, dict):
            status = str(
                getattr(
                    raw.get("status", "completed"),
                    "value",
                    raw.get("status", "completed"),
                )
            ).lower()
            if status not in {"completed", "success", "successful", "planned"}:
                return None
            raw_plan = raw.get("plan", raw.get("execution_plan", []))
            plan = self._normalize_dict_plan(raw_plan)
            return PlanningResult(
                status=PlannerStatus.COMPLETED
                if plan or self._is_goal_achieved(goal, current_state)
                else PlannerStatus.FAILED,
                plan=plan,
                goal=goal,
                current_state=dict(current_state),
                quality=self._evaluate_plan_quality(plan, current_state, goal),
                warnings=list(raw.get("warnings", []) or []),
                metadata={
                    "htn_used": True,
                    **(
                        raw.get("metadata", {})
                        if isinstance(raw.get("metadata"), dict)
                        else {}
                    ),
                },
            )
        if raw is not None:
            status = self._status_value(getattr(raw, "status", "completed"))
            if status and status not in {
                "completed",
                "success",
                "successful",
                "planned",
            }:
                return None
            tasks = getattr(raw, "plan", None)
            if tasks is None:
                tasks = getattr(raw, "execution_plan", None)
            if tasks is None:
                return None
            plan = self._convert_htn_result_to_plan(raw)
            return PlanningResult(
                status=PlannerStatus.COMPLETED
                if plan or self._is_goal_achieved(goal, current_state)
                else PlannerStatus.FAILED,
                plan=plan,
                goal=goal,
                current_state=dict(current_state),
                quality=self._evaluate_plan_quality(plan, current_state, goal),
                metadata={"htn_used": True},
            )
        return None

    def _normalize_dict_plan(self, raw_plan: Any) -> List[Dict[str, Any]]:
        """Normaliza listas de nodos/diccionarios a pasos declarativos de plan."""
        normalized: List[Dict[str, Any]] = []
        for index, raw in enumerate(_as_values(raw_plan)):
            if isinstance(raw, dict):
                item = copy.deepcopy(raw)
                node_id = str(item.get("id", item.get("action", f"plan_step_{index}")))
                item["id"] = node_id
                item.setdefault("action", node_id)
                item.setdefault("name", node_id)
                item.setdefault("type", "action")
                item["cost"] = _finite_nonnegative(item.get("cost", 1.0), 1.0)
                if not isinstance(item.get("parameters"), dict):
                    item["parameters"] = {}
                item["preconditions"] = _as_values(item.get("preconditions", []))
                item["effects"] = _as_values(item.get("effects", []))
                normalized.append(item)
            elif getattr(raw, "id", None) is not None:
                if self._node_type_value(raw) in {"action", "task"}:
                    normalized.append(self._convert_node_to_execution_node(raw))
                else:
                    node_id = str(getattr(raw, "id", f"plan_step_{index}"))
                    normalized.append(
                        {
                            "id": node_id,
                            "action": node_id,
                            "name": str(getattr(raw, "name", node_id)),
                            "description": str(getattr(raw, "description", "")),
                            "type": "htn_task",
                            "cost": _finite_nonnegative(getattr(raw, "cost", 1.0), 1.0),
                            "parameters": copy.deepcopy(
                                getattr(raw, "parameters", {}) or {}
                            ),
                            "preconditions": _as_values(
                                getattr(raw, "preconditions", [])
                            ),
                            "effects": _as_values(getattr(raw, "effects", [])),
                        }
                    )
            else:
                logger.warning(
                    "[PLANNER] Se omite paso HTN no interpretable en posicion %s", index
                )
        return normalized

    def _convert_htn_result_to_plan(self, htn_result: Any) -> List[Dict[str, Any]]:
        tasks = getattr(htn_result, "execution_plan", None)
        if tasks is None:
            tasks = getattr(htn_result, "plan", [])
        plan: List[Dict[str, Any]] = []
        for index, task in enumerate(tasks or []):
            if isinstance(task, dict):
                item = dict(task)
                item.setdefault("id", str(item.get("action", f"htn_task_{index}")))
                item.setdefault("action", item["id"])
                item.setdefault("type", "htn_task")
                item.setdefault("cost", 1.0)
                item.setdefault("parameters", {})
                plan.append(item)
                continue
            cost = _finite_nonnegative(getattr(task, "cost", 1.0), 1.0)
            task_id = str(getattr(task, "id", f"htn_task_{index}"))
            plan.append(
                {
                    "id": task_id,
                    "name": str(getattr(task, "name", task_id)),
                    "action": str(getattr(task, "action", task_id) or task_id),
                    "description": str(getattr(task, "description", "")),
                    "type": "htn_task",
                    "cost": cost,
                    "parameters": dict(getattr(task, "parameters", {}) or {}),
                    "preconditions": list(getattr(task, "preconditions", []) or []),
                    "effects": list(getattr(task, "effects", []) or []),
                    "metadata": {"htn_result": True},
                }
            )
        return plan

    # ==================================================================
    # GRAPH <-> PLANNER
    # ==================================================================

    def set_state_graph(self, state_graph: StateGraph) -> None:
        if state_graph is None:
            raise ValueError("state_graph no puede ser None")
        nodes = getattr(state_graph, "nodes", None)
        if not isinstance(nodes, dict):
            raise TypeError("state_graph debe exponer un diccionario nodes")
        self.state_graph = state_graph
        self.use_astar = True
        setter = (
            getattr(self.htn_manager, "set_state_graph", None)
            if self.htn_manager
            else None
        )
        if callable(setter):
            try:
                setter(state_graph)
            except Exception:
                logger.exception(
                    "[PLANNER] No se pudo propagar el grafo al HTN manager"
                )
        logger.info("[PLANNER] Grafo de estados establecido (%s nodos)", len(nodes))

    def get_state_graph(self) -> Optional[StateGraph]:
        return self.state_graph

    def create_graph_from_nodes(self, nodes: Dict[str, Node]) -> StateGraph:
        if not isinstance(nodes, dict):
            raise TypeError("nodes debe ser un diccionario de ID a Node")
        normalized: Dict[str, Node] = {}
        for key, node in nodes.items():
            if node is None:
                continue
            node_id = getattr(node, "id", None)
            if not isinstance(node_id, str) or not node_id.strip():
                logger.warning("[PLANNER] Se ignora un nodo sin ID valido: %r", key)
                continue
            if key != node_id:
                logger.debug(
                    "[PLANNER] La clave %r se normaliza al ID %r", key, node_id
                )
            if node_id in normalized and normalized[node_id] is not node:
                logger.warning(
                    "[PLANNER] ID duplicado en grafo, se conserva el primero: %s",
                    node_id,
                )
                continue
            normalized[node_id] = node
        graph = GraphBuilder.build(
            normalized, "declared", self.heuristic, self._build_graph_edges
        )
        self.available_nodes.update(normalized)
        self.set_state_graph(graph)
        return graph

    def _build_graph_edges(self, graph: StateGraph, nodes: Dict[str, Node]) -> None:
        """Genera solo transiciones respaldadas por dependencias o semantica."""
        if graph is None:
            return
        for source_id, source_node in nodes.items():
            for target_id, target_node in nodes.items():
                if source_id == target_id or not self._should_create_edge(
                    source_node, target_node
                ):
                    continue
                cost = self._calculate_edge_cost_for_graph(source_node, target_node)
                conditions = self._get_edge_conditions(source_node, target_node)
                try:
                    # Las precondiciones del destino ya van como condiciones:
                    # pasarlas tambien como precondiciones las evaluaba y las
                    # cobraba dos veces.
                    graph.add_edge(
                        source_id,
                        target_id,
                        cost,
                        conditions,
                        "planning",
                        effects=list(getattr(target_node, "effects", []) or []),
                    )
                except TypeError:
                    graph.add_edge(source_id, target_id, cost)
                except Exception:
                    logger.exception(
                        "[PLANNER] No se pudo crear arista %s -> %s",
                        source_id,
                        target_id,
                    )

    def _should_create_edge(self, source_node: Node, target_node: Node) -> bool:
        """No conecta nodos solo por compartir tipo o aplicacion."""
        source_id = str(getattr(source_node, "id", ""))
        target_id = str(getattr(target_node, "id", ""))
        source_type = self._node_type_value(source_node)
        target_type = self._node_type_value(target_node)

        # Dependencias y jerarquia declaradas tienen prioridad semantica.
        target_dependencies = _as_values(getattr(target_node, "dependencies", []))
        if source_id in {
            str(getattr(item, "id", item)) for item in target_dependencies
        }:
            return True
        source_children = _as_values(getattr(source_node, "children", []))
        if target_id in {str(getattr(item, "id", item)) for item in source_children}:
            return True
        if str(getattr(target_node, "parent", "") or "") == source_id:
            return True
        if str(getattr(source_node, "parent", "") or "") == target_id:
            return False

        source_metadata = getattr(source_node, "metadata", {}) or {}
        target_metadata = getattr(target_node, "metadata", {}) or {}
        explicit_next = (
            _as_values(source_metadata.get("next_nodes", []))
            if isinstance(source_metadata, dict)
            else []
        )
        explicit_before = (
            _as_values(target_metadata.get("depends_on", []))
            if isinstance(target_metadata, dict)
            else []
        )
        if target_id in {str(getattr(item, "id", item)) for item in explicit_next}:
            return True
        if source_id in {str(getattr(item, "id", item)) for item in explicit_before}:
            return True

        source_facts = self._node_effect_facts(source_node)
        target_preconditions = _as_values(getattr(target_node, "preconditions", []))
        if self._facts_support_conditions(source_facts, target_preconditions):
            return True

        # Un estado puede habilitar una accion si sus hechos declarados satisfacen
        # sus precondiciones; no existe conexion automatica state->action.
        if source_type == "state" and target_type == "action":
            return self._facts_support_conditions(
                self._node_state_facts(source_node), target_preconditions
            )
        return False

    def _calculate_edge_cost_for_graph(
        self, source_node: Node, target_node: Node
    ) -> float:
        target_cost = _finite_nonnegative(getattr(target_node, "cost", 1.0), 1.0)
        source_app = _normalize_text(getattr(source_node, "application", None))
        target_app = _normalize_text(getattr(target_node, "application", None))
        cost = target_cost
        if source_app and target_app:
            cost *= 0.8 if source_app == target_app else 1.2
        if self._node_type_value(source_node) == "goal":
            cost *= 1.5
        cost += 0.1 * len(_as_values(getattr(target_node, "preconditions", [])))
        return max(0.0, _finite_nonnegative(cost, 1.0))

    def _get_edge_conditions(self, source_node: Node, target_node: Node) -> List[Any]:
        del source_node
        # Las tipadas van como ``Condition``: el grafo las evalua entonces con
        # la implementacion unica y no con sus propias reglas de diccionario.
        return [
            as_condition(item) if isinstance(item, dict) and "type" in item else item
            for item in _as_values(getattr(target_node, "preconditions", []))
        ]

    def integrate_graph_with_htn(self, graph: StateGraph, htn_manager: Any) -> None:
        self.set_state_graph(graph)
        self.set_htn_manager(htn_manager)
        for method_name, args in (
            ("set_planner", (self,)),
            ("set_htn_manager", (htn_manager,)),
        ):
            method = getattr(graph, method_name, None)
            if callable(method):
                try:
                    method(*args)
                except Exception:
                    logger.exception(
                        "[PLANNER] Fallo la integracion del grafo mediante %s",
                        method_name,
                    )

    def validate_graph_integration(self) -> List[str]:
        if self.state_graph is None:
            return ["Grafo de estados no configurado"]
        errors: List[str] = []
        validate = getattr(self.state_graph, "validate_graph", None)
        if callable(validate):
            try:
                validation = validate()
                if isinstance(validation, dict):
                    errors.extend(
                        str(item) for item in (validation.get("errors", []) or [])
                    )
                elif isinstance(validation, list):
                    errors.extend(str(item) for item in validation)
            except Exception as exc:
                errors.append(f"Error validando grafo: {exc}")
        graph_nodes = getattr(self.state_graph, "nodes", {})
        # Lo que se dejo fuera a proposito (sin accion ejecutable) no es un error.
        absent = set(self.available_nodes) - set(graph_nodes) - self._excluded_node_ids()
        errors.extend(f"Nodo no encontrado en grafo: {node_id}" for node_id in sorted(absent))
        for method_name in ("add_node", "add_edge"):
            if not callable(getattr(self.state_graph, method_name, None)):
                errors.append(f"M\u00e9todo requerido no encontrado en grafo: {method_name}")
        if not hasattr(self.state_graph, "edges"):
            errors.append("Propiedad requerida no encontrada en grafo: edges")
        return errors

    def _excluded_node_ids(self) -> set[str]:
        """Nodos que el ultimo grafo dejo fuera por no poder ejecutarse."""
        diagnostics = getattr(self, "graph_diagnostics", {})
        return {str(item.get("node_id")) for item in diagnostics.get("excluded", [])}

    def get_graph_integration_status(self) -> Dict[str, Any]:
        errors = self.validate_graph_integration()
        graph_stats = None
        if self.state_graph is not None:
            stats_method = getattr(self.state_graph, "get_graph_stats", None)
            if callable(stats_method):
                try:
                    graph_stats = stats_method()
                except Exception as exc:
                    errors.append(f"Error obteniendo estad\u00edsticas: {exc}")
        return {
            "graph_configured": self.state_graph is not None,
            "htn_manager_available": self.htn_manager is not None,
            "integration_valid": not errors,
            "graph_stats": graph_stats,
            "integration_errors": errors,
            "graph_diagnostics": copy.deepcopy(getattr(self, "graph_diagnostics", {})),
        }

    # ==================================================================
    # CONFIGURACION DEL GRAFO / A*
    # ==================================================================

    def configure_astar_planning(
        self,
        heuristic_type: HeuristicType = HeuristicType.GOAL_DISTANCE,
        heuristic_weight: float = 1.0,
        graph_type: str = "navigation",
    ) -> None:
        if not self.available_nodes:
            self.available_nodes = self._get_available_nodes()
        try:
            weight = max(0.0, _finite_float(heuristic_weight, 1.0))
            self.heuristic = Heuristic(heuristic_type, weight)
        except Exception as exc:
            logger.warning(
                "[PLANNER] Heuristica no valida; se usa coste uniforme: %s", exc
            )
            self.heuristic = Heuristic(HeuristicType.UNIFORM_COST)

        try:
            # Solo entra en el grafo lo que se puede ejecutar: capacidades con
            # accion real y pasos cuya accion esta registrada.
            nodes, excluded = self._plannable_nodes(dict(self.available_nodes))
            graph = GraphBuilder.build(
                nodes,
                graph_type,
                self.heuristic,
                None if graph_type == "navigation" else self._build_graph_edges,
            )
            self.graph_diagnostics = {
                "graph_type": graph_type,
                "nodes": len(nodes),
                "excluded": excluded,
            }
            self.set_state_graph(graph)
        except Exception as exc:
            logger.exception("[PLANNER] Fallo la construccion del grafo %s", graph_type)
            raise RuntimeError(
                f"No se pudo configurar el grafo {graph_type}: {exc}"
            ) from exc
        self.use_astar = True

    def _create_graph_edges_from_nodes(self) -> None:
        if self.state_graph is None:
            return
        nodes = getattr(self.state_graph, "nodes", {})
        self._build_graph_edges(self.state_graph, nodes)

    def set_custom_graph(self, graph: StateGraph) -> None:
        self.set_state_graph(graph)

    # ==================================================================
    # PLANIFICACION PRINCIPAL
    # ==================================================================

    def plan(
        self,
        goal: Goal,
        current_state: Optional[Dict[str, Any]] = None,
        available_nodes: Optional[Dict[str, Node]] = None,
        max_planning_time: float = 30.0,
        find_alternatives: bool = True,
        use_optimization: bool = False,
    ) -> PlanningResult:
        started = time.perf_counter()
        state = (
            self._normalize_state(current_state)
            if current_state is not None
            else self._get_default_state()
        )
        nodes = (
            dict(available_nodes)
            if available_nodes is not None
            else self._get_available_nodes()
        )
        invalid = self._validate_goal_request(goal, max_planning_time)
        if invalid:
            return self._failure_result(invalid, goal, state, started)
        try:
            nodes, missing = self._nodes_for_planning(nodes, available_nodes is None)
            result = self._plan_with_optional_optimization(
                goal, state, nodes, max_planning_time, use_optimization
            )
            if (
                result.status != PlannerStatus.COMPLETED
                and available_nodes is None
                and self._htn_fallback_applies(goal, nodes)
            ):
                result = self._plan_from_htn(goal, state) or result
            result.metadata["capabilities_missing"] = missing
            if result.status == PlannerStatus.COMPLETED:
                result.plan = self._with_constraint_steps(result.plan, goal)
                ui_validation = self.validate_ui_resources_for_plan(result.plan, state)
                result.metadata["ui_validation"] = ui_validation
                if ui_validation["missing_resources"]:
                    resolved = self.resolve_ui_conflicts(result.plan, state)
                    if resolved != result.plan:
                        result.plan = resolved
                        result.metadata["ui_resolved"] = True
                    result.plan = self._insert_calibration_steps(result.plan)
                result.metadata["ui_readiness"] = self.check_ui_readiness(
                    goal, state, nodes
                )
                result.metadata["calibration_requirements"] = self.get_calibration_requirements(
                    goal
                )
                if find_alternatives and self.state_graph is not None and result.plan:
                    # Solo con nodos de la aplicacion del objetivo: abrir otra no es una alternativa.
                    result.alternatives = self._find_alternative_plans_astar(
                        goal, state, self._nodes_for_goal(goal, nodes), result.plan
                    )
            result.plan_id = result.plan_id or self._new_plan_id()
            result.goal = result.goal or goal
            self._stamp_steps(result, goal)
            result.current_state = dict(state)
            result.execution_time = time.perf_counter() - started
            self._record_planning_history(goal, state, result, "planner")
            return result
        except Exception as exc:
            logger.exception("[PLANNER] Error de planificacion")
            return self._failure_result(
                f"Error de planificaci\u00f3n: {exc}", goal, state, started
            )

    # ==================================================================
    # PLAN DESDE EL METODO HTN Y PASOS DE RESTRICCIONES (15.5)
    # ==================================================================

    _NAVIGATION_GOAL_TYPES = frozenset({"navigate", "navigate_stream"})
    # Restriccion del objetivo -> (accion registrada, parametros ademas de app_name).
    _CONSTRAINT_ACTIONS = (
        ("monitor", "move_application_to_monitor", lambda value: {"monitor_num": int(value)}),
        ("window", "maximize_or_restore_application", lambda value: {"maximize": value == "maximized"}),
    )

    def _htn_fallback_applies(self, goal: Goal, nodes: Dict[str, Node]) -> bool:
        """El plan por HTN solo vale donde el catalogo de nodos no tiene con que planificar.

        Navegar: nunca hay nodos para una direccion. Abrir o cerrar: la
        aplicacion esta en el catalogo pero no declara la capacidad que pide el
        objetivo (las descubiertas en el equipo no declaran ninguna). Si la
        declara y el plan no sale es que sus precondiciones no se cumplen, y
        no se rodean; una aplicacion que el catalogo no conoce no se planifica.
        """
        goal_type = str(getattr(goal, "type", "")).lower()
        if goal_type in self._NAVIGATION_GOAL_TYPES:
            return True
        application = self._goal_application(goal)
        if not application or self._goal_catalog_application(goal) is None:
            return False
        wanted = {goal_type, goal_type.replace("_application", "")}
        return not any(
            self._node_application(node) == application
            and self._node_type_value(node) == NodeType.ACTION.value
            and str((getattr(node, "metadata", None) or {}).get("capability") or "").lower() in wanted
            for node in nodes.values()
        )

    def _plan_from_htn(self, goal: Goal, state: Dict[str, Any]) -> Optional[PlanningResult]:
        """Plan con las hojas del metodo HTN del objetivo, o None si no da un plan valido.

        HTN descompone; el plan se valida como cualquier otro y lo ejecuta el
        ``Executor``: no hay un segundo ejecutor. Cada hoja tiene que llevar
        una accion registrada.
        """
        self.initialize_htn_manager()
        decompose = getattr(self.htn_manager, "decompose_goal", None)
        if not callable(decompose):
            return None
        # Que la aplicacion esta en el catalogo ya se ha comprobado aqui.
        known = dict(state, applications_known=True) if self._goal_application(goal) else state
        tasks = decompose(goal, known)
        if not isinstance(tasks, list):
            return None
        leaves = [
            task for task in tasks
            if not getattr(task, "children", None) and not (getattr(task, "metadata", None) or {}).get("logical_container")
        ]
        plan = [step for step in (self._step_from_task(task, goal) for task in leaves) if step is not None]
        if not plan or len(plan) != len(leaves):
            return None
        validation = self.validate_plan(plan, goal, state)
        if not validation["valid"]:
            logger.info("[PLANNER] El plan HTN de %s no es valido: %s", goal.id, self._validation_messages(validation))
            return None
        return PlanningResult(
            status=PlannerStatus.COMPLETED,
            plan=plan,
            goal=goal,
            current_state=dict(state),
            quality=self._evaluate_plan_quality(plan, state, goal),
            metadata={
                "algorithm": "htn",
                "htn_used": True,
                "plan_length": len(plan),
                "plan_cost": self._plan_cost(plan),
                "action_verification": self.validate_plan_actions(plan),
                "plan_validation": validation,
            },
        )

    def _step_from_task(self, task: Any, goal: Goal) -> Optional[Dict[str, Any]]:
        """Paso de plan de una hoja HTN con accion registrada; None si no la tiene."""
        metadata = getattr(task, "metadata", None)
        action = str((metadata or {}).get("action") or "") if isinstance(metadata, dict) else ""
        if not action:
            return None
        return self._action_step(
            step_id=str(task.id),
            action=action,
            parameters=dict(metadata.get("parameters") or {}),
            goal=goal,
            name=str(getattr(task, "name", action)),
            dependencies=[str(item) for item in getattr(task, "dependencies", None) or []],
        )

    def _action_step(
        self,
        step_id: str,
        action: str,
        parameters: Dict[str, Any],
        goal: Goal,
        name: str,
        dependencies: List[str],
    ) -> Optional[Dict[str, Any]]:
        """Paso de plan que ejecuta una accion registrada; None si no esta registrada."""
        registry = self._get_action_registry()
        info = registry.get_action(action) if registry is not None else None
        if info is None:
            return None
        application = self._goal_application(goal)
        effects = [str(effect) for effect in _as_values(getattr(info, "effects", []))]
        # El hecho de estado de la aplicacion, con la misma clave que usan los
        # nodos del catalogo y el ejecutor ("<clave>_open" / "<clave>_closed").
        suffix = {"open_application": "open", "close_application": "closed"}.get(action)
        if application and suffix:
            effects = [f"{application}_{suffix}"]
        return {
            "id": step_id,
            "name": name,
            "action": action,
            "description": str(getattr(info, "description", "") or name),
            "type": NodeType.ACTION.value,
            "parameters": parameters,
            "preconditions": [],
            "effects": effects,
            "cost": _finite_nonnegative(getattr(info, "cost", 1.0), 1.0),
            "application": self._goal_catalog_application(goal) if application else None,
            "ui_element": None,
            "action_category": getattr(info, "category", None),
            "dependencies": dependencies,
            "alternatives": [],
            "metadata": {"source": "htn", "capability": getattr(info, "capability", None)},
        }

    def _with_constraint_steps(self, plan: List[Dict[str, Any]], goal: Goal) -> List[Dict[str, Any]]:
        """El plan mas un paso por cada restriccion del objetivo de abrir una aplicacion.

        ``monitor=N`` mueve la ventana a ese monitor y ``window=maximized`` la
        maximiza, despues de abrirla (o directamente, si ya estaba abierta).
        Pasar dos veces el mismo plan no repite los pasos. Una restriccion sin
        accion registrada no anade nada.
        """
        if str(getattr(goal, "type", "")).lower() != "open_application":
            return plan
        values = constraint_values(getattr(goal, "constraints", None))
        target = self._goal_target_string(goal)
        present = {str(step.get("id")) for step in plan if isinstance(step, dict)}
        extended = list(plan)
        for key, action, build in self._CONSTRAINT_ACTIONS:
            step_id = f"{goal.id}_{key}"
            if key not in values or step_id in present:
                continue
            try:
                parameters = {"app_name": target, **build(values[key])}
            except (TypeError, ValueError):
                logger.warning("[PLANNER] Restriccion %s=%s no valida; se ignora", key, values[key])
                continue
            previous = [str(extended[-1].get("id"))] if extended else []
            step = self._action_step(step_id, action, parameters, goal, action, previous)
            if step is not None:
                extended.append(step)
        return extended

    @staticmethod
    def _stamp_steps(result: PlanningResult, goal: Goal) -> None:
        """Anota en cada paso de que plan y objetivo es y que lugar ocupa."""
        for index, step in enumerate(result.plan):
            if isinstance(step, dict):
                step.update({
                    "step_index": index,
                    "plan_id": result.plan_id,
                    "goal_id": getattr(goal, "id", None),
                })

    def _plan_with_optional_optimization(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
        use_optimization: bool,
    ) -> PlanningResult:
        if use_optimization:
            self._ensure_optimization_systems()
            if self.optimization_manager is not None:
                try:
                    optimized = self.optimization_manager.optimize_planning(
                        goal, current_state, available_nodes, max_planning_time
                    )
                    if isinstance(optimized, PlanningResult):
                        return optimized
                    if isinstance(optimized, dict) and "status" in optimized:
                        status = self._status_value(optimized.get("status"))
                        return PlanningResult(
                            status=PlannerStatus.COMPLETED
                            if status in {"completed", "success"}
                            else PlannerStatus.FAILED,
                            plan=self._normalize_dict_plan(optimized.get("plan", [])),
                            goal=goal,
                            current_state=dict(current_state),
                            warnings=list(optimized.get("warnings", []) or []),
                            metadata={"optimized": True},
                        )
                except Exception as exc:
                    logger.warning(
                        "[PLANNER] Optimizacion no disponible; continua planificacion base: %s",
                        exc,
                    )
        return self.base_plan(goal, current_state, available_nodes, max_planning_time)

    def base_plan(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> PlanningResult:
        """Solo la busqueda del plan (A* o determinista), sin lo que ``plan()`` hace despues.

        Es lo que llama el optimizador: con ``plan()`` se repetian la calibracion
        previa, las alternativas y el historial, y el paso de calibrar salia dos veces.
        """
        if self.state_graph is not None and self.use_astar:
            return self._create_plan_astar(
                goal, current_state, available_nodes, max_planning_time
            )
        return self._create_plan(
            goal, current_state, available_nodes, max_planning_time
        )

    def _create_plan_astar(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> PlanningResult:
        if self._is_goal_achieved(goal, current_state):
            return PlanningResult(
                status=PlannerStatus.COMPLETED,
                plan=[],
                goal=goal,
                current_state=dict(current_state),
                quality=PlanQuality.OPTIMAL,
                metadata={"message": "Objetivo ya alcanzado", "algorithm": "none"},
            )
        if self.state_graph is None:
            return self._create_plan(
                goal, current_state, available_nodes, max_planning_time
            )

        def fallback(reason: str, **extra: Any) -> PlanningResult:
            return self._astar_fallback(
                reason, extra, goal, current_state, available_nodes, max_planning_time
            )

        start_id = self._get_start_node_for_goal(goal, current_state)
        goal_id = self._get_goal_node_for_goal(goal)
        if not start_id or not goal_id:
            return fallback(
                f"No se pudieron resolver extremos de A*: start={start_id}, goal={goal_id}"
            )
        try:
            route = self._search_route(start_id, goal_id, current_state, max_planning_time)
            path, total_cost, alternatives, metadata = self._normalize_route_result(route)
        except Exception as exc:
            logger.exception("[PLANNER] Error en A*")
            return fallback(f"Error en A*: {exc}")
        if not path or path[-1] != goal_id:
            return fallback(
                "No se encontr\u00f3 una ruta con A*", start_node=start_id, goal_node=goal_id
            )
        # El nodo inicial es la situacion de partida, no un paso: ejecutarlo
        # repetiria una accion que el estado ya da por hecha.
        plan = self._convert_path_to_plan(path, available_nodes, skip_first=True)
        if not plan:
            return fallback("La ruta no contiene acciones planificables")
        verification = self.validate_plan_actions(plan)
        if verification["nonexistent_actions"]:
            return fallback(
                "La ruta de A* usa acciones no registradas: "
                + ", ".join(verification["nonexistent_actions"])
            )
        to_dict = getattr(route, "to_dict", None)
        return PlanningResult(
            status=PlannerStatus.COMPLETED,
            plan=plan,
            goal=goal,
            current_state=dict(current_state),
            quality=self._evaluate_plan_quality(plan, current_state, goal),
            alternatives=self._normalize_alternative_plans(
                alternatives, available_nodes
            ),
            metadata={
                **metadata,
                "algorithm": "A*",
                "path": path,
                "total_cost": total_cost,
                "plan_cost": self._plan_cost(plan),
                "start_node": start_id,
                "goal_node": goal_id,
                "action_verification": verification,
                "iterations": getattr(route, "iterations", None),
                "search_time": getattr(route, "elapsed_time", None),
                # La ruta completa: saltos con su coste, iteraciones, tiempo y
                # estado final simulado.
                "route": to_dict() if callable(to_dict) else None,
            },
        )

    def _search_route(
        self,
        start_id: str,
        goal_id: str,
        current_state: Dict[str, Any],
        max_planning_time: float,
    ) -> Any:
        """Busca la ruta partiendo del estado actual mas lo que afirma el nodo inicial."""
        graph = self.state_graph
        start_node = graph.nodes.get(start_id)
        state = dict(current_state)
        if start_node is not None and self._node_type_value(start_node) == "state":
            # Estar en un nodo de estado da por ciertos sus hechos; lo observado manda.
            assumed = self._apply_declared_effects({}, getattr(start_node, "effects", []))
            state = {**assumed, **state}
        max_iterations = self._time_budget_to_iterations(max_planning_time)
        try:
            return graph.find_route(
                start_id,
                goal_id,
                state,
                strategy=SearchStrategy.A_STAR,
                max_iterations=max_iterations,
                find_alternatives=False,
            )
        except TypeError:
            return graph.find_path_astar(
                start_id,
                goal_id,
                state,
                max_iterations=max_iterations,
                find_alternatives=False,
            )

    def _astar_fallback(
        self,
        reason: str,
        extra: Dict[str, Any],
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> PlanningResult:
        """Plan determinista cuando A* no da una ruta ejecutable, con el motivo anotado."""
        logger.info("[PLANNER] A* no usable (%s); se planifica en determinista", reason)
        result = self._create_plan(goal, current_state, available_nodes, max_planning_time)
        result.warnings.insert(0, reason)
        result.metadata.setdefault("algorithm_fallback", "deterministic")
        result.metadata["fallback_reason"] = reason
        result.metadata.update(extra)
        return result

    @staticmethod
    def _plan_cost(plan: List[Dict[str, Any]]) -> float:
        """Suma de los costes declarados de los pasos (igual en A* y en determinista)."""
        return sum(_finite_nonnegative(step.get("cost", 1.0), 1.0) for step in plan)

    def _create_plan(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        max_planning_time: float,
    ) -> PlanningResult:
        del (
            max_planning_time
        )  # Esta estrategia es determinista y no consume un solver temporal.
        if self._is_goal_achieved(goal, current_state):
            return PlanningResult(
                status=PlannerStatus.COMPLETED,
                plan=[],
                goal=goal,
                current_state=dict(current_state),
                quality=PlanQuality.OPTIMAL,
                metadata={
                    "message": "Objetivo ya alcanzado",
                    "algorithm": "deterministic",
                    "action_verification": self.validate_plan_actions([]),
                },
            )
        required_capabilities = self._safe_required_capabilities(goal)
        plan, unresolved = self._build_hierarchical_plan(
            goal, current_state, available_nodes, required_capabilities
        )
        verification = self.validate_plan_actions(plan)
        validation = self.validate_plan(plan, goal, current_state)
        blocked = self._blocked_capabilities(goal, unresolved, available_nodes, plan, current_state)
        metadata: Dict[str, Any] = {
            "algorithm": "deterministic",
            "plan_length": len(plan),
            "total_cost": self._plan_cost(plan),
            "plan_cost": self._plan_cost(plan),
            "capabilities_used": required_capabilities,
            "capabilities_requested": required_capabilities,
            # Capacidades pedidas para las que no hay paso ejecutable ahora.
            "capabilities_unresolved": unresolved,
            # Y por que: precondiciones de sus nodos que el estado no cumple.
            "preconditions_unmet": blocked,
            "action_verification": verification,
            "plan_validation": validation,
        }
        warnings: List[str] = [
            "Sin paso para {capability}: {node_id} necesita {conditions}".format(
                capability=item["capability"], node_id=item["node_id"],
                conditions=", ".join(entry["condition"] for entry in item["unmet"]),
            )
            for item in blocked
        ]
        if verification["nonexistent_actions"]:
            warnings.append(
                "Acciones inexistentes en el plan: "
                + ", ".join(verification["nonexistent_actions"])
            )
        if not plan or not validation["valid"]:
            # Un plan vacio o que no demuestra llegar al objetivo no se entrega.
            warnings.insert(0, "No se pudo construir un plan v\u00e1lido")
            warnings.extend(self._validation_messages(validation))
            return PlanningResult(
                status=PlannerStatus.FAILED,
                goal=goal,
                current_state=dict(current_state),
                warnings=warnings,
                metadata=metadata,
            )
        return PlanningResult(
            status=PlannerStatus.COMPLETED,
            plan=plan,
            goal=goal,
            current_state=dict(current_state),
            quality=self._evaluate_plan_quality(plan, current_state, goal),
            warnings=warnings,
            metadata=metadata,
        )

    # ==================================================================
    # VALIDACION DE UN PLAN YA CONSTRUIDO
    # ==================================================================

    def validate_plan(
        self,
        plan: List[Dict[str, Any]],
        goal: Goal,
        current_state: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Recorre el plan sobre un estado simulado y dice si se puede ejecutar y cumple el objetivo.

        Devuelve ``valid``, ``errors`` (cada uno con el indice del paso, su
        ``kind`` y el detalle) y ``goal_reached``. Un paso falla si sus
        precondiciones no se cumplen cuando le toca, si depende de un paso que
        no va antes, o si su accion no esta registrada o no acepta sus parametros.
        """
        state = copy.deepcopy(current_state)
        errors: List[Dict[str, Any]] = []
        seen: set[str] = set()
        effects: List[Any] = []
        for index, step in enumerate(plan):
            errors.extend(self._step_errors(index, step, state, seen))
            seen.add(str(step.get("id")))
            step_effects = _as_values(step.get("effects", []))
            effects.extend(step_effects)
            state = self._apply_declared_effects(state, step_effects)
        goal_reached = self._is_goal_achieved(goal, state) or self._goal_satisfied_by_effects(effects, goal)
        return {
            "valid": not errors and goal_reached,
            "errors": errors,
            "goal_reached": goal_reached,
        }

    def _step_errors(
        self, index: int, step: Dict[str, Any], state: Dict[str, Any], seen: set[str]
    ) -> List[Dict[str, Any]]:
        """Errores de un paso en el estado en que le toca ejecutarse."""
        errors: List[Dict[str, Any]] = []

        def error(kind: str, detail: Any) -> None:
            errors.append({"step": index, "id": step.get("id"), "kind": kind, "detail": detail})

        unmet = [
            str(condition) for condition in _as_values(step.get("preconditions", []))
            if not self._condition_holds(condition, state)
        ]
        if unmet:
            error("precondition", unmet)
        missing = [
            str(item) for item in _as_values(step.get("dependencies", [])) if str(item) not in seen
        ]
        if missing:
            error("dependency", missing)
        action = self._resolve_node_action_name(step)
        registry = self._get_action_registry()
        if action and registry is not None:
            if registry.get_action(action) is None:
                error("action", action)
            elif not registry.validate_action(action, step.get("parameters") or {}):
                error("parameters", action)
        return errors

    def _condition_holds(self, condition: Any, state: Dict[str, Any]) -> bool:
        evaluate = getattr(condition, "evaluate", None)
        if callable(evaluate):
            try:
                return bool(evaluate(state))
            except Exception:
                return False
        return self._evaluate_condition_with_state(condition, state)

    @staticmethod
    def _validation_messages(validation: Dict[str, Any]) -> List[str]:
        messages = [
            f"Paso {item['step']} ({item['id']}): {item['kind']} {item['detail']}"
            for item in validation["errors"]
        ]
        if not validation["goal_reached"]:
            messages.append("El plan no demuestra que se alcance el objetivo")
        return messages

    # ==================================================================
    # NODOS / RUTAS
    # ==================================================================

    def _get_available_nodes(self) -> Dict[str, Node]:
        nodes = dict(self.available_nodes)
        if not nodes:
            nodes = self._create_compatibility_nodes()
            self.available_nodes.update(nodes)
        try:
            self.load_application_knowledge()
        except Exception as exc:
            logger.debug("[PLANNER] Conocimiento de aplicaciones no cargado: %s", exc)
        return dict(self.available_nodes)

    def _create_compatibility_nodes(self) -> Dict[str, Node]:
        """Nodos minimos de compatibilidad; no representan ejecucion ya realizada."""
        return {
            "chrome.closed": Node(
                id="chrome.closed",
                type=NodeType.STATE,
                name="Chrome cerrado",
                description="Estado inicial de Chrome",
                effects=["chrome_closed"],
                metadata={"application": "chrome", "state": "closed"},
            ),
            "chrome.open": Node(
                id="chrome.open",
                type=NodeType.ACTION,
                name="Abrir Chrome",
                preconditions=["application_available"],
                effects=["chrome_open"],
                cost=10.0,
                application="chrome",
                action_category="open_application",
                parameters={"application": "chrome"},
            ),
            "chrome.activate": Node(
                id="chrome.activate",
                type=NodeType.ACTION,
                name="Activar Chrome",
                preconditions=["chrome_open"],
                effects=["chrome_active"],
                cost=2.0,
                application="chrome",
                action_category="activate_window",
            ),
            "focus_address_bar": Node(
                id="focus_address_bar",
                type=NodeType.ACTION,
                name="Enfocar barra de direcci\u00f3n",
                preconditions=["chrome_active"],
                effects=["address_bar_focused"],
                cost=1.0,
                application="chrome",
                ui_element="address_bar",
                action_category="focus_element",
            ),
            "click_address_bar": Node(
                id="click_address_bar",
                type=NodeType.ACTION,
                name="Click en barra de direcci\u00f3n",
                preconditions=["chrome_active"],
                effects=["address_bar_focused"],
                cost=1.5,
                application="chrome",
                ui_element="address_bar",
                action_category="focus_element",
            ),
            "hotkey_ctrl_l": Node(
                id="hotkey_ctrl_l",
                type=NodeType.ACTION,
                name="Atajo Ctrl+L",
                preconditions=["chrome_active"],
                effects=["address_bar_focused"],
                cost=0.5,
                application="chrome",
                action_category="focus_element",
                metadata={"hotkey": ["ctrl", "l"]},
            ),
            "type_url": Node(
                id="type_url",
                type=NodeType.ACTION,
                name="Escribir URL",
                preconditions=["address_bar_focused"],
                effects=["url_typed"],
                cost=1.0,
                application="chrome",
                ui_element="address_bar",
                action_category="type_text",
            ),
            "press_enter": Node(
                id="press_enter",
                type=NodeType.ACTION,
                name="Presionar Enter",
                preconditions=["url_typed"],
                effects=["destination_loaded", "url_changed"],
                cost=1.0,
                application="chrome",
                action_category="press_key",
            ),
            "search_google": Node(
                id="search_google",
                type=NodeType.ACTION,
                name="Buscar en Google",
                preconditions=["chrome_active"],
                effects=["search_performed"],
                cost=3.0,
                application="chrome",
                action_category="search",
                metadata={"search_engine": "google"},
            ),
        }

    def _get_start_node_for_goal(
        self, goal: Goal, current_state: Dict[str, Any]
    ) -> Optional[str]:
        if self.state_graph is None:
            return None
        nodes = self.state_graph.nodes
        goal_type = str(getattr(goal, "type", "")).lower()
        app = self._goal_application(goal) or "chrome"

        # Priorizar estados explicitos del contexto en vez de elegir el primer nodo.
        state_candidates: List[Tuple[int, str]] = []
        for node_id, node in nodes.items():
            if self._node_type_value(node) != "state":
                continue
            score = 0
            metadata = getattr(node, "metadata", {}) or {}
            metadata_app = (
                self._normalize_identifier(metadata.get("application", ""))
                if isinstance(metadata, dict)
                else ""
            )
            state_value = (
                str(metadata.get("state", "")).lower()
                if isinstance(metadata, dict)
                else ""
            )
            if metadata_app and app and metadata_app == app:
                score += 1
            if self._state_node_matches_context(node, current_state):
                score += 20
            if metadata_app and state_value:
                positive_key = f"{metadata_app}_{state_value.replace(' ', '_')}"
                if positive_key in current_state:
                    expected = bool(current_state[positive_key])
                    if expected:
                        score += 12
                    else:
                        score -= 4
                opposite = {
                    "open": "closed",
                    "closed": "open",
                    "active": "inactive",
                    "inactive": "active",
                }.get(state_value)
                if (
                    opposite
                    and f"{metadata_app}_{opposite}" in current_state
                    and current_state[f"{metadata_app}_{opposite}"]
                ):
                    score -= 8
            fact_names = self._node_state_facts(node)
            for key, value in current_state.items():
                if value and str(key).lower() in fact_names:
                    score += 2
            if state_value and current_state.get(f"{metadata_app}_{state_value}"):
                score += 8
            if score > 1:
                state_candidates.append((score, node_id))
        if state_candidates:
            state_candidates.sort(key=lambda item: (-item[0], item[1]))
            return state_candidates[0][1]

        compatibility_candidates = []
        if goal_type in {"navigate", "navigate_stream", "search"}:
            if current_state.get("chrome_active"):
                compatibility_candidates.append("chrome.activate")
            if current_state.get("chrome_open"):
                compatibility_candidates.append("chrome.open")
            compatibility_candidates.append("chrome.closed")
        elif goal_type in {"open_application", "close_application"}:
            # ``app_<clave>`` es el nodo de la aplicacion en el catalogo: de el
            # salen sus capacidades.
            compatibility_candidates.extend(
                (f"{app}.closed", f"{app}.open", f"{app}.active", f"app_{app}")
            )
        for candidate in compatibility_candidates:
            if candidate in nodes and self._node_type_value(nodes[candidate]) in {
                "state",
                "action",
                "application",
            }:
                return candidate
        return None

    def _get_goal_node_for_goal(self, goal: Goal) -> Optional[str]:
        if self.state_graph is None:
            return None
        nodes = self.state_graph.nodes
        goal_type = str(getattr(goal, "type", "")).lower()
        target = self._goal_target_string(goal).lower()
        goal_app = self._goal_application(goal)
        candidates: List[Tuple[float, str]] = []
        for node_id, node in nodes.items():
            # Abrir o cerrar una aplicacion solo lo cumple un nodo suyo: antes
            # valia cualquier nodo con un efecto "open", de la aplicacion que fuera.
            if goal_app and self._node_application(node) != goal_app:
                continue
            node_type = self._node_type_value(node)
            if node_type in {
                "goal",
                "intention",
                "plan",
                "resource",
                "application",
                "ui_element",
            }:
                # Un nodo Goal no se considera destino salvo que tenga una
                # transicion entrante explicita y no haya mejor terminal de accion.
                if node_type == "goal" and self._has_incoming_edge(node_id):
                    pass
                else:
                    continue
            effects = getattr(node, "effects", []) or []
            if not self._goal_satisfied_by_effects(
                effects, goal
            ) and not self._node_can_satisfy_goal(node, goal):
                continue
            score = 0.0
            low_id = node_id.lower()
            low_name = str(getattr(node, "name", "")).lower()
            if goal_type and goal_type in low_id:
                score += 5
            if goal_type and goal_type in low_name:
                score += 3
            if target and target in low_id:
                score += 4
            if target and target in low_name:
                score += 2
            if self._goal_satisfied_by_effects(effects, goal):
                score += 8
            if node_type == "action":
                score += 3
            elif node_type == "task":
                score += 2
            elif node_type == "state":
                score += 1
            candidates.append((score, node_id))
        if candidates:
            candidates.sort(key=lambda item: (-item[0], item[1]))
            return candidates[0][1]

        # Compatibilidad: solo se acepta un ID legacy si existe realmente (los de
        # abrir y cerrar son de Chrome y solo valen para Chrome).
        if goal_app and goal_app != "chrome":
            return None
        for candidate in {
            "navigate": ("press_enter", "destination.loaded"),
            "navigate_stream": ("press_enter", "destination.loaded"),
            "search": ("search_google",),
            "open_application": ("chrome.activate", "chrome.open"),
            "close_application": ("chrome.closed",),
        }.get(goal_type, ()):
            if candidate in nodes:
                return candidate
        return None

    def _convert_path_to_plan(
        self,
        path: Sequence[str],
        available_nodes: Dict[str, Node],
        skip_first: bool = False,
    ) -> List[Dict[str, Any]]:
        """Pasos de accion de una ruta, en orden, cada uno con el salto que lo origina.

        Con ``skip_first`` el primer nodo es solo el punto de partida.
        """
        plan: List[Dict[str, Any]] = []
        previous: Optional[str] = None
        for index, node_id in enumerate(path):
            source, previous = previous, node_id
            node = available_nodes.get(node_id)
            if node is None and self.state_graph is not None:
                node = self.state_graph.nodes.get(node_id)
            if node is None:
                logger.warning(
                    "[PLANNER] La ruta contiene un nodo ausente: %s", node_id
                )
                continue
            if (skip_first and index == 0) or self._node_type_value(node) not in {"action", "task"}:
                continue
            step = self._convert_node_to_execution_node(node)
            step["transition"] = {"source": source, "target": node_id}
            plan.append(step)
        return plan

    def _convert_node_to_execution_node(self, node: Node) -> Dict[str, Any]:
        node_id = str(getattr(node, "id", ""))
        metadata = getattr(node, "metadata", {}) or {}
        parameters = self._step_parameters(node, metadata)
        execution_node: Dict[str, Any] = {
            "id": node_id,
            "name": str(getattr(node, "name", node_id)),
            "action": node_id,
            "description": str(getattr(node, "description", "")),
            "type": self._node_type_value(node),
            "parameters": copy.deepcopy(parameters)
            if isinstance(parameters, dict)
            else {},
            "preconditions": _as_values(getattr(node, "preconditions", [])),
            "effects": _as_values(getattr(node, "effects", [])),
            "cost": _finite_nonnegative(getattr(node, "cost", 1.0), 1.0),
            "application": getattr(node, "application", None),
            "ui_element": getattr(node, "ui_element", None),
            # Sin la categoria, las alternativas se reconocian por palabras del nombre.
            "action_category": getattr(node, "action_category", None),
            "dependencies": [str(item) for item in _as_values(getattr(node, "dependencies", []))],
            "alternatives": [],
        }
        if isinstance(metadata, dict) and metadata:
            execution_node["metadata"] = copy.deepcopy(metadata)
            if metadata.get("capability") is not None:
                execution_node["capability"] = str(metadata["capability"])
        if execution_node["ui_element"]:
            resource_id = f"{execution_node['application'] or 'unknown'}.{execution_node['ui_element']}"
            execution_node["ui_resource_id"] = resource_id
            manager = self.coordinate_manager
            if manager is not None:
                try:
                    strategy = getattr(
                        manager, "get_execution_strategy_for_action", None
                    )
                    if callable(strategy):
                        execution_node["ui_strategy"] = strategy(node_id, resource_id)
                    alternatives = getattr(manager, "get_resource_alternatives", None)
                    if callable(alternatives):
                        # Solo los identificadores: el recurso lleva coordenadas de este equipo
                        # y el plan se guarda en JSON.
                        found: Any = alternatives(resource_id)
                        execution_node["ui_alternatives"] = [
                            str(getattr(alternative, "id", alternative)) for alternative in found or []
                        ]
                except Exception as exc:
                    logger.debug(
                        "[PLANNER] No se pudo resolver estrategia UI %s: %s",
                        resource_id,
                        exc,
                    )
        return execution_node

    # ==================================================================
    # PLAN DETERMINISTA
    # ==================================================================

    def _build_hierarchical_plan(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        required_capabilities: List[str],
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Pasos para las capacidades pedidas y las capacidades que quedan sin paso."""
        plan: List[Dict[str, Any]] = []
        unresolved: List[str] = []
        simulated_state = copy.deepcopy(current_state)
        used_ids: set[str] = set()
        nodes = self._nodes_for_goal(goal, available_nodes)
        for capability in required_capabilities:
            candidates = self._find_nodes_for_capability(
                capability, nodes, simulated_state
            )
            best = self._select_best_node(candidates, simulated_state)
            if best is None:
                # Una capacidad puede ser redundante si el estado actual ya
                # demuestra su efecto; no se inventa una accion para suplirla.
                if not self._capability_already_satisfied(capability, simulated_state):
                    unresolved.append(capability)
                continue
            if best.id in used_ids:
                continue
            item = self._convert_node_to_execution_node(best)
            # La capacidad que declara el nodo o, si no declara ninguna, la pedida.
            item.setdefault("capability", capability)
            plan.append(item)
            used_ids.add(best.id)
            simulated_state = self._apply_declared_effects(
                simulated_state, getattr(best, "effects", [])
            )
        # Sin paso de relleno: antes, si ninguna capacidad tenia paso ejecutable,
        # se anadia cualquier nodo relacionado sin mirar sus precondiciones.
        return self._optimize_plan(plan, current_state), unresolved

    def _blocked_capabilities(
        self,
        goal: Goal,
        capabilities: List[str],
        available_nodes: Dict[str, Node],
        plan: List[Dict[str, Any]],
        current_state: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Por que no hay paso para cada capacidad: precondiciones de sus nodos sin cumplir.

        Se miran contra el estado que deja el plan construido, que es el que
        vio cada capacidad al buscar su paso. Solo si el objetivo es de una
        aplicacion: en los demas serian las condiciones de todas las del
        catalogo ("no puedo buscar gatos: falta cerrar Chrome").
        """
        if not capabilities or not self._goal_application(goal):
            return []
        state = copy.deepcopy(current_state)
        for step in plan:
            state = self._apply_declared_effects(state, _as_values(step.get("effects", [])))
        blocked: List[Dict[str, Any]] = []
        for capability in capabilities:
            for node in self._nodes_for_goal(goal, available_nodes).values():
                if self._node_type_value(node) not in {"action", "task"} \
                        or not self._node_provides_capability(node, capability):
                    continue
                unmet = unmet_conditions(_as_values(getattr(node, "preconditions", [])), state)
                if unmet:
                    blocked.append({"capability": capability, "node_id": str(node.id), "unmet": unmet})
        return blocked

    def _find_nodes_for_capability(
        self,
        capability: str,
        available_nodes: Dict[str, Node],
        current_state: Dict[str, Any],
    ) -> List[Node]:
        result: List[Node] = []
        for node in available_nodes.values():
            if self._node_type_value(node) not in {"action", "task"}:
                continue
            try:
                checker = getattr(node, "can_execute", None)
                if callable(checker) and not checker(current_state):
                    continue
            except Exception:
                # Una API legacy de validacion no debe convertir una excepcion
                # en permiso para anadir la accion al plan.
                continue
            if self._node_provides_capability(node, capability):
                result.append(node)
        return result

    def _node_provides_capability(self, node: Node, capability: str) -> bool:
        requested = _slug(capability)
        if not requested:
            return False
        node_id = _slug(getattr(node, "id", ""))
        action_category = _slug(getattr(node, "action_category", ""))
        name = _slug(getattr(node, "name", ""))
        metadata = getattr(node, "metadata", {}) or {}
        raw_capabilities = (
            metadata.get("capabilities", []) if isinstance(metadata, dict) else []
        )
        declared = {_slug(item) for item in _as_values(raw_capabilities)}
        if isinstance(metadata, dict) and metadata.get("capability") is not None:
            declared.add(_slug(metadata["capability"]))
        aliases = {
            "activate_window": {"activate", "activate_window", "focus_window"},
            "open_application": {"open", "launch", "open_application"},
            "close_application": {"close", "close_application", "quit"},
            "focus_element": {"focus", "click", "focus_element"},
            "type_text": {"type", "write", "type_text"},
            "press_key": {"press", "key", "press_key"},
            "navigate": {"navigate", "browse", "open_url"},
        }
        accepted = aliases.get(requested, {requested})
        all_labels = {node_id, action_category, name, *declared}
        if accepted.intersection(all_labels):
            return True
        tokens = (
            set(node_id.split("_"))
            | set(action_category.split("_"))
            | set(name.split("_"))
        )
        if any(alias in tokens for alias in accepted):
            return True
        # La aplicacion solo identifica al proveedor; no implica que toda accion
        # de esa aplicacion implemente cualquier capacidad solicitada.
        return False

    def _select_best_node(
        self, nodes: List[Node], current_state: Dict[str, Any]
    ) -> Optional[Node]:
        if not nodes:
            return None
        scored: List[Tuple[float, str, Node]] = []
        for node in nodes:
            score = -_finite_nonnegative(getattr(node, "cost", 1.0), 1.0) * 0.1
            score += _finite_float(getattr(node, "success_rate", 0.0), 0.0) * 10.0
            score -= (
                _finite_nonnegative(getattr(node, "average_execution_time", 0.0), 0.0)
                * 0.5
            )
            app = getattr(node, "application", None)
            if app and current_state.get(
                f"{self._normalize_identifier(app)}_open", False
            ):
                score += 5.0
            ui_element = getattr(node, "ui_element", None)
            manager = self.coordinate_manager
            if ui_element and app and manager is not None:
                resource_id = f"{app}.{ui_element}"
                try:
                    if manager.has_resource(resource_id):
                        score += 8.0
                    else:
                        score -= 3.0
                    fallbacks = getattr(
                        manager, "get_fallback_strategies", lambda _rid: []
                    )(resource_id)
                    score += min(3, len(fallbacks or [])) * 0.5
                except Exception:
                    pass
            scored.append((score, str(getattr(node, "id", "")), node))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored[0][2]

    def _optimize_plan(
        self, plan: List[Dict[str, Any]], current_state: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        del current_state
        # Solo se quitan pasos identicos consecutivos. Repetir una accion en otra
        # posicion puede ser deliberado y por tanto no es una redundancia segura.
        result: List[Dict[str, Any]] = []
        previous_signature = None
        for node in plan:
            if not isinstance(node, dict):
                continue
            signature = (
                node.get("id"),
                repr(node.get("parameters", {})),
                node.get("action"),
            )
            if signature == previous_signature:
                continue
            result.append(node)
            previous_signature = signature
        return result

    # ==================================================================
    # UI / COORDENADAS
    # ==================================================================

    def validate_ui_resources_for_plan(
        self, plan: List[Dict[str, Any]], current_state: Dict[str, Any]
    ) -> Dict[str, Any]:
        del current_state
        result: Dict[str, Any] = {
            "total_nodes": len(plan),
            "ui_nodes": 0,
            "available_resources": 0,
            "missing_resources": 0,
            "alternative_strategies": 0,
            "needs_manual_calibration": [],
            "resource_status": {},
            "recommendations": [],
        }
        manager = self.coordinate_manager
        for node in plan:
            if not isinstance(node, dict) or not node.get("ui_element"):
                continue
            result["ui_nodes"] += 1
            app = node.get("application") or "unknown"
            resource_id = f"{app}.{node['ui_element']}"
            try:
                available = bool(manager and manager.has_resource(resource_id))
            except Exception:
                available = False
            if available:
                result["available_resources"] += 1
                result["resource_status"][resource_id] = "available"
                try:
                    result["alternative_strategies"] += len(
                        manager.get_fallback_strategies(resource_id) or []
                    )
                except Exception:
                    pass
                continue
            result["missing_resources"] += 1
            # "unknown": no consta en ningun sitio; "missing": se conoce y falta calibrarlo.
            result["resource_status"][resource_id] = self._missing_resource_status(app, node["ui_element"])
            try:
                can_calibrate = bool(
                    manager and manager.can_calibrate_element(app, node["ui_element"])
                )
            except Exception:
                can_calibrate = False
            if can_calibrate:
                result["recommendations"].append(
                    f"Calibrar autom\u00e1ticamente: {resource_id}"
                )
            else:
                result["needs_manual_calibration"].append(resource_id)
                result["recommendations"].append(
                    f"Requiere calibraci\u00f3n manual: {resource_id}"
                )
        return result

    def _missing_resource_status(self, app: str, element: str) -> str:
        """Estado de un recurso que no se puede usar: ``unknown`` o ``missing``."""
        status_of = getattr(self.coordinate_manager, "element_status", None)
        try:
            return "unknown" if callable(status_of) and status_of(app, element) == "unknown" else "missing"
        except Exception:
            return "missing"

    def get_optimal_ui_strategy(
        self, action_id: str, resource_id: Optional[str] = None
    ) -> Dict[str, Any]:
        manager = self.coordinate_manager
        if manager is None:
            return {
                "action_id": action_id,
                "resource_id": resource_id,
                "resource_available": False,
                "priority": "low",
                "warning": "CoordinateManager no disponible",
            }
        try:
            strategy = manager.get_execution_strategy_for_action(action_id, resource_id)
            strategy = (
                dict(strategy) if isinstance(strategy, dict) else {"strategy": strategy}
            )
            if strategy.get("resource_available"):
                priority = "high"
            elif strategy.get("alternative_resources") or strategy.get(
                "alternative_methods"
            ):
                priority = "medium"
            else:
                priority = "low"
            strategy["priority"] = priority
            return strategy
        except Exception as exc:
            logger.warning("[PLANNER] Error obteniendo estrategia UI: %s", exc)
            return {
                "action_id": action_id,
                "resource_id": resource_id,
                "priority": "low",
                "error": str(exc),
            }

    def resolve_ui_conflicts(
        self, plan: List[Dict[str, Any]], current_state: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        del current_state
        resolved: List[Dict[str, Any]] = []
        manager = self.coordinate_manager
        for node in plan:
            if not isinstance(node, dict):
                continue
            ui_element = node.get("ui_element")
            app = node.get("application") or "unknown"
            if not ui_element or manager is None:
                resolved.append(node)
                if ui_element and manager is None:
                    unresolved = dict(node)
                    unresolved["ui_resolution_required"] = True
                    if resolved[-1] is node:
                        resolved[-1] = unresolved
                continue
            resource_id = f"{app}.{ui_element}"
            try:
                if manager.has_resource(resource_id):
                    resolved.append(node)
                    continue
                alternatives = manager.get_resource_alternatives(resource_id) or []
                if alternatives:
                    alt = dict(node)
                    alternative = alternatives[0]
                    # El elemento es el nombre del recurso alternativo, no su tipo ("button").
                    alt["ui_element"] = getattr(alternative, "name", None) or ui_element
                    alt["ui_resource_id"] = getattr(alternative, "id", resource_id)
                    alt["strategy"] = "alternative_resource"
                    resolved.append(alt)
                    continue
                fallbacks = manager.get_fallback_strategies(resource_id) or []
                if fallbacks:
                    alt = dict(node)
                    alt["strategy"] = "alternative_method"
                    alt["fallback_method"] = fallbacks[0]
                    alt["cost"] = _finite_nonnegative(alt.get("cost", 1.0), 1.0) + 1.0
                    resolved.append(alt)
                    continue
            except Exception as exc:
                logger.debug("[PLANNER] Error resolviendo UI %s: %s", resource_id, exc)
            unresolved = dict(node)
            unresolved["ui_resolution_required"] = True
            resolved.append(unresolved)
        return resolved

    def _insert_calibration_steps(self, plan: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Antepone la calibracion de una aplicacion a su primer paso con un recurso sin calibrar (12.7).

        Solo cuando hace falta y se puede: el paso sigue sin recurso tras
        buscarle alternativa, la aplicacion esta en el catalogo, le falta
        calibracion y existe la accion de calibrar. Entonces el paso deja de
        estar pendiente y depende de la calibracion, una sola por aplicacion.
        En cualquier otro caso el paso sigue marcado y el ejecutor bloquea el
        objetivo en vez de pulsar algo sin calibrar. Pasar dos veces el mismo
        plan no repite la calibracion.
        """
        present = {str(step.get("id")) for step in plan if isinstance(step, dict)}
        inserted: Dict[str, str] = {}
        result: List[Dict[str, Any]] = []
        for step in plan:
            app = str(step.get("application") or "").strip() if isinstance(step, dict) else ""
            if not app or not step.get("ui_resolution_required"):
                result.append(step)
                continue
            if app not in inserted:
                calibration = self._calibration_step(app)
                inserted[app] = str(calibration["id"]) if calibration else ""
                if calibration and inserted[app] not in present:
                    result.append(calibration)
            if inserted[app]:
                result.append(self._step_after_calibration(step, inserted[app]))
            else:
                result.append(step)
        return result

    @staticmethod
    def _step_after_calibration(step: Dict[str, Any], calibration_id: str) -> Dict[str, Any]:
        """Copia del paso que ya no espera su recurso: depende de la calibracion."""
        ready = dict(step)
        ready["ui_resolution_required"] = False
        ready["calibration_step"] = calibration_id
        dependencies = list(step.get("dependencies") or [])
        ready["dependencies"] = dependencies if calibration_id in dependencies else dependencies + [calibration_id]
        return ready

    def _calibration_step(self, app: str) -> Optional[Dict[str, Any]]:
        """Paso que calibra ``app``, o None si no hace falta o no se puede calibrar."""
        manager = getattr(getattr(self, "application_integrator", None), "application_manager", None)
        status_of = getattr(manager, "get_calibration_status", None)
        if not callable(status_of) or not self.action_exists(CALIBRATION_ACTION):
            return None
        try:
            status = status_of(app)
        except Exception as exc:
            logger.warning("[PLANNER] No se pudo consultar la calibracion de %s: %s", app, exc)
            return None
        if not isinstance(status, dict) or not status.get("registered") or not status.get("calibration_required"):
            return None
        return {
            "id": f"calibrate_{application_state_key(app)}",
            "name": f"Calibrar {app}",
            "action": CALIBRATION_ACTION,
            "type": "action",
            # El pipeline abre o reutiliza la aplicacion: no exige que este abierta.
            "parameters": {"app_name": app},
            "preconditions": [],
            "effects": [],
            "cost": 15.0,
            "application": app,
            "ui_element": None,
            "dependencies": [],
            "alternatives": [],
            # Con su capacidad, ningun otro paso de la aplicacion pasa por alternativa suya.
            "capability": "calibrate_ui",
            "action_category": "calibration",
            "metadata": {"inserted_for": "calibration_required", "capability": "calibrate_ui"},
        }

    def get_calibration_requirements(self, goal: Any = None) -> List[str]:
        '''Expone los requisitos de calibracion de un goal al planificador.'''
        calibrator = self.calibrator
        if calibrator is None:
            try:
                from src.hands.calibration.calibrator import get_enhanced_calibrator

                calibrator = get_enhanced_calibrator()
                self.calibrator = calibrator
                self.calibration_manager = getattr(calibrator, "calibration_manager", None)
            except Exception:
                calibrator = None
        if calibrator is None:
            return []
        method = getattr(calibrator, "get_calibration_requirements_for_goal", None)
        if not callable(method):
            return []
        try:
            result = method(goal)
        except Exception:
            return []
        if isinstance(result, (list, tuple)):
            return [str(item) for item in result]
        return []

    def get_calibration_requirements_for_goal(self, goal: Any = None) -> List[str]:
        return self.get_calibration_requirements(goal)

    def calibration_requirements_for_goal(self, goal: Any = None) -> List[str]:
        return self.get_calibration_requirements(goal)

    def check_ui_readiness(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Optional[Dict[str, Node]] = None,
    ) -> Dict[str, Any]:
        readiness: Dict[str, Any] = {
            "goal": getattr(goal, "id", None),
            "ui_ready": True,
            "missing_resources": [],
            "calibration_needed": [],
            "alternative_strategies": [],
            "recommendations": [],
        }
        manager = self.coordinate_manager
        nodes_map = (
            dict(available_nodes)
            if available_nodes is not None
            else dict(self.available_nodes)
        )
        for capability in self._safe_required_capabilities(goal):
            nodes = self._find_nodes_for_capability(
                capability, nodes_map, current_state
            )
            for node in nodes:
                app = getattr(node, "application", None)
                ui_element = getattr(node, "ui_element", None)
                if not app or not ui_element:
                    continue
                resource_id = f"{app}.{ui_element}"
                try:
                    if manager is not None and manager.has_resource(resource_id):
                        continue
                    readiness["ui_ready"] = False
                    if resource_id not in readiness["missing_resources"]:
                        readiness["missing_resources"].append(resource_id)
                    can_calibrate = bool(
                        manager and manager.can_calibrate_element(app, ui_element)
                    )
                    if can_calibrate:
                        readiness["calibration_needed"].append(resource_id)
                        readiness["recommendations"].append(
                            f"Auto-calibrar: {resource_id}"
                        )
                    else:
                        readiness["recommendations"].append(
                            f"Requiere calibraci\u00f3n manual: {resource_id}"
                        )
                    if manager is not None:
                        readiness["alternative_strategies"].extend(
                            manager.get_fallback_strategies(resource_id) or []
                        )
                except Exception:
                    readiness["ui_ready"] = False
                    if resource_id not in readiness["missing_resources"]:
                        readiness["missing_resources"].append(resource_id)
        for requirement in self.get_calibration_requirements(goal):
            if requirement not in readiness["calibration_needed"]:
                readiness["calibration_needed"].append(requirement)
            recommendation = f"Calibrar: {requirement}"
            if recommendation not in readiness["recommendations"]:
                readiness["recommendations"].append(recommendation)
        return readiness

    # ==================================================================
    # PLANES ALTERNATIVOS
    # ==================================================================

    def _find_alternative_plans_astar(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        original_plan: List[Dict[str, Any]],
    ) -> List[List[Dict[str, Any]]]:
        del goal
        alternatives: List[List[Dict[str, Any]]] = []
        for index, original_node in enumerate(original_plan):
            capability = str(original_node.get("action", original_node.get("id", "")))
            candidates = [
                node
                for node in available_nodes.values()
                if str(node.id) != str(original_node.get("id"))
                and self._node_type_value(node) in {"action", "task"}
                and self._same_capability_or_category(node, original_node)
            ]
            for candidate in sorted(
                candidates,
                key=lambda item: (
                    _finite_nonnegative(getattr(item, "cost", 1.0), 1.0),
                    str(item.id),
                ),
            )[:2]:
                if not self._candidate_preconditions_compatible(
                    candidate, current_state, original_plan[:index]
                ):
                    continue
                alt_plan = (
                    list(original_plan[:index])
                    + [self._convert_node_to_execution_node(candidate)]
                    + list(original_plan[index + 1 :])
                )
                if alt_plan != original_plan and alt_plan not in alternatives:
                    alternatives.append(alt_plan)
                if len(alternatives) >= 3:
                    return alternatives
        return alternatives

    def _find_alternatives_for_node(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        available_nodes: Dict[str, Node],
        original_plan: List[Dict[str, Any]],
        original_node: Dict[str, Any],
        position: int,
    ) -> List[List[Dict[str, Any]]]:
        del goal
        results: List[List[Dict[str, Any]]] = []
        for candidate in available_nodes.values():
            if str(candidate.id) == str(
                original_node.get("id")
            ) or self._node_type_value(candidate) not in {"action", "task"}:
                continue
            if not self._same_capability_or_category(candidate, original_node):
                continue
            if not self._candidate_preconditions_compatible(
                candidate, current_state, original_plan[:position]
            ):
                continue
            # Copias: el plan nuevo no comparte pasos con el que fallo.
            alt_plan = (
                copy.deepcopy(original_plan[:position])
                + [self._convert_node_to_execution_node(candidate)]
                + copy.deepcopy(original_plan[position + 1 :])
            )
            if alt_plan != original_plan:
                results.append(alt_plan)
        return results[:3]

    def _select_best_alternative(
        self,
        alternatives: List[List[Dict[str, Any]]],
        current_state: Dict[str, Any],
        goal: Goal,
        original_plan: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        del goal
        if not alternatives:
            return []
        original = original_plan or current_state.get("original_plan", [])
        scored: List[Tuple[float, int, List[Dict[str, Any]]]] = []
        for plan in alternatives:
            cost = sum(_finite_nonnegative(node.get("cost", 1.0), 1.0) for node in plan)
            similarity = self._calculate_plan_similarity(plan, original)
            compatibility = self._calculate_state_compatibility(plan, current_state)
            score = -(cost * 0.1) + similarity * 10.0 + compatibility * 5.0
            scored.append((score, len(plan), plan))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored[0][2]

    def _calculate_plan_similarity(
        self, alt_plan: List[Dict[str, Any]], original_plan: List[Dict[str, Any]]
    ) -> float:
        if not original_plan:
            return 1.0 if not alt_plan else 0.0
        compare_count = min(len(alt_plan), len(original_plan))
        matches = sum(
            1
            for index in range(compare_count)
            if alt_plan[index].get("action") == original_plan[index].get("action")
        )
        return matches / max(1, len(original_plan))

    def _calculate_state_compatibility(
        self, plan: List[Dict[str, Any]], current_state: Dict[str, Any]
    ) -> float:
        # Simula efectos declarativos en una copia para no puntuar cada paso contra
        # un estado congelado que aun no incluye los efectos de pasos anteriores.
        state = copy.deepcopy(current_state)
        checks = matches = 0
        for node in plan:
            for condition in node.get("preconditions", []) or []:
                checks += 1
                if self._evaluate_condition_with_state(condition, state):
                    matches += 1
            state = self._apply_declared_effects(state, node.get("effects", []))
        return matches / checks if checks else 1.0

    def _evaluate_condition_with_state(
        self, condition: Any, state: Dict[str, Any]
    ) -> bool:
        if not isinstance(condition, (str, dict)) or (isinstance(condition, dict) and "type" in condition):
            # ``Condition`` o diccionario tipado: implementacion unica (antes un
            # ``Condition`` era siempre falso y el tipo del diccionario se ignoraba).
            return evaluate_condition(condition, state)
        if isinstance(condition, dict):
            key = condition.get(
                "key", condition.get("state_key", condition.get("name"))
            )
            if not key:
                return False
            expected = condition.get("value", condition.get("equals", True))
            return state.get(str(key)) == expected
        condition = condition.strip()
        if not condition:
            return True
        if condition.startswith("not "):
            return not self._evaluate_condition_with_state(condition[4:].strip(), state)
        if condition in state:
            return bool(state[condition])
        app_states = state.get("application_states", {})
        if isinstance(app_states, dict):
            for prefix in ("chrome_", "app_"):
                if condition.startswith(prefix):
                    app_key, _, state_key = condition[len(prefix) :].partition("_")
                    candidate = app_states.get(app_key)
                    if isinstance(candidate, dict) and state_key:
                        return bool(candidate.get(state_key, False))
        if condition.startswith("ui_"):
            ui = state.get("ui_elements", {})
            return (
                isinstance(ui, dict) and condition[3:] in ui and bool(ui[condition[3:]])
            )
        # Desconocido no equivale a verdadero: una alternativa con precondiciones
        # que no se pueden comprobar no obtiene una puntuacion artificial.
        return False

    # ==================================================================
    # REPLANIFICACION
    # ==================================================================

    def replan(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        failed_plan: List[Dict[str, Any]],
        failed_node_index: int,
    ) -> PlanningResult:
        state = self._normalize_state(current_state)
        invalid = self._validate_goal_request(goal, 15.0)
        if invalid is None and not 0 <= failed_node_index < len(failed_plan):
            invalid = "\u00cdndice de nodo fallido inv\u00e1lido"
        if invalid:
            return PlanningResult(
                status=PlannerStatus.FAILED,
                goal=goal,
                current_state=state,
                warnings=[invalid],
            )
        failed_node = failed_plan[failed_node_index]
        # Solo valen alternativas que se pueden ejecutar y que son de la
        # aplicacion del objetivo.
        nodes, _ = self._plannable_nodes(self._get_available_nodes())
        alternatives = self._find_alternatives_for_node(
            goal,
            state,
            self._nodes_for_goal(goal, nodes),
            failed_plan,
            failed_node,
            failed_node_index,
        )
        if alternatives:
            best = self._select_best_alternative(
                alternatives, state, goal, original_plan=failed_plan
            )
            if best:
                result = PlanningResult(
                    status=PlannerStatus.COMPLETED,
                    plan=best,
                    plan_id=self._new_plan_id(),
                    goal=goal,
                    current_state=state,
                    quality=PlanQuality.SUBOPTIMAL,
                    alternatives=alternatives,
                    metadata={
                        "replan_from": failed_node.get("id"),
                        "alternatives_count": len(alternatives),
                        "replan_reason": "node_failure",
                        "partial_replan": True,
                    },
                )
                self._stamp_steps(result, goal)
                return result
        logger.info(
            "[PLANNER] Sin alternativa local; se intenta una planificacion completa"
        )
        # Plan entero desde el estado actual: lo ya hecho consta en ese estado.
        result = self.plan(goal, state, max_planning_time=15.0, find_alternatives=True)
        result.metadata["partial_replan"] = False
        result.metadata["replan_from"] = failed_node.get("id")
        if result.status == PlannerStatus.COMPLETED and self._starts_with_step(result.plan, failed_node):
            # Empezar por el paso que acaba de fallar, sin nada nuevo antes, es
            # repetir el fallo. Si el plan trae otro paso delante, el contexto cambia.
            result.status = PlannerStatus.FAILED
            result.plan = []
            result.warnings.insert(0, "El plan nuevo empieza por el paso que fall\u00f3")
        return result

    def _starts_with_step(self, plan: List[Dict[str, Any]], failed_node: Dict[str, Any]) -> bool:
        """True si ``plan`` empieza por la misma accion con los mismos parametros que ``failed_node``."""
        def signature(step: Dict[str, Any]) -> Tuple[Any, Any]:
            return (self._resolve_node_action_name(step) or step.get("id"), step.get("parameters") or {})

        first = plan[0] if plan else None
        return isinstance(first, dict) and signature(first) == signature(failed_node)

    # ==================================================================
    # CALIDAD / COSTES
    # ==================================================================

    def _evaluate_plan_quality(
        self, plan: List[Dict[str, Any]], current_state: Dict[str, Any], goal: Goal
    ) -> PlanQuality:
        del current_state, goal
        if not plan:
            return PlanQuality.OPTIMAL
        total_cost = sum(
            _finite_nonnegative(node.get("cost", 1.0), 1.0) for node in plan
        )
        if len(plan) <= 3 and total_cost <= 5:
            return PlanQuality.OPTIMAL
        if len(plan) <= 5 and total_cost <= 10:
            return PlanQuality.SUBOPTIMAL
        return PlanQuality.MINIMAL

    def _optimize_integrated_plan(
        self, result: PlanningResult, current_state: Dict[str, Any], goal: Goal
    ) -> PlanningResult:
        del current_state, goal
        original_length = len(result.plan)
        result.plan = self._remove_redundancies(result.plan)
        result.metadata["optimized"] = True
        result.metadata["original_length"] = original_length
        result.metadata["optimized_length"] = len(result.plan)
        return result

    @staticmethod
    def _remove_redundancies(plan: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        previous_key = None
        for node in plan:
            key = (node.get("id"), repr(node.get("parameters", {})), node.get("action"))
            if result and key == previous_key:
                continue
            result.append(node)
            previous_key = key
        return result

    def _ensure_learning_system(self) -> None:
        """El sistema de aprendizaje es uno por proceso: el que alimenta el registro de acciones."""
        if self.learning_system is None:
            from src.hands.planner.learning_system import get_learning_system

            self.learning_system = get_learning_system()

    def _with_learned_costs(self, nodes: Dict[str, Node]) -> Dict[str, Node]:
        """Los nodos con el coste corregido por lo aprendido; los del catalogo no se tocan."""
        adjustments = self.get_cost_adjustments()
        if not adjustments:
            return nodes
        from src.hands.planner.learning_system import learning_key

        result = dict(nodes)
        for node_id, node in nodes.items():
            action = (getattr(node, "metadata", None) or {}).get("action")
            delta = adjustments.get(learning_key(str(action), getattr(node, "application", None))) if action else None
            if delta:
                result[node_id] = copy.copy(node)
                result[node_id].cost = max(0.0, _finite_nonnegative(node.cost, 1.0) + delta)
        return result

    def _ensure_optimization_systems(self) -> None:
        self._ensure_learning_system()
        if self.optimization_manager is None:
            try:
                try:
                    from src.hands.planner.optimization import OptimizationManager
                except ImportError:
                    from src.hands.planner.optimization import OptimizationManager
                self.optimization_manager = OptimizationManager(self)
            except Exception as exc:
                logger.debug("[PLANNER] OptimizationManager no disponible: %s", exc)

    # ==================================================================
    # APLICACIONES
    # ==================================================================

    @staticmethod
    def _step_parameters(node: Node, metadata: Any) -> Any:
        """Parametros del paso: los de la accion registrada si el nodo la lleva."""
        if isinstance(metadata, dict) and metadata.get("plannable") is True and metadata.get("action"):
            return metadata.get("action_parameters") or {}
        return getattr(node, "parameters", {}) or {}

    def _nodes_for_planning(
        self, nodes: Dict[str, Node], own_catalog: bool
    ) -> Tuple[Dict[str, Node], List[Dict[str, Any]]]:
        """Registra ``nodes`` en el catalogo y devuelve con cuales se planifica.

        Con el catalogo propio solo valen las capacidades con accion real
        (3.8.7.1); los nodos que da quien llama se usan tal cual.
        """
        self.available_nodes.update(nodes)
        return self._plannable_nodes(nodes) if own_catalog else (nodes, [])

    def _plannable_nodes(
        self, nodes: Dict[str, Node]
    ) -> Tuple[Dict[str, Node], List[Dict[str, Any]]]:
        """Quita las capacidades de aplicacion sin accion real o sin soporte del SO (3.8.7.1).

        Devuelve los nodos con los que se planifica y las capacidades que se
        quedan fuera con su motivo. Si no se puede comprobar, no se quita nada.
        """
        integrator = self.application_integrator
        usable: Dict[str, Node] = nodes
        missing: List[Dict[str, Any]] = []
        if integrator is not None:
            try:
                plannable, unsupported = integrator.split_plannable_nodes(nodes)
                usable, missing = dict(plannable), list(unsupported)
            except Exception as exc:
                logger.warning(
                    "[PLANNER] No se pudieron comprobar las capacidades planificables: %s", exc
                )
                return nodes, []
        usable, without_action = self._drop_unregistered(usable)
        return self._with_learned_costs(usable), missing + without_action

    def _drop_unregistered(
        self, nodes: Dict[str, Node]
    ) -> Tuple[Dict[str, Node], List[Dict[str, Any]]]:
        """Quita los pasos propios cuya accion no esta registrada.

        Un paso asi no se puede ejecutar: dejarlo hacia que A* y el plan
        determinista lo eligieran (``chrome.activate`` ganaba a la apertura
        real). Las capacidades de aplicacion las decide ``_plannable_nodes``; un
        nodo con su propia funcion se conserva. Sin registro no se quita nada.
        """
        if self._get_action_registry() is None:
            return nodes, []
        kept: Dict[str, Node] = {}
        dropped: List[Dict[str, Any]] = []
        for node_id, node in nodes.items():
            action = self._unregistered_action(node)
            if action is None:
                kept[node_id] = node
            else:
                dropped.append({"node_id": node_id, "action": action, "reason_code": "action_missing"})
        return kept, dropped

    def _unregistered_action(self, node: Node) -> Optional[str]:
        """Nombre de la accion que le falta a un paso propio, o None si se puede ejecutar."""
        metadata = getattr(node, "metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        if self._node_type_value(node) not in {"action", "task"} \
                or metadata.get("source") == "application_knowledge":
            return None
        node_id = str(getattr(node, "id", ""))
        action = self._resolve_node_action_name({
            "id": node_id,
            "action": node_id,
            "metadata": metadata,
            "execute_callback": getattr(node, "execute_callback", None),
        })
        return action if action and not self.action_exists(action) else None

    def _goal_application(self, goal: Goal) -> str:
        """Clave de estado de la aplicacion de un objetivo de abrir o cerrar ("" si es otro).

        El destino se resuelve en el catalogo: "Google Chrome" y "chrome" son la
        misma aplicacion y dan la clave que usan sus nodos y el ejecutor.
        """
        if str(getattr(goal, "type", "")).lower() not in {"open_application", "close_application"}:
            return ""
        return application_state_key(
            self._goal_catalog_application(goal) or self._goal_target_string(goal)
        )

    def _goal_catalog_application(self, goal: Goal) -> Optional[str]:
        """Nombre en el catalogo de la aplicacion que nombra el objetivo, o None."""
        target = self._goal_target_string(goal)
        manager = getattr(getattr(self, "application_integrator", None), "application_manager", None)
        try:
            application = manager.get_application(target) if manager is not None and target else None
        except Exception as exc:
            logger.debug("[PLANNER] No se pudo resolver la aplicacion %s: %s", target, exc)
            application = None
        name = getattr(application, "name", None)
        return str(name) if name else None

    def _nodes_for_goal(self, goal: Goal, nodes: Dict[str, Node]) -> Dict[str, Node]:
        """Nodos con los que se puede cumplir el objetivo.

        Abrir o cerrar una aplicacion solo usa sus nodos y los que no son de
        ninguna: antes entraba el paso mas barato de cualquier aplicacion.
        """
        application = self._goal_application(goal)
        if not application:
            return nodes
        return {
            node_id: node
            for node_id, node in nodes.items()
            if self._node_application(node) in ("", application)
        }

    @staticmethod
    def _node_application(node: Any) -> str:
        """Clave de estado de la aplicacion de un nodo ("" si no es de ninguna)."""
        metadata = getattr(node, "metadata", None)
        declared = metadata.get("application") if isinstance(metadata, dict) else None
        return application_state_key(getattr(node, "application", None) or declared)

    def get_plannable_application_capabilities(
        self, app_name: str, window_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Capacidades de ``app_name`` con accion real, SO disponible y recursos vigentes."""
        integrator = self.application_integrator
        return [] if integrator is None else list(integrator.get_plannable_capabilities(app_name, window_id))

    def explain_missing_capability(
        self, app_name: str, capability: str, window_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        """Que falta para usar ``capability`` en ``app_name`` (``None`` si nada falta)."""
        integrator = self.application_integrator
        return None if integrator is None else integrator.explain_missing_capability(app_name, capability, window_id)

    def get_application_ui_relation(
        self, app_name: str, window_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """Elementos observados de ``app_name``, la accion que los pulsa y a donde llevan (3.8.7.3)."""
        integrator = self.application_integrator
        return {} if integrator is None else integrator.get_ui_relation(app_name, window_id)

    def load_application_knowledge(self) -> None:
        integrator = self.application_integrator
        if integrator is None:
            return
        try:
            manager = getattr(integrator, "application_manager", None)
            applications = getattr(manager, "applications", {}) or {}
            if not isinstance(applications, dict):
                logger.warning(
                    "[PLANNER] El gestor de aplicaciones no expone un diccionario applications"
                )
                return
        except Exception as exc:
            logger.warning(
                "[PLANNER] No se pudo acceder al conocimiento de aplicaciones: %s", exc
            )
            return
        for app_name in applications:
            try:
                nodes = integrator.convert_application_to_nodes(str(app_name)) or []
                for node in nodes:
                    node_id = getattr(node, "id", None)
                    if isinstance(node_id, str) and node_id.strip():
                        self.available_nodes[node_id] = node
            except Exception as exc:
                logger.warning(
                    "[PLANNER] Error cargando aplicacion %s: %s", app_name, exc
                )

    def get_applications_by_capability(self, capability_name: str) -> List[str]:
        integrator = self.application_integrator
        if integrator is None:
            return []
        try:
            try:
                from src.hands.apps.applications_core import ApplicationCapability
            except ImportError:
                from src.hands.apps.applications_core import ApplicationCapability
            capability = ApplicationCapability(capability_name)
            return list(integrator.get_applications_by_capability(capability) or [])
        except Exception as exc:
            logger.warning("[PLANNER] Capacidad no valida %s: %s", capability_name, exc)
            try:
                return list(
                    integrator.get_applications_by_capability(capability_name) or []
                )
            except Exception:
                return []

    def get_application_capabilities(self, app_name: str) -> Dict[str, Any]:
        if self.application_integrator is None:
            return {}
        try:
            capabilities = self.application_integrator.get_application_capabilities(
                app_name
            )
            return capabilities if isinstance(capabilities, dict) else {}
        except Exception as exc:
            logger.warning(
                "[PLANNER] Error obteniendo capacidades de %s: %s", app_name, exc
            )
            return {}

    def get_application_capabilities_as_list(self, app_name: str) -> List[str]:
        """Expone las capacidades de una aplicacion en formato consumible por el
        planificador: una lista de identificadores canonicos de capacidad.

        Reutiliza el contrato canonico :meth:`get_application_capabilities` (no
        duplica logica) y transforma ese dict -cuyas claves son nombres
        especificos de la aplicacion- a una lista de los identificadores
        canonicos de capacidad (``descriptor["capability"]``) que el planificador
        consume en la fase de planificacion. Normaliza con :func:`_slug` para
        coincidir con el vocabulario canonico usado en
        :meth:`_node_provides_capability`.

        Maneja el ausente -integrador no disponible, aplicacion desconocida o
        aplicacion conocida sin capacidades declaradas- devolviendo ``[]`` en
        lugar de lanzar ni devolver estructuras parciales.
        """
        capabilities = self.get_application_capabilities(app_name)
        if not isinstance(capabilities, dict) or not capabilities:
            return []
        identifiers: List[str] = []
        seen: set = set()
        for descriptor in capabilities.values():
            if not isinstance(descriptor, dict):
                continue
            identifier = _slug(descriptor.get("capability"))
            if identifier and identifier not in seen:
                identifiers.append(identifier)
                seen.add(identifier)
        return identifiers

    def trace_application_capability_to_action(
        self,
        app_name: str,
        capability: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Trazabilidad aplicacion -> capability -> accion.

        Documenta, para cada capability expuesta por ``app_name``, los nodos de
        accion que la proporcionan y si la accion efectiva esta registrada en
        el ``ActionRegistry``.

        Es la union de las verificaciones ya existentes, sin duplicar logica:

        * ``get_application_capabilities_as_list`` (3.3.3.1) expone los
          identificadores canonicos de capability de la aplicacion.
        * ``_node_provides_capability`` resuelve el matching capability -> nodo.
        * ``_resolve_node_action_name`` y ``action_exists`` (3.3.3.2) verifican
          que la accion efectiva del nodo esta registrada.

        A diferencia de ``_find_nodes_for_capability``, esta trazabilidad NO
        aplica el filtro de estado (``can_execute``): documenta que capacidades
        y acciones *existen*, no cuales son ejecutables en un estado concreto.
        Los nodos se restringen a la aplicacion solicitada (normalizacion
        insensible a mayusculas/minusculas) para evitar fugas entre aplicaciones
        (p.ej. ``spotify_open`` al trazar la capability ``open`` de Chrome).

        Args:
            app_name: Nombre de la aplicacion a trazar.
            capability: Si se pasa, traza solo esa capability en lugar de todas
                las expuestas por la aplicacion.

        Returns:
            Dict con ``application``, ``available`` (True si la aplicacion
            expone capabilities) y ``capabilities``: lista ordenada de entries,
            cada una con ``capability``, ``providing_nodes``
            (cada nodo: ``node_id``, ``action_name``, ``action_exists``,
            ``action_category``, ``category_action_exists``, ``source``),
            ``implemented_actions`` (acciones registradas que la cuben) y
            ``covered`` (``True`` si alguna accion registrada implementa la
            capability).
        """
        result: Dict[str, Any] = {
            "application": app_name,
            "available": False,
            "capabilities": [],
        }
        available_nodes = self._get_available_nodes()
        capabilities = (
            [capability] if capability else self.get_application_capabilities_as_list(app_name)
        )
        result["available"] = bool(capabilities)
        if not capabilities:
            return result

        app_key = self._normalize_identifier(app_name)
        for cap in capabilities:
            entry: Dict[str, Any] = {
                "capability": cap,
                "providing_nodes": [],
                "implemented_actions": set(),
                "covered": False,
                "covering_action": None,
            }
            for node in available_nodes.values():
                if self._node_type_value(node) not in {"action", "task"}:
                    continue
                node_app = self._normalize_identifier(
                    getattr(node, "application", None) or ""
                )
                if node_app != app_key:
                    continue
                if not self._node_provides_capability(node, cap):
                    continue
                action_name = self._resolve_node_action_name(
                    {
                        "id": str(getattr(node, "id", "")),
                        "action": str(getattr(node, "id", "")),
                        "metadata": getattr(node, "metadata", {}) or {},
                    }
                )
                action_category = getattr(node, "action_category", None)
                node_action_exists = bool(action_name) and self.action_exists(action_name)
                category_exists = bool(action_category) and self.action_exists(action_category)
                if node_action_exists:
                    entry["implemented_actions"].add(action_name)
                if category_exists:
                    entry["implemented_actions"].add(action_category)
                entry["providing_nodes"].append(
                    {
                        "node_id": str(getattr(node, "id", "")),
                        "action_name": action_name,
                        "action_exists": node_action_exists,
                        "action_category": action_category,
                        "category_action_exists": category_exists,
                        "source": (getattr(node, "metadata", {}) or {}).get("source"),
                    }
                )
            if entry["implemented_actions"]:
                entry["covering_action"] = sorted(entry["implemented_actions"])[0]
            entry["covered"] = bool(entry["implemented_actions"])
            entry["implemented_actions"] = sorted(entry["implemented_actions"])
            result["capabilities"].append(entry)
        return result

    def find_application_for_goal(self, goal: Goal) -> Optional[str]:
        goal_type = str(getattr(goal, "type", "")).lower()
        if goal_type in {"open_application", "close_application"}:
            # La aplicacion es la que nombra el objetivo, no la primera de su tipo.
            return self._goal_catalog_application(goal)
        type_mapping = {
            "navigate": ["browser"],
            "navigate_stream": ["browser", "streaming"],
            "search": ["browser", "media"],
            "play": ["media"],
            "open_application": ["desktop", "browser", "media"],
            "development": ["editor"],
            "streaming": ["streaming"],
        }
        try:
            manager = getattr(self.application_integrator, "application_manager", None)
            if manager is None:
                return None
            for app_type in type_mapping.get(goal_type, []):
                method = getattr(manager, "get_applications_by_type", None)
                apps = method(app_type) if callable(method) else []
                if apps:
                    name = getattr(apps[0], "name", None)
                    if name:
                        return str(name)
            apps = getattr(manager, "applications", {}) or {}
            if isinstance(apps, dict):
                requested = self._safe_required_capabilities(goal)
                for app_name, app in apps.items():
                    checker = getattr(app, "is_capable", None)
                    if not callable(checker):
                        continue
                    for capability in requested:
                        try:
                            if checker(capability):
                                return str(getattr(app, "name", app_name))
                        except Exception:
                            continue
        except Exception as exc:
            logger.debug("[PLANNER] Error buscando aplicacion: %s", exc)
        return None

    def build_application_aware_plan(
        self, goal: Goal, current_state: Dict[str, Any]
    ) -> PlanningResult:
        self.load_application_knowledge()
        target_app = self.find_application_for_goal(goal)
        if not target_app:
            result = self._create_plan(
                goal,
                self._normalize_state(current_state),
                self._get_available_nodes(),
                30.0,
            )
            result.metadata["application_used"] = None
            result.metadata["application_capabilities"] = []
            return result
        normalized_app = _normalize_text(target_app)
        nodes = {
            node_id: node
            for node_id, node in self.available_nodes.items()
            if _normalize_text(getattr(node, "application", "")) == normalized_app
        }
        if not nodes:
            nodes = self._get_available_nodes()
        nodes, missing = self._plannable_nodes(nodes)
        result = self._create_plan(
            goal, self._normalize_state(current_state), nodes, 30.0
        )
        result.metadata["capabilities_missing"] = missing
        result.metadata["application_used"] = target_app
        result.metadata["application_capabilities"] = (
            self.get_application_capabilities_as_list(target_app)
        )
        return result

    # ==================================================================
    # VERIFICACION DE ACCIONES EXISTENTES (3.3.3.2)
    # ==================================================================

    def _get_action_registry(self) -> Optional[Any]:
        """Obtiene el ActionRegistry disponible a traves del executor o directamente.

        Reutiliza el registro del executor cuando existe; en caso contrario
        intenta resolverlo mediante la funcion de acceso global.  Si en ningun
        caso esta disponible, devuelve ``None`` para que los llamadores
        preserven el plan sin filtrar (modo paso seguro).
        """
        executor = getattr(self, "executor", None)
        registry = getattr(executor, "action_registry", None) if executor else None
        if registry is not None:
            return registry
        try:
            from src.hands.actions.action_registry import get_action_registry

            return get_action_registry()
        except Exception as exc:  # pragma: no cover - zona defensiva
            logger.debug("[PLANNER] ActionRegistry no disponible: %s", exc)
            return None

    def action_exists(self, action_name: str) -> bool:
        """Verifica si *action_name* esta registrada en el ActionRegistry."""
        if not isinstance(action_name, str) or not action_name.strip():
            return False
        registry = self._get_action_registry()
        if registry is None:
            return False
        try:
            return registry.get_action(action_name) is not None
        except Exception as exc:
            logger.debug("[PLANNER] Error verificando accion %s: %s", action_name, exc)
            return False

    @staticmethod
    def _resolve_node_action_name(node: Dict[str, Any]) -> Optional[str]:
        """Determina el nombre de accion efectivo de un paso de plan.

        Replica la logica de resolucion de ``Executor._execute_node_action``:

        * Si el nodo dispone de ``execute_callback``, no necesita estar en el
          ActionRegistry -> devuelve ``None``.
        * En caso contrario, resuelve el nombre mediante
          ``metadata["action_name"]`` / ``metadata["action"]`` (cuando el
          ``action`` del nodo coincide con su ``id``) o, por defecto, el
          ``id`` del nodo.
        """
        if not isinstance(node, dict):
            return None
        metadata = node.get("metadata", {})
        if not isinstance(metadata, dict):
            metadata = {}

        callback = node.get("execute_callback") or metadata.get("execute_callback")
        if callable(callback):
            return None

        action_name = node.get("action")
        node_id = node.get("id")
        explicit_action = metadata.get("action_name") or metadata.get("action")
        if explicit_action and (
            not action_name or str(action_name) == str(node_id)
        ):
            action_name = explicit_action
        action_name = action_name or node_id
        return str(action_name) if action_name else None

    def validate_plan_actions(
        self, plan: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Verifica que las acciones de *plan* existen en el ActionRegistry.

        Un paso se considera **valido** cuando:

        * Tiene ``execute_callback`` (ejecutable sin registro), o
        * Su nombre de accion efectivo esta registrado en el ActionRegistry.

        Devuelve un diccionario con la informacion de verificacion.
        """
        steps = plan if isinstance(plan, list) else []
        total_steps = len(steps)
        registry = self._get_action_registry()
        existing: List[str] = []
        nonexistent: List[str] = []
        steps_with_callback = 0

        for step in steps:
            if not isinstance(step, dict):
                continue
            action_name = self._resolve_node_action_name(step)
            if action_name is None:
                steps_with_callback += 1
                continue
            if registry is None:
                # Sin ActionRegistry no se puede verificar: no se marca como
                # inexistente (modo paso seguro).
                existing.append(action_name)
                continue
            if self.action_exists(action_name):
                existing.append(action_name)
            else:
                nonexistent.append(action_name)

        return {
            "total_steps": total_steps,
            "valid_steps": len(existing) + steps_with_callback,
            "nonexistent_actions": nonexistent,
            "existing_actions": existing,
            "steps_with_callback": steps_with_callback,
            "valid": len(nonexistent) == 0,
            "registry_available": registry is not None,
        }

    def filter_existing_actions(
        self, plan: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Filtra los pasos de *plan* cuyas acciones no existen en el ActionRegistry.

        Conserva los pasos que tienen ``execute_callback`` o cuyo nombre de
        accion efectivo esta registrado.  El plan original no se modifica.
        """
        filtered, _ = self._filter_plan_actions(plan)
        return filtered

    def _filter_plan_actions(
        self, plan: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Filtra pasos con acciones inexistentes del plan.

        Retorna una tupla ``(plan_filtrado, acciones_eliminadas)``.  Cuando el
        ActionRegistry no esta disponible, el plan se conserva sin cambios.
        """
        registry = self._get_action_registry()
        if registry is None:
            return plan, []

        filtered: List[Dict[str, Any]] = []
        removed: List[str] = []
        for step in plan or []:
            if not isinstance(step, dict):
                continue
            action_name = self._resolve_node_action_name(step)
            if action_name is None:
                filtered.append(step)
                continue
            if self.action_exists(action_name):
                filtered.append(step)
            else:
                removed.append(action_name)
                logger.warning(
                    "[PLANNER] Accion inexistente filtrada del plan: %s",
                    action_name,
                )
        return filtered, removed

    def is_application_available(self, app_name: str) -> bool:
        try:
            try:
                from src.hands.apps.application_preflight import ApplicationPreflight
            except ImportError:
                from src.hands.apps.application_preflight import ApplicationPreflight
            result = ApplicationPreflight().check(
                {"name": app_name, "app_id": ""}
            )
            return bool(isinstance(result, dict) and result.get("allowed", False))
        except Exception as exc:
            logger.warning("[PLANNER] Error verificando %s: %s", app_name, exc)
            return False

    def get_application_ui_requirements(
        self, app_name: str, capability: str
    ) -> List[str]:
        if self.application_integrator is None:
            return []
        try:
            try:
                from src.hands.apps.applications_core import ApplicationCapability

                capability_obj: Any = ApplicationCapability(capability)
            except (ImportError, ValueError, TypeError):
                capability_obj = capability
            return list(
                self.application_integrator.get_ui_elements_for_capability(
                    app_name, capability_obj
                )
                or []
            )
        except Exception as exc:
            logger.warning("[PLANNER] Error obteniendo requisitos UI: %s", exc)
            return []

    # ==================================================================
    # ESTADISTICAS / DELEGACION DE EJECUCION COMPATIBLE
    # ==================================================================

    def get_planning_stats(self) -> Dict[str, Any]:
        if not self.planning_history:
            return {
                "total_plans": 0,
                "successful_plans": 0,
                "success_rate": 0.0,
                "average_planning_time": 0.0,
                "average_plan_length": 0.0,
                "last_planning": None,
            }
        history = list(self.planning_history)
        total = len(history)
        successful = sum(1 for item in history if item.get("success", False))
        return {
            "total_plans": total,
            "successful_plans": successful,
            "success_rate": successful / total,
            "average_planning_time": sum(
                _finite_nonnegative(item.get("execution_time", 0.0), 0.0)
                for item in history
            )
            / total,
            "average_plan_length": sum(
                int(item.get("plan_length", 0)) for item in history
            )
            / total,
            "last_planning": copy.deepcopy(history[-1]),
        }

    def execute_plan(
        self, plan: List[Dict[str, Any]], plan_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Delegacion explicita legacy. Nunca ejecuta acciones dentro del Planner."""
        if self.executor is None:
            return {
                "plan_id": plan_id,
                "execution_status": "not_executed",
                "execution_time": 0.0,
                "success": False,
                "error": "No hay executor configurado",
            }
        try:
            executor_method = getattr(self.executor, "execute_plan", None)
            if callable(executor_method):
                raw = executor_method(plan, plan_id=plan_id)
            elif callable(self.executor):
                raw = self.executor(plan)
            else:
                return {
                    "plan_id": plan_id,
                    "execution_status": "not_executed",
                    "execution_time": 0.0,
                    "success": False,
                    "error": "El executor no expone una API compatible",
                }
            if isinstance(raw, dict):
                success = bool(raw.get("success", False))
                elapsed = _finite_nonnegative(raw.get("execution_time", 0.0), 0.0)
                error = raw.get("error")
            else:
                success = bool(raw)
                elapsed = 0.0
                error = None if success else "El executor no confirm\u00f3 el \u00e9xito"
            return {
                "plan_id": plan_id,
                "execution_status": "success" if success else "failed",
                "execution_time": elapsed,
                "success": success,
                "error": error,
            }
        except Exception as exc:
            logger.exception("[PLANNER] El executor externo fallo")
            return {
                "plan_id": plan_id,
                "execution_status": "failed",
                "execution_time": 0.0,
                "success": False,
                "error": str(exc),
            }

    def record_execution_result(
        self,
        plan: List[Dict[str, Any]],
        execution_time: float,
        success: bool,
        context: Dict[str, Any],
    ) -> None:
        """Registra feedback tras una ejecucion externa real; plan() no lo simula."""
        elapsed = _finite_nonnegative(execution_time, 0.0)
        if self.optimization_manager is not None and callable(
            getattr(self.optimization_manager, "record_execution_result", None)
        ):
            try:
                self.optimization_manager.record_execution_result(
                    plan, elapsed, bool(success), context
                )
            except Exception:
                logger.exception(
                    "[PLANNER] No se pudo registrar resultado en OptimizationManager"
                )
        if self.learning_system is not None:
            method = getattr(self.learning_system, "record_plan_execution", None)
            if callable(method):
                try:
                    plan_id = (
                        str(context.get("plan_id", ""))
                        if isinstance(context, dict)
                        else ""
                    )
                    method(
                        plan_id=plan_id or self._new_plan_id(),
                        goal_id=(
                            context.get("goal_id")
                            if isinstance(context, dict)
                            else None
                        ),
                        plan=[
                            str(node.get("id", node.get("action", ""))) for node in plan
                        ],
                        success=bool(success),
                        execution_time=elapsed,
                        total_estimated_cost=sum(
                            _finite_nonnegative(node.get("cost", 1.0), 1.0)
                            for node in plan
                        ),
                        context=dict(context or {}),
                    )
                except Exception:
                    logger.exception(
                        "[PLANNER] No se pudo registrar feedback de aprendizaje"
                    )

    def get_optimization_stats(self) -> Dict[str, Any]:
        if self.optimization_manager is None:
            return {"optimization_available": False}
        try:
            result = self.optimization_manager.get_optimization_stats()
            return (
                result
                if isinstance(result, dict)
                else {"optimization_available": True, "stats": result}
            )
        except Exception as exc:
            return {"optimization_available": False, "error": str(exc)}

    def clear_optimization_cache(self) -> None:
        method = (
            getattr(self.optimization_manager, "clear_cache", None)
            if self.optimization_manager
            else None
        )
        if callable(method):
            method()

    def enable_optimization(self, optimization_type: str, enabled: bool = True) -> None:
        if self.optimization_manager is None:
            self._ensure_optimization_systems()
        if self.optimization_manager is None:
            return
        try:
            try:
                from src.hands.planner.optimization import OptimizationType
            except ImportError:
                from src.hands.planner.optimization import OptimizationType
            selected = OptimizationType(optimization_type)
            self.optimization_manager.enable_optimization(selected, bool(enabled))
        except Exception as exc:
            logger.warning("[PLANNER] Error configurando optimizacion: %s", exc)

    def export_optimization_data(self, filepath: str) -> None:
        method = (
            getattr(self.optimization_manager, "export_optimization_data", None)
            if self.optimization_manager
            else None
        )
        if callable(method):
            method(filepath)

    def import_optimization_data(self, filepath: str) -> None:
        method = (
            getattr(self.optimization_manager, "import_optimization_data", None)
            if self.optimization_manager
            else None
        )
        if callable(method):
            method(filepath)

    def get_optimization_recommendations(self) -> List[str]:
        stats = self.get_optimization_stats()
        recommendations: List[str] = []
        if stats.get("cache_hit_rate", 0) < 0.1 and stats.get(
            "optimization_available", True
        ):
            recommendations.append("Revisar la reutilizaci\u00f3n de rutas en cach\u00e9")
        return recommendations

    # ==================================================================
    # UTILIDADES INTERNAS
    # ==================================================================

    def _record_planning_history(
        self,
        goal: Goal,
        current_state: Dict[str, Any],
        result: PlanningResult,
        method: str,
    ) -> None:
        record = {
            "timestamp": time.time(),
            "goal_id": getattr(goal, "id", None),
            "goal_type": getattr(goal, "type", None),
            "plan_length": len(result.plan),
            "execution_time": result.execution_time,
            "quality": result.quality.value,
            "alternatives_found": len(result.alternatives),
            "current_state": copy.deepcopy(current_state),
            "success": result.status == PlannerStatus.COMPLETED,
            "status": result.status.value,
            "method": method,
            "plan_id": result.plan_id,
        }
        self.planning_history.append(record)
        del self.planning_history[:-MAX_PLANNING_HISTORY]  # cada uno lleva una copia del estado
        # Importante: no se llama a record_plan_execution aqui. Que exista un plan
        # no demuestra que haya sido ejecutado ni que sus acciones hayan tenido exito.

    def _get_default_state(self) -> Dict[str, Any]:
        return {
            "timestamp": time.time(),
            "application_states": {},
            "ui_elements": {},
            "available_actions": [],
            "last_actions": [],
            "constraints": [],
        }

    @staticmethod
    def _safe_required_capabilities(goal: Goal) -> List[str]:
        try:
            value = goal.get_required_capabilities()
        except Exception:
            value = getattr(goal, "required_capabilities", [])
        raw = _as_values(value)
        result: List[str] = []
        seen: set[str] = set()
        for item in raw:
            text = str(getattr(item, "value", item) or "").strip()
            if text and text.lower() not in seen:
                result.append(text)
                seen.add(text.lower())
        return result

    @staticmethod
    def _is_goal_expired(goal: Goal) -> bool:
        deadline = getattr(goal, "deadline", None)
        if deadline is not None:
            try:
                if float(deadline) < time.time():
                    return True
            except (TypeError, ValueError, OverflowError):
                pass
        method = getattr(goal, "is_expired", None)
        if callable(method):
            try:
                return bool(method())
            except Exception:
                return False
        return False

    def _is_goal_achieved(self, goal: Goal, current_state: Dict[str, Any]) -> bool:
        application = self._goal_application(goal)
        if application:
            # Con la clave del catalogo: el destino "Google Chrome" y el estado
            # "chrome_open" hablan de la misma aplicacion.
            is_open = bool(current_state.get(f"{application}_open", False))
            return is_open if str(getattr(goal, "type", "")).lower() == "open_application" else not is_open
        method = getattr(goal, "is_achieved", None)
        if callable(method):
            try:
                return bool(method(current_state))
            except Exception:
                logger.debug(
                    "[PLANNER] No se pudo evaluar logro del objetivo", exc_info=True
                )
        metadata = getattr(goal, "metadata", {}) or {}
        criteria = metadata.get("target_state") if isinstance(metadata, dict) else None
        if isinstance(criteria, dict):
            return all(
                current_state.get(key) == value for key, value in criteria.items()
            )
        return False

    @staticmethod
    def _node_type_value(node: Any) -> str:
        value = getattr(getattr(node, "type", None), "value", getattr(node, "type", ""))
        return str(value).strip().lower()

    @staticmethod
    def _status_value(status: Any) -> str:
        return (
            str(getattr(status, "value", status if status is not None else ""))
            .strip()
            .lower()
        )

    @staticmethod
    def _normalize_identifier(value: Any) -> str:
        return _normalize_text(value).replace(" ", "_").replace("-", "_")

    @staticmethod
    def _state_node_matches_context(node: Node, current_state: Dict[str, Any]) -> bool:
        requirements = getattr(node, "state_requirements", None)
        if isinstance(requirements, dict) and requirements:
            return all(
                current_state.get(key) == value for key, value in requirements.items()
            )
        metadata = getattr(node, "metadata", {}) or {}
        if isinstance(metadata, dict):
            requirements = metadata.get("state_requirements")
            if isinstance(requirements, dict) and requirements:
                return all(
                    current_state.get(key) == value
                    for key, value in requirements.items()
                )
        return False

    def _node_can_satisfy_goal(self, node: Node, goal: Goal) -> bool:
        goal_type = str(getattr(goal, "type", "")).lower()
        text = " ".join(
            (
                str(getattr(node, "id", "")),
                str(getattr(node, "name", "")),
                str(getattr(node, "description", "")),
                " ".join(map(str, _as_values(getattr(node, "effects", [])))),
            )
        ).lower()
        target = self._goal_target_string(goal).lower()
        keywords = {
            "navigate": (
                "navigate",
                "destination",
                "loaded",
                "url_changed",
                "navigated_to",
            ),
            "navigate_stream": (
                "navigate",
                "stream",
                "loaded",
                "destination",
                "navigated_to",
            ),
            "search": ("search", "result", "found"),
            "open_application": ("open", "active", "running", "launched"),
            "close_application": ("close", "closed", "stopped"),
        }.get(goal_type, (goal_type,) if goal_type else ())
        if target and target in text:
            return True
        return any(keyword in text for keyword in keywords if keyword)

    def _goal_satisfied_by_effects(self, effects: Any, goal: Goal) -> bool:
        goal_type = str(getattr(goal, "type", "")).lower()
        target = self._goal_target_string(goal).lower()
        values = [self._effect_name(item).lower() for item in _as_values(effects)]
        if goal_type in {"navigate", "navigate_stream", "navigate_to_entity"}:
            return any(
                any(
                    token in effect
                    for token in (
                        "url_changed",
                        "destination_loaded",
                        "navigated",
                        "loaded",
                    )
                )
                for effect in values
            )
        if goal_type == "search":
            return any(
                "search" in effect or "result" in effect or "found" in effect
                for effect in values
            )
        if goal_type == "open_application":
            return any(
                "open" in effect or "active" in effect or "running" in effect
                for effect in values
            )
        if goal_type == "close_application":
            return any("closed" in effect or "stopped" in effect for effect in values)
        return bool(target and any(target in effect for effect in values))

    @staticmethod
    def _effects_support_preconditions(effects: Any, preconditions: Any) -> bool:
        return Planner._facts_support_conditions(
            _as_values(effects), _as_values(preconditions)
        )

    @staticmethod
    def _facts_support_conditions(
        facts: Iterable[Any], conditions: Iterable[Any]
    ) -> bool:
        fact_values: set[str] = set()
        for fact in facts or []:
            if isinstance(fact, dict):
                key = fact.get("key", fact.get("state_key", fact.get("name")))
                if key is not None:
                    fact_values.add(str(key).lower())
                    fact_values.add(
                        f"{key}={fact.get('value', fact.get('equals', True))}".lower()
                    )
            else:
                value = str(getattr(fact, "value", fact)).strip().lower()
                if value:
                    fact_values.add(value)
        for condition in conditions or []:
            if isinstance(condition, dict):
                key = condition.get(
                    "key", condition.get("state_key", condition.get("name"))
                )
                if key is not None:
                    expected = condition.get("value", condition.get("equals", True))
                    if (
                        f"{key}={expected}".lower() in fact_values
                        or str(key).lower() in fact_values
                    ):
                        return True
            else:
                value = str(getattr(condition, "value", condition)).strip().lower()
                if value and value in fact_values:
                    return True
        return False

    @staticmethod
    def _normalize_route_result(
        raw_result: Any,
    ) -> Tuple[List[str], float, List[List[str]], Dict[str, Any]]:
        """Normaliza RouteResult, diccionarios, tuplas y listas legacy."""
        if raw_result is None:
            return [], 0.0, [], {"route_result_missing": True}
        if isinstance(raw_result, dict):
            status = str(
                getattr(
                    raw_result.get("status", ""), "value", raw_result.get("status", "")
                )
            ).lower()
            success = raw_result.get("success")
            path = raw_result.get("path", raw_result.get("route", [])) or []
            metadata = raw_result.get("metadata", {})
            if not isinstance(metadata, dict):
                metadata = {}
            if success is False or status in {"failed", "error", "not_found"}:
                return [], 0.0, [], {**metadata, "route_error": raw_result.get("error")}
            return (
                list(path),
                _finite_nonnegative(
                    raw_result.get("total_cost", raw_result.get("cost", 0.0)), 0.0
                ),
                _normalize_alternative_paths(
                    raw_result.get(
                        "alternative_paths", raw_result.get("alternatives", [])
                    )
                ),
                metadata,
            )
        if hasattr(raw_result, "path"):
            success = getattr(raw_result, "success", None)
            status = str(
                getattr(
                    getattr(raw_result, "status", None),
                    "value",
                    getattr(raw_result, "status", ""),
                )
            ).lower()
            metadata = getattr(raw_result, "metadata", {}) or {}
            if success is False or status in {"failed", "error", "not_found"}:
                return (
                    [],
                    0.0,
                    [],
                    {
                        **(metadata if isinstance(metadata, dict) else {}),
                        "route_error": getattr(raw_result, "error", None),
                    },
                )
            return (
                list(getattr(raw_result, "path", []) or []),
                _finite_nonnegative(getattr(raw_result, "total_cost", 0.0), 0.0),
                _normalize_alternative_paths(
                    getattr(raw_result, "alternative_paths", []) or []
                ),
                dict(metadata) if isinstance(metadata, dict) else {},
            )
        if isinstance(raw_result, tuple):
            path = (
                list(raw_result[0] or [])
                if len(raw_result) > 0 and isinstance(raw_result[0], (list, tuple))
                else []
            )
            cost = (
                _finite_nonnegative(raw_result[1], 0.0) if len(raw_result) > 1 else 0.0
            )
            alternatives = (
                _normalize_alternative_paths(raw_result[2])
                if len(raw_result) > 2
                else []
            )
            metadata = (
                raw_result[3]
                if len(raw_result) > 3 and isinstance(raw_result[3], dict)
                else {}
            )
            return path, cost, alternatives, metadata
        if isinstance(raw_result, list):
            return list(raw_result), 0.0, [], {}
        return [], 0.0, [], {"unsupported_route_result_type": type(raw_result).__name__}

    # ==================================================================
    # TRANSICIONES COMPATIBLES
    # ==================================================================

    def _create_sequential_navigation_edges(self) -> None:
        """Anade secuencia legacy unicamente cuando los nodos existen."""
        if self.state_graph is None:
            return
        sequences = [
            ("chrome.closed", "chrome.open"),
            ("chrome.open", "chrome.activate"),
            ("chrome.activate", "focus_address_bar"),
            ("chrome.activate", "hotkey_ctrl_l"),
            ("focus_address_bar", "type_url"),
            ("hotkey_ctrl_l", "type_url"),
            ("type_url", "press_enter"),
        ]
        edge_lookup = self._edge_pairs()
        for source, target in sequences:
            if (
                source not in self.state_graph.nodes
                or target not in self.state_graph.nodes
            ):
                continue
            # La secuencia historica solo se usa cuando el grafo contiene alguno
            # de los nodos de compatibilidad, no como atajo generico entre apps.
            if source.startswith("chrome.") or target in {
                "focus_address_bar",
                "hotkey_ctrl_l",
                "type_url",
                "press_enter",
            }:
                if (source, target) not in edge_lookup:
                    try:
                        self.state_graph.add_edge(
                            source, target, 1.0, [], "compatibility"
                        )
                        edge_lookup.add((source, target))
                    except Exception:
                        logger.debug(
                            "[PLANNER] No se pudo anadir transicion legacy",
                            exc_info=True,
                        )

    # ==================================================================
    # HELPERS ADICIONALES DE INTEGRACION
    # ==================================================================

    def _validate_goal_request(
        self, goal: Goal, max_planning_time: float
    ) -> Optional[str]:
        if goal is None or not str(getattr(goal, "id", "") or "").strip():
            return "Objetivo inv\u00e1lido: falta un ID"
        contract_errors = validate_goal(goal)
        if contract_errors:
            return "Objetivo inv\u00e1lido: " + "; ".join(contract_errors)
        try:
            budget = float(max_planning_time)
            if not math.isfinite(budget) or budget <= 0:
                return "max_planning_time debe ser un n\u00famero finito mayor que cero"
        except (TypeError, ValueError, OverflowError):
            return "max_planning_time no es v\u00e1lido"
        if self._is_goal_expired(goal):
            return "El objetivo ha expirado"
        if str(getattr(goal, "status", "")).lower() == "aborted":
            return "El objetivo fue abortado"
        return None

    def _failure_result(
        self, message: str, goal: Optional[Goal], state: Dict[str, Any], started: float
    ) -> PlanningResult:
        return PlanningResult(
            status=PlannerStatus.FAILED,
            goal=goal,
            current_state=dict(state),
            execution_time=time.perf_counter() - started,
            warnings=[message],
        )

    def _new_plan_id(self) -> str:
        return f"plan_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _normalize_state(value: Any) -> Dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        try:
            return copy.deepcopy(value)
        except Exception:
            return dict(value)

    @staticmethod
    def _goal_target_string(goal: Any) -> str:
        target = getattr(goal, "target", "")
        if isinstance(target, dict):
            for key in (
                "app_name",
                "application",
                "name",
                "url",
                "query",
                "target",
                "stream",
            ):
                value = target.get(key)
                if value:
                    return str(value)
            return " ".join(
                str(value) for value in target.values() if value is not None
            )
        return str(target or "")

    def _node_effect_facts(self, node: Any) -> set[str]:
        facts = {
            self._effect_name(effect).strip().lower()
            for effect in _as_values(getattr(node, "effects", []))
        }
        facts.update(self._node_state_facts(node))
        return {fact for fact in facts if fact}

    def _node_state_facts(self, node: Any) -> set[str]:
        facts: set[str] = set()
        node_type = self._node_type_value(node)
        node_id = str(getattr(node, "id", "")).strip().lower()
        if node_type == "state" and node_id:
            facts.add(node_id)
            facts.add(node_id.replace(".", "_"))
        requirements = getattr(node, "state_requirements", {}) or {}
        modifications = getattr(node, "state_modifications", {}) or {}
        metadata = getattr(node, "metadata", {}) or {}
        for payload in (requirements, modifications):
            if isinstance(payload, dict):
                for key, value in payload.items():
                    facts.add(str(key).lower())
                    facts.add(f"{key}={value}".lower())
        if isinstance(metadata, dict):
            app = _normalize_text(
                metadata.get("application", getattr(node, "application", ""))
            )
            state = _normalize_text(metadata.get("state", ""))
            if app and state:
                facts.update(
                    {
                        f"{app}_{state}",
                        f"{app}.{state}",
                        f"{app}_{state.replace(' ', '_')}",
                    }
                )
                facts.add(state)
            for key, value in metadata.items():
                if key in {"application", "state", "source", "mapping_phase"}:
                    continue
                if isinstance(value, bool) and value:
                    facts.add(str(key).lower())
                    if app:
                        facts.add(f"{app}_{str(key).lower()}")
        return facts

    def _has_incoming_edge(self, node_id: str) -> bool:
        return any(target == node_id for _, target in self._edge_pairs())

    def _edge_pairs(self) -> set[Tuple[str, str]]:
        edges = (
            getattr(self.state_graph, "edges", [])
            if self.state_graph is not None
            else []
        )
        pairs: set[Tuple[str, str]] = set()
        if isinstance(edges, dict):
            pairs.update(
                tuple(key)
                for key in edges
                if isinstance(key, (tuple, list)) and len(key) == 2
            )
        else:
            try:
                for edge in edges:
                    source = getattr(edge, "source_id", None)
                    target = getattr(edge, "target_id", None)
                    if source is not None and target is not None:
                        pairs.add((str(source), str(target)))
            except TypeError:
                pass
        return pairs

    def _time_budget_to_iterations(self, max_planning_time: float) -> int:
        # StateGraph recibe max_iterations, no un deadline en segundos. Se usa una
        # equivalencia conservadora y se deja constancia para no prometer timeout real.
        budget = _finite_nonnegative(max_planning_time, 30.0)
        return max(1, min(200_000, int(budget * 100)))

    def _normalize_alternative_plans(
        self, alternatives: Any, nodes: Dict[str, Node]
    ) -> List[List[Dict[str, Any]]]:
        result = []
        for path in _normalize_alternative_paths(alternatives):
            plan = self._convert_path_to_plan(path, nodes, skip_first=True)
            if plan and plan not in result:
                result.append(plan)
            if len(result) >= 3:
                break
        return result

    def _candidate_preconditions_compatible(
        self,
        node: Node,
        current_state: Dict[str, Any],
        preceding_plan: List[Dict[str, Any]],
    ) -> bool:
        state = copy.deepcopy(current_state)
        for step in preceding_plan:
            state = self._apply_declared_effects(state, _as_values(step.get("effects", [])))
        preconditions = _as_values(getattr(node, "preconditions", []))
        # Si no existe una representacion de estado suficiente, no descartamos
        # automaticamente la alternativa: el executor/precondition manager puede
        # validar las condiciones dinamicas reales antes de ejecutarla.
        known_state = bool(state)
        return (
            all(
                self._evaluate_condition_with_state(condition, state)
                for condition in preconditions
            )
            if known_state
            else True
        )

    def _same_capability_or_category(
        self, candidate: Node, original_node: Dict[str, Any]
    ) -> bool:
        metadata = original_node.get("metadata", {}) or {}
        capability = metadata.get("capability") if isinstance(metadata, dict) else None
        original_category = original_node.get("action_category") or (
            metadata.get("action_category") if isinstance(metadata, dict) else None
        )
        candidate_metadata = getattr(candidate, "metadata", {}) or {}
        candidate_capability = (
            candidate_metadata.get("capability")
            if isinstance(candidate_metadata, dict)
            else None
        )
        candidate_category = getattr(candidate, "action_category", None)
        if capability and candidate_capability:
            return _normalize_text(capability) == _normalize_text(candidate_capability)
        if original_category and candidate_category:
            return _normalize_text(original_category) == _normalize_text(
                candidate_category
            )
        original_app = _normalize_text(original_node.get("application", ""))
        candidate_app = _normalize_text(getattr(candidate, "application", ""))
        original_tokens = set(_normalize_text(original_node.get("name", "")).split())
        candidate_tokens = set(_normalize_text(getattr(candidate, "name", "")).split())
        return bool(
            original_app
            and original_app == candidate_app
            and original_tokens.intersection(candidate_tokens)
        )

    def _capability_already_satisfied(
        self, capability: str, state: Dict[str, Any]
    ) -> bool:
        key = _normalize_text(capability).replace(" ", "_")
        if not key:
            return False
        aliases = {key, f"{key}_done", f"{key}_completed", f"{key}_performed"}
        return any(state.get(alias) is True for alias in aliases)

    @staticmethod
    def _apply_declared_effects(
        state: Dict[str, Any], effects: Iterable[Any]
    ) -> Dict[str, Any]:
        return apply_declared_effects(state, effects)

    @staticmethod
    def _effect_name(effect: Any) -> str:
        """Nombre del hecho que deja un efecto (texto, Enum, diccionario o ``Effect``)."""
        if isinstance(effect, dict):
            return str(effect.get("key", effect.get("state_key", effect.get("name", ""))) or "")
        if callable(getattr(effect, "apply", None)):
            return str(getattr(effect, "key", "") or "")
        return str(getattr(effect, "value", effect) or "")

    @staticmethod
    def _calculate_goal_complexity(goal: Goal, current_state: Dict[str, Any]) -> int:
        required = Planner._safe_required_capabilities(goal)
        missing = sum(
            1
            for capability in required
            if not current_state.get(
                f"{_normalize_text(capability).replace(' ', '_')}_done"
            )
        )
        constraints = _as_values(getattr(goal, "constraints", []))
        return max(1, missing + len(constraints))


def _normalize_text(value: Any) -> str:
    return " ".join(
        str(getattr(value, "value", value) or "")
        .strip()
        .lower()
        .replace("_", " ")
        .split()
    )


def _slug(value: Any) -> str:
    """Normaliza nombres de capacidades sin perder el separador de palabras."""
    return "_".join(_normalize_text(value).replace(".", " ").replace("-", " ").split())


def _finite_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _finite_nonnegative(value: Any, default: float = 0.0) -> float:
    number = _finite_float(value, default)
    return number if number >= 0 else default


def _as_values(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, (tuple, set, frozenset)):
        return list(value)
    if isinstance(value, (str, bytes)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _normalize_alternative_paths(value: Any) -> List[List[str]]:
    if not isinstance(value, (list, tuple)):
        return []
    result: List[List[str]] = []
    for path in value:
        if isinstance(path, (list, tuple)) and all(
            isinstance(item, str) for item in path
        ):
            result.append(list(path))
    return result


__all__ = ["Planner", "PlanningResult", "PlannerStatus", "PlanQuality"]
