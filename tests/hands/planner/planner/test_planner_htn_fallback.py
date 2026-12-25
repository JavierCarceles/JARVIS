# -*- coding: ascii -*-
"""
Plan desde el metodo HTN y pasos de restricciones (15.5).

``Planner`` real con el catalogo doble de ``tests/helpers`` (mas una aplicacion
que el catalogo conoce pero que no declara capacidades) y un registro de
acciones doble. El plan por HTN solo entra donde el catalogo de nodos no tiene
con que planificar: una aplicacion sin capacidades o una direccion web. No
rodea precondiciones que no se cumplen ni planifica aplicaciones desconocidas.
Aqui solo se planifica: ninguna accion se ejecuta.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, cast

import pytest

from src.hands.planner.node import Goal, constraint_values, contradictory_constraints, validate_goal
from src.hands.planner.planner import Planner, PlannerStatus
from tests.helpers.catalogo_planificable import BLOC, IntegradorPlanificable, catalogo_de_nodos

PAINT = "Paint"
URL = "https://example.com/pagina"
PAINT_CERRADA = {"paint_closed": True, "paint_open": False}


class _Registro:
    """Registro de acciones: nombre -> parametros que acepta (todos obligatorios)."""

    PARAMETROS = {
        "open_application": {"app_name"},
        "close_application": {"app_name"},
        "navigate_to_url": {"url"},
        "move_application_to_monitor": {"app_name", "monitor_num"},
        "maximize_or_restore_application": {"app_name", "maximize"},
    }
    EFECTOS = {"navigate_to_url": ["url_changed"], "open_application": ["application_open"]}

    def get_action(self, name: str) -> Any:
        if name not in self.PARAMETROS:
            return None
        return SimpleNamespace(name=name, description=name, effects=self.EFECTOS.get(name, []), cost=2.0,
                               category="prueba", capability=name)

    def validate_action(self, name: str, parameters: Dict[str, Any]) -> bool:
        return set(parameters) == self.PARAMETROS.get(name)


@pytest.fixture
def planner() -> Planner:
    planificador = Planner()
    integrador = IntegradorPlanificable()
    integrador.application_manager.apps["paint"] = SimpleNamespace(name=PAINT)
    planificador.application_integrator = cast(Any, integrador)
    planificador.executor = SimpleNamespace(action_registry=_Registro())
    planificador.coordinate_manager = None
    planificador.available_nodes = catalogo_de_nodos()
    return planificador


def _abrir(app: str = PAINT, restricciones: Any = ()) -> Goal:
    return Goal(id="abrir", type="open_application", target=app, description=f"Abrir {app}",
                constraints=list(restricciones))


def _acciones(plan: List[Dict[str, Any]]) -> List[Any]:
    return [(paso["action"], paso["parameters"]) for paso in plan]


# ---------------------------------------------------------------------------
# Cuando entra el plan por HTN
# ---------------------------------------------------------------------------


def test_una_aplicacion_del_catalogo_sin_capacidades_se_planifica_con_su_metodo_htn(planner):
    resultado = planner.plan(_abrir(), PAINT_CERRADA)

    assert resultado.status is PlannerStatus.COMPLETED
    assert resultado.metadata["algorithm"] == "htn"
    assert _acciones(resultado.plan) == [("open_application", {"app_name": PAINT})]
    paso = resultado.plan[0]
    assert (paso["effects"], paso["application"], paso["type"]) == (["paint_open"], PAINT, "action")
    assert paso["cost"] == pytest.approx(2.0)
    assert resultado.metadata["plan_validation"]["valid"] is True


def test_cerrar_una_aplicacion_sin_capacidades_tambien(planner):
    objetivo = Goal(id="cerrar", type="close_application", target=PAINT, description="Cerrar Paint")

    resultado = planner.plan(objetivo, {"paint_open": True, "paint_closed": False})

    assert resultado.status is PlannerStatus.COMPLETED
    assert _acciones(resultado.plan) == [("close_application", {"app_name": PAINT})]
    assert resultado.plan[0]["effects"] == ["paint_closed"]


def test_navegar_a_una_direccion_es_un_paso_si_hay_navegador(planner):
    objetivo = Goal(id="navegar", type="navigate", target=URL, description="Navegar a la pagina")

    resultado = planner.plan(objetivo, {"browser_available": True})

    assert resultado.status is PlannerStatus.COMPLETED
    assert _acciones(resultado.plan) == [("navigate_to_url", {"url": URL})]
    assert (resultado.plan[0]["effects"], resultado.plan[0]["application"]) == (["url_changed"], None)


def test_sin_navegador_no_hay_plan_para_navegar(planner):
    objetivo = Goal(id="navegar", type="navigate", target=URL, description="Navegar a la pagina")

    assert planner.plan(objetivo, {"browser_available": False}).status is PlannerStatus.FAILED


# ---------------------------------------------------------------------------
# Cuando no entra
# ---------------------------------------------------------------------------


def test_una_aplicacion_que_el_catalogo_no_conoce_no_se_planifica(planner):
    resultado = planner.plan(_abrir("Aplicacion desconocida"), {"aplicacion_desconocida_closed": True})

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []


def test_no_rodea_las_precondiciones_de_una_aplicacion_que_si_tiene_capacidades(planner):
    # El Bloc de notas tiene su nodo de abrir, pero no se sabe si esta cerrado.
    resultado = planner.plan(_abrir(BLOC), {})

    assert resultado.status is PlannerStatus.FAILED
    assert resultado.plan == []


def test_con_los_nodos_que_da_quien_llama_no_se_usa_htn(planner):
    resultado = planner.plan(_abrir(), PAINT_CERRADA, available_nodes=planner.available_nodes)

    assert resultado.status is PlannerStatus.FAILED


def test_una_hoja_sin_accion_registrada_no_da_plan(planner):
    # Solo en este registro: el atributo de instancia tapa al de la clase.
    planner.executor.action_registry.PARAMETROS = {"close_application": {"app_name"}}

    assert planner._plan_from_htn(_abrir(), PAINT_CERRADA) is None


# ---------------------------------------------------------------------------
# Restricciones del objetivo como pasos
# ---------------------------------------------------------------------------


def test_cada_restriccion_es_un_paso_despues_de_abrir(planner):
    resultado = planner.plan(_abrir(restricciones=["monitor=2", "window=maximized"]), PAINT_CERRADA)

    assert _acciones(resultado.plan) == [
        ("open_application", {"app_name": PAINT}),
        ("move_application_to_monitor", {"app_name": PAINT, "monitor_num": 2}),
        ("maximize_or_restore_application", {"app_name": PAINT, "maximize": True}),
    ]
    ids = [paso["id"] for paso in resultado.plan]
    assert [paso["dependencies"] for paso in resultado.plan] == [[], [ids[0]], [ids[1]]]
    assert [paso["step_index"] for paso in resultado.plan] == [0, 1, 2]


def test_con_la_aplicacion_ya_abierta_el_plan_son_solo_las_restricciones(planner):
    resultado = planner.plan(_abrir(restricciones=["monitor=2"]), {"paint_open": True, "paint_closed": False})

    assert resultado.status is PlannerStatus.COMPLETED
    assert _acciones(resultado.plan) == [("move_application_to_monitor", {"app_name": PAINT, "monitor_num": 2})]
    assert resultado.plan[0]["dependencies"] == []


def test_pasar_dos_veces_el_plan_no_repite_los_pasos_de_restricciones(planner):
    objetivo = _abrir(restricciones=["monitor=2", "window=maximized"])

    una = planner._with_constraint_steps([], objetivo)
    dos = planner._with_constraint_steps(una, objetivo)

    assert [paso["id"] for paso in dos] == [paso["id"] for paso in una] == ["abrir_monitor", "abrir_window"]


@pytest.mark.parametrize("restricciones, esperado", [
    (["window=normal"], [("maximize_or_restore_application", {"app_name": PAINT, "maximize": False})]),
    (["monitor=dos"], []),            # no es un numero: se ignora
    (["sin pantalla completa"], []),  # texto libre: no es clave=valor
    ([], []),
])
def test_solo_las_restricciones_que_se_entienden_dan_paso(planner, restricciones, esperado):
    assert _acciones(planner._with_constraint_steps([], _abrir(restricciones=restricciones))) == esperado


def test_un_objetivo_que_no_es_de_abrir_no_lleva_pasos_de_restricciones(planner):
    objetivo = Goal(id="cerrar", type="close_application", target=PAINT, description="Cerrar Paint",
                    constraints=["monitor=2"])

    assert planner._with_constraint_steps([], objetivo) == []


# ---------------------------------------------------------------------------
# Restricciones contradictorias (15.1.4)
# ---------------------------------------------------------------------------


def test_las_restricciones_clave_valor_se_leen_en_minusculas_y_la_primera_manda():
    assert constraint_values(["Monitor = 2", "window=Maximized", "texto libre", "monitor=3"]) == {
        "monitor": "2", "window": "maximized",
    }


@pytest.mark.parametrize("restricciones, repetidas", [
    (["monitor=1", "monitor=2"], ["monitor"]),
    (["monitor=2", "MONITOR = 2"], []),      # el mismo valor dos veces no se contradice
    (["monitor=1", "window=maximized"], []),
    (["texto libre", "otro texto"], []),
])
def test_dos_valores_distintos_para_la_misma_clave_se_contradicen(restricciones, repetidas):
    assert contradictory_constraints(restricciones) == repetidas


def test_un_objetivo_con_restricciones_contradictorias_no_es_valido_ni_se_planifica(planner):
    objetivo = _abrir(restricciones=["monitor=1", "monitor=2"])

    assert validate_goal(objetivo) == ["restricciones contradictorias: monitor"]
    resultado = planner.plan(objetivo, PAINT_CERRADA)
    assert resultado.status is PlannerStatus.FAILED
    assert resultado.warnings[0].startswith("Objetivo inv")
