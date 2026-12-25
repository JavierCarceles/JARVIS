# -*- coding: ascii -*-
"""
Insercion de la calibracion en un plan solo cuando hace falta (12.7).

``Planner`` real con un catalogo doble que dice que aplicaciones estan
registradas y a cuales les falta calibracion: el paso de calibrar se antepone
al primer paso de la aplicacion que sigue sin su recurso de interfaz, una sola
vez por aplicacion, y solo si la accion de calibrar existe. Cuando no se
puede, el paso sigue marcado para que el ejecutor bloquee el objetivo. Aqui
solo se planifica: no se calibra ni se abre nada.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from src.hands.planner.planner import CALIBRATION_ACTION, Planner

BLOC = "Bloc de notas"
CALCULADORA = "Calculadora"


class _Catalogo:
    """Catalogo que dice si una aplicacion esta registrada y si le falta calibracion."""

    def __init__(self, estados: Dict[str, Dict[str, Any]]) -> None:
        self.estados = estados
        self.consultas: List[str] = []

    def get_calibration_status(self, app_name: str) -> Dict[str, Any]:
        self.consultas.append(app_name)
        if app_name not in self.estados:
            raise RuntimeError("catalogo no disponible")
        return {"application": app_name, **self.estados[app_name]}


def _planner(estados: Dict[str, Dict[str, Any]], acciones: Any = (CALIBRATION_ACTION,)) -> Planner:
    planificador = Planner()
    planificador.application_integrator = SimpleNamespace(application_manager=_Catalogo(estados))  # type: ignore[assignment]
    registro = SimpleNamespace(get_action=lambda nombre: object() if nombre in acciones else None)
    planificador.executor = SimpleNamespace(action_registry=registro)
    return planificador


def _paso(step_id: str, app: Any = BLOC, pendiente: bool = True, **campos: Any) -> Dict[str, Any]:
    paso: Dict[str, Any] = {"id": step_id, "action": step_id, "application": app, "dependencies": []}
    if pendiente:
        paso.update(ui_element="boton", ui_resolution_required=True)
    paso.update(campos)
    return paso


def _ids(plan: List[Dict[str, Any]]) -> List[str]:
    return [str(paso["id"]) for paso in plan]


FALTA = {"registered": True, "calibration_required": True}


def test_la_calibracion_se_antepone_al_paso_que_la_necesita():
    planificador = _planner({BLOC: FALTA})
    plan = [_paso("abrir", pendiente=False), _paso("pulsar")]

    resultado = planificador._insert_calibration_steps(plan)

    assert _ids(resultado) == ["abrir", "calibrate_bloc_de_notas", "pulsar"]
    calibrar, pulsar = resultado[1], resultado[2]
    assert (calibrar["action"], calibrar["parameters"]) == (CALIBRATION_ACTION, {"app_name": BLOC})
    assert calibrar["preconditions"] == []
    assert pulsar["ui_resolution_required"] is False
    assert pulsar["dependencies"] == ["calibrate_bloc_de_notas"]
    assert plan[1]["ui_resolution_required"] is True  # el plan de entrada no se toca


def test_dos_pasos_de_la_misma_aplicacion_comparten_una_sola_calibracion():
    planificador = _planner({BLOC: FALTA, CALCULADORA: FALTA})
    plan = [_paso("uno"), _paso("dos"), _paso("tres", app=CALCULADORA)]

    resultado = planificador._insert_calibration_steps(plan)

    assert _ids(resultado) == ["calibrate_bloc_de_notas", "uno", "dos", "calibrate_calculadora", "tres"]
    assert [paso["ui_resolution_required"] for paso in resultado if "ui_resolution_required" in paso] == [
        False, False, False]
    assert planificador.application_integrator.application_manager.consultas == [BLOC, CALCULADORA]


def test_pasar_dos_veces_el_plan_no_repite_la_calibracion():
    planificador = _planner({BLOC: FALTA})
    primera = planificador._insert_calibration_steps([_paso("pulsar")])
    # Otra pasada del planificador vuelve a marcar el paso como pendiente.
    otra_vez = [dict(paso, ui_resolution_required=True) if paso["id"] == "pulsar" else paso for paso in primera]

    segunda = planificador._insert_calibration_steps(otra_vez)

    assert _ids(segunda) == ["calibrate_bloc_de_notas", "pulsar"]
    assert segunda[1]["ui_resolution_required"] is False
    assert segunda[1]["dependencies"] == ["calibrate_bloc_de_notas"]


@pytest.mark.parametrize("estados, acciones", [
    ({BLOC: {"registered": True, "calibration_required": False}}, (CALIBRATION_ACTION,)),  # ya calibrada
    ({BLOC: {"registered": False, "calibration_required": True}}, (CALIBRATION_ACTION,)),  # no esta en el catalogo
    ({BLOC: FALTA}, ()),                                                                   # no hay accion de calibrar
    ({}, (CALIBRATION_ACTION,)),                                                           # el catalogo falla
])
def test_si_no_hace_falta_o_no_se_puede_calibrar_el_paso_sigue_pendiente(estados, acciones):
    plan = [_paso("pulsar")]

    resultado = _planner(estados, acciones)._insert_calibration_steps(plan)

    assert _ids(resultado) == ["pulsar"]
    assert resultado[0]["ui_resolution_required"] is True


def test_un_paso_con_su_recurso_o_sin_aplicacion_no_pide_calibracion():
    planificador = _planner({BLOC: FALTA})
    plan = [_paso("con_recurso", pendiente=False), _paso("sin_aplicacion", app=None)]

    resultado = planificador._insert_calibration_steps(plan)

    assert resultado == plan
    assert planificador.application_integrator.application_manager.consultas == []


def test_sin_catalogo_no_se_inserta_nada():
    planificador = Planner()
    planificador.application_integrator = None
    plan = [_paso("pulsar")]

    assert planificador._insert_calibration_steps(plan) == plan
