# -*- coding: ascii -*-
"""
Replanificar tras un paso fallido (9.4, 9.5).

``Planner`` real con el catalogo conocido de dos aplicaciones: un objetivo que
ya no vale no se replanifica, la alternativa tiene que ser de la aplicacion del
objetivo, poder ejecutarse y cumplir sus precondiciones, el cambio local deja
intacto lo demas del plan, y un plan nuevo que empieza por el paso que acaba de
fallar se rechaza. Aqui solo se planifica: no se ejecuta ninguna accion.
"""

from __future__ import annotations

import copy
import time
from types import SimpleNamespace
from typing import Any, Dict, List, cast

import pytest

from src.hands.planner.node import Goal, Node, NodeType
from src.hands.planner.planner import Planner, PlannerStatus
from tests.helpers.catalogo_planificable import (
    BLOC,
    CALCULADORA,
    IntegradorPlanificable,
    catalogo_de_nodos,
)

ABRIR_BLOC = "bloc_de_notas_open"
ABRIR_DESDE_MENU = "bloc_de_notas_open_menu"
CERRADA = {"bloc_de_notas_closed": True, "bloc_de_notas_open": False, "calculadora_closed": True}


class _Registro:
    """Registro de acciones: nombre -> parametros que acepta (todos obligatorios)."""

    PARAMETROS = {"open_application": {"app_name"}, "close_application": {"app_name"},
                  "open_from_menu": {"app_name"}}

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


def _abrir_bloc(**campos: Any) -> Goal:
    return Goal(id="abrir", type="open_application", target=BLOC, description=f"Abrir {BLOC}", **campos)


def _abrir_desde_menu(exige: str = "bloc_de_notas_closed") -> Node:
    """Otra forma de abrir el Bloc de notas: misma capacidad, otra accion registrada."""
    return Node(
        id=ABRIR_DESDE_MENU, type=NodeType.ACTION, name="Abrir desde el menu", cost=6.0,
        preconditions=[exige], effects=["bloc_de_notas_open"], application=BLOC, parent="app_bloc_de_notas",
        metadata={"source": "application_knowledge", "capability": "open", "application": BLOC,
                  "plannable": True, "action": "open_from_menu", "action_parameters": {"app_name": BLOC}},
    )


def _paso_de(planner: Planner, node_id: str) -> Dict[str, Any]:
    return planner._convert_node_to_execution_node(planner.available_nodes[node_id])


def _plan_fallido(planner: Planner) -> List[Dict[str, Any]]:
    """Plan de abrir el Bloc de notas seguido de un paso que no tiene que ver con el fallo."""
    despues = {"id": "despues", "name": "Paso siguiente", "action": "despues", "parameters": {},
               "preconditions": [], "effects": [], "cost": 1.0, "application": None, "alternatives": []}
    return [_paso_de(planner, ABRIR_BLOC), despues]


def _ids(plan: List[Dict[str, Any]]) -> List[str]:
    return [str(paso["id"]) for paso in plan]


# ---------------------------------------------------------------------------
# Peticiones que no se atienden
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("indice", [-1, 2, 99])
def test_un_indice_fuera_del_plan_no_se_replanifica(planner, indice):
    resultado = planner.replan(_abrir_bloc(), CERRADA, _plan_fallido(planner), indice)

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []
    assert resultado.warnings == ["\u00cdndice de nodo fallido inv\u00e1lido"]


def test_un_objetivo_abortado_no_se_replanifica(planner):
    planner.available_nodes[ABRIR_DESDE_MENU] = _abrir_desde_menu()
    objetivo = _abrir_bloc()
    objetivo.record_result(False, aborted=True)

    resultado = planner.replan(objetivo, CERRADA, _plan_fallido(planner), 0)

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []
    assert resultado.warnings == ["El objetivo fue abortado"]


def test_un_objetivo_caducado_no_se_replanifica(planner):
    planner.available_nodes[ABRIR_DESDE_MENU] = _abrir_desde_menu()
    objetivo = _abrir_bloc(deadline=time.time() - 60)

    resultado = planner.replan(objetivo, CERRADA, _plan_fallido(planner), 0)

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.warnings == ["El objetivo ha expirado"]


def test_un_objetivo_abortado_tampoco_se_planifica(planner):
    objetivo = _abrir_bloc()
    objetivo.record_result(False, aborted=True)

    assert planner.plan(objetivo, CERRADA).status is PlannerStatus.FAILED


# ---------------------------------------------------------------------------
# Cambio local
# ---------------------------------------------------------------------------


def test_otra_forma_de_la_misma_capacidad_sustituye_solo_al_paso_fallido(planner):
    planner.available_nodes[ABRIR_DESDE_MENU] = _abrir_desde_menu()
    fallido = _plan_fallido(planner)
    original = copy.deepcopy(fallido)

    resultado = planner.replan(_abrir_bloc(), CERRADA, fallido, 0)

    assert resultado.status is PlannerStatus.COMPLETED
    assert _ids(resultado.plan) == [ABRIR_DESDE_MENU, "despues"]
    assert resultado.metadata["partial_replan"] is True
    assert resultado.metadata["replan_from"] == ABRIR_BLOC
    assert resultado.plan[0]["metadata"]["action"] == "open_from_menu"
    # Todos los pasos dicen de que plan nuevo son y que lugar ocupan en el.
    assert [(paso["step_index"], paso["plan_id"]) for paso in resultado.plan] == [
        (0, resultado.plan_id), (1, resultado.plan_id),
    ]
    assert fallido == original  # el plan que fallo no se toca


def test_la_alternativa_que_no_cumple_sus_precondiciones_no_se_elige(planner):
    planner.available_nodes[ABRIR_DESDE_MENU] = _abrir_desde_menu(exige="menu_de_inicio_visible")

    resultado = planner.replan(_abrir_bloc(), CERRADA, _plan_fallido(planner), 0)

    assert ABRIR_DESDE_MENU not in _ids(resultado.plan)
    assert resultado.metadata["partial_replan"] is False


def test_no_vale_la_misma_capacidad_de_otra_aplicacion(planner):
    # La Calculadora tambien tiene "open" y esta cerrada: abrirla no arregla nada.
    resultado = planner.replan(_abrir_bloc(), CERRADA, _plan_fallido(planner), 0)

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []
    assert resultado.metadata["partial_replan"] is False
    assert resultado.warnings[0] == "El plan nuevo empieza por el paso que fall\u00f3"


def test_una_alternativa_sin_accion_registrada_no_se_propone(planner):
    sin_accion = _abrir_desde_menu()
    sin_accion.metadata = {"capability": "open", "application": BLOC}  # paso propio, sin accion
    planner.available_nodes[ABRIR_DESDE_MENU] = sin_accion

    resultado = planner.replan(_abrir_bloc(), CERRADA, _plan_fallido(planner), 0)

    assert ABRIR_DESDE_MENU not in _ids(resultado.plan)


# ---------------------------------------------------------------------------
# Plan entero: no repetir el fallo sin que cambie nada
# ---------------------------------------------------------------------------


def test_solo_se_rechaza_el_plan_que_empieza_por_el_paso_fallido(planner):
    fallido = _paso_de(planner, ABRIR_BLOC)
    otro = _paso_de(planner, "bloc_de_notas_close")
    con_otros_parametros = {**fallido, "parameters": {"app_name": CALCULADORA}}

    assert planner._starts_with_step([fallido], fallido) is True
    assert planner._starts_with_step([otro, fallido], fallido) is False  # hay un paso nuevo delante
    assert planner._starts_with_step([con_otros_parametros], fallido) is False
    assert planner._starts_with_step([], fallido) is False


# ---------------------------------------------------------------------------
# Categoria de la accion
# ---------------------------------------------------------------------------


def test_el_paso_lleva_la_categoria_y_con_ella_se_reconoce_la_alternativa(planner):
    def enfocar(node_id: str, nombre: str, categoria: str) -> Node:
        nodo = Node(id=node_id, type=NodeType.ACTION, name=nombre, application=BLOC)
        nodo.mark_as_reusable_action(categoria)
        return nodo

    original = planner._convert_node_to_execution_node(enfocar("pulsar_barra", "Pulsar la barra", "enfocar"))

    assert original["action_category"] == "enfocar"
    # Misma categoria aunque el nombre no comparta palabras; y al reves no.
    assert planner._same_capability_or_category(enfocar("atajo", "Atajo de teclado", "enfocar"), original) is True
    assert planner._same_capability_or_category(enfocar("cerrar", "Cerrar la barra", "cerrar"), original) is False
