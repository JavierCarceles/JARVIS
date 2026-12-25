"""Tipos base para el sistema de precondiciones y efectos.

Evita importaciones circulares con ``action_registry`` y mantiene un contrato
comun para la evaluacion de condiciones y la aplicacion de efectos sobre el
estado utilizado por el grafo y el planificador.

Las condiciones invalidas fallan de forma segura. Los efectos devuelven un
estado nuevo y no modifican el estado de entrada.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from math import isfinite
from typing import Any, Callable, Dict, List, Optional, Set

from src.core.log import get_logger

logger = get_logger(__name__)


State = Dict[str, Any]
ConditionFunction = Callable[[State], bool]
EffectFunction = Callable[[State, Dict[str, Any]], State]

_MAX_COMPOSITE_DEPTH = 64


class ConditionType(Enum):
    """Tipos de condiciones de precondicion/efecto."""

    STATE_EQUALS = "state_equals"
    STATE_EXISTS = "state_exists"
    STATE_TRUE = "state_true"
    STATE_GREATER_THAN = "state_greater_than"
    STATE_LESS_THAN = "state_less_than"
    APPLICATION_OPEN = "application_open"
    APPLICATION_ACTIVE = "application_active"
    UI_ELEMENT_AVAILABLE = "ui_element_available"
    UI_ELEMENT_CALIBRATED = "ui_element_calibrated"
    CUSTOM_FUNCTION = "custom_function"
    COMPOSITE_AND = "composite_and"
    COMPOSITE_OR = "composite_or"


def _safe_copy(value: Any, memo: Optional[Dict[int, Any]] = None) -> Any:
    """Copia valores comunes de forma defensiva, tolerando objetos no copiables.

    ``deepcopy`` conserva normalmente la topologia de objetos y los ciclos. Si
    un objeto personalizado impide copiar el contenedor completo, se intenta
    copiar recursivamente sus elementos; el ultimo recurso para un objeto
    opaco es conservar la referencia en lugar de hacer fallar todo el estado.
    """
    if memo is None:
        memo = {}

    value_id = id(value)
    if value_id in memo:
        return memo[value_id]

    if isinstance(value, dict):
        result: Dict[Any, Any] = {}
        memo[value_id] = result
        for key, item in value.items():
            try:
                copied_key = _safe_copy(key, memo)
                copied_item = _safe_copy(item, memo)
                result[copied_key] = copied_item
            except Exception:
                try:
                    result[key] = item
                except Exception:
                    continue
        return result

    if isinstance(value, list):
        result_list: List[Any] = []
        memo[value_id] = result_list
        result_list.extend(_safe_copy(item, memo) for item in value)
        return result_list

    if isinstance(value, set):
        result_set: Set[Any] = set()
        memo[value_id] = result_set
        for item in value:
            try:
                result_set.add(_safe_copy(item, memo))
            except Exception:
                try:
                    result_set.add(item)
                except Exception:
                    continue
        return result_set

    if isinstance(value, tuple):
        # Tuplas ordinarias no suelen contener ciclos mutables directos; el
        # intento de deepcopy conserva correctamente los casos soportados.
        try:
            result_tuple = deepcopy(value, memo)
            memo[value_id] = result_tuple
            return result_tuple
        except Exception:
            try:
                result_tuple = tuple(_safe_copy(item, memo) for item in value)
                memo[value_id] = result_tuple
                return result_tuple
            except Exception:
                return value

    try:
        result = deepcopy(value, memo)
        memo[value_id] = result
        return result
    except Exception:
        return value


def application_state_key(name: Any) -> str:
    """Clave unica de una aplicacion en los hechos de estado (``<clave>_open``...).

    Minusculas y cualquier separador como guion bajo: "Bloc de notas" es
    ``bloc_de_notas`` para el objetivo, el planificador y el ejecutor.
    """
    text = "".join(character if character.isalnum() else " " for character in str(name or "").lower())
    return "_".join(text.split())


# Hecho de estado de una aplicacion -> hechos contrarios, que dejan de ser ciertos.
_OPPOSITE_STATE_SUFFIXES = {
    "_open": ("_closed",),
    "_closed": ("_open", "_active"),
    "_active": ("_inactive",),
    "_inactive": ("_active",),
}


def atom_state_changes(atom: Any) -> Dict[str, bool]:
    """Hechos que deja un efecto de texto: el suyo a True y sus contrarios a False.

    "chrome_open" deja tambien "chrome_closed" a False. Un hecho que no es un
    estado de aplicacion solo se pone a True.
    """
    key = str(atom or "").strip()
    if not key:
        return {}
    changes = {key: True}
    for suffix, opposites in _OPPOSITE_STATE_SUFFIXES.items():
        if key.endswith(suffix) and len(key) > len(suffix):
            for opposite in opposites:
                changes[key[: -len(suffix)] + opposite] = False
    return changes


def _normalize_name(value: Any) -> str:
    """Normaliza nombres usados como claves de estado."""
    if value is None:
        return ""
    return str(value).strip().lower()


def _is_mapping(value: Any) -> bool:
    return isinstance(value, dict)


def _safe_number(value: Any) -> Optional[float]:
    """Convierte a float unicamente valores numericos finitos."""
    if isinstance(value, bool):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _as_bool(value: Any) -> bool:
    """Interpreta flags comunes sin tratar la cadena ``'false'`` como cierta."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        number = _safe_number(value)
        return bool(number) if number is not None else False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {
            "",
            "0",
            "false",
            "no",
            "off",
            "closed",
            "inactive",
            "none",
            "null",
        }:
            return False
        if normalized in {"1", "true", "yes", "on", "open", "active", "running"}:
            return True
    return bool(value)


def _get_nested_state_value(
    state: State,
    key: Optional[str],
    default: Any = None,
) -> Any:
    """Obtiene una clave directa o una ruta sencilla separada por puntos."""
    if key is None:
        return default
    try:
        if key in state:
            return state[key]
    except (TypeError, KeyError):
        return default

    path = str(key)
    if not path:
        return default

    current: Any = state
    for part in path.split("."):
        if not _is_mapping(current) or part not in current:
            return default
        current = current[part]
    return current


def _get_application_state(state: State, app_name: Any) -> Dict[str, Any]:
    """Busca el estado de una aplicacion en varios formatos compatibles."""
    name = str(app_name or "").strip()
    normalized = _normalize_name(name)
    if not normalized:
        return {}

    for container_name in ("applications", "application_states"):
        container = state.get(container_name)
        if not _is_mapping(container):
            continue

        for candidate in (name, normalized):
            value = container.get(candidate)
            if _is_mapping(value):
                return value

        for key, value in container.items():
            if _normalize_name(key) == normalized and _is_mapping(value):
                return value

    return {}


def _get_boolean_application_flag(
    state: State,
    app_name: Any,
    flag: str,
) -> bool:
    """Obtiene un flag de aplicacion desde estado plano o anidado."""
    normalized_app = _normalize_name(app_name)
    if not normalized_app:
        return False

    app_state = _get_application_state(state, app_name)
    if flag in app_state:
        return _as_bool(app_state.get(flag))

    state_label = str(app_state.get("state", "")).strip().lower()
    if flag == "open" and state_label in {"open", "opened", "active", "running"}:
        return True
    if flag == "active" and state_label in {"active", "foreground"}:
        return True

    candidates = (
        # La clave que escriben el planificador y el ejecutor ("bloc_de_notas_open").
        f"{application_state_key(app_name)}_{flag}",
        f"{normalized_app}_{flag}",
        f"app_{normalized_app}_{flag}",
        f"{normalized_app}.{flag}",
    )
    return any(_as_bool(state.get(key, False)) for key in candidates)


def _get_ui_element_state(
    state: State,
    app_name: Any,
    element_name: Any,
) -> Dict[str, Any]:
    """Busca el estado de un elemento UI sin confundir aplicaciones distintas."""
    app = str(app_name or "").strip()
    element = str(element_name or "").strip()
    normalized_app = _normalize_name(app)
    normalized_element = _normalize_name(element)
    if not normalized_element:
        return {}

    ui_elements = state.get("ui_elements")
    if not _is_mapping(ui_elements):
        return {}

    # Formato anidado: {app: {elemento: {...}}}.
    if normalized_app:
        app_bucket: Optional[Dict[str, Any]] = None
        for key, value in ui_elements.items():
            if _normalize_name(key) == normalized_app and _is_mapping(value):
                app_bucket = value
                break

        if app_bucket is not None:
            for key, value in app_bucket.items():
                if _normalize_name(key) == normalized_element and _is_mapping(value):
                    return value
            # Si la aplicacion esta presente pero ese elemento no, no se debe
            # aceptar por error un elemento homonimo de otra aplicacion.
            return {}

        # Formatos planos compuestos con la aplicacion incluida en la clave.
        for key in (
            f"{normalized_app}_{normalized_element}",
            f"{normalized_app}.{normalized_element}",
        ):
            value = ui_elements.get(key)
            if _is_mapping(value):
                return value

    # Formato plano legado: {elemento: {available: ..., calibrated: ...}}.
    for key, value in ui_elements.items():
        if _normalize_name(key) == normalized_element and _is_mapping(value):
            # No interpretar como elemento una carpeta de otra aplicacion.
            if any(
                prop in value
                for prop in ("available", "calibrated", "focused", "visible")
            ):
                return value

    return {}


def _resolve_condition_type(value: Any) -> ConditionType:
    """Convierte un enum, valor textual o alias historico a ``ConditionType``.

    Los tipos desconocidos se rechazan en vez de convertirse silenciosamente
    en ``STATE_TRUE``, ya que esa conversion podria autorizar una accion por
    error.
    """
    if isinstance(value, ConditionType):
        return value

    normalized = str(value or "").strip().lower()
    aliases = {
        "state": ConditionType.STATE_EQUALS,
        "equals": ConditionType.STATE_EQUALS,
        "equal": ConditionType.STATE_EQUALS,
        "true": ConditionType.STATE_TRUE,
        "functional": ConditionType.CUSTOM_FUNCTION,
        "custom": ConditionType.CUSTOM_FUNCTION,
        "function": ConditionType.CUSTOM_FUNCTION,
    }
    if normalized in aliases:
        return aliases[normalized]

    for condition_type in ConditionType:
        if condition_type.value == normalized:
            return condition_type

    raise ValueError(f"Tipo de condicion no soportado: {value!r}")


@dataclass
class Condition:
    """Representa una condicion que debe cumplirse para ejecutar una accion."""

    type: ConditionType
    key: Optional[str] = None
    expected_value: Any = None
    function: Optional[ConditionFunction] = None
    description: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)

    def evaluate(self, state: State) -> bool:
        """Evalua la condicion contra el estado actual sin mutarlo."""
        return self._evaluate(state, set(), 0)

    def _evaluate(
        self,
        state: State,
        active_conditions: Set[int],
        depth: int,
    ) -> bool:
        if not isinstance(state, dict) or depth > _MAX_COMPOSITE_DEPTH:
            return False

        condition_id = id(self)
        if condition_id in active_conditions:
            return False

        try:
            condition_type = _resolve_condition_type(self.type)
        except (TypeError, ValueError):
            return False

        try:
            if condition_type == ConditionType.STATE_EQUALS:
                sentinel = object()
                actual = _get_nested_state_value(state, self.key, sentinel)
                return actual is not sentinel and actual == self.expected_value

            if condition_type == ConditionType.STATE_EXISTS:
                sentinel = object()
                return (
                    _get_nested_state_value(state, self.key, sentinel) is not sentinel
                )

            if condition_type == ConditionType.STATE_TRUE:
                return _as_bool(_get_nested_state_value(state, self.key, False))

            if condition_type in {
                ConditionType.STATE_GREATER_THAN,
                ConditionType.STATE_LESS_THAN,
            }:
                current = _safe_number(_get_nested_state_value(state, self.key, None))
                expected = _safe_number(self.expected_value)
                if current is None or expected is None:
                    return False
                if condition_type == ConditionType.STATE_GREATER_THAN:
                    return current > expected
                return current < expected

            if condition_type == ConditionType.APPLICATION_OPEN:
                app_name = self.parameters.get("app_name") or self.parameters.get(
                    "application"
                )
                if app_name:
                    return _get_boolean_application_flag(state, app_name, "open")
                if self.key:
                    direct_value = _get_nested_state_value(state, self.key, None)
                    if direct_value is not None:
                        return _as_bool(direct_value)
                derived = str(self.key or "")
                if derived.endswith("_open"):
                    derived = derived[:-5]
                return _get_boolean_application_flag(state, derived, "open")

            if condition_type == ConditionType.APPLICATION_ACTIVE:
                app_name = self.parameters.get("app_name") or self.parameters.get(
                    "application"
                )
                if app_name:
                    return _get_boolean_application_flag(state, app_name, "active")
                if self.key:
                    direct_value = _get_nested_state_value(state, self.key, None)
                    if direct_value is not None:
                        return _as_bool(direct_value)
                derived = str(self.key or "")
                if derived.endswith("_active"):
                    derived = derived[:-7]
                return _get_boolean_application_flag(state, derived, "active")

            if condition_type in {
                ConditionType.UI_ELEMENT_AVAILABLE,
                ConditionType.UI_ELEMENT_CALIBRATED,
            }:
                app_name = self.parameters.get("app_name") or self.parameters.get(
                    "application"
                )
                element_name = self.parameters.get("element_name") or self.key
                ui_state = _get_ui_element_state(state, app_name, element_name)
                property_name = (
                    "available"
                    if condition_type == ConditionType.UI_ELEMENT_AVAILABLE
                    else "calibrated"
                )
                if property_name in ui_state:
                    return _as_bool(ui_state.get(property_name))

                normalized_app = _normalize_name(app_name)
                normalized_element = _normalize_name(element_name)
                suffix_key = f"{normalized_app}_{normalized_element}_{property_name}"
                legacy_key = f"ui_{normalized_app}_{normalized_element}_{property_name}"
                return _as_bool(state.get(suffix_key, False)) or _as_bool(
                    state.get(legacy_key, False)
                )

            if condition_type == ConditionType.CUSTOM_FUNCTION:
                if not callable(self.function):
                    return False
                # Evita que una funcion de condicion cambie el estado del plan.
                return bool(self.function(_safe_copy(state)))

            if condition_type in {
                ConditionType.COMPOSITE_AND,
                ConditionType.COMPOSITE_OR,
            }:
                sub_conditions = self.parameters.get("conditions", [])
                if not isinstance(sub_conditions, (list, tuple)):
                    return False
                active_conditions.add(condition_id)
                try:
                    evaluated = (
                        _coerce_condition(item)._evaluate(
                            state, active_conditions, depth + 1
                        )
                        for item in sub_conditions
                    )
                    return (
                        all(evaluated)
                        if condition_type == ConditionType.COMPOSITE_AND
                        else any(evaluated)
                    )
                finally:
                    active_conditions.discard(condition_id)

            return False
        except Exception:
            # Una condicion invalida nunca debe habilitar una accion.
            return False


@dataclass
class Effect:
    """Representa un efecto que modifica el estado tras ejecutar una accion."""

    type: str
    key: str
    value: Any = None
    function: Optional[EffectFunction] = None
    description: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    cumulative: bool = False

    def apply(
        self,
        state: State,
        execution_result: Optional[Dict[str, Any]] = None,
        strict: bool = False,
    ) -> State:
        """Aplica el efecto y devuelve un estado nuevo sin mutar la entrada.

        Si el efecto no se puede aplicar (tipo no soportado, funcion que
        falla) devuelve el estado sin cambios; con ``strict`` lanza, para que
        quien aplica varios efectos pueda no aplicar ninguno.
        """
        if not isinstance(state, dict):
            return {}
        original = _safe_copy(state)
        result = execution_result if isinstance(execution_result, dict) else {}
        try:
            return self._apply_internal(
                original,
                result,
                active_effects=set(),
                depth=0,
            )
        except Exception as exc:
            if strict:
                raise
            try:
                logger.warning(
                    "No se pudo aplicar el efecto %s sobre %r: %s",
                    self.type,
                    self.key,
                    exc,
                )
            except Exception:
                pass
            return _safe_copy(state)

    def _apply_internal(
        self,
        state: State,
        execution_result: Dict[str, Any],
        active_effects: Set[int],
        depth: int,
    ) -> State:
        if depth > _MAX_COMPOSITE_DEPTH:
            return state

        effect_id = id(self)
        effect_type = str(self.type or "state_set").strip().lower()
        key = str(self.key or "").strip()
        result_state = _safe_copy(state)

        if effect_type == "state_set":
            if not key:
                return result_state
            result_state[key] = _safe_copy(self.value)
            return result_state

        if effect_type in {"state_increment", "state_decrement"}:
            if not key:
                return result_state
            current_raw = result_state.get(key, 0)
            current_number = _safe_number(current_raw)
            delta = _safe_number(self.value if self.value is not None else 1)
            if current_number is None or delta is None:
                return result_state
            new_value = (
                current_number + delta
                if effect_type == "state_increment"
                else current_number - delta
            )
            if not isfinite(new_value):
                return result_state
            if (
                isinstance(current_raw, int)
                and not isinstance(current_raw, bool)
                and new_value.is_integer()
            ):
                result_state[key] = int(new_value)
            else:
                result_state[key] = new_value
            return result_state

        if effect_type == "state_append":
            if not key:
                return result_state
            current_list = result_state.get(key, [])
            if not isinstance(current_list, list):
                current_list = []
            current_list.append(_safe_copy(self.value))
            result_state[key] = current_list
            return result_state

        if effect_type == "state_remove":
            if not key:
                return result_state
            current_list = result_state.get(key, [])
            if isinstance(current_list, list):
                result_state[key] = [
                    item for item in current_list if item != self.value
                ]
            return result_state

        if effect_type in {
            "application_open",
            "application_close",
            "application_activate",
        }:
            app_name = (
                self.parameters.get("app_name")
                or self.parameters.get("application")
                or key
            )
            normalized_app = _normalize_name(app_name)
            if not normalized_app:
                return result_state

            if effect_type == "application_open":
                changes = {"open": True, "active": True}
            elif effect_type == "application_close":
                changes = {"open": False, "active": False}
            else:
                changes = {"active": True}

            for flag, value in changes.items():
                result_state[f"{application_state_key(app_name)}_{flag}"] = value
            _update_application_state(result_state, app_name, changes)
            return result_state

        if effect_type in {"ui_element_calibrate", "ui_element_focus"}:
            app_name = self.parameters.get("app_name") or self.parameters.get(
                "application"
            )
            element_name = self.parameters.get("element_name") or key
            normalized_app = _normalize_name(app_name)
            normalized_element = _normalize_name(element_name)
            if not normalized_element:
                return result_state

            if effect_type == "ui_element_calibrate":
                changes = {"calibrated": True, "available": True}
                properties = ("calibrated", "available")
            else:
                changes = {"focused": True}
                properties = ("focused",)

            for property_name in properties:
                result_state[
                    f"{normalized_app}_{normalized_element}_{property_name}"
                ] = True
            _update_ui_element_state(result_state, app_name, element_name, changes)
            return result_state

        if effect_type == "custom_function":
            if not callable(self.function):
                return result_state
            # La funcion opera sobre una copia transaccional. Solo se acepta el
            # estado retornado si es un diccionario; mutaciones externas del
            # resultado de ejecucion no se propagan.
            transformed = self.function(
                _safe_copy(result_state), _safe_copy(execution_result)
            )
            return (
                _safe_copy(transformed)
                if isinstance(transformed, dict)
                else result_state
            )

        if effect_type == "composite":
            if effect_id in active_effects:
                return result_state
            sub_effects = self.parameters.get("effects", [])
            if not isinstance(sub_effects, (list, tuple)):
                return result_state
            active_effects.add(effect_id)
            try:
                for item in sub_effects:
                    sub_effect = _coerce_effect(item)
                    if id(sub_effect) in active_effects:
                        continue
                    result_state = sub_effect._apply_internal(
                        result_state,
                        execution_result,
                        active_effects,
                        depth + 1,
                    )
            finally:
                active_effects.discard(effect_id)
            return result_state

        # Un tipo desconocido no cambia el estado, y tampoco lo cambian los
        # efectos que lo acompanan en un compuesto: o todos o ninguno.
        raise ValueError(f"Tipo de efecto no soportado: {self.type!r}")


# Nombres con los que un diccionario da la clave y el valor esperado. Antes
# cada modulo aceptaba un juego distinto y la misma condicion daba resultados
# distintos segun quien la evaluara.
_CONDITION_KEY_KEYS = ("key", "state_key", "state", "name")
_EXPECTED_VALUE_KEYS = ("expected_value", "value", "equals", "expected")
# Tipos que leen un dato del estado por su clave: si falta, el motivo es "missing".
_KEYED_CONDITION_TYPES = frozenset({
    ConditionType.STATE_EQUALS,
    ConditionType.STATE_EXISTS,
    ConditionType.STATE_TRUE,
    ConditionType.STATE_GREATER_THAN,
    ConditionType.STATE_LESS_THAN,
})
_MISSING = object()


def _known_condition_type(raw_type: Any) -> bool:
    try:
        _resolve_condition_type(raw_type)
    except (TypeError, ValueError):
        return False
    return True


def _typed_condition(condition: Any) -> Optional[Condition]:
    """``Condition`` equivalente a un diccionario o a un atomo de texto; None si no se entiende."""
    if isinstance(condition, Condition):
        return condition
    if isinstance(condition, str):
        atom = condition.strip()
        return Condition(type=ConditionType.STATE_TRUE, key=atom) if atom else None
    if (
        isinstance(condition, dict)
        and isinstance(condition.get("parameters", {}), dict)
        and _known_condition_type(condition.get("type", ConditionType.STATE_TRUE.value))
    ):
        return _condition_from_mapping(condition)
    return None


def _function_failure(condition: Any, state: State) -> Optional[str]:
    """Por que no se cumple una condicion funcional; lo que no es una funcion no se entiende."""
    if not callable(condition):
        return "invalid"
    try:
        # Sobre una copia: comprobar una condicion no cambia el estado.
        return None if condition(_safe_copy(state)) else "false"
    except Exception:
        return "invalid"


def _condition_failure(condition: Any, state: State) -> Optional[str]:
    """Por que no se cumple ``condition``: ``false``, ``missing`` o ``invalid`` (None si se cumple)."""
    if isinstance(condition, bool):
        return None if condition else "false"
    typed = _typed_condition(condition)
    if typed is None:
        return _function_failure(condition, state)
    if not _known_condition_type(typed.type):
        return "invalid"
    if typed.evaluate(state):
        return None
    missing = (
        _resolve_condition_type(typed.type) in _KEYED_CONDITION_TYPES
        and _get_nested_state_value(state, typed.key, _MISSING) is _MISSING
    )
    return "missing" if missing else "false"


def condition_text(condition: Any) -> str:
    """Texto corto de una condicion para un mensaje de diagnostico."""
    if isinstance(condition, str):
        return condition.strip()
    if isinstance(condition, Condition):
        condition = {"type": condition.type, "key": condition.key}
    if isinstance(condition, dict):
        key = next((condition[name] for name in _CONDITION_KEY_KEYS if condition.get(name) is not None), None)
        if "type" not in condition:
            return str(key) if key is not None else ", ".join(str(name) for name in condition)
        raw_type = condition["type"]
        text = str(getattr(raw_type, "value", raw_type))
        return f"{text}({key})" if key is not None else text
    return getattr(condition, "__name__", type(condition).__name__)


def evaluate_condition(condition: Any, state: Any) -> bool:
    """Dice si ``condition`` se cumple en ``state``.

    Es la unica implementacion de las condiciones tipadas (``Condition`` o
    diccionario con ``type``): registro de acciones, nodos, planificador y
    ejecutores delegan aqui. Tambien admite un atomo de texto (el dato existe
    y es cierto), un booleano y una funcion. Lo que no se entiende es falso.
    """
    return isinstance(state, dict) and _condition_failure(condition, state) is None


def unmet_conditions(conditions: Any, state: Any) -> List[Dict[str, str]]:
    """Condiciones que no se cumplen, cada una con su motivo.

    ``reason`` es ``false`` (se evaluo y no se cumple), ``missing`` (el estado
    no tiene el dato que lee) o ``invalid`` (no es una condicion que se
    entienda: tipo desconocido, forma no admitida, funcion que falla).
    """
    if conditions is None:
        return []
    if not isinstance(conditions, (list, tuple, set, frozenset)):
        conditions = [conditions]
    safe_state = state if isinstance(state, dict) else {}
    unmet: List[Dict[str, str]] = []
    for condition in conditions:
        reason = _condition_failure(condition, safe_state)
        if reason is not None:
            unmet.append({"condition": condition_text(condition), "reason": reason})
    return unmet


def _apply_one_effect(effect: Any, state: State, execution_result: Any) -> State:
    """Estado tras un efecto; lanza si el efecto no se puede aplicar."""
    if isinstance(effect, Effect) or (isinstance(effect, dict) and ("type" in effect or "function" in effect)):
        return _coerce_effect(effect).apply(state, execution_result, strict=True)
    if isinstance(effect, dict):
        # Forma antigua sin tipo: {clave, valor}.
        key = next((effect[name] for name in _CONDITION_KEY_KEYS if effect.get(name) is not None), None)
        if key is None:
            raise ValueError(f"Efecto sin clave: {effect!r}")
        state[str(key)] = _safe_copy(effect.get("value", effect.get("equals", True)))
        return state
    applier = getattr(effect, "apply", None)
    if callable(applier):
        updated = applier(state)
        if not isinstance(updated, dict):
            raise ValueError(f"El efecto {effect!r} no devolvio un estado")
        return updated
    atom = getattr(effect, "value", effect)  # un Enum vale por su valor
    if not isinstance(atom, str) or not atom.strip():
        raise ValueError(f"Efecto no soportado: {effect!r}")
    state.update(atom_state_changes(atom))
    return state


def apply_effects(effects: Any, state: Any, execution_result: Any = None) -> State:
    """Estado que queda al aplicar todos los efectos, sin tocar ``state``.

    O se aplican todos o ninguno: si un efecto no se puede aplicar lanza
    ``ValueError`` y quien llama conserva su estado. Admite ``Effect``,
    diccionarios (con ``type`` o en la forma antigua clave/valor) y atomos de
    texto: ``"x"`` pone ``x`` a verdadero y, si es un estado de aplicacion,
    sus contrarios a falso (``atom_state_changes``).
    """
    result = _safe_copy(state) if isinstance(state, dict) else {}
    if effects is None:
        return result
    if not isinstance(effects, (list, tuple, set, frozenset)):
        effects = [effects]
    for effect in effects:
        try:
            result = _apply_one_effect(effect, result, execution_result)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"No se pudo aplicar el efecto {effect!r}: {exc}") from exc
    return result


def _condition_from_mapping(value: Dict[str, Any]) -> Condition:
    """``Condition`` que describe un diccionario; un tipo desconocido nunca se cumple."""
    parameters = value.get("parameters", {})
    if not isinstance(parameters, dict):
        parameters = {}
    if "conditions" in value and "conditions" not in parameters:
        # Compuesta con las hijas al nivel del diccionario: sin esto se leia
        # una lista vacia y ``composite_and`` se cumplia siempre.
        parameters = {**parameters, "conditions": value["conditions"]}

    raw_type = value.get("type", ConditionType.STATE_TRUE.value)
    candidate = value.get("function")
    function: Optional[ConditionFunction] = candidate if callable(candidate) else None
    try:
        condition_type = _resolve_condition_type(raw_type)
    except (TypeError, ValueError):
        condition_type = ConditionType.CUSTOM_FUNCTION
        function = lambda _: False
    expected_name = next((name for name in _EXPECTED_VALUE_KEYS if name in value), None)
    if expected_name is None and str(raw_type).strip().lower() == "state":
        # ``{"type": "state", "key": "ready"}`` pregunta si el dato es cierto.
        condition_type = ConditionType.STATE_TRUE

    return Condition(
        type=condition_type,
        key=next((value[name] for name in _CONDITION_KEY_KEYS if value.get(name) is not None), None),
        expected_value=value.get(expected_name) if expected_name else None,
        function=function,
        description=str(value.get("description", "") or ""),
        parameters=parameters,
    )


def as_condition(value: Any) -> Condition:
    """``Condition`` equivalente a un diccionario, un atomo de texto o un ``Condition``.

    Lo que no se entiende da una condicion que nunca se cumple.
    """
    return _coerce_condition(value)


def _coerce_condition(value: Any) -> Condition:
    """Convierte una condicion soportada a ``Condition`` de forma segura."""
    if isinstance(value, Condition):
        return value
    if isinstance(value, dict):
        return _condition_from_mapping(value)
    if isinstance(value, str):
        return Condition(type=ConditionType.STATE_TRUE, key=value)
    return Condition(
        type=ConditionType.CUSTOM_FUNCTION,
        function=lambda _: False,
    )


def _coerce_effect(value: Any) -> Effect:
    """Convierte un efecto soportado a ``Effect``."""
    if isinstance(value, Effect):
        return value

    if isinstance(value, dict):
        parameters = value.get("parameters", {})
        if not isinstance(parameters, dict):
            parameters = {}

        key = value.get("key", value.get("state", ""))
        function_candidate = value.get("function")
        return Effect(
            type=str(value.get("type", "state_set") or "state_set"),
            key=str(key or ""),
            value=value.get("value"),
            function=function_candidate if callable(function_candidate) else None,
            description=str(value.get("description", "") or ""),
            parameters=parameters,
            cumulative=bool(value.get("cumulative", False)),
        )

    if isinstance(value, str):
        return Effect(type="state_set", key=value, value=True)

    return Effect(type="state_set", key="", value=None)


def _update_application_state(
    state: State,
    app_name: Any,
    changes: Dict[str, Any],
) -> None:
    """Actualiza, cuando existe, el formato anidado ``applications``."""
    applications = state.get("applications")
    if not isinstance(applications, dict) or not app_name:
        return

    normalized = _normalize_name(app_name)
    target = next(
        (
            value
            for key, value in applications.items()
            if _normalize_name(key) == normalized and isinstance(value, dict)
        ),
        None,
    )
    if isinstance(target, dict):
        target.update(_safe_copy(changes))


def _update_ui_element_state(
    state: State,
    app_name: Any,
    element_name: Any,
    changes: Dict[str, Any],
) -> None:
    """Actualiza, cuando existe, el formato ``ui_elements`` compatible."""
    ui_elements = state.get("ui_elements")
    if not isinstance(ui_elements, dict) or not element_name:
        return

    normalized_app = _normalize_name(app_name)
    normalized_element = _normalize_name(element_name)

    # Formato {app: {elemento: {...}}}.
    if normalized_app:
        for app_key, app_bucket in ui_elements.items():
            if _normalize_name(app_key) != normalized_app or not isinstance(
                app_bucket, dict
            ):
                continue
            for element_key, value in app_bucket.items():
                if _normalize_name(element_key) == normalized_element and isinstance(
                    value, dict
                ):
                    value.update(_safe_copy(changes))
                    return
            # No anadir un elemento inexistente ni actualizar otro del mismo nombre.
            return

    # Formato plano {elemento: {...}}.
    for element_key, value in ui_elements.items():
        if (
            _normalize_name(element_key) == normalized_element
            and isinstance(value, dict)
            and any(
                prop in value
                for prop in ("available", "calibrated", "focused", "visible")
            )
        ):
            value.update(_safe_copy(changes))
            return


__all__ = [
    "ConditionType",
    "Condition",
    "Effect",
    "State",
    "ConditionFunction",
    "EffectFunction",
    "application_state_key",
    "apply_effects",
    "as_condition",
    "atom_state_changes",
    "condition_text",
    "evaluate_condition",
    "unmet_conditions",
]
