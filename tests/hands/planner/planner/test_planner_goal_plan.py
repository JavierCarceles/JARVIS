# -*- coding: ascii -*-
"""
Del objetivo al plan: candidatos, validacion, A* y trazabilidad (6.4, 6.5, 7.1-7.4, 8.6).

``Planner`` real con un catalogo conocido de dos aplicaciones (abrir y cerrar
cada una, con su accion registrada) y un registro de acciones doble: el plan
solo usa nodos de la aplicacion del objetivo, un plan vacio o que no demuestra
llegar al objetivo falla con su motivo, la validacion senala cada paso que no
se puede ejecutar, A* da la ruta y el paso con su transicion y cae al plan
determinista con el motivo, y el resultado se puede serializar. Ninguna accion
se ejecuta: aqui solo se planifica.
"""

from __future__ import annotations

import json
from enum import Enum
from types import SimpleNamespace
from typing import Any, Dict, List, cast

import pytest

from src.hands.planner.application_integration import ApplicationKnowledgeIntegrator
from src.hands.planner.node import Goal, application_state_key, atom_state_changes
from src.hands.planner.planner import Planner, PlannerStatus, PlanningResult
from src.hands.planner.preconditions_effects_types import Condition, ConditionType, Effect
from tests.helpers.catalogo_planificable import (
    BLOC,
    CALCULADORA,
    PASO_SIN_ACCION,
    IntegradorPlanificable,
    catalogo_de_nodos,
)

class _Registro:
    """Registro de acciones: nombre -> parametros que acepta (todos obligatorios)."""

    PARAMETROS = {"open_application": {"app_name"}, "close_application": {"app_name"}}

    def get_action(self, name: str) -> Any:
        return SimpleNamespace(name=name) if name in self.PARAMETROS else None

    def validate_action(self, name: str, parameters: Dict[str, Any]) -> bool:
        return set(parameters) == self.PARAMETROS.get(name)


@pytest.fixture
def planner() -> Planner:
    planificador = Planner()
    planificador.application_integrator = cast(Any, IntegradorPlanificable())
    planificador.executor = SimpleNamespace(action_registry=_Registro())
    planificador.coordinate_manager = None
    planificador.available_nodes = catalogo_de_nodos()
    return planificador


def _abrir(app: str = BLOC) -> Goal:
    return Goal(id="abrir", type="open_application", target=app, description=f"Abrir {app}")


def _cerrar(app: str = BLOC) -> Goal:
    return Goal(id="cerrar", type="close_application", target=app, description=f"Cerrar {app}")


CERRADA = {"bloc_de_notas_closed": True, "bloc_de_notas_open": False, "calculadora_closed": True}
ABIERTA = {"bloc_de_notas_closed": False, "bloc_de_notas_open": True}


def _paso(step_id: str = "paso", **campos: Any) -> Dict[str, Any]:
    paso = {"id": step_id, "action": "open_application", "parameters": {"app_name": BLOC},
            "preconditions": [], "effects": ["bloc_de_notas_open"], "dependencies": []}
    paso.update(campos)
    return paso


# ---------------------------------------------------------------------------
# Claves de estado y aplicacion del objetivo
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("nombre, clave", [
    ("Chrome", "chrome"), ("Bloc de notas", "bloc_de_notas"), ("  Google   Chrome ", "google_chrome"),
    ("7-Zip", "7_zip"), ("mi_app", "mi_app"), ("VS.Code", "vs_code"), ("", ""), (None, ""),
])
def test_la_clave_de_estado_de_una_aplicacion_es_unica(nombre, clave):
    assert application_state_key(nombre) == clave


@pytest.mark.parametrize("hecho, cambios", [
    ("listo", {"listo": True}),
    ("chrome_open", {"chrome_open": True, "chrome_closed": False}),
    ("chrome_closed", {"chrome_closed": True, "chrome_open": False, "chrome_active": False}),
    ("chrome_active", {"chrome_active": True, "chrome_inactive": False}),
    ("chrome_inactive", {"chrome_inactive": True, "chrome_active": False}),
    ("  ", {}),
])
def test_un_hecho_de_estado_de_aplicacion_niega_sus_contrarios(hecho, cambios):
    assert atom_state_changes(hecho) == cambios


@pytest.mark.parametrize("objetivo, clave", [
    (_abrir("Bloc de notas"), "bloc_de_notas"),
    (_abrir("notepad"), "bloc_de_notas"),          # alias del catalogo
    (_cerrar("CALCULADORA"), "calculadora"),
    (_abrir("Aplicacion desconocida"), "aplicacion_desconocida"),
    (Goal(id="n", type="navigate", target="https://example.com", description="Ir"), ""),
])
def test_la_aplicacion_del_objetivo_se_resuelve_en_el_catalogo(planner, objetivo, clave):
    assert planner._goal_application(objetivo) == clave


def test_el_objetivo_se_da_por_cumplido_con_la_clave_del_catalogo(planner):
    # El destino dice "notepad" y el estado habla de "bloc_de_notas".
    assert planner._is_goal_achieved(_abrir("notepad"), ABIERTA) is True
    assert planner._is_goal_achieved(_abrir("notepad"), CERRADA) is False
    assert planner._is_goal_achieved(_cerrar("notepad"), CERRADA) is True
    assert planner._is_goal_achieved(_cerrar("notepad"), ABIERTA) is False


# ---------------------------------------------------------------------------
# Efectos simulados
# ---------------------------------------------------------------------------


class _Hecho(Enum):
    LISTO = "listo"


def test_los_efectos_simulados_admiten_texto_enum_diccionario_y_effect():
    estado = {"chrome_closed": True}

    resultado = Planner._apply_declared_effects(estado, [
        "chrome_open", _Hecho.LISTO, {"key": "n", "value": 5}, Effect(type="state_set", key="k", value=7),
    ])

    assert resultado == {"chrome_closed": False, "chrome_open": True, "listo": True, "n": 5, "k": 7}
    assert estado == {"chrome_closed": True}


# ---------------------------------------------------------------------------
# Plan determinista
# ---------------------------------------------------------------------------


def test_con_la_aplicacion_cerrada_el_plan_es_abrirla_con_su_accion_registrada(planner):
    resultado = planner._create_plan(_abrir(), CERRADA, planner.available_nodes, 30.0)

    assert resultado.status is PlannerStatus.COMPLETED
    assert [paso["id"] for paso in resultado.plan] == ["bloc_de_notas_open"]
    paso = resultado.plan[0]
    assert Planner._resolve_node_action_name(paso) == "open_application"
    assert paso["parameters"] == {"app_name": BLOC}
    assert paso["capability"] == "open"
    assert resultado.metadata["plan_validation"] == {"valid": True, "errors": [], "goal_reached": True}
    assert resultado.metadata["capabilities_unresolved"] == ["activate_window"]
    assert resultado.metadata["plan_cost"] == pytest.approx(5.0)


def test_cerrar_una_aplicacion_abierta_usa_su_accion_de_cierre(planner):
    resultado = planner._create_plan(_cerrar(), ABIERTA, planner.available_nodes, 30.0)

    assert resultado.status is PlannerStatus.COMPLETED
    assert [Planner._resolve_node_action_name(paso) for paso in resultado.plan] == ["close_application"]
    assert resultado.metadata["plan_validation"]["goal_reached"] is True


@pytest.mark.parametrize("objetivo, estado", [(_abrir(), ABIERTA), (_cerrar(), CERRADA)])
def test_un_objetivo_ya_cumplido_da_un_plan_vacio_y_completado(planner, objetivo, estado):
    resultado = planner._create_plan(objetivo, estado, planner.available_nodes, 30.0)

    assert resultado.status is PlannerStatus.COMPLETED
    assert resultado.plan == []
    assert resultado.metadata["action_verification"]["total_steps"] == 0


@pytest.mark.parametrize("objetivo, estado", [
    (_abrir(), {}),                               # no se sabe si esta cerrada
    (_abrir("Aplicacion desconocida"), CERRADA),  # no hay nodos de esa aplicacion
])
def test_sin_paso_ejecutable_el_plan_falla_y_no_se_rellena_con_otro_paso(planner, objetivo, estado):
    resultado = planner._create_plan(objetivo, estado, planner.available_nodes, 30.0)

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []
    assert resultado.warnings[0].startswith("No se pudo construir un plan")
    assert resultado.metadata["capabilities_unresolved"] == ["open_application", "activate_window"]
    assert resultado.metadata["plan_validation"]["goal_reached"] is False
    assert resultado.metadata["action_verification"]["total_steps"] == 0


def test_no_se_usa_el_paso_mas_barato_de_otra_aplicacion_y_el_plan_es_estable(planner):
    primero = planner._create_plan(_abrir(), CERRADA, planner.available_nodes, 30.0)
    segundo = planner._create_plan(_abrir(), CERRADA, planner.available_nodes, 30.0)

    assert [paso["application"] for paso in primero.plan] == [BLOC]
    assert [paso["id"] for paso in primero.plan] == [paso["id"] for paso in segundo.plan]
    assert primero.metadata["plan_cost"] == pytest.approx(segundo.metadata["plan_cost"])


# ---------------------------------------------------------------------------
# Validacion de un plan ya construido
# ---------------------------------------------------------------------------


def test_un_plan_correcto_es_valido(planner):
    plan = [
        _paso("uno", effects=["preparado"]),
        _paso("dos", preconditions=["preparado"], dependencies=["uno"]),
    ]

    assert planner.validate_plan(plan, _abrir(), CERRADA) == {"valid": True, "errors": [], "goal_reached": True}


@pytest.mark.parametrize("plan, errores", [
    ([_paso(preconditions=["nadie_lo_produce"])],
     [{"step": 0, "id": "paso", "kind": "precondition", "detail": ["nadie_lo_produce"]}]),
    ([_paso("uno", dependencies=["dos"]), _paso("dos")],
     [{"step": 0, "id": "uno", "kind": "dependency", "detail": ["dos"]}]),
    ([_paso(action="accion_sin_registrar")],
     [{"step": 0, "id": "paso", "kind": "action", "detail": "accion_sin_registrar"}]),
    ([_paso(parameters={})],
     [{"step": 0, "id": "paso", "kind": "parameters", "detail": "open_application"}]),
    ([_paso("uno", preconditions=["preparado"]), _paso("dos", effects=["preparado"])],
     [{"step": 0, "id": "uno", "kind": "precondition", "detail": ["preparado"]}]),
])
def test_cada_paso_que_no_se_puede_ejecutar_se_senala_con_su_indice(planner, plan, errores):
    validacion = planner.validate_plan(plan, _abrir(), CERRADA)

    assert validacion["valid"] is False
    assert validacion["errors"] == errores


def test_un_plan_ejecutable_que_no_cumple_el_objetivo_no_es_valido(planner):
    validacion = planner.validate_plan([_paso(effects=["otra_cosa"])], _abrir(), CERRADA)

    assert validacion == {"valid": False, "errors": [], "goal_reached": False}


def test_la_validacion_admite_condiciones_tipadas_y_no_cambia_el_estado(planner):
    condicion = Condition(type=ConditionType.STATE_TRUE, key="bloc_de_notas_closed")
    estado = dict(CERRADA)

    assert planner.validate_plan([_paso(preconditions=[condicion])], _abrir(), estado)["valid"] is True
    assert estado == CERRADA


# ---------------------------------------------------------------------------
# Peticion y resultado
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("objetivo", [
    Goal(id="sin_destino", type="open_application", target="", description="Abrir"),
    Goal(id="sin_tipo", type="", target="Bloc de notas", description="Abrir"),
    Goal(id="prioridad", type="open_application", target="Bloc de notas", description="Abrir", priority=0),
])
def test_un_objetivo_que_no_cumple_su_contrato_no_se_planifica(planner, objetivo):
    resultado = planner.plan(objetivo, CERRADA, available_nodes=planner.available_nodes)

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []
    assert resultado.warnings[0].startswith("Objetivo inv")


def test_el_resultado_se_puede_serializar_y_conserva_el_orden():
    def funcion(**_argumentos: Any) -> None:
        return None

    plan: List[Dict[str, Any]] = [
        {"id": "uno", "action": "open_application", "execute_callback": funcion, "cost": 2.0},
        {"id": "dos", "action": "close_application", "cost": 3.0,
         "preconditions": [Condition(type=ConditionType.STATE_TRUE, key="x")]},
    ]
    resultado = PlanningResult(status=PlannerStatus.COMPLETED, plan=plan, plan_id="p1", goal=_abrir(),
                               current_state={"x": True}, metadata={"total_cost": 5.0})

    datos = json.loads(json.dumps(resultado.to_dict()))

    assert datos["status"] == "completed"
    assert [paso["id"] for paso in datos["plan"]] == ["uno", "dos"]
    assert datos["plan"][0]["execute_callback"] == "<non-serializable-callable>"
    assert datos["goal"]["id"] == "abrir"
    assert sum(paso["cost"] for paso in datos["plan"]) == pytest.approx(datos["metadata"]["total_cost"])


# ---------------------------------------------------------------------------
# A*
# ---------------------------------------------------------------------------


def test_el_grafo_solo_contiene_lo_que_se_puede_ejecutar(planner):
    planner.configure_astar_planning(graph_type="application")

    assert PASO_SIN_ACCION not in planner.state_graph.nodes
    assert set(planner.state_graph.nodes) == set(planner.available_nodes) - {PASO_SIN_ACCION}
    assert planner.graph_diagnostics["excluded"] == [
        {"node_id": PASO_SIN_ACCION, "action": PASO_SIN_ACCION, "reason_code": "action_missing"},
    ]
    assert planner.state_graph.heuristic is planner.heuristic
    assert PASO_SIN_ACCION in planner.available_nodes  # el catalogo no se toca
    assert planner.get_graph_integration_status()["graph_diagnostics"]["nodes"] == 6


def test_el_nodo_inicial_y_el_objetivo_son_los_de_la_aplicacion_pedida(planner):
    planner.configure_astar_planning(graph_type="application")

    assert planner._get_start_node_for_goal(_abrir(CALCULADORA), CERRADA) == "app_calculadora"
    assert planner._get_goal_node_for_goal(_abrir(CALCULADORA)) == "calculadora_open"
    assert planner._get_goal_node_for_goal(_cerrar(BLOC)) == "bloc_de_notas_close"
    assert planner._get_goal_node_for_goal(_abrir("Aplicacion desconocida")) is None


def test_a_estrella_da_la_ruta_y_el_paso_con_su_transicion_y_su_traza(planner):
    planner.configure_astar_planning(graph_type="application")

    resultado = planner.plan(_abrir(), CERRADA, available_nodes=planner.available_nodes)

    assert resultado.status is PlannerStatus.COMPLETED
    assert resultado.metadata["algorithm"] == "A*"
    assert resultado.metadata["path"] == ["app_bloc_de_notas", "bloc_de_notas_open"]
    assert [paso["id"] for paso in resultado.plan] == ["bloc_de_notas_open"]
    paso = resultado.plan[0]
    assert paso["transition"] == {"source": "app_bloc_de_notas", "target": "bloc_de_notas_open"}
    assert (paso["step_index"], paso["goal_id"], paso["plan_id"]) == (0, "abrir", resultado.plan_id)
    assert Planner._resolve_node_action_name(paso) == "open_application"
    ruta = resultado.metadata["route"]
    assert ruta["final_state"]["bloc_de_notas_open"] is True
    assert ruta["final_state"]["bloc_de_notas_closed"] is False
    assert resultado.metadata["iterations"] == ruta["iterations"]
    assert resultado.metadata["plan_cost"] == pytest.approx(5.0)
    assert "algorithm_fallback" not in resultado.metadata


@pytest.mark.parametrize("objetivo, estado, motivo", [
    (_abrir(), {}, "No se encontr"),                                # sin ruta: no se sabe si esta cerrada
    (_abrir("Aplicacion desconocida"), CERRADA, "No se pudieron resolver extremos"),
])
def test_sin_ruta_cae_al_plan_determinista_y_dice_por_que(planner, objetivo, estado, motivo):
    planner.configure_astar_planning(graph_type="application")

    resultado = planner.plan(objetivo, estado, available_nodes=planner.available_nodes)

    assert resultado.metadata["algorithm_fallback"] == "deterministic"
    assert resultado.metadata["fallback_reason"].startswith(motivo)
    assert resultado.warnings[0] == resultado.metadata["fallback_reason"]
    assert resultado.status is PlannerStatus.FAILED


def test_si_la_busqueda_lanza_se_planifica_en_determinista(planner):
    planner.configure_astar_planning(graph_type="application")

    def rota(*_argumentos: Any, **_opciones: Any) -> Any:
        raise RuntimeError("grafo roto")

    planner.state_graph.find_route = rota

    resultado = planner.plan(_abrir(), CERRADA, available_nodes=planner.available_nodes)

    assert resultado.status is PlannerStatus.COMPLETED
    assert resultado.metadata["fallback_reason"] == "Error en A*: grafo roto"
    assert resultado.metadata["algorithm"] == "deterministic"
    assert [paso["id"] for paso in resultado.plan] == ["bloc_de_notas_open"]


def test_sin_a_estrella_no_se_busca_en_el_grafo(planner):
    planner.configure_astar_planning(graph_type="application")
    planner.use_astar = False
    llamadas: List[Any] = []
    planner.state_graph.find_route = lambda *argumentos, **_opciones: llamadas.append(argumentos)

    resultado = planner.plan(_abrir(), CERRADA, available_nodes=planner.available_nodes, find_alternatives=False)

    assert llamadas == []
    assert resultado.metadata["algorithm"] == "deterministic"


def test_el_estado_de_entrada_no_se_cambia(planner):
    planner.configure_astar_planning(graph_type="application")
    estado = dict(CERRADA)

    planner.plan(_abrir(), estado, available_nodes=planner.available_nodes)

    assert estado == CERRADA


# ---------------------------------------------------------------------------
# Capacidad de abrir y cerrar en el catalogo
# ---------------------------------------------------------------------------


def _capacidad(nombre: str, exige: Any = (), deja: Any = ()) -> Any:
    return SimpleNamespace(capability=nombre, name=f"{nombre}_bloc", description="", required_ui_elements=[],
                           preconditions=list(exige), effects=list(deja), cost=3.0)


@pytest.mark.parametrize("capacidad, exige, deja", [
    (_capacidad("open", ["bloc_de_notas_closed"]), ["bloc_de_notas_closed"], ["bloc_de_notas_open"]),
    (_capacidad("open", [], ["bloc_de_notas_open", "bloc_de_notas_active"]), [],
     ["bloc_de_notas_open", "bloc_de_notas_active"]),
    (_capacidad("close"), ["bloc_de_notas_open"], ["bloc_de_notas_closed"]),
    (_capacidad("navigate", [], ["url_changed"]), ["bloc_de_notas_open"], ["url_changed"]),
    (_capacidad("search"), ["bloc_de_notas_open"], []),
])
def test_abrir_no_exige_la_aplicacion_abierta_y_abrir_y_cerrar_dejan_su_hecho(capacidad, exige, deja):
    integrador = ApplicationKnowledgeIntegrator.__new__(ApplicationKnowledgeIntegrator)

    nodo = integrador._create_capability_node(SimpleNamespace(name=BLOC), capacidad)

    assert nodo.id == f"bloc_de_notas_{capacidad.capability}"
    assert nodo.preconditions == exige
    assert nodo.effects == deja


# ---------------------------------------------------------------------------
# Planificar con optimizacion (17.1, 17.2)
# ---------------------------------------------------------------------------


def test_con_optimizacion_se_planifica_y_se_revisa_una_sola_vez(planner, monkeypatch):
    """El optimizador llamaba a ``plan()`` entero: la calibracion previa salia dos veces."""
    llamadas: List[str] = []
    for nombre in ("base_plan", "check_ui_readiness", "_record_planning_history", "_insert_calibration_steps"):
        original = getattr(planner, nombre)
        monkeypatch.setattr(
            planner, nombre,
            lambda *args, _nombre=nombre, _original=original, **kwargs: llamadas.append(_nombre) or _original(
                *args, **kwargs))

    normal = planner.plan(_abrir(), dict(CERRADA))
    sin_optimizar = list(llamadas)
    llamadas.clear()
    optimizado = planner.plan(_abrir(), dict(CERRADA), use_optimization=True)

    assert normal.status == optimizado.status == PlannerStatus.COMPLETED
    assert [paso["action"] for paso in optimizado.plan] == [paso["action"] for paso in normal.plan]
    assert llamadas == sin_optimizar


def test_lo_aprendido_cambia_el_coste_del_plan_y_no_el_catalogo(planner):
    """Las muestras se anotan con el nombre de la aplicacion y el plan lleva el coste corregido (18.3.3)."""
    antes = planner.plan(_abrir(), dict(CERRADA))
    nodo = next(n for n in planner.available_nodes.values()
                if (n.metadata or {}).get("action") == "open_application" and n.application == BLOC)
    declarado = nodo.cost
    for _ in range(50):
        planner.learning_system.record_action_execution(
            "open_application", True, 0.01, declarado, application=BLOC)

    despues = planner.plan(_abrir(), dict(CERRADA))

    assert [p["action"] for p in despues.plan] == [p["action"] for p in antes.plan]
    assert sum(p["cost"] for p in despues.plan) < sum(p["cost"] for p in antes.plan)
    assert nodo.cost == declarado
