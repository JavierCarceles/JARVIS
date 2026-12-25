"""

Ejecutor mejorado de JARVIS con arquitectura de planificacion jerarquica.

Responsabilidades mejoradas:

- Ejecutar acciones individuales con verificacion de precondiciones y efectos

- Ejecutar planes completos (listas de nodos)

- Manejar estado del mundo y actualizaciones

- Soportar replanificacion cuando una accion falla

- Integrarse con el sistema de nodos y objetivos

- Mantener compatibilidad con acciones legacy

El Executor ahora es el corazon del sistema de ejecucion que:

1. Recibe un plan (lista de nodos)

2. Ejecuta nodo por nodo

3. Verifica resultados y actualiza estado

4. Si falla, intenta replanificacion o alternativa

5. Devuelve el resultado completo de la ejecucion

"""

from __future__ import annotations

import ast
import copy
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.hands.apps import applications_core as applications

from src.hands.input import keyboard, mouse  # noqa: F401 - registran sus acciones al importarse

from src.hands.actions.action_registry import (
    ActionInfo,
    ActionRegistry,
    get_action_registry,
    normalize_action_result,
)

from src.hands.planner.node import Goal, application_state_key, apply_declared_effects
from src.hands.planner.preconditions_effects_types import condition_text, evaluate_condition
from src.core.config import get_predictive_config, get_timeout_config

from src.core.log import get_logger

from src.memory.storage import get_memory_manager

logger = get_logger(__name__)


try:
    from src.hands.planner.learning_system import get_learning_system
    LEARNING_AVAILABLE = True
except ImportError:
    get_learning_system = None
    LEARNING_AVAILABLE = False
    logger.warning("Sistema de aprendizaje no disponible; FASE 18 parcialmente deshabilitada")

class ExecutionStatus(Enum):

    """Estados de ejecucion de un nodo o plan."""

    PENDING = "pending"

    RUNNING = "running"

    SUCCESS = "success"

    FAILED = "failed"

    RETRYING = "retrying"

    ALTERNATIVE = "alternative"

class ActionVerificationError(RuntimeError):
    """La accion se ejecuto pero su verificador no confirma el resultado."""


# Fallos tras los que no se prueba otra via: la accion pudo tener efecto.
UNCERTAIN_FAILURES = frozenset({"verification", "timeout"})


@dataclass
class ExecutionResult:
    """Resultado de ejecucion de un nodo o plan."""
    status: ExecutionStatus
    result: Any = None
    error: Optional[str] = None
    execution_time: float = 0.0
    node_id: Optional[str] = None
    plan_id: Optional[str] = None
    retries: int = 0
    alternatives_tried: List[str] = field(default_factory=list)
    last_actions: List[str] = field(default_factory=list)
    successful_nodes: List[str] = field(default_factory=list)
    failed_nodes: List[Dict[str, Any]] = field(default_factory=list)
    # Lo siguiente no va en ``to_dict`` (su forma la usan consumidores antiguos).
    # Por que fallo: precondition, action, verification, timeout o cancelled.
    failure_kind: Optional[str] = None
    # Resultado de cada paso de un plan, en orden, con su indice.
    step_results: List[Dict[str, Any]] = field(default_factory=list)
    # Paso que se ejecuto de verdad cuando fue una alternativa del planificado.
    executed_node: Optional[Dict[str, Any]] = None
    # Error estructurado de la accion que fallo (candidatos, instrucciones), si lo trae.
    operation_error: Any = None

    @property
    def partial_success(self) -> bool:
        """El plan fallo despues de completar al menos un paso."""
        return self.status != ExecutionStatus.SUCCESS and bool(self.successful_nodes)

    def __bool__(self) -> bool:
        """Permite que los adaptadores legacy respeten el estado real del resultado."""
        return self.status == ExecutionStatus.SUCCESS

    def to_dict(self) -> Dict[str, Any]:
        try:
            result = copy.deepcopy(self.result)
        except Exception:
            # Un resultado que no se puede copiar (un manejador nativo) va tal cual:
            # no convierte en fallo un paso que salio bien.
            result = self.result
        return {
            "status": self.status.value,
            "result": result,
            "error": self.error,
            "execution_time": self.execution_time,
            "node_id": self.node_id,
            "plan_id": self.plan_id,
            "retries": self.retries,
            "alternatives_tried": list(self.alternatives_tried),
            "last_actions": list(self.last_actions),
            "successful_nodes": list(self.successful_nodes),
            "failed_nodes": copy.deepcopy(self.failed_nodes),
        }

def _browser_available() -> bool:
    """Si el sistema tiene un navegador que se pueda abrir. Solo consulta."""
    import webbrowser

    try:
        webbrowser.get()
    except webbrowser.Error:
        return False
    return True


@dataclass
class _ReplanRun:
    """Estado de una ejecucion con replanificacion."""

    plan: List[Dict[str, Any]]
    plan_id: str
    index: int = 0
    stop_reason: str = "completed"
    replan_attempts: int = 0
    # Paso que ahora ocupa una alternativa.
    replaced_index: int = -1
    # Acciones ya probadas en el paso actual.
    tried: set = field(default_factory=set)
    successful_nodes: List[str] = field(default_factory=list)
    failed_nodes: List[Dict[str, Any]] = field(default_factory=list)
    alternatives_used: List[str] = field(default_factory=list)


@dataclass
class ExecutionState:
    """Estado actual del mundo para ejecucion."""
    timestamp: float
    application_states: Dict[str, Dict[str, Any]]
    ui_elements: Dict[str, Dict[str, Any]]
    available_actions: List[str]
    last_actions: List[str]
    constraints: List[str]

    def update(self, update_data: Dict[str, Any]) -> None:
        """Actualiza el estado y fusiona los diccionarios anidados."""
        if not isinstance(update_data, dict):
            raise TypeError("update_data debe ser un diccionario")
        for key, value in update_data.items():
            if key.startswith("_") or key == "timestamp":
                continue
            current = self.__dict__.get(key)
            if isinstance(current, dict) and isinstance(value, dict):
                current.update(copy.deepcopy(value))
            elif isinstance(current, list) and isinstance(value, list):
                setattr(self, key, copy.deepcopy(value))
            else:
                self.__dict__[key] = copy.deepcopy(value)
        self.timestamp = time.time()

    def to_dict(self) -> Dict[str, Any]:
        """Devuelve una instantanea independiente del estado, incluidos campos extendidos."""
        return copy.deepcopy(self.__dict__)

class Executor:

    """Ejecutor mejorado con soporte para planificacion jerarquica y replanificacion."""

    _COMMAND_PATTERN = re.compile(
        r"\[CMD:\s*([a-zA-Z0-9_]+)(?:\((.*?)\))?\]",
        flags=re.DOTALL,
    )

    def __init__(self, action_registry: Optional[ActionRegistry] = None):
        """Inicializa el ejecutor sin importar Planner durante la carga del modulo."""
        self.action_registry = action_registry or get_action_registry()
        self.memory_manager = get_memory_manager()
        self.timeout_config = get_timeout_config()
        self.predictive_config = get_predictive_config()
        self.last_predictions: List[Dict[str, Any]] = []
        self.current_state = self._initialize_state()
        self.active_executions: Dict[str, ExecutionResult] = {}
        self._execution_lock = threading.RLock()
        self._cancel_event = threading.Event()

        try:
            # Importacion diferida para romper el ciclo Executor <-> Planner.
            from src.hands.planner.planner import Planner
            self.planner = Planner(self)
        except Exception as exc:
            self.planner = None
            logger.warning("[EXECUTOR] Planner no disponible durante la inicializacion: %s", exc)

        self.learning_system = get_learning_system() if LEARNING_AVAILABLE and callable(get_learning_system) else None
        logger.info("Ejecutor mejorado inicializado")
        try:
            logger.info("[EXECUTOR] Total de %s acciones disponibles", len(self.action_registry.list_actions()))
        except Exception:
            logger.info("[EXECUTOR] Ejecutor inicializado")
        if self.learning_system is not None:
            logger.info("[EXECUTOR] Sistema de aprendizaje FASE 18 habilitado")

    def _initialize_state(self) -> ExecutionState:

        """Inicializa el estado del mundo."""

        return ExecutionState(

            timestamp=time.time(),

            application_states={},

            ui_elements={},

            available_actions=list(self.action_registry.list_actions()),

            last_actions=[],

            constraints=[]

        )

    # ========================================================================

    # EJECUCION DE PLANES COMPLETOS (FASE 7-9)

    # ========================================================================

    def cancel(self) -> None:
        """Pide detener el plan antes de su siguiente paso; el paso en marcha termina.

        Vale para el plan en curso o, si no hay ninguno, para el siguiente que
        empiece. Al terminar ese plan la peticion se borra.
        """
        self._cancel_event.set()

    def clear_cancellation(self) -> None:
        self._cancel_event.clear()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def execute_plan(
        self,
        plan: List[Dict[str, Any]],
        plan_id: Optional[str] = None,
        max_retries: int = 3,
        timeout_per_node: Optional[float] = None,
    ) -> ExecutionResult:
        """Ejecuta un plan de forma secuencial; no declara exito ante un fallo."""
        with self._execution_lock:
            try:
                return self._execute_plan_serial(plan, plan_id, max_retries, timeout_per_node)
            finally:
                # El plan siguiente no hereda una cancelacion ya atendida.
                self._cancel_event.clear()

    def _execute_plan_serial(
        self,
        plan: List[Dict[str, Any]],
        plan_id: Optional[str],
        max_retries: int,
        timeout_per_node: Optional[float],
    ) -> ExecutionResult:
        started = time.perf_counter()
        if not isinstance(plan, list) or not plan:
            return ExecutionResult(
                status=ExecutionStatus.FAILED,
                error="Plan vac\u00edo o con formato no v\u00e1lido",
                plan_id=plan_id,
                execution_time=0.0,
            )

        effective_plan_id = plan_id or f"plan_{int(time.time() * 1000)}"
        result = ExecutionResult(status=ExecutionStatus.PENDING, plan_id=effective_plan_id)
        self.active_executions[effective_plan_id] = result
        logger.info("[EXECUTOR] Ejecutando plan %s con %s pasos", effective_plan_id, len(plan))
        try:
            for index, raw_node in enumerate(plan):
                if not self._run_plan_step(result, raw_node, index, max_retries, timeout_per_node):
                    break

            if result.status == ExecutionStatus.PENDING:
                result.status = ExecutionStatus.SUCCESS
                result.result = {"message": "Plan ejecutado correctamente", "world_state": self._get_state_for_planning()}
            result.execution_time = max(result.execution_time, time.perf_counter() - started)
            return result
        except Exception as exc:
            result.status = ExecutionStatus.FAILED
            result.error = f"Error ejecutando plan: {exc}"
            result.execution_time = max(result.execution_time, time.perf_counter() - started)
            logger.exception("[EXECUTOR] Fallo no controlado durante el plan %s", effective_plan_id)
            return result
        finally:
            result.execution_time = max(result.execution_time, time.perf_counter() - started)
            self._learn_from_serial_plan(effective_plan_id, plan, result)
            self.active_executions.pop(effective_plan_id, None)

    def _learn_from_serial_plan(self, plan_id: str, plan: List[Any], result: ExecutionResult) -> None:
        """Entrega al sistema de aprendizaje el resultado de un plan ejecutado en serie."""
        if self.learning_system is None or result.status == ExecutionStatus.PENDING:
            return
        try:
            plan_ids = [
                str(item.get("id", item.get("action", ""))) if isinstance(item, dict)
                else str(getattr(item, "id", ""))
                for item in plan
            ]
            total_cost = sum(
                self._safe_cost(item.get("cost", 1.0) if isinstance(item, dict) else getattr(item, "cost", 1.0))
                for item in plan
            )
            self.learning_system.record_plan_execution(
                plan_id=plan_id,
                goal_id="unknown",
                plan=plan_ids,
                success=result.status == ExecutionStatus.SUCCESS,
                execution_time=result.execution_time,
                total_estimated_cost=total_cost,
                context={
                    "successful_nodes": list(result.successful_nodes),
                    "failed_nodes": copy.deepcopy(result.failed_nodes),
                    "alternatives_tried": list(result.alternatives_tried),
                },
            )
        except Exception:
            logger.exception("[EXECUTOR] No se pudo registrar el resultado del plan %s", plan_id)

    def _run_plan_step(
        self,
        result: ExecutionResult,
        raw_node: Any,
        index: int,
        max_retries: int,
        timeout: Optional[float],
    ) -> bool:
        """Ejecuta el paso ``index`` y lo anota en ``result``. False si el plan se detiene."""
        if self._cancel_event.is_set():
            self._stop_plan(result, f"node_{index}", "Plan cancelado antes de este paso", "cancelled")
            result.result = {"cancelled": True}
            return False
        node = self._normalize_plan_node(raw_node, index)
        if node is None:
            self._stop_plan(result, f"node_{index}", f"Nodo {index} no v\u00e1lido", "invalid")
            return False

        node_id = str(node.get("id") or node.get("action") or f"node_{index}")
        node_result = self._execute_node(node, node_id, max(0, int(max_retries)), timeout)
        result.execution_time += max(0.0, node_result.execution_time)
        if node_result.status != ExecutionStatus.SUCCESS:
            alternative_result = self._try_alternative(node, node_result, timeout)
            if alternative_result.status == ExecutionStatus.SUCCESS:
                node_result = alternative_result
                result.execution_time += max(0.0, alternative_result.execution_time)
                result.alternatives_tried.extend(alternative_result.alternatives_tried or [alternative_result.node_id or "unknown"])
        result.step_results.append({"index": index, "failure_kind": node_result.failure_kind, **node_result.to_dict()})

        if node_result.status != ExecutionStatus.SUCCESS:
            self._stop_plan(
                result, node_id,
                f"Nodo {node_id} fall\u00f3 sin alternativa v\u00e1lida: {node_result.error or 'error desconocido'}",
                node_result.failure_kind, node_result.error,
            )
            result.result = node_result.to_dict()
            result.operation_error = node_result.operation_error
            self._update_world_state_after_failure(node, node_result)
            return False

        # Si se ejecuto una alternativa, sus efectos son los que cuentan.
        self._update_world_state(
            node_result.executed_node or node, node_result,
            {"plan_id": result.plan_id, "step_index": index},
        )
        result.last_actions.append(node_result.node_id or node_id)
        result.successful_nodes.append(node_result.node_id or node_id)
        return True

    @staticmethod
    def _stop_plan(
        result: ExecutionResult,
        node_id: str,
        error: str,
        kind: Optional[str],
        node_error: Optional[str] = None,
    ) -> None:
        """Deja el plan como fallido en ``node_id`` con el tipo de fallo."""
        result.status = ExecutionStatus.FAILED
        result.error = error
        result.failure_kind = kind
        result.failed_nodes.append({"id": node_id, "error": node_error or error, "kind": kind})

    @staticmethod
    def _normalize_plan_node(raw_node: Any, index: int) -> Optional[Dict[str, Any]]:
        if isinstance(raw_node, dict):
            node = copy.deepcopy(raw_node)
        elif hasattr(raw_node, "id"):
            node = {
                "id": getattr(raw_node, "id", f"node_{index}"),
                "name": getattr(raw_node, "name", ""),
                "action": getattr(raw_node, "action", None) or getattr(raw_node, "id", None),
                "description": getattr(raw_node, "description", ""),
                "type": getattr(raw_node, "type", None),
                "parameters": copy.deepcopy(getattr(raw_node, "parameters", {}) or {}),
                "preconditions": copy.deepcopy(getattr(raw_node, "preconditions", []) or []),
                "effects": copy.deepcopy(getattr(raw_node, "effects", []) or []),
                "cost": getattr(raw_node, "cost", 1.0),
                "application": getattr(raw_node, "application", None),
                "ui_element": getattr(raw_node, "ui_element", None),
                "metadata": copy.deepcopy(getattr(raw_node, "metadata", {}) or {}),
            }
        else:
            return None
        node.setdefault("id", node.get("action") or f"node_{index}")
        node.setdefault("parameters", {})
        node.setdefault("preconditions", [])
        node.setdefault("effects", [])
        node.setdefault("alternatives", [])
        if not isinstance(node["parameters"], dict):
            return None
        if not isinstance(node["preconditions"], (list, tuple)):
            return None
        if not isinstance(node["effects"], (list, tuple)):
            return None
        node["preconditions"] = list(node["preconditions"])
        node["effects"] = list(node["effects"])
        return node

    def _execute_node(
        self,
        node: Dict[str, Any],
        node_id: str,
        max_retries: int,
        timeout: Optional[float],
    ) -> ExecutionResult:
        """Ejecuta un paso y solo reintenta cuando se declara seguro."""
        started = time.perf_counter()
        result = ExecutionResult(status=ExecutionStatus.PENDING, node_id=node_id)
        metadata = node.get("metadata", {}) if isinstance(node.get("metadata"), dict) else {}
        retry_safe = bool(node.get("retry_safe", metadata.get("retry_safe", metadata.get("idempotent", False))))
        attempts_allowed = max(0, int(max_retries)) if retry_safe else 0

        for attempt in range(attempts_allowed + 1):
            result.retries = attempt
            if attempt:
                result.status = ExecutionStatus.RETRYING
                logger.warning("[EXECUTOR] Reintento seguro %s/%s para %s", attempt, attempts_allowed, node_id)
                time.sleep(min(1.0, 0.25 * attempt))

            unmet = self._unmet_node_preconditions(node)
            if unmet:
                result.status = ExecutionStatus.FAILED
                # El error dice cuales: sin eso no se sabia que faltaba.
                result.error = "Precondiciones no satisfechas: " + ", ".join(unmet)
                result.failure_kind = "precondition"
                break

            try:
                result.status = ExecutionStatus.RUNNING
                raw_result = self._execute_node_action(node, timeout)
                if raw_result is None:
                    result.status = ExecutionStatus.FAILED
                    result.error = "La ejecuci\u00f3n devolvi\u00f3 None"
                    result.failure_kind = "action"
                    break
                if self._verify_node_success(node, raw_result):
                    result.status = ExecutionStatus.SUCCESS
                    result.result = raw_result
                    result.error = None
                    result.failure_kind = None
                    break
                result.status = ExecutionStatus.FAILED
                result.result = raw_result
                result.error = "La verificaci\u00f3n del resultado fall\u00f3"
                # Una accion pudo producir efectos aunque la verificacion falle.
                result.failure_kind = "verification"
                break
            except Exception as exc:
                result.status = ExecutionStatus.FAILED
                result.error = str(exc)
                result.failure_kind = self._failure_kind_of(exc)
                result.operation_error = getattr(exc, "operation_error", None)
                logger.warning("[EXECUTOR] Fallo en el nodo %s: %s", node_id, exc)
                # A timed-out physical action has an uncertain outcome and is never retried here.
                if isinstance(exc, TimeoutError) or attempt >= attempts_allowed:
                    break

        result.execution_time = max(0.0, time.perf_counter() - started)
        if self.learning_system is not None:
            try:
                self.learning_system.record_node_execution(
                    node_id=node_id,
                    success=result.status == ExecutionStatus.SUCCESS,
                    execution_time=result.execution_time,
                    estimated_cost=self._safe_cost(node.get("cost", 1.0)),
                    context={"attempts": result.retries + 1, "alternatives_tried": list(result.alternatives_tried)},
                    application=node.get("application"),
                )
            except Exception:
                logger.exception("[EXECUTOR] No se pudo registrar el aprendizaje del nodo %s", node_id)
        return result

    @staticmethod
    def _failure_kind_of(exc: BaseException) -> str:
        """Tipo de fallo de una excepcion al ejecutar un paso."""
        if isinstance(exc, TimeoutError):
            return "timeout"
        if isinstance(exc, ActionVerificationError):
            return "verification"
        return "action"

    @staticmethod
    def _safe_cost(value: Any, default: float = 1.0) -> float:
        try:
            number = float(value)
            return max(0.0, number) if math.isfinite(number) else default
        except (TypeError, ValueError):
            return default

    def _verify_node_success(self, node: Dict[str, Any], result: Any) -> bool:
        """Verifica confirmaciones explicitas sin confundir el estado previo con el posterior."""
        checker = node.get("success_checker")
        metadata = node.get("metadata", {}) if isinstance(node.get("metadata"), dict) else {}
        checker = checker or metadata.get("success_checker")
        if callable(checker):
            try:
                return bool(checker(result))
            except Exception:
                logger.exception("[EXECUTOR] El verificador personalizado fallo para %s", node.get("id"))
                return False

        # execute_action ya ejecuta ActionInfo.verify_success antes de retornar:
        # aqui vale el veredicto comun a todos los ejecutores.
        return bool(normalize_action_result(result)["success"])

    def _replan_after_failure(
        self,
        plan: List[Dict[str, Any]],
        failed_node_index: int,
        current_state: Dict[str, Any],
        goal: Any = None,
        excluded: Any = None,
    ) -> List[Dict[str, Any]]:
        """Construye un plan alternativo sin tocar el plan original.

        ``excluded`` son las acciones ya probadas en ese paso: no se vuelven a
        proponer (sin esto se alternaba entre dos que fallan). Si no hay
        alternativa, devuelve el mismo plan.
        """
        if failed_node_index < 0 or failed_node_index >= len(plan):
            logger.error("[EXECUTOR] Indice de nodo fallido fuera de rango: %s", failed_node_index)
            return plan

        failed_node = plan[failed_node_index]
        tried = set(excluded or ())
        candidates = [
            candidate for candidate in self._declared_alternatives(failed_node)
            if self._effective_action(candidate) not in tried
        ]
        if not candidates:
            candidates = [
                candidate for candidate in self._find_alternative_nodes(failed_node, current_state)
                if self._effective_action(candidate) not in tried
            ]
        if not candidates:
            replanned = self._planner_replan(plan, failed_node_index, current_state, goal, tried)
            if replanned is not None:
                return replanned
            logger.warning("[EXECUTOR] No se encontro alternativa para %s", failed_node.get("id"))
            return plan

        new_plan = copy.deepcopy(plan)
        new_plan[failed_node_index] = candidates[0]
        if self.learning_system is not None:
            try:
                self.learning_system.record_replanification(
                    original_plan=[str(item.get("id", "")) for item in plan],
                    new_plan=[str(item.get("id", item.get("action", ""))) for item in new_plan],
                    reason=f"failed_node_{failed_node.get('id', failed_node_index)}",
                    success=True,
                    execution_time=0.0,
                )
            except Exception:
                logger.exception("[EXECUTOR] No se pudo registrar la replanificacion")
        return new_plan

    def _declared_alternatives(self, failed_node: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Pasos alternativos que declara un paso, en orden.

        Cada uno hereda del paso original lo que no declara y las alternativas
        que van detras de el, para que si tambien falla se pruebe la siguiente.
        """
        declared = list(failed_node.get("alternatives", []) or [])
        inherited = {
            "parameters": failed_node.get("parameters", {}) or {},
            "preconditions": failed_node.get("preconditions", []) or [],
            "effects": failed_node.get("effects", []) or [],
        }
        candidates: List[Dict[str, Any]] = []
        for position, alternative in enumerate(declared):
            if isinstance(alternative, dict):
                candidate = copy.deepcopy(alternative)
            elif isinstance(alternative, str) and alternative.strip():
                candidate = {
                    "id": f"alternative_{alternative.strip()}",
                    "action": alternative.strip(),
                    "cost": self._safe_cost(failed_node.get("cost", 1.0)) * 0.9,
                }
            else:
                continue
            for key, value in inherited.items():
                candidate.setdefault(key, copy.deepcopy(value))
            candidate.setdefault("application", failed_node.get("application"))
            candidate.setdefault("ui_element", failed_node.get("ui_element"))
            # Las suyas primero y despues las que quedan del paso original (un paso
            # normalizado siempre trae la lista, aunque vacia).
            candidate["alternatives"] = (
                list(candidate.get("alternatives") or []) + copy.deepcopy(declared[position + 1:])
            )
            candidates.append(candidate)
        return candidates

    @staticmethod
    def _effective_action(node: Dict[str, Any]) -> str:
        """Nombre de la accion que ejecuta un paso (la registrada, si el paso la declara)."""
        metadata = node.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        action_name = node.get("action")
        explicit = metadata.get("action_name") or metadata.get("action")
        if explicit and (not action_name or action_name == node.get("id")):
            action_name = explicit
        return str(action_name or node.get("id") or "")

    def _planner_replan(
        self,
        plan: List[Dict[str, Any]],
        index: int,
        current_state: Dict[str, Any],
        goal: Any,
        tried: set,
    ) -> Optional[List[Dict[str, Any]]]:
        """Lo ya ejecutado seguido de lo que el planificador propone ahora, o None.

        El planificador da un cambio local (el mismo plan con el paso fallido
        sustituido) o un plan entero calculado desde el estado actual, que deja
        obsoletos los pasos que quedaban. No se acepta si lo siguiente que se
        ejecutaria ya se probo en este punto.
        """
        if goal is None or isinstance(goal, dict) or self.planner is None:
            return None
        try:
            replanned = self.planner.replan(goal, current_state, plan, index)
        except Exception:
            logger.exception("[EXECUTOR] El planificador no pudo replanificar")
            return None
        status = getattr(getattr(replanned, "status", None), "value", None)
        steps = list(getattr(replanned, "plan", []) or [])
        metadata = getattr(replanned, "metadata", None)
        local = isinstance(metadata, dict) and metadata.get("partial_replan") is True
        # Un cambio local repite el prefijo; un plan entero empieza en lo que falta.
        next_steps, invalid = self._normalized_plan(steps[index:] if local else steps)
        if str(status) != "completed" or invalid:
            return None
        if self._effective_action(next_steps[0]) in tried:
            return None
        return copy.deepcopy(plan[:index]) + next_steps

    def _find_alternative_nodes(self, failed_node: Dict[str, Any], current_state: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Encuentra hasta tres acciones registradas que ofrezcan capacidad compatible."""
        action_name = str(failed_node.get("action") or failed_node.get("id") or "")
        capability = self._extract_capability_from_action(action_name)
        try:
            getter = getattr(self.action_registry, "get_all_actions", None)
            available_actions = getter() if callable(getter) else None
            if not isinstance(available_actions, dict):
                names = self.action_registry.list_actions()
                available_actions = {name: self.action_registry.get_action(name) for name in names}
        except Exception as exc:
            logger.warning("[EXECUTOR] No se pudieron enumerar acciones alternativas: %s", exc)
            return []

        alternatives: List[Dict[str, Any]] = []
        for candidate_name, action_info in available_actions.items():
            if not candidate_name or candidate_name == action_name or action_info is None:
                continue
            try:
                matches = getattr(action_info, "matches_preconditions", None)
                if callable(matches) and not matches(current_state):
                    continue
                if not self._action_provides_capability(action_info, capability):
                    continue
                parameters = copy.deepcopy(failed_node.get("parameters", {}) or {})
                alternatives.append({
                    "id": f"alt_{candidate_name}",
                    "name": getattr(action_info, "description", candidate_name),
                    "action": candidate_name,
                    "parameters": parameters,
                    "preconditions": copy.deepcopy(getattr(action_info, "preconditions", []) or []),
                    "effects": copy.deepcopy(getattr(action_info, "effects", []) or []),
                    "cost": self._safe_cost(getattr(action_info, "cost", 1.0)) * 0.9,
                    "application": getattr(action_info, "application", None),
                    "ui_element": getattr(action_info, "requires_ui_element", None),
                    "alternatives": [],
                })
            except Exception:
                logger.debug("[EXECUTOR] Se omitio una posible alternativa %s", candidate_name, exc_info=True)
        return alternatives[:3]

    def _extract_capability_from_action(self, action_name: str) -> str:

        """Extrae la capacidad principal de un nombre de accion."""

        capability_mapping = {

            "focus_address_bar": "focus_element",

            "click_address_bar": "focus_element",

            "hotkey_ctrl_l": "focus_element",

            "type_url": "type_text",

            "press_enter": "press_key",

            "open_chrome": "open_application",

            "activate_chrome": "activate_window",

            "minimize_chrome": "minimize_window"

        }

        return capability_mapping.get(action_name, action_name)

    def _action_provides_capability(self, action_info: ActionInfo, capability: str) -> bool:
        """Comprueba compatibilidad por nombre, tipo, categoria o capacidad declarada."""
        capability = str(capability or "").strip().lower()
        if not capability:
            return False
        name = str(getattr(action_info, "name", "") or "").lower()
        action_type = getattr(action_info, "action_type", None)
        action_type = str(getattr(action_type, "value", action_type) or "").lower()
        category = str(getattr(action_info, "category", "") or "").lower()
        declared_capability = str(getattr(action_info, "capability", None) or "").strip().lower()
        return (
            capability in name
            or capability == action_type
            or capability in category
            or capability == declared_capability
        )

    def _should_replan(self, plan: List[Dict[str, Any]], failed_node_index: int) -> bool:

        """Determina si se debe replanificar despues de un fallo."""

        if failed_node_index >= len(plan):

            return False

        failed_node = plan[failed_node_index]

        # Si el nodo tiene alternativas definidas, replanificar

        if failed_node.get("alternatives"):

            return True

        # Si el nodo es critico (alta prioridad o sin alternativas), no replanificar

        # Un coste ausente o no numerico cuenta como 1 (antes lanzaba al comparar).
        cost = self._safe_cost(failed_node.get("cost", 1.0))

        if cost > 5.0:  # Nodos caros son mas criticos

            return False

        # Replanificar para nodos de bajo coste que tienen alternativas

        return cost <= 3.0

    def execute_plan_with_replan(
        self,
        plan: List[Dict[str, Any]],
        goal: Optional[Dict[str, Any]] = None,
        max_replan_attempts: int = 2,
        start_index: int = 0,
        plan_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Ejecuta un plan con replanificacion local y registro del resultado real.

        ``start_index`` reanuda el plan en ese paso (ver ``checkpoint_index``).
        ``stop_reason`` dice por que termino: ``completed``, ``goal_achieved``,
        ``replan_limit``, ``no_alternative``, ``not_replannable`` o ``cancelled``.
        """
        with self._execution_lock:
            try:
                return self._execute_with_replan(plan, goal, max_replan_attempts, start_index, plan_id)
            finally:
                self._cancel_event.clear()

    def _execute_with_replan(
        self,
        plan: List[Dict[str, Any]],
        goal: Any,
        max_replan_attempts: int,
        start_index: int,
        plan_id: Optional[str],
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        active_plan, invalid = self._normalized_plan(plan)
        if invalid:
            return {"status": "failed", "success": False, "error": invalid, "execution_time": 0.0, "replan_attempts": 0}

        run = _ReplanRun(active_plan, plan_id or f"plan_{int(time.time() * 1000)}", index=max(0, int(start_index)))
        keep_going = True
        while keep_going and run.index < len(run.plan):
            keep_going = self._replan_step(run, goal, max_replan_attempts)

        finished = run.index >= len(run.plan)
        # Tras el ultimo paso se vuelve a mirar si el objetivo quedo cumplido.
        goal_achieved = run.stop_reason == "goal_achieved" or (
            finished and self._stop_before_step(goal) == "goal_achieved"
        )
        success = goal_achieved or finished
        elapsed = max(0.0, time.perf_counter() - started)
        # Copias: quien aprende no comparte listas con el resultado devuelto.
        self._learn_from_plan(run.plan_id, goal, run.plan, success, elapsed, {
            "successful_nodes": list(run.successful_nodes), "failed_nodes": copy.deepcopy(run.failed_nodes),
            "replan_attempts": run.replan_attempts, "goal_achieved": goal_achieved,
        })

        return {
            "status": "success" if success else "failed",
            "success": success,
            "plan_id": run.plan_id,
            "successful_nodes": run.successful_nodes,
            "failed_nodes": run.failed_nodes,
            "alternatives_used": run.alternatives_used,
            "stop_reason": run.stop_reason,
            "execution_time": elapsed,
            "replan_attempts": run.replan_attempts,
            "total_nodes": len(run.plan),
            "goal_achieved": goal_achieved,
            "world_state": self._get_state_for_planning(),
        }

    def _replan_step(self, run: _ReplanRun, goal: Any, max_replan_attempts: int) -> bool:
        """Ejecuta el paso actual o lo sustituye si falla. False si la ejecucion se detiene."""
        run.stop_reason = self._stop_before_step(goal) or "completed"
        if run.stop_reason != "completed":
            return False

        index = run.index
        node = run.plan[index]
        node_id = str(node.get("id") or node.get("action") or f"node_{index}")
        node_result = self._execute_node(node, node_id, max_retries=0, timeout=30.0)
        if node_result.status == ExecutionStatus.SUCCESS:
            self._update_world_state(node, node_result, {"plan_id": run.plan_id, "step_index": index})
            run.successful_nodes.append(node_result.node_id or node_id)
            if index == run.replaced_index:
                run.alternatives_used.append(self._effective_action(node))
            run.index += 1
            run.tried = set()
            return True

        run.failed_nodes.append({"id": node_id, "error": node_result.error, "kind": node_result.failure_kind})
        self._update_world_state_after_failure(node, node_result)
        run.tried.add(self._effective_action(node))
        run.stop_reason, replacement = self._replacement_after_failure(
            run.plan, index, node_result, goal, run.tried, run.replan_attempts, max_replan_attempts
        )
        if replacement is None:
            return False
        # El prefijo ya ejecutado no cambia; se sustituye el paso actual y los
        # siguientes, y el mismo indice ejecuta el sustituto.
        run.plan = copy.deepcopy(run.plan[:index]) + copy.deepcopy(replacement[index:])
        run.replaced_index = index
        run.replan_attempts += 1
        run.stop_reason = "completed"
        return True

    def _stop_before_step(self, goal: Any) -> Optional[str]:
        """Motivo para no ejecutar el siguiente paso: cancelado u objetivo ya cumplido."""
        if self._cancel_event.is_set():
            return "cancelled"
        if goal is not None and self._goal_reached(goal, self._get_state_for_planning()):
            return "goal_achieved"
        return None

    def _normalized_plan(self, plan: Any) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Pasos del plan en forma de diccionario, o el motivo por el que el plan no vale."""
        if not isinstance(plan, list) or not plan:
            return [], "Plan vac\u00edo"
        nodes: List[Dict[str, Any]] = []
        for index, raw_node in enumerate(plan):
            normalized = self._normalize_plan_node(raw_node, index)
            if normalized is None:
                return [], f"Nodo {index} no v\u00e1lido"
            nodes.append(normalized)
        return nodes, None

    def _learn_from_plan(
        self,
        plan_id: str,
        goal: Any,
        plan: List[Dict[str, Any]],
        success: bool,
        elapsed: float,
        context: Dict[str, Any],
    ) -> None:
        """Entrega al sistema de aprendizaje el resultado real de un plan."""
        if self.learning_system is None:
            return
        goal_id = goal.get("id") if isinstance(goal, dict) else getattr(goal, "id", None)
        try:
            self.learning_system.record_plan_execution(
                plan_id=plan_id,
                goal_id=str(goal_id or "unknown"),
                plan=[str(item.get("id", item.get("action", ""))) for item in plan],
                success=success,
                execution_time=elapsed,
                total_estimated_cost=sum(self._safe_cost(item.get("cost", 1.0)) for item in plan),
                context=context,
            )
        except Exception:
            logger.exception("[EXECUTOR] No se pudo registrar la ejecucion del plan")

    def _replacement_after_failure(
        self,
        active_plan: List[Dict[str, Any]],
        index: int,
        node_result: ExecutionResult,
        goal: Any,
        tried: set,
        replan_attempts: int,
        max_replan_attempts: int,
    ) -> Tuple[str, Optional[List[Dict[str, Any]]]]:
        """Plan que sustituye el paso fallido, o por que no se sustituye."""
        if node_result.failure_kind in UNCERTAIN_FAILURES:
            # La accion pudo tener efecto: otra via lo repetiria.
            return "not_replannable", None
        if replan_attempts >= max(0, int(max_replan_attempts)):
            return "replan_limit", None
        if not self._should_replan(active_plan, index):
            return "not_replannable", None
        new_plan = self._replan_after_failure(active_plan, index, self._get_state_for_planning(), goal, tried)
        if new_plan == active_plan:
            return "no_alternative", None
        return "completed", new_plan

    def checkpoint_index(self, plan: List[Dict[str, Any]], plan_id: str) -> int:
        """Paso por el que reanudar ``plan`` despues de su ultimo paso correcto guardado.

        Devuelve el siguiente al guardado solo si es de este plan, termino bien y
        el paso de esa posicion es el mismo; en cualquier otro caso 0 (se empieza
        de nuevo).
        """
        try:
            saved = self.memory_manager.get_world_state().system_info.get("last_execution")
        except Exception as exc:
            logger.debug("[EXECUTOR] Sin punto de reanudacion: %s", exc)
            return 0
        if not isinstance(saved, dict) or saved.get("plan_id") != plan_id or saved.get("status") != "success":
            return 0
        index = saved.get("step_index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(plan):
            return 0
        step = plan[index]
        step_id = step.get("id") if isinstance(step, dict) else getattr(step, "id", None)
        return index + 1 if str(step_id) == str(saved.get("node_id")) else 0

    def _goal_reached(self, goal: Any, state: Dict[str, Any]) -> bool:
        """Objetivo cumplido segun ``state``, con la aplicacion resuelta en el catalogo."""
        name = self._goal_application_name(goal)
        opened = state.get(f"{application_state_key(name)}_open") if name else None
        if opened is None:
            return self._goal_achieved(goal, state)
        goal_type = goal.get("type") if isinstance(goal, dict) else getattr(goal, "type", "")
        return bool(opened) if str(goal_type).lower() == "open_application" else not bool(opened)

    def _update_world_state_after_failure(self, node: Dict[str, Any], result: ExecutionResult) -> None:
        """Registra el fallo y su timestamp, persistiendolo en el estado del mundo.

        El fallo real se guarda tanto por aplicacion (para que la replanificacion
        y verificacion puedan consultar si una aplicacion fallo) como en un
        registro global de fallos recientes. No altera los estados de exito.
        """
        application = str(node.get("application") or "").strip()
        if application:
            self.current_state.application_states.setdefault(application, {})["last_action_failed"] = True
        self.current_state.timestamp = time.time()
        ts = self.current_state.timestamp
        failure_entry = {
            "node_id": result.node_id or node.get("id"),
            "action": node.get("action") or node.get("id"),
            "application": application or None,
            "error": result.error,
            "timestamp": ts,
            "execution_time": result.execution_time,
            "status": result.status.value,
        }
        # Persistir el fallo real por aplicacion (alimenta replanificacion/verificacion).
        if application:
            app_key = application_state_key(application)
            try:
                self.memory_manager.update_world_state(
                    f"app_{app_key}",
                    {
                        "last_action_failed": True,
                        "last_error": result.error,
                        "last_failure_timestamp": ts,
                        "last_failed_node": failure_entry["node_id"],
                    },
                )
            except Exception:
                logger.exception("[EXECUTOR] No se pudo persistir el fallo de la aplicacion %s", application)
        # Persistir registro global de fallos recientes (historia acotada a 50).
        try:
            world_state = self.memory_manager.get_world_state()
            system_info = getattr(world_state, "system_info", None)
            if not isinstance(system_info, dict):
                system_info = {}
            failures = list(system_info.get("last_failures", []) or [])
            failures.append(failure_entry)
            failures = failures[-50:]
            self.memory_manager.update_world_state("last_failures", failures)
        except Exception:
            logger.exception("[EXECUTOR] No se pudo persistir el registro global de fallos")

    def _goal_achieved(self, goal: Dict[str, Any], current_state: Dict[str, Any]) -> bool:
        """Comprueba objetivos conocidos usando tanto estado plano como estado anidado."""
        if not isinstance(goal, dict):
            goal = {
                "type": getattr(goal, "type", None),
                "target": getattr(goal, "target", None),
                "metadata": getattr(goal, "metadata", {}) or {},
            }
        goal_type = str(goal.get("type", "")).lower()
        target = goal.get("target")
        if goal_type in {"navigate", "navigate_stream"}:
            target_url = target if isinstance(target, str) else target.get("url") if isinstance(target, dict) else None
            if not target_url:
                return False
            current_url = current_state.get("current_url")
            return isinstance(current_url, str) and current_url.rstrip("/") == str(target_url).rstrip("/")
        if goal_type in {"open_application", "close_application"}:
            target_name = application_state_key(target)
            if not target_name:
                return False
            opened = current_state.get(f"{target_name}_open")
            app_states = current_state.get("application_states", {})
            nested = app_states.get(target_name, {}) if isinstance(app_states, dict) else {}
            if opened is None and isinstance(nested, dict):
                opened = nested.get("open")
            opened = bool(opened) if opened is not None else False
            return opened if goal_type == "open_application" else not opened
        if goal_type == "search":
            return bool(current_state.get("search_performed"))
        metadata = goal.get("metadata", {})
        target_state = metadata.get("target_state") if isinstance(metadata, dict) else None
        if isinstance(target_state, dict) and target_state:
            return all(self._get_nested_value(current_state, str(k)) == v for k, v in target_state.items())
        return False

    def _execute_node_action(self, node: Dict[str, Any], timeout: Optional[float]) -> Any:
        """Ejecuta callback explicito o accion registrada vinculada al nodo."""
        parameters = node.get("parameters", {}) or {}
        if not isinstance(parameters, dict):
            raise TypeError("Los parametros del nodo deben ser un diccionario")
        metadata = node.get("metadata", {}) if isinstance(node.get("metadata"), dict) else {}
        callback = node.get("execute_callback") or metadata.get("execute_callback")
        if callable(callback):
            result = callback(current_state=self._get_state_for_planning(), **copy.deepcopy(parameters))
            return result

        action_name = node.get("action")
        node_id = node.get("id")
        explicit_action = metadata.get("action_name") or metadata.get("action")
        if explicit_action and (not action_name or action_name == node_id):
            action_name = explicit_action
        action_name = action_name or node_id
        if not action_name:
            raise ValueError("Nodo sin accion definida")
        node_type = str(getattr(node.get("type"), "value", node.get("type", ""))).lower()
        if node_type in {"state", "resource", "goal", "application", "ui_element", "result", "plan"}:
            raise ValueError(f"El nodo {node_id} es declarativo y no se puede ejecutar como accion")
        verify = node.get("verify", metadata.get("verify", True))
        # Sin estado: las precondiciones del paso ya se comprobaron en
        # ``_check_node_preconditions``. Pasar aqui el estado las volvia a evaluar
        # con el registro, que no deriva hechos como ``application_open`` y
        # rechazaba siempre acciones como ``close_application``.
        return self.execute_action(str(action_name), dict(parameters), state=None, verify=bool(verify), timeout=timeout)

    def _check_node_preconditions(self, node: Dict[str, Any]) -> bool:
        """Evalua todas las precondiciones; las desconocidas no se consideran verdaderas."""
        return not self._unmet_node_preconditions(node)

    def _unmet_node_preconditions(self, node: Dict[str, Any]) -> List[str]:
        """Precondiciones del paso que no se cumplen ahora, por su nombre."""
        conditions = node.get("preconditions", []) or []
        # Una sola instantanea para todas: sacarla copia el estado entero.
        state = self._get_state_for_planning() if conditions else {}
        unmet = [condition_text(condition) for condition in conditions if not self._evaluate_condition(condition, state)]
        if unmet:
            logger.warning("[EXECUTOR] Precondiciones no satisfechas para nodo %s: %s", node.get("id"), unmet)
        return unmet

    def _evaluate_condition(self, condition: Any, state: Optional[Dict[str, Any]] = None) -> bool:
        """Evalua condiciones tipadas, callbacks, diccionarios o claves de estado.

        ``state`` es la instantanea sobre la que se evalua; sin ella se saca una.
        """
        if state is None:
            state = self._get_state_for_planning()
        if isinstance(condition, bool):
            return condition
        if callable(condition):
            try:
                return bool(condition(state))
            except Exception:
                logger.exception("[EXECUTOR] Error evaluando precondicion callable")
                return False
        if not isinstance(condition, (str, dict)):
            # Compatibilidad con objetos Condition del modulo preconditions_effects_types.
            for method_name in ("evaluate", "is_satisfied", "check", "matches"):
                evaluator = getattr(condition, method_name, None)
                if callable(evaluator):
                    try:
                        return bool(evaluator(state))
                    except TypeError:
                        try:
                            return bool(evaluator())
                        except Exception:
                            return False
                    except Exception:
                        return False
            converter = getattr(condition, "to_dict", None)
            if callable(converter):
                try:
                    converted = converter()
                    if isinstance(converted, dict):
                        return self._evaluate_condition(converted, state)
                except Exception:
                    return False
            return False

        if isinstance(condition, dict) and "type" in condition:
            # Condicion tipada: la misma implementacion que el registro y el
            # planificador (antes aqui se ignoraba el tipo y se comparaba por igualdad).
            return evaluate_condition(condition, state)

        if isinstance(condition, dict):
            key = condition.get("key", condition.get("state", condition.get("path")))
            if key is None:
                return all(self._evaluate_condition({"key": k, "value": v}, state) for k, v in condition.items())
            expected = condition.get("equals", condition.get("value", condition.get("expected", True)))
            actual = self._get_nested_value(state, str(key))
            operator = str(condition.get("operator", "eq")).lower()
            try:
                if operator in {"eq", "=="}:
                    return actual == expected
                if operator in {"ne", "!="}:
                    return actual != expected
                if operator in {"gt", ">"}:
                    return actual > expected
                if operator in {"gte", ">="}:
                    return actual >= expected
                if operator in {"lt", "<"}:
                    return actual < expected
                if operator in {"lte", "<="}:
                    return actual <= expected
                if operator == "exists":
                    return actual is not None
            except (TypeError, ValueError):
                return False
            return False

        key = condition.strip()
        if not key:
            return True
        actual = self._get_nested_value(state, key)
        if actual is not None:
            return bool(actual)

        lowered = key.lower()
        app_states = self.current_state.application_states
        normalized_apps = {
            application_state_key(name): details
            for name, details in app_states.items()
        }
        if lowered.startswith("app_"):
            return lowered[4:] in normalized_apps
        if lowered.startswith("ui_"):
            requested = lowered[3:]
            return any(str(name).lower() == requested for name in self.current_state.ui_elements)

        # Generic application/browser conditions can be satisfied by the canonical nested state.
        if lowered in {"application_open", "application_active", "browser_open", "browser_active"}:
            target_field = "active" if lowered.endswith("active") else "open"
            browser_only = lowered.startswith("browser_")
            for app_name, details in normalized_apps.items():
                if not isinstance(details, dict):
                    continue
                if browser_only and not any(browser in app_name for browser in ("chrome", "edge", "firefox", "browser")):
                    continue
                if bool(details.get(target_field, False)):
                    return True
            return False

        for suffix, field_name in (("_open", "open"), ("_active", "active"), ("_closed", "open")):
            if lowered.endswith(suffix):
                app_name = lowered[:-len(suffix)]
                app_state = normalized_apps.get(app_name, {})
                if isinstance(app_state, dict) and field_name in app_state:
                    value = bool(app_state[field_name])
                    return not value if suffix == "_closed" else value

        if lowered in {"application_available", "browser_available"}:
            browser_only = lowered == "browser_available"
            if any(
                not browser_only or any(browser in name for browser in ("chrome", "edge", "firefox", "browser"))
                for name in normalized_apps
            ):
                return True
            # If the runtime hasn't observed an application yet, consult the declarative catalog.
            manager_factory = getattr(applications, "get_application_manager", None)
            if callable(manager_factory):
                try:
                    manager = manager_factory()
                    catalog = getattr(manager, "applications", {}) or {}
                    if isinstance(catalog, dict):
                        if not browser_only and catalog:
                            return True
                        return any(any(browser in str(name).lower() for browser in ("chrome", "edge", "firefox", "browser")) for name in catalog)
                except Exception:
                    pass
            if not browser_only:
                return bool(state.get("available_actions"))
            return False
        if lowered == "resources_available":
            return bool(state.get("resources_available", state.get("available_actions")))
        return False

    @staticmethod
    def _get_nested_value(state: Dict[str, Any], key: str) -> Any:
        if key in state:
            return state[key]
        current: Any = state
        for part in key.split("."):
            if not isinstance(current, dict) or part not in current:
                return None
            current = current[part]
        return current

    def _try_alternative(
        self,
        node: Dict[str, Any],
        failed_result: ExecutionResult,
        timeout: Optional[float] = None,
    ) -> ExecutionResult:
        """Prueba alternativas declaradas, sin repetir la accion original.

        No se prueba ninguna si el fallo deja el resultado en duda (verificacion
        o tiempo agotado): la accion pudo tener efecto y otra via lo duplicaria.
        """
        alternatives = node.get("alternatives", []) or []
        if not alternatives or failed_result.failure_kind in UNCERTAIN_FAILURES:
            return failed_result

        started = time.perf_counter()
        tried: List[str] = []
        for raw_alternative in alternatives:
            if isinstance(raw_alternative, dict):
                alternative_node = copy.deepcopy(raw_alternative)
                action_name = alternative_node.get("action") or alternative_node.get("id")
                alternative_node.setdefault("parameters", copy.deepcopy(node.get("parameters", {}) or {}))
                alternative_node.setdefault("preconditions", copy.deepcopy(node.get("preconditions", []) or []))
                alternative_node.setdefault("effects", copy.deepcopy(node.get("effects", []) or []))
                alternative_node.setdefault("application", node.get("application"))
                alternative_node.setdefault("ui_element", node.get("ui_element"))
                alternative_node.setdefault("cost", self._safe_cost(node.get("cost", 1.0)) * 0.9)
                alternative_node["action"] = action_name
                alternative_label = str(alternative_node.get("id") or action_name or "unknown")
            else:
                action_name = str(raw_alternative or "").strip()
                alternative_label = action_name
                alternative_node = {
                    "id": f"alternative_{action_name}",
                    "action": action_name,
                    "parameters": copy.deepcopy(node.get("parameters", {}) or {}),
                    "preconditions": copy.deepcopy(node.get("preconditions", []) or []),
                    "effects": copy.deepcopy(node.get("effects", []) or []),
                    "application": node.get("application"),
                    "ui_element": node.get("ui_element"),
                    "cost": self._safe_cost(node.get("cost", 1.0)) * 0.9,
                    "alternatives": [],
                }
            if not action_name or action_name == node.get("action"):
                continue
            tried.append(alternative_label)
            try:
                if not self._check_node_preconditions(alternative_node):
                    continue
                raw = self._execute_node_action(alternative_node, timeout=timeout)
                if raw is not None and self._verify_node_success(alternative_node, raw):
                    return ExecutionResult(
                        status=ExecutionStatus.SUCCESS,
                        result=raw,
                        execution_time=max(0.0, time.perf_counter() - started),
                        node_id=alternative_label,
                        retries=failed_result.retries,
                        alternatives_tried=tried,
                        executed_node=alternative_node,
                    )
            except Exception as exc:
                logger.warning("[EXECUTOR] Alternativa %s fallo: %s", alternative_label, exc)

        failed_result.alternatives_tried = list(dict.fromkeys((failed_result.alternatives_tried or []) + tried))
        return failed_result

    def _update_world_state(
        self,
        node: Dict[str, Any],
        result: ExecutionResult,
        checkpoint: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Actualiza el mundo unicamente tras confirmar el exito del nodo.

        ``checkpoint`` (``plan_id`` e indice del paso) se guarda con el ultimo
        paso correcto para poder reanudar el plan.
        """
        if result.status != ExecutionStatus.SUCCESS:
            return
        app_name = str(node.get("application") or "").strip()
        app_key = application_state_key(app_name)
        app_state = self.current_state.application_states.setdefault(app_name, {}) if app_name else None
        effects = [str(effect).strip().lower() for effect in (node.get("effects", []) or [])]
        for effect in effects:
            # Solo los efectos de esta aplicacion: "tab_closed" no cierra el navegador. Los
            # demas hechos los anota ``_record_declared_facts``.
            if effect in {"app_open", "application_open", f"{app_key}_open"}:
                if app_state is not None:
                    app_state["open"] = True
                if app_key:
                    state_key = effect if effect.endswith("_open") and effect != "application_open" else f"{app_key}_open"
                    setattr(self.current_state, "timestamp", time.time())
                    # Keep flattened keys in sync for old precondition consumers.
                    self.current_state.constraints = [c for c in self.current_state.constraints if c != state_key]
                    self.current_state.__dict__[state_key] = True
            elif effect in {"app_active", "application_active", f"{app_key}_active"}:
                if app_state is not None:
                    app_state["active"] = True
                if app_key:
                    self.current_state.__dict__[f"{app_key}_active"] = True
            elif effect in {"app_closed", "application_closed", f"{app_key}_closed"}:
                if app_state is not None:
                    app_state["open"] = False
                    # Una aplicacion cerrada no puede seguir en primer plano.
                    app_state["active"] = False
                if app_key:
                    self.current_state.__dict__[f"{app_key}_open"] = False
                    self.current_state.__dict__[f"{app_key}_active"] = False
            elif effect in {"app_minimized", "window_minimized"}:
                if app_state is not None:
                    app_state["active"] = False
            elif effect in {"address_bar_focused", "element_focused", "focused"} or effect.endswith("_focused"):
                element = node.get("ui_element") or effect.removesuffix("_focused")
                if element:
                    self.current_state.ui_elements.setdefault(str(element), {})["focused"] = True
            elif effect in {"url_typed", "text_typed", "typed"}:
                if app_state is not None:
                    app_state["url_typed" if effect == "url_typed" else "typed"] = True
            elif effect in {"destination_loaded", "page_loaded", "url_changed"}:
                if app_state is not None:
                    app_state["destination_loaded"] = True
                self.current_state.__dict__["destination_loaded"] = True
            elif effect in {"search_performed", "results_displayed"}:
                self.current_state.__dict__["search_performed"] = True

        self._record_declared_facts(node)
        raw_result = result.result
        if isinstance(raw_result, dict):
            updates = raw_result.get("state_updates") or raw_result.get("new_state_updates")
            if isinstance(updates, dict):
                self._apply_state_updates(updates)
            if isinstance(raw_result.get("new_state"), dict):
                self._apply_state_updates(raw_result["new_state"])
            for key in ("current_url", "resolved_url", "entity_resolved", "search_performed", "browser_ready"):
                if key in raw_result:
                    self.current_state.__dict__[key] = raw_result[key]

        ui_element = node.get("ui_element")
        if ui_element:
            ui_state = self.current_state.ui_elements.setdefault(str(ui_element), {})
            for effect in effects:
                if "focus" in effect:
                    ui_state["focused"] = True
                if "click" in effect:
                    ui_state["clicked"] = True
                if "typed" in effect or effect == "text_typed":
                    ui_state["typed"] = True

        self.current_state.timestamp = time.time()
        executed_id = result.node_id or str(node.get("id") or node.get("action") or "unknown")
        # Sin repetidos y en el orden real: una accion que se repite pasa al final.
        previous = [action for action in self.current_state.last_actions if action != executed_id]
        self.current_state.last_actions = (previous + [executed_id])[-100:]
        self._clear_failure(app_name, app_key, app_state)
        try:
            # ``update_world_state`` recibe clave y valor: con un solo diccionario
            # lanzaba y el ultimo paso correcto nunca se guardaba.
            self.memory_manager.update_world_state("last_execution", {
                "node_id": executed_id,
                "timestamp": self.current_state.timestamp,
                "status": result.status.value,
                "node_effects": effects,
                "application": app_name or None,
                "ui_element": ui_element,
                **(checkpoint or {}),
            })
        except Exception:
            logger.exception("[EXECUTOR] No se pudo persistir el estado tras %s", executed_id)

    def _clear_failure(self, app_name: str, app_key: str, app_state: Optional[Dict[str, Any]]) -> None:
        """Una accion que sale bien borra la marca de fallo que dejo la anterior en esa aplicacion."""
        if app_state is None or not app_state.pop("last_action_failed", False):
            return
        try:
            self.memory_manager.update_world_state(f"app_{app_key}", {"last_action_failed": False})
        except Exception:
            logger.exception("[EXECUTOR] No se pudo borrar la marca de fallo de %s", app_name)

    def _record_declared_facts(self, node: Dict[str, Any]) -> None:
        """Anota los hechos que deja un paso confirmado, como los simula el planificador.

        Sin ellos, un plan nuevo calculado desde este estado volveria a incluir
        pasos ya hechos (escribir dos veces el mismo texto, por ejemplo).
        """
        before = self._get_state_for_planning()
        try:
            after = apply_declared_effects(before, node.get("effects", []) or [])
        except Exception:
            logger.exception("[EXECUTOR] No se pudieron anotar los efectos de %s", node.get("id"))
            return
        self.current_state.update({
            key: value for key, value in after.items()
            if key not in before or before[key] != value
        })

    def _apply_state_updates(self, updates: Dict[str, Any]) -> None:
        """Fusiona actualizaciones explicitas con el estado runtime."""
        if not isinstance(updates, dict):
            return
        for key, value in updates.items():
            if key == "application_states" and isinstance(value, dict):
                for app, app_data in value.items():
                    if isinstance(app_data, dict):
                        self.current_state.application_states.setdefault(str(app), {}).update(copy.deepcopy(app_data))
            elif key == "ui_elements" and isinstance(value, dict):
                for element, element_data in value.items():
                    if isinstance(element_data, dict):
                        self.current_state.ui_elements.setdefault(str(element), {}).update(copy.deepcopy(element_data))
            elif key in {"available_actions", "last_actions", "constraints"} and isinstance(value, list):
                setattr(self.current_state, key, list(value))
            elif key != "timestamp":
                self.current_state.__dict__[key] = copy.deepcopy(value)

    def execute_action(
        self,
        action_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        state: Any = None,
        verify: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        """Ejecuta una accion registrada y verifica su resultado antes de confirmarlo."""
        started = time.perf_counter()
        if not isinstance(action_name, str) or not action_name.strip():
            raise ValueError("action_name debe ser un nombre no vacio")
        safe_parameters = dict(parameters or {})
        if not isinstance(parameters, (dict, type(None))):
            raise TypeError("parameters debe ser un diccionario")

        action_info = self.action_registry.get_action(action_name)
        if action_info is None:
            raise ValueError(f"Accion no encontrada: {action_name}")
        state_value = state.__dict__ if hasattr(state, "__dict__") and not isinstance(state, dict) else state

        try:
            validate = getattr(self.action_registry, "validate_action", None)
            if callable(validate) and not validate(action_name, safe_parameters):
                raise ValueError(f"Parametros no validos para: {action_name}")
            checker = getattr(action_info, "matches_preconditions", None)
            if state_value is not None and callable(checker) and not checker(state_value):
                raise ValueError(f"Precondiciones no satisfechas para: {action_name}")

            def invoke() -> Any:
                return self.action_registry.execute_action(action_name, safe_parameters)

            if timeout is not None and float(timeout) > 0:
                pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-action")
                future = pool.submit(invoke)
                try:
                    result = future.result(timeout=float(timeout))
                except FuturesTimeoutError as exc:
                    future.cancel()
                    # Una accion fisica ya iniciada no se puede cancelar de forma segura.
                    # No se reintenta automaticamente tras este resultado incierto.
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise TimeoutError(
                        f"Accion {action_name} supero {float(timeout):.2f}s; el resultado externo puede ser incierto"
                    ) from exc
                except BaseException:
                    pool.shutdown(wait=True)
                    raise
                else:
                    pool.shutdown(wait=True)
            else:
                result = invoke()

            verifier = getattr(action_info, "verify_success", None)
            if verify and callable(verifier) and not verifier(result, **safe_parameters):
                raise ActionVerificationError(f"Accion ejecutada pero no verificada: {action_name}")
        except Exception as exc:
            elapsed = max(0.0, time.perf_counter() - started)
            logger.warning("[EXECUTOR] La accion %s fallo tras %.2f s: %s", action_name, elapsed, exc)
            raise

        # Lo que se aprende de la accion lo anota el observador del registro.
        return result

    def can_execute(
        self,
        action_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        state: Any = None,
    ) -> bool:
        """Comprueba si una accion registrada puede ejecutarse ahora."""
        try:
            action_info = self.action_registry.get_action(action_name)
            if action_info is None:
                return False
            safe_parameters = dict(parameters or {})
            validate = getattr(self.action_registry, "validate_action", None)
            if callable(validate) and not validate(action_name, safe_parameters):
                return False
            state_value = state.__dict__ if hasattr(state, "__dict__") and not isinstance(state, dict) else state
            checker = getattr(action_info, "matches_preconditions", None)
            return state_value is None or not callable(checker) or bool(checker(state_value))
        except Exception:
            return False

    def process_and_execute(self, llm_response: str) -> str:

        """Procesa respuesta LLM y ejecuta comando (mantenido para compatibilidad)."""

        if not isinstance(llm_response, str):

            return str(llm_response)

        match = self._COMMAND_PATTERN.search(llm_response)

        if not match:

            return llm_response.strip()

        command_name = match.group(1)

        args_str = match.group(2)


        clean_text = (

            llm_response[:match.start()] + llm_response[match.end():]

        ).strip()

        try:

            parsed_args = self._parse_args(args_str)

            result = self._execute_legacy_or_registered(command_name, parsed_args)

            if result is not None and not isinstance(result, str):

                result = str(result)

            return result or clean_text

        except Exception as exc:

            logger.error(r"[EXECUTOR] Error ejecutando comando legacy %s: %s", llm_response, exc)

            return f"Error en ejecuci\u00f3n: {exc}"

    def _execute_legacy_or_registered(self, command_name: str, positional_args: tuple) -> Any:
        """Ejecuta el comando por el registro de acciones, que es el unico despacho.

        Una funcion sin registrar no se llama: antes cualquier funcion de los
        modulos de acciones, tambien las internas, se podia ejecutar por su nombre.
        """
        action_info = self.action_registry.get_action(command_name)
        if action_info is None:
            raise ValueError(f"Comando no reconocido: {command_name}")
        parameters = self._positional_to_named_parameters(action_info, positional_args)
        return self.execute_action(action_info.name, parameters)

    def _positional_to_named_parameters(self, action_info: ActionInfo, positional_args: tuple) -> Dict[str, Any]:

        """Convierte argumentos posicionales a nombrados."""

        if not positional_args:

            return {}

        parameter_names = list(action_info.parameters.keys())

        if len(positional_args) > len(parameter_names):

            raise ValueError(

                f"Demasiados argumentos para {action_info.name}: "

                f"esperados {len(parameter_names)}, recibidos {len(positional_args)}"

            )

        return {

            parameter_names[index]: value for index, value in enumerate(positional_args)

        }

    def _parse_args(self, args_str: Optional[str]) -> tuple:

        """Parsea argumentos mediante ast.literal_eval."""

        if args_str is None:

            return ()

        args_str = args_str.strip()

        if not args_str:

            return ()

        try:

            parsed_args = ast.literal_eval(f"({args_str})")

            return parsed_args if isinstance(parsed_args, tuple) else (parsed_args,)

        except (ValueError, SyntaxError, TypeError) as exc:

            raise ValueError(f"Argumentos no validos: {args_str}") from exc

    # ========================================================================

    # ESTADO Y ESTADISTICAS

    # ========================================================================

    def get_current_state(self) -> ExecutionState:

        """Obtiene el estado actual del mundo."""

        return self.current_state

    def update_state(self, update_data: Dict[str, Any]) -> None:

        """Actualiza el estado del mundo."""

        self.current_state.update(update_data)

    def get_action_stats(self) -> Dict[str, Any]:
        """Obtiene estadisticas de ejecucion de acciones."""
        stats = getattr(self.learning_system, "action_stats", None) or {}
        return {name: asdict(value) for name, value in stats.items()}

    # ========================================================================

    # INTERFACES DE APRENDIZAJE (FASE 18)

    # ========================================================================

    def get_learning_insights(self) -> Dict[str, Any]:

        """

        Obtiene insights del sistema de aprendizaje (FASE 18).

        Returns:

            Insights detallados del sistema de aprendizaje

        """

        if not self.learning_system:

            return {"error": "Sistema de aprendizaje no disponible"}

        return self.learning_system.get_system_insights()

    def get_action_learning_insights(self, action_name: str) -> Dict[str, Any]:

        """

        Obtiene insights especificos de una accion (FASE 18).

        Args:

            action_name: Nombre de la accion

        Returns:

            Insights detallados de la accion

        """

        if not self.learning_system:

            return {"error": "Sistema de aprendizaje no disponible"}

        return self.learning_system.get_action_insights(action_name)

    def get_cost_adjustments(self) -> Dict[str, float]:

        """

        Obtiene ajustes de coste aprendidos (FASE 18).

        Returns:

            Ajustes de coste por accion

        """

        if not self.learning_system:

            return {}

        return self.learning_system.get_cost_adjustments()

    def export_learning_data(self, filepath: str) -> None:

        """

        Exporta datos de aprendizaje (FASE 18).

        Args:

            filepath: Ruta del archivo de exportacion

        """

        if not self.learning_system:

            logger.warning(r"Sistema de aprendizaje no disponible para exportar")

            return

        self.learning_system.export_learning_data(filepath)

    def import_learning_data(self, filepath: str) -> None:

        """

        Importa datos de aprendizaje (FASE 18).

        Args:

            filepath: Ruta del archivo de importacion

        """

        if not self.learning_system:

            logger.warning(r"Sistema de aprendizaje no disponible para importar")

            return

        self.learning_system.import_learning_data(filepath)

    def clear_learning_data(self) -> None:

        """Limpia datos de aprendizaje (FASE 18)."""

        if not self.learning_system:

            logger.warning(r"Sistema de aprendizaje no disponible para limpiar")

            return

        self.learning_system.clear_learning_data()

    def enable_learning(self, enabled: bool = True) -> None:

        """

        Habilita o deshabilita el aprendizaje (FASE 18).

        Args:

            enabled: Si se debe habilitar el aprendizaje

        """

        if not self.learning_system:

            logger.warning(r"Sistema de aprendizaje no disponible")

            return

        self.learning_system.enable_learning(enabled)

    # ========================================================================

    # INTERFACES PUBLICAS

    # ========================================================================

    def list_commands(self) -> List[str]:
        """Lista todas las acciones registradas."""
        return sorted(self.action_registry.list_actions())

    def get_plannable_actions(self) -> Dict[str, ActionInfo]:

        """Obtiene acciones disponibles para planificacion."""

        return self.action_registry.get_plannable_actions()

    def get_action_info(self, action_name: str) -> Optional[ActionInfo]:

        """Obtiene informacion de una accion especifica."""

        return self.action_registry.get_action(action_name)

    # ========================================================================

    # EJECUCION DE OBJETIVOS (FASE 7 - INTEGRACION CON PLANIFICADOR)

    # ========================================================================

    def execute_goal(
        self,
        goal: Goal,
        max_planning_time: float = 30.0,
        find_alternatives: bool = True,
        plan_id: Optional[str] = None,
        enable_learning: bool = True,
        optimize: bool = False,
        confirm: Optional[Callable[[List[Dict[str, Any]]], Optional[str]]] = None,
    ) -> Dict[str, Any]:
        """Planifica y ejecuta un objetivo, devolviendo el resultado confirmado.

        ``confirm`` recibe los pasos ya planificados y devuelve una pregunta si
        alguno exige que el usuario lo acepte antes: entonces no se ejecuta
        nada y el resultado lleva ``blocked_reason="confirmation_required"``.
        """
        started = time.perf_counter()
        if goal is None or not getattr(goal, "id", None):
            return {"success": False, "error": "Objetivo inv\u00e1lido", "goal_id": None}
        if self.planner is None:
            return {"success": False, "error": "Planner no disponible", "goal_id": goal.id}

        old_learning_state = getattr(self.learning_system, "learning_enabled", None) if self.learning_system else None
        executing = False
        try:
            if self.learning_system is not None:
                self.learning_system.enable_learning(bool(enable_learning))
            # Se parte de lo que dice el SO, no de lo que se supone: sin esto
            # "cierra X" con una aplicacion nunca observada se daba por cumplido.
            self._observe_goal_application(goal)
            self._configure_graph_planning()
            planning_result = self.planner.plan(
                goal=goal,
                current_state=self._get_state_for_planning(),
                max_planning_time=max(0.01, float(max_planning_time)),
                find_alternatives=bool(find_alternatives),
                use_optimization=bool(optimize),
            )
            status = getattr(getattr(planning_result, "status", None), "value", getattr(planning_result, "status", None))
            planned_steps = list(getattr(planning_result, "plan", []) or [])
            blocked = self._blocked_goal_result(goal, planning_result, planned_steps, started)
            if blocked is not None:
                return blocked
            if str(status).lower() != "completed":
                return {
                    "success": False,
                    "error": "Planificaci\u00f3n fallida",
                    "goal_id": goal.id,
                    "planning_time": getattr(planning_result, "execution_time", 0.0),
                    "warnings": list(getattr(planning_result, "warnings", []) or []),
                    "plan": None,
                    "total_time": max(0.0, time.perf_counter() - started),
                }

            actual_plan_id = plan_id or f"goal_{goal.id}_{int(time.time() * 1000)}"
            question = confirm(planned_steps) if callable(confirm) and planned_steps else None
            if question:
                return {
                    "success": False,
                    "blocked": True,
                    "blocked_reason": "confirmation_required",
                    "question": question,
                    "goal_id": goal.id,
                    "goal_type": getattr(goal, "type", None),
                    "plan": planned_steps,
                    "total_time": max(0.0, time.perf_counter() - started),
                }
            if not planned_steps:
                # El Planner utiliza un plan vacio cuando el objetivo ya esta satisfecho.
                self._goal_lifecycle(goal, "record_result", True)
                quality = getattr(getattr(planning_result, "quality", None), "value", getattr(planning_result, "quality", None))
                return {
                    "success": True,
                    "goal_id": goal.id,
                    "goal_type": getattr(goal, "type", None),
                    "plan_id": actual_plan_id,
                    "plan_length": 0,
                    "planning_time": max(0.0, float(getattr(planning_result, "execution_time", 0.0) or 0.0)),
                    "execution_time": 0.0,
                    "total_time": max(0.0, time.perf_counter() - started),
                    "quality": quality,
                    "alternatives_found": len(getattr(planning_result, "alternatives", []) or []),
                    "plan": [],
                    "execution_status": "success",
                    "error": None,
                    "goal_verified": self._goal_verified(goal),
                    "world_state": self._get_state_for_planning(),
                    "message": "Objetivo ya alcanzado; no se requiere ejecuci\u00f3n",
                }
            self._goal_lifecycle(goal, "mark_executing")
            executing = True
            execution_result = self.execute_plan(planned_steps, plan_id=actual_plan_id)
            quality = getattr(getattr(planning_result, "quality", None), "value", getattr(planning_result, "quality", None))
            executed = execution_result.status == ExecutionStatus.SUCCESS
            # El resultado de las acciones no basta: se vuelve a mirar el SO.
            goal_verified = self._goal_verified(goal) if executed else None
            success = executed and goal_verified is not False
            error = execution_result.error
            if executed and not success:
                error = "Las acciones terminaron bien pero el sistema no muestra el objetivo cumplido"
            self._goal_lifecycle(goal, "record_result", success, error=error)
            self._learn_goal_result(goal, success, goal_verified, execution_result.execution_time)
            return {
                "success": success,
                "goal_id": goal.id,
                "goal_type": getattr(goal, "type", None),
                "plan_id": actual_plan_id,
                "plan_length": len(getattr(planning_result, "plan", []) or []),
                "planning_time": max(0.0, float(getattr(planning_result, "execution_time", 0.0) or 0.0)),
                "execution_time": execution_result.execution_time,
                "total_time": max(0.0, time.perf_counter() - started),
                "quality": quality,
                "alternatives_found": len(getattr(planning_result, "alternatives", []) or []),
                "plan": getattr(planning_result, "plan", []),
                "execution_status": execution_result.status.value,
                "error": error,
                "goal_verified": goal_verified,
                "operation_error": execution_result.operation_error,
                "partial_success": execution_result.partial_success,
                "step_results": list(execution_result.step_results),
                "execution_result": execution_result.to_dict(),
                "world_state": self._get_state_for_planning(),
            }
        except Exception as exc:
            logger.exception("[EXECUTOR] Error ejecutando el objetivo %s", getattr(goal, "id", None))
            # Con "plan" presente quien llama sabe que el plan llego a ejecutarse y no lo repite por otra via.
            return {"success": False, "error": str(exc), "goal_id": getattr(goal, "id", None),
                    "plan": [] if executing else None, "total_time": max(0.0, time.perf_counter() - started)}
        finally:
            if self.learning_system is not None and old_learning_state is not None:
                try:
                    self.learning_system.enable_learning(bool(old_learning_state))
                except Exception:
                    logger.exception("[EXECUTOR] No se pudo restaurar la configuracion de aprendizaje")

    def _learn_goal_result(self, goal: Any, success: bool, verified: Optional[bool], seconds: float) -> None:
        """Entrega al aprendizaje el resultado de un objetivo contrastado con el sistema."""
        if self.learning_system is None:
            return
        application = self._goal_application_name(goal)
        key = f"{getattr(goal, 'type', 'goal')}|{application_state_key(application)}" if application else str(
            getattr(goal, "type", "goal"))
        try:
            self.learning_system.record_goal_result(key, success, {"goal_verified": verified}, seconds)
        except Exception:
            logger.exception("[EXECUTOR] No se pudo registrar el resultado del objetivo %s", key)

    def _configure_graph_planning(self) -> None:
        """Reconstruye el grafo del planificador con lo que se puede ejecutar ahora."""
        configure = getattr(self.planner, "configure_astar_planning", None)
        if not callable(configure):
            return
        try:
            # shortcut: se reconstruye en cada objetivo (aristas en O(n^2) sobre
            # los nodos); guardarlo por catalogo y permisos si el catalogo crece.
            configure(graph_type="application")
        except RuntimeError as exc:
            logger.warning("[EXECUTOR] Sin grafo para A*; se planifica en determinista: %s", exc)

    @staticmethod
    def _goal_lifecycle(goal: Any, method_name: str, *args: Any, **kwargs: Any) -> None:
        """Anota en el Goal su paso de estado, si el objeto lleva ese ciclo de vida."""
        method = getattr(goal, method_name, None)
        if callable(method):
            method(*args, **kwargs)

    def _blocked_goal_result(
        self,
        goal: Any,
        planning_result: Any,
        steps: List[Dict[str, Any]],
        started: float,
    ) -> Optional[Dict[str, Any]]:
        """Resultado de un objetivo que no puede empezar porque falta una condicion previa (11.6).

        Falta un recurso de interfaz calibrado en algun paso del plan, o no hay
        plan porque las precondiciones de sus pasos no se cumplen. No se
        ejecuta nada y el objetivo queda ``blocked``: cuando lo que falta se
        cumpla, se vuelve a pedir y se planifica de nuevo. None si no es el caso.
        """
        metadata = getattr(planning_result, "metadata", None)
        metadata = metadata if isinstance(metadata, dict) else {}
        reason = "ui_resources_missing"
        missing = [
            str(step.get("ui_resource_id") or step.get("ui_element"))
            for step in steps
            if isinstance(step, dict) and step.get("ui_resolution_required")
        ]
        if not steps and not missing:
            reason = "preconditions_unmet"
            missing = [
                str(entry.get("condition"))
                for item in metadata.get("preconditions_unmet", []) or []
                for entry in item.get("unmet", [])
            ]
        missing = list(dict.fromkeys(missing))
        if not missing:
            return None
        self._goal_lifecycle(goal, "mark_blocked", reason, missing)
        logger.info("[EXECUTOR] Objetivo %s bloqueado (%s): falta %s", getattr(goal, "id", None), reason, missing)
        return {
            "success": False,
            "blocked": True,
            "blocked_reason": reason,
            "missing": missing,
            "preparation": self._preparation_for(metadata) if reason == "ui_resources_missing" else [],
            "error": "Falta una condici\u00f3n previa: " + ", ".join(missing),
            "goal_id": getattr(goal, "id", None),
            "goal_type": getattr(goal, "type", None),
            "plan": None,
            "warnings": list(getattr(planning_result, "warnings", []) or []),
            "total_time": max(0.0, time.perf_counter() - started),
        }

    def _preparation_for(self, metadata: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Acciones registradas con las que se puede preparar lo que falta (calibrar la aplicacion)."""
        readiness = metadata.get("ui_readiness")
        needed = readiness.get("calibration_needed", []) if isinstance(readiness, dict) else []
        if not needed or self.action_registry.get_action("calibrate_application_ui") is None:
            return []
        apps = list(dict.fromkeys(str(resource).rsplit(".", 1)[0] for resource in needed))
        return [{"action": "calibrate_application_ui", "parameters": {"app_name": app}} for app in apps]

    @staticmethod
    def _goal_application_name(goal: Any) -> Optional[str]:
        """Nombre en el catalogo de la aplicacion de un objetivo de abrir o cerrar."""
        if isinstance(goal, dict):
            goal_type, target = goal.get("type"), goal.get("target")
        else:
            goal_type, target = getattr(goal, "type", ""), getattr(goal, "target", None)
        if str(goal_type or "").lower() not in {"open_application", "close_application"}:
            return None
        if isinstance(target, dict):
            target = target.get("app_name") or target.get("application") or target.get("name")
        name = str(target or "").strip()
        if not name:
            return None
        try:
            application = applications.get_application_manager().get_application(name)
        except Exception as exc:
            logger.debug("[EXECUTOR] No se pudo consultar la aplicacion %s: %s", name, exc)
            application = None
        return str(getattr(application, "name", None) or name)

    def _observe_goal_application(self, goal: Any, verifying: bool = False) -> Optional[bool]:
        """Mira en el SO si la aplicacion del objetivo esta abierta y lo anota en el estado.

        Solo lectura. Devuelve None si el objetivo no es de abrir o cerrar.
        Antes de abrir consta como cerrada, para que la accion de abrir se
        ejecute siempre: si ya esta abierta la trae al frente. Que tenga un
        proceso no dice que se vea (en la bandeja, minimizada, sin ventanas).
        Para cerrar y para comprobar el resultado (``verifying``) se miran su
        proceso y sus ventanas.
        """
        # Si hay navegador en el sistema (lo exigen los metodos de navegacion).
        self.current_state.update({"browser_available": _browser_available()})
        name = self._goal_application_name(goal)
        if name is None:
            return None
        if applications.is_web_page(name):
            return self._observe_web_page(goal, name, verifying)
        opening = str(getattr(goal, "type", "")).lower() == "open_application"
        # Por su proceso o, si el catalogo no declara ejecutable (paquetes,
        # aplicaciones descubiertas), por alguna ventana identificada como suya.
        is_open = (verifying or not opening) and bool(
            applications.is_application_open(name) or applications.has_application_window(name))
        details = self.current_state.application_states.setdefault(name, {})
        details["open"] = is_open
        if not is_open:
            details["active"] = False
        return is_open

    def _observe_web_page(self, goal: Any, name: str, verifying: bool) -> Optional[bool]:
        """Una pagina (YouTube) no tiene proceso ni ventana propios: no se puede comprobar en el SO.

        Para que el objetivo se ejecute siempre, consta como cerrada si se quiere
        abrir y como abierta si se quiere cerrar (la accion de cerrar dice si no
        la encuentra). Al verificar, None: vale el resultado de la accion.
        """
        if verifying:
            return None
        is_open = str(getattr(goal, "type", "")).lower() == "close_application"
        self.current_state.application_states.setdefault(name, {}).update(open=is_open, active=False)
        return is_open

    def _goal_verified(self, goal: Any) -> Optional[bool]:
        """Contrasta con el SO si un objetivo de abrir o cerrar se cumplio (None si es otro)."""
        is_open = self._observe_goal_application(goal, verifying=True)
        if is_open is None:
            return None
        return is_open if str(getattr(goal, "type", "")).lower() == "open_application" else not is_open

    def _get_state_for_planning(self) -> Dict[str, Any]:
        """Devuelve una instantanea independiente y compatible del estado actual."""
        # Lleva tambien las claves que anaden los resultados de las acciones (current_url).
        state = self.current_state.to_dict()
        state["applications"] = copy.deepcopy(self.current_state.application_states)
        for application, details in self.current_state.application_states.items():
            if not isinstance(details, dict):
                continue
            key = application_state_key(application)
            # Cada hecho observado da tambien su contrario: una transicion que
            # exige "<app>_closed" solo se puede recorrer si se sabe que lo esta.
            # Una aplicacion sin observar no da ninguno de los dos.
            if "open" in details:
                state[f"{key}_open"] = bool(details["open"])
                state[f"{key}_closed"] = not bool(details["open"])
            if "active" in details:
                state[f"{key}_active"] = bool(details["active"])
                state[f"{key}_inactive"] = not bool(details["active"])
        for element, details in self.current_state.ui_elements.items():
            if isinstance(details, dict):
                for property_name, value in details.items():
                    state[f"ui_{element}_{property_name}"] = copy.deepcopy(value)
        return state

    def create_goal_from_command(self, command_name: str, parameters: Dict[str, Any]) -> Optional[Goal]:

        """

        Crea un objetivo a partir de un comando legacy.

        Args:

            command_name: Nombre del comando

            parameters: Parametros del comando

        Returns:

            Goal creado o None si no se puede crear

        """

        # Mapeo basico de comandos a tipos de objetivo

        command_goal_mapping = {

            "abrir_youtube": ("open_application", "youtube"),

            "abrir_chrome": ("open_application", "chrome"),

            "navegar_a": ("navigate", parameters.get("url", "")),

            "buscar_en_google": ("search", parameters.get("query", "")),

            "cerrar_chrome": ("close_application", "chrome"),

        }

        if command_name in command_goal_mapping:

            goal_type, target = command_goal_mapping[command_name]

            return Goal(

                id=f"goal_{command_name}_{int(time.time())}",

                type=goal_type,

                target=target,

                description=f"Objetivo desde comando: {command_name}",

                metadata={

                    "original_command": command_name,

                    "parameters": parameters,

                    "created_from_legacy": True

                }

            )

        return None

_executor_instance: Optional[Executor] = None
_executor_instance_lock = threading.Lock()

def get_executor() -> Executor:
    """Obtiene el singleton global de Executor de manera segura ante concurrencia."""
    global _executor_instance
    if _executor_instance is None:
        with _executor_instance_lock:
            if _executor_instance is None:
                _executor_instance = Executor()
    return _executor_instance

__all__ = ["Executor", "ExecutionResult", "ExecutionStatus", "ExecutionState", "get_executor"]
