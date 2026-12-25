# -*- coding: ascii -*-
"""
Contrato comun de precondiciones y efectos (FASE 10).

Una condicion tipada (``Condition`` o diccionario con ``type``) tiene una sola
implementacion y da lo mismo la evalue el registro de acciones, un nodo, el
gestor, el planificador, su grafo o cualquiera de los dos ejecutores. Los
efectos se aplican todos o ninguno, y una accion solo deja sus efectos en el
estado cuando se ha ejecutado y verificado. Se usan los objetos de produccion
con acciones de prueba que anotan si se las llama; no se ejecuta nada real.
"""

from __future__ import annotations

import copy
from enum import Enum
from typing import Any, Callable, Dict, List

import pytest

import src.hands.actions.executor as executor_module
from src.hands.actions.action_registry import ActionInfo, ActionRegistry, ActionType, get_action_registry
from src.hands.actions.executor import ExecutionStatus, Executor
from src.hands.planner.graph import GraphEdge
from src.hands.planner.node import Node, NodeType, Task, TaskStatus, apply_declared_effects
from src.hands.planner.planner import Planner
from src.hands.planner.preconditions_effects import PreconditionsEffectsManager
from src.hands.planner.preconditions_effects_types import (
    Condition,
    ConditionType,
    Effect,
    apply_effects,
    evaluate_condition,
    unmet_conditions,
)
from src.hands.planner.task_executor import TaskExecutor
from src.tools.executor import UnifiedExecutor

ESTADO = {
    "n": 5,
    "modo": "edit",
    "listo": True,
    "vacio": None,
    "texto": "false",
    "chrome_open": True,
    "applications": {"Bloc de notas": {"open": True, "active": False}},
    "ui_elements": {"chrome": {"barra": {"available": True, "calibrated": False}}},
}


def _tipada(tipo: str, clave: Any = None, **campos: Any) -> Dict[str, Any]:
    condicion: Dict[str, Any] = {"type": tipo, **campos}
    if clave is not None:
        condicion["key"] = clave
    return condicion


def _accion(nombre: str = "accion", funcion: Any = None, **campos: Any) -> ActionInfo:
    return ActionInfo(
        name=nombre, description=nombre, action_type=ActionType.APPLICATION,
        function=funcion or (lambda: "hecho"), parameters={}, module="prueba", category="prueba",
        tags=[], confidence_threshold=0.5, **campos,
    )


# ---------------------------------------------------------------------------
# Condiciones: cada tipo, datos ausentes y formas que no se entienden
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("condicion, esperado", [
    (_tipada("state_equals", "modo", value="edit"), True),
    (_tipada("state_equals", "modo", expected_value="edit"), True),   # los nombres del valor
    (_tipada("state_equals", "modo", equals="edit"), True),           # esperado son equivalentes
    (_tipada("state_equals", "modo", value="view"), False),
    ({"type": "state_equals", "state_key": "modo", "value": "edit"}, True),  # y los de la clave
    (_tipada("state_exists", "n"), True),
    (_tipada("state_exists", "vacio"), True),                          # existe aunque valga None
    (_tipada("state_exists", "nada"), False),
    (_tipada("state_true", "listo"), True),
    (_tipada("state_true", "texto"), False),                           # el texto "false" no es cierto
    (_tipada("state", "listo"), True),                                 # alias sin valor: es cierto?
    (_tipada("state", "modo", value="edit"), True),                    # alias con valor: es igual?
    (_tipada("state_greater_than", "n", value=3), True),
    (_tipada("state_greater_than", "n", value=5), False),
    (_tipada("state_greater_than", "n", value="abc"), False),          # comparar con algo que no es numero
    (_tipada("state_less_than", "n", value=10), True),
    (_tipada("state_less_than", "nada", value=10), False),             # dato ausente: no es 0
    (_tipada("application_open", parameters={"app_name": "Bloc de notas"}), True),
    (_tipada("application_active", parameters={"app_name": "Bloc de notas"}), False),
    (_tipada("application_open", parameters={"app_name": "chrome"}), True),   # hecho plano
    (_tipada("application_open", parameters={"app_name": "Calculadora"}), False),
    (_tipada("ui_element_available", parameters={"app_name": "chrome", "element_name": "barra"}), True),
    (_tipada("ui_element_calibrated", parameters={"app_name": "chrome", "element_name": "barra"}), False),
    (_tipada("custom_function", function=lambda estado: estado["n"] == 5), True),
    (_tipada("custom_function", function=lambda estado: estado["no_existe"]), False),  # la funcion falla
    (_tipada("composite_and", parameters={"conditions": ["listo", _tipada("state_greater_than", "n", value=3)]}), True),
    (_tipada("composite_and", parameters={"conditions": ["listo", "nada"]}), False),
    (_tipada("composite_or", parameters={"conditions": ["nada", _tipada("state_true", "listo")]}), True),
    (_tipada("composite_and", conditions=["nada"]), False),            # hijas al nivel del diccionario
    (_tipada("nunca_visto", "listo"), False),                          # tipo desconocido
    (Condition(type=ConditionType.STATE_TRUE, key="listo"), True),
    ("listo", True),
    ("nada", False),
    ("", False),
    (True, True),
    (False, False),
    (lambda estado: estado["n"] > 1, True),
    (42, False),
    (None, False),
    (object(), False),
])
def test_cada_forma_de_condicion_se_evalua_contra_el_estado(condicion, esperado):
    assert evaluate_condition(condicion, ESTADO) is esperado


def test_la_aplicacion_de_una_condicion_se_busca_tambien_por_su_clave_de_estado():
    condicion = _tipada("application_open", parameters={"app_name": "Bloc de notas"})

    assert evaluate_condition(condicion, {"bloc_de_notas_open": True}) is True
    assert evaluate_condition(condicion, {"bloc_de_notas_open": False}) is False


def test_una_condicion_compuesta_que_se_contiene_a_si_misma_termina_y_es_falsa():
    diccionario: Dict[str, Any] = {"type": "composite_and", "parameters": {"conditions": []}}
    diccionario["parameters"]["conditions"].append(diccionario)
    objeto = Condition(type=ConditionType.COMPOSITE_OR, parameters={"conditions": []})
    objeto.parameters["conditions"].append(objeto)

    assert evaluate_condition(diccionario, ESTADO) is False
    assert evaluate_condition(objeto, ESTADO) is False


def test_sin_un_estado_que_sea_diccionario_nada_se_cumple():
    assert evaluate_condition("listo", None) is False
    assert evaluate_condition(True, "no es un estado") is False


def test_evaluar_no_cambia_el_estado_ni_deja_que_lo_cambie_una_funcion():
    estado = {"lista": [1]}

    def anade(recibido: Dict[str, Any]) -> bool:
        recibido["lista"].append(2)
        return True

    assert evaluate_condition(anade, estado) is True
    assert evaluate_condition(_tipada("custom_function", function=anade), estado) is True
    assert estado == {"lista": [1]}


def test_cada_condicion_que_no_se_cumple_dice_por_que():
    condiciones = [
        "listo",                                              # se cumple: no aparece
        "nada",
        _tipada("state_equals", "modo", value="view"),
        _tipada("raro", "x"),
        42,
        _tipada("state_greater_than", "falta", value=1),
        lambda estado: estado["no_existe"],
    ]

    assert unmet_conditions(condiciones, ESTADO) == [
        {"condition": "nada", "reason": "missing"},
        {"condition": "state_equals(modo)", "reason": "false"},
        {"condition": "raro(x)", "reason": "invalid"},
        {"condition": "int", "reason": "invalid"},
        {"condition": "state_greater_than(falta)", "reason": "missing"},
        {"condition": "<lambda>", "reason": "invalid"},
    ]
    assert unmet_conditions(None, ESTADO) == []
    assert unmet_conditions("nada", {}) == [{"condition": "nada", "reason": "missing"}]


# ---------------------------------------------------------------------------
# La misma condicion tipada da lo mismo en todos los que la evaluan
# ---------------------------------------------------------------------------


def _con_el_ejecutor(condicion: Any, estado: Dict[str, Any]) -> bool:
    ejecutor = Executor(ActionRegistry())
    ejecutor.update_state(estado)
    return ejecutor._evaluate_condition(condicion)


def _con_el_grafo_del_planificador(condicion: Any, estado: Dict[str, Any]) -> bool:
    destino = Node(id="destino", type=NodeType.ACTION, name="destino", preconditions=[condicion])
    arista = GraphEdge("origen", "destino", 1.0, conditions=Planner()._get_edge_conditions(destino, destino))
    return arista.can_traverse(estado)


EVALUADORES: Dict[str, Callable[[Any, Dict[str, Any]], bool]] = {
    "tipos": evaluate_condition,
    "gestor": lambda condicion, estado: PreconditionsEffectsManager().evaluate_condition(condicion, estado),
    "registro": lambda condicion, estado: _accion(preconditions=[condicion]).matches_preconditions(estado),
    "nodo": lambda condicion, estado: Node(
        id="n", type=NodeType.ACTION, name="n", preconditions=[condicion]).can_execute(estado),
    "tareas": TaskExecutor._evaluate_precondition,
    "planificador": lambda condicion, estado: Planner()._evaluate_condition_with_state(condicion, estado),
    "grafo": _con_el_grafo_del_planificador,
    "ejecutor": _con_el_ejecutor,
}


@pytest.mark.parametrize("condicion, estado, esperado", [
    (_tipada("state_greater_than", "n", value=3), {"n": 5}, True),          # antes: falso en 4 de ellos
    (_tipada("state_less_than", "n", value=3), {}, False),                  # antes: cierto en el nodo
    (_tipada("state_equals", "m", expected_value="edit"), {"m": "edit"}, True),
    (_tipada("state_equals", "m", expected_value="edit"), {"m": "view"}, False),  # antes: cierto en tareas
    (_tipada("composite_or", parameters={"conditions": ["a", "b"]}), {"b": True}, True),
    (_tipada("window_visible", "x"), {"x": True}, False),                   # tipo desconocido: bloquea
    (Condition(type=ConditionType.STATE_TRUE, key="x"), {"x": True}, True),  # antes: falso en 3 de ellos
])
def test_una_condicion_tipada_da_lo_mismo_la_evalue_quien_la_evalue(condicion, estado, esperado):
    resultados = {nombre: evaluar(condicion, dict(estado)) for nombre, evaluar in EVALUADORES.items()}

    assert resultados == dict.fromkeys(EVALUADORES, esperado)


# ---------------------------------------------------------------------------
# Efectos: se aplican todos o ninguno
# ---------------------------------------------------------------------------


class _Hecho(Enum):
    LISTO = "listo"


def test_los_efectos_admiten_texto_enum_diccionario_y_effect_sin_tocar_la_entrada():
    estado = {"chrome_open": True, "chrome_active": True, "n": 1, "lista": ["a"]}
    original = copy.deepcopy(estado)

    resultado = apply_effects([
        "chrome_closed",                                          # deja sus contrarios a falso
        _Hecho.LISTO,
        {"key": "k", "value": 5},                                 # forma antigua, sin tipo
        {"type": "state_increment", "key": "n"},
        {"type": "state_append", "key": "lista", "value": "b"},
        Effect(type="state_set", key="e", value=[1]),
        {"type": "application_open", "parameters": {"app_name": "Bloc de notas"}},  # sin clave
    ], estado)

    assert resultado == {
        "chrome_open": False, "chrome_active": False, "chrome_closed": True, "listo": True,
        "k": 5, "n": 2, "lista": ["a", "b"], "e": [1],
        "bloc_de_notas_open": True, "bloc_de_notas_active": True,
    }
    assert estado == original


@pytest.mark.parametrize("efecto", [
    {"type": "teletransporte", "key": "x"},        # tipo no soportado
    {"value": 3},                                  # forma antigua sin clave
    42,                                            # no es un efecto
    "",
    Effect(type="composite", key="", parameters={"effects": [
        {"type": "state_set", "key": "c", "value": 1}, {"type": "raro", "key": "d"},
    ]}),
])
def test_si_un_efecto_no_se_puede_aplicar_no_se_aplica_ninguno(efecto):
    estado = {"a": 1}

    with pytest.raises(ValueError):
        apply_effects(["b", efecto], estado)

    assert estado == {"a": 1}
    # El paso de un plan no deja nada, ni lo valido que iba delante.
    assert apply_declared_effects(estado, ["b", efecto]) == {"a": 1}


def test_un_effect_no_soportado_deja_el_estado_igual_y_en_modo_estricto_lo_dice():
    efecto = Effect(type="teletransporte", key="x")

    assert efecto.apply({"a": 1}) == {"a": 1}
    with pytest.raises(ValueError):
        efecto.apply({"a": 1}, strict=True)


# ---------------------------------------------------------------------------
# Registro de acciones
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("precondiciones, pasa", [
    ([True], True),
    ([], True),
    ([42], False),            # antes bastaba con que fuera "verdadero"
    ([object()], False),
    ([False], False),
    ([_tipada("nunca_visto", "x")], False),
])
def test_lo_que_no_es_una_condicion_bloquea_la_accion(precondiciones, pasa):
    assert _accion(preconditions=precondiciones).matches_preconditions({"x": True}) is pasa


def test_el_registro_dice_que_precondiciones_faltan_y_por_que():
    accion = _accion(
        preconditions=["listo", "nada", _tipada("raro", "x"), {"modo": "view"}],
        preconditions_functions=[lambda estado: False],
    )

    assert accion.unmet_preconditions(ESTADO) == [
        {"condition": "nada", "reason": "missing"},
        {"condition": "raro(x)", "reason": "invalid"},
        {"condition": "modo", "reason": "false"},
        {"condition": "<lambda>", "reason": "false"},
    ]
    assert _accion(preconditions=["listo"]).unmet_preconditions(ESTADO) == []


def test_los_efectos_de_una_accion_son_atomicos_y_no_tocan_el_estado_de_quien_llama():
    def falla_a_medias(estado: Dict[str, Any], resultado: Any = None) -> Dict[str, Any]:
        del resultado
        estado["anidado"]["tocado"] = True
        raise RuntimeError("a medias")

    original = {"anidado": {"tocado": False}}

    assert _accion(effects=["hecho", falla_a_medias]).apply_effects(original, {}) == {"anidado": {"tocado": False}}
    assert _accion(effects=["hecho", {"type": "raro", "key": "x"}]).apply_effects(original, {}) == original
    assert original == {"anidado": {"tocado": False}}


def test_los_efectos_de_una_accion_valen_sin_clave_y_dejan_los_hechos_contrarios():
    accion = _accion(effects=["chrome_closed", {"type": "application_open", "parameters": {"app_name": "Bloc de notas"}}])

    assert accion.apply_effects({"chrome_open": True}, {}) == {
        "chrome_open": False, "chrome_active": False, "chrome_closed": True,
        "bloc_de_notas_open": True, "bloc_de_notas_active": True,
    }


def _atomos(valor: Any) -> List[str]:
    valores = valor if isinstance(valor, (list, tuple, set, frozenset)) else [valor]
    return [item for item in valores if isinstance(item, str)]


def _lo_deriva_el_ejecutor(atomo: str) -> bool:
    """Hechos que ``Executor._evaluate_condition`` saca del estado de las aplicaciones."""
    genericos = {"application_open", "application_active", "browser_open", "browser_active",
                 "application_available", "browser_available", "resources_available"}
    return atomo in genericos or atomo.startswith(("app_", "ui_")) or atomo.endswith(("_open", "_closed", "_active"))


def test_ninguna_accion_registrada_exige_un_hecho_que_nadie_produce():
    # Importar el ejecutor registra las acciones de teclado, raton y aplicaciones.
    assert executor_module.keyboard is not None
    acciones = [
        info for info in get_action_registry().get_all_actions().values()
        if str(info.module).startswith("src.")
    ]
    producidos = {atomo for info in acciones for atomo in _atomos(info.effects)}

    sin_productor = sorted(
        (info.name, atomo)
        for info in acciones
        for atomo in _atomos(info.preconditions)
        if atomo not in producidos and not _lo_deriva_el_ejecutor(atomo)
    )

    assert acciones
    assert sin_productor == []


# ---------------------------------------------------------------------------
# Ejecutor de planes: precondicion -> accion -> verificacion -> estado
# ---------------------------------------------------------------------------


def _paso(node_id: str, funcion: Callable[..., Any], **campos: Any) -> Dict[str, Any]:
    paso: Dict[str, Any] = {"id": node_id, "action": node_id, "parameters": {}, "preconditions": [],
                            "effects": [], "metadata": {"execute_callback": funcion}}
    paso.update(campos)
    return paso


def _hecho(**_argumentos: Any) -> Dict[str, Any]:
    return {"success": True}


def _tarda(**_argumentos: Any) -> Dict[str, Any]:
    raise TimeoutError("tarde")


def _no_confirma(**_argumentos: Any) -> None:
    return None


@pytest.fixture
def ejecutor() -> Executor:
    return Executor(ActionRegistry())


def test_el_ejecutor_respeta_el_tipo_de_la_precondicion_y_nombra_la_que_falla(ejecutor):
    paso = _paso("medir", _hecho, preconditions=[_tipada("state_greater_than", "n", value=3)])

    ejecutor.update_state({"n": 1})
    bloqueado = ejecutor.execute_plan([paso])
    ejecutor.update_state({"n": 5})
    permitido = ejecutor.execute_plan([paso])

    assert (bloqueado.status, bloqueado.failure_kind) == (ExecutionStatus.FAILED, "precondition")
    assert "state_greater_than(n)" in bloqueado.failed_nodes[0]["error"]
    assert permitido.status is ExecutionStatus.SUCCESS


def test_el_efecto_de_un_paso_habilita_la_precondicion_del_siguiente(ejecutor):
    # Antes "address_bar_focused" se guardaba en otro sitio y el paso siguiente nunca pasaba.
    plan = [
        _paso("enfocar", _hecho, effects=["address_bar_focused"]),
        _paso("escribir", _hecho, preconditions=["address_bar_focused"], effects=[{"type": "state_set", "key": "url", "value": "x"}]),
    ]

    resultado = ejecutor.execute_plan(plan)

    assert resultado.status is ExecutionStatus.SUCCESS
    assert ejecutor._get_state_for_planning()["url"] == "x"


@pytest.mark.parametrize("funcion, verificador", [
    (_hecho, lambda _resultado: False),   # verificacion negativa
    (_tarda, None),                       # tiempo agotado
    (_no_confirma, None),                 # la accion no confirma nada
])
def test_sin_ejecucion_verificada_el_estado_no_cambia(ejecutor, funcion, verificador):
    paso = _paso("dudoso", funcion, effects=["hecho", {"type": "state_set", "key": "k", "value": 1}])
    if verificador is not None:
        paso["metadata"]["success_checker"] = verificador
    antes = ejecutor._get_state_for_planning()

    resultado = ejecutor.execute_plan([paso])

    despues = ejecutor._get_state_for_planning()
    assert resultado.status is ExecutionStatus.FAILED
    assert "hecho" not in despues
    assert "k" not in despues
    assert despues["application_states"] == antes["application_states"]


# ---------------------------------------------------------------------------
# Ejecutor de tareas (HTN) con una accion registrada
# ---------------------------------------------------------------------------


class _RegistroDeUnaAccion:
    """ActionRegistry con una accion real (``ActionInfo``) que cuenta sus ejecuciones."""

    def __init__(self, accion: ActionInfo) -> None:
        self.accion = accion
        self.ejecuciones = 0

    def get_action(self, nombre: str) -> Any:
        return self.accion if nombre == self.accion.name else None

    def can_execute(self, nombre: str, parametros: Any = None, state: Any = None) -> bool:
        del nombre, parametros
        return state is None or self.accion.matches_preconditions(state)

    def execute_action(self, nombre: str, parametros: Dict[str, Any]) -> Any:
        del nombre
        self.ejecuciones += 1
        funcion = self.accion.function
        assert funcion is not None
        return funcion(**parametros)


def _ejecutar_tarea(monkeypatch: Any, accion: ActionInfo, estado: Dict[str, Any]) -> Any:
    registro = _RegistroDeUnaAccion(accion)
    monkeypatch.setattr("src.hands.planner.task_executor.get_action_registry", lambda: registro)
    tarea = Task(id="t1", name="t1", description="")
    tarea.metadata = {"action": accion.name}
    return registro, TaskExecutor().execute_task(tarea, estado)


def test_una_tarea_no_ejecuta_la_accion_si_falta_su_precondicion_y_dice_cual(monkeypatch):
    accion = _accion("marcar", lambda: "marcado", preconditions=["listo"], effects=["marcado"])

    registro, resultado = _ejecutar_tarea(monkeypatch, accion, {})

    assert resultado.status == TaskStatus.FAILED
    assert registro.ejecuciones == 0
    assert "listo" in resultado.error_message
    assert resultado.result["preconditions_unmet"] == [{"condition": "listo", "reason": "missing"}]


def test_una_tarea_con_la_precondicion_cumplida_ejecuta_una_vez_y_deja_el_efecto(monkeypatch):
    accion = _accion("marcar", lambda: "marcado", preconditions=["listo"], effects=["marcado"])

    registro, resultado = _ejecutar_tarea(monkeypatch, accion, {"listo": True})

    assert resultado.status == TaskStatus.COMPLETED, resultado.error_message
    assert registro.ejecuciones == 1
    assert resultado.new_state["marcado"] is True


def test_si_el_verificador_de_la_accion_dice_que_no_la_tarea_falla_y_no_deja_efectos(monkeypatch):
    accion = _accion("marcar", lambda: "marcado", effects=["marcado"], success_checker=lambda resultado: False)

    registro, resultado = _ejecutar_tarea(monkeypatch, accion, {})

    assert resultado.status == TaskStatus.FAILED
    assert registro.ejecuciones == 1
    assert "no verificada" in resultado.error_message
    assert "marcado" not in resultado.new_state


# ---------------------------------------------------------------------------
# Flujo de main.py: UnifiedExecutor
# ---------------------------------------------------------------------------


@pytest.fixture
def unificado() -> Any:
    registro = ActionRegistry()
    llamadas: List[str] = []

    def registrar(nombre: str, respuesta: str, **campos: Any) -> None:
        def funcion() -> str:
            llamadas.append(nombre)
            return respuesta

        registro.register_action(name=nombre, description=nombre, **campos)(funcion)

    registrar("encender", "encendida", effects=["luz_encendida"])
    registrar("leer", "leyendo", preconditions=["luz_encendida"])
    registrar("romper", "roto", effects=["roto"], success_checker=lambda resultado: False)
    ejecutor = UnifiedExecutor()
    ejecutor.registry = registro
    ejecutor.llamadas = llamadas  # type: ignore[attr-defined]
    return ejecutor


def test_main_no_ejecuta_una_accion_si_falta_su_precondicion_y_la_nombra(unificado):
    respuesta = unificado.process_and_execute("[CMD: leer()]")

    assert unificado.llamadas == []
    assert "luz_encendida" in respuesta


def test_main_anota_los_efectos_de_lo_ejecutado_y_con_ellos_se_cumple_la_precondicion(unificado):
    assert unificado.process_and_execute("[CMD: encender()]") == "encendida"
    assert unificado.state["luz_encendida"] is True

    assert unificado.process_and_execute("[CMD: leer()]") == "leyendo"
    assert unificado.llamadas == ["encender", "leer"]


def test_main_no_anota_efectos_de_una_accion_que_no_se_verifica(unificado):
    respuesta = unificado.process_and_execute("[CMD: romper()]")

    assert unificado.llamadas == ["romper"]
    assert respuesta.startswith("Error en la ejecuci")
    assert "roto" not in unificado.state
