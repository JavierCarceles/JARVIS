# -*- coding: ascii -*-
"""
Recursos de interfaz en los planes (13.2, 13.3).

``Planner`` real con un gestor de coordenadas doble: la alternativa de un
recurso conserva su nombre (no su tipo), un elemento desconocido se distingue
de uno conocido sin calibrar, y el paso del plan lleva solo identificadores de
recursos, nunca coordenadas. No se lee ``macros_coords.json`` ni se ejecuta nada.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List

from src.hands.planner.node import Node, NodeType
from src.hands.planner.planner import Planner

APP = "Chrome"


class _Coordenadas:
    """Gestor de coordenadas: nada esta calibrado; dice que conoce y que alternativas hay."""

    def __init__(self, conocidos: Any = (), alternativas: Any = ()) -> None:
        self.conocidos = set(conocidos)
        self.alternativas = list(alternativas)

    def has_resource(self, resource_id: str) -> bool:
        del resource_id
        return False

    def element_status(self, application: str, element: str) -> str:
        return "known" if f"{application}.{element}" in self.conocidos else "unknown"

    def can_calibrate_element(self, application: str, element: str) -> bool:
        del application, element
        return True

    def get_resource_alternatives(self, resource_id: str) -> List[Any]:
        del resource_id
        return list(self.alternativas)

    def get_fallback_strategies(self, resource_id: str) -> List[str]:
        del resource_id
        return []

    def get_execution_strategy_for_action(self, action_id: str, resource_id: str) -> Dict[str, Any]:
        return {"action_id": action_id, "resource_id": resource_id, "resource_available": False}


def _planner(coordenadas: Any) -> Planner:
    planificador = Planner()
    planificador.coordinate_manager = coordenadas
    return planificador


def _paso(elemento: str) -> Dict[str, Any]:
    return {"id": f"pulsar_{elemento}", "application": APP, "ui_element": elemento}


# Recurso con sus coordenadas de equipo, como los que publica el gestor real.
ATAJO = SimpleNamespace(
    id="chrome.atajo_barra", name="atajo_barra", element_type="button",
    calibrated_coordinates={1: (3582, 339)},
)


def test_la_alternativa_de_un_recurso_conserva_su_nombre_y_no_su_tipo():
    planificador = _planner(_Coordenadas(alternativas=[ATAJO]))

    resuelto = planificador.resolve_ui_conflicts([_paso("address_bar")], {})[0]

    assert resuelto["ui_element"] == "atajo_barra"  # antes quedaba "button"
    assert resuelto["ui_resource_id"] == "chrome.atajo_barra"
    assert resuelto["strategy"] == "alternative_resource"
    assert "ui_resolution_required" not in resuelto


def test_un_elemento_desconocido_se_distingue_de_uno_sin_calibrar():
    planificador = _planner(_Coordenadas(conocidos=[f"{APP}.address_bar"]))

    validacion = planificador.validate_ui_resources_for_plan([_paso("address_bar"), _paso("inventado")], {})

    assert validacion["resource_status"] == {f"{APP}.address_bar": "missing", f"{APP}.inventado": "unknown"}
    assert validacion["missing_resources"] == 2


def test_sin_estado_de_elemento_en_el_gestor_todo_lo_que_falta_es_missing():
    sin_estado = SimpleNamespace(has_resource=lambda resource_id: False)

    validacion = _planner(sin_estado).validate_ui_resources_for_plan([_paso("address_bar")], {})

    assert validacion["resource_status"] == {f"{APP}.address_bar": "missing"}


def test_el_paso_del_plan_lleva_identificadores_de_recursos_y_no_coordenadas():
    planificador = _planner(_Coordenadas(alternativas=[ATAJO]))
    nodo = Node(id="chrome_pulsar_barra", type=NodeType.ACTION, name="Pulsar la barra",
                application=APP, ui_element="address_bar")

    paso = planificador._convert_node_to_execution_node(nodo)

    assert paso["ui_resource_id"] == f"{APP}.address_bar"
    assert paso["ui_alternatives"] == ["chrome.atajo_barra"]
    assert "3582" not in json.dumps(paso)  # y el paso se puede guardar en JSON
