# -*- coding: ascii -*-
"""
Objetivo -> plan -> ejecucion -> comprobacion contra el sistema (6.5.6, 6.9, 7.6, 7.7).

``Executor`` real con un registro de acciones propio (abrir y cerrar son dobles
que anotan la llamada), el catalogo doble de ``tests/helpers`` y el estado del
"sistema operativo" simulado con un diccionario: se observa la aplicacion antes
de planificar, se ejecuta la accion registrada con sus parametros, el resultado
se contrasta con el sistema y un exito que el sistema no confirma no cuenta.
No se abre ni se cierra ninguna aplicacion real.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple, cast

import pytest

from src.hands.actions.action_registry import ActionRegistry
from src.hands.actions.executor import Executor
from src.hands.apps import applications_core
from src.hands.planner.node import Goal
from tests.helpers.catalogo_planificable import (
    BLOC,
    CALCULADORA,
    CatalogoDeAplicaciones,
    IntegradorPlanificable,
    catalogo_de_nodos,
)


class _Entorno:
    """Executor con sus dobles: que hay abierto en el sistema y que acciones se llamaron."""

    def __init__(self, monkeypatch: Any) -> None:
        self.abiertas: Dict[str, bool] = {BLOC: False, CALCULADORA: False}
        self.llamadas: List[Tuple[str, str]] = []
        self.el_sistema_obedece = True
        self.fallo: Any = None
        registro = ActionRegistry()

        # Funciones sueltas: el registro anota la accion en la funcion, y en un
        # metodo ligado no se pueden poner atributos.
        def abrir(app_name: str) -> str:
            return self._abrir(app_name)

        def cerrar(app_name: str) -> str:
            return self._cerrar(app_name)

        registro.register_action(name="open_application", description="Abre una aplicacion")(abrir)
        registro.register_action(name="close_application", description="Cierra una aplicacion")(cerrar)
        self.executor = Executor(registro)
        # El sistema y el catalogo se sustituyen despues de crear el Executor, para
        # no construir con ellos los singletons reales.
        monkeypatch.setattr(applications_core, "is_application_open", lambda name: self.abiertas.get(name, False))
        monkeypatch.setattr(applications_core, "has_application_window", lambda name: False)
        monkeypatch.setattr(applications_core, "get_application_manager", CatalogoDeAplicaciones)
        planner = self.executor.planner
        planner.application_integrator = cast(Any, IntegradorPlanificable())
        planner.coordinate_manager = None
        planner.available_nodes = catalogo_de_nodos()

    def _abrir(self, app_name: str) -> str:
        return self._accion("open_application", app_name, True)

    def _cerrar(self, app_name: str) -> str:
        return self._accion("close_application", app_name, False)

    def _accion(self, nombre: str, app_name: str, queda_abierta: bool) -> str:
        self.llamadas.append((nombre, app_name))
        if self.fallo is not None:
            raise self.fallo
        if self.el_sistema_obedece:
            self.abiertas[app_name] = queda_abierta
        return f"{nombre} {app_name}"

    def ejecutar(self, objetivo: Goal) -> Dict[str, Any]:
        return self.executor.execute_goal(objetivo, enable_learning=False)


@pytest.fixture
def entorno(monkeypatch) -> _Entorno:
    return _Entorno(monkeypatch)


def _abrir(app: str = BLOC) -> Goal:
    return Goal(id="abrir", type="open_application", target=app, description=f"Abrir {app}")


def _cerrar(app: str = BLOC) -> Goal:
    return Goal(id="cerrar", type="close_application", target=app, description=f"Cerrar {app}")


# ---------------------------------------------------------------------------
# Estado para planificar
# ---------------------------------------------------------------------------


def test_cada_hecho_observado_de_una_aplicacion_da_tambien_su_contrario(entorno):
    executor = entorno.executor
    executor.current_state.application_states = {
        "Google Chrome": {"open": False},
        "Bloc de notas": {"open": True, "active": False},
        "Sin observar": {},
    }

    estado = executor._get_state_for_planning()

    assert (estado["google_chrome_open"], estado["google_chrome_closed"]) == (False, True)
    assert "google_chrome_active" not in estado
    assert (estado["bloc_de_notas_open"], estado["bloc_de_notas_closed"]) == (True, False)
    assert (estado["bloc_de_notas_active"], estado["bloc_de_notas_inactive"]) == (False, True)
    assert not any(clave.startswith("sin_observar_") for clave in estado)


@pytest.mark.parametrize("condicion, se_cumple", [
    ("bloc_de_notas_closed", True),
    ("bloc_de_notas_open", False),
    ("calculadora_closed", False),   # sin observar: no se sabe
    ("calculadora_open", False),
    ("app_bloc_de_notas", True),
    ("app_calculadora", False),
])
def test_una_condicion_sobre_una_aplicacion_sin_observar_no_se_da_por_cierta(entorno, condicion, se_cumple):
    entorno.executor.current_state.application_states = {"Bloc de notas": {"open": False}}

    assert entorno.executor._evaluate_condition(condicion) is se_cumple


# ---------------------------------------------------------------------------
# Objetivo de abrir y de cerrar
# ---------------------------------------------------------------------------


def test_abrir_una_aplicacion_cerrada_ejecuta_su_accion_y_el_sistema_lo_confirma(entorno):
    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is True
    assert resultado["goal_verified"] is True
    assert resultado["execution_status"] == "success"
    assert entorno.llamadas == [("open_application", BLOC)]
    assert [paso["id"] for paso in resultado["plan"]] == ["bloc_de_notas_open"]
    assert resultado["plan"][0]["parameters"] == {"app_name": BLOC}
    estado = resultado["world_state"]
    assert (estado["bloc_de_notas_open"], estado["bloc_de_notas_closed"]) == (True, False)


def test_el_ultimo_paso_correcto_queda_guardado(entorno):
    resultado = entorno.ejecutar(_abrir())

    guardado = entorno.executor.memory_manager.get_world_state().system_info["last_execution"]

    assert guardado["node_id"] == "bloc_de_notas_open"
    assert guardado["status"] == "success"
    assert guardado["plan_id"] == resultado["plan_id"]
    assert guardado["step_index"] == 0


def test_abrir_una_aplicacion_ya_abierta_ejecuta_su_accion_que_la_trae_al_frente(entorno):
    """Con proceso puede estar en la bandeja, minimizada o sin ventanas: darlo por hecho no abria nada."""
    entorno.abiertas[BLOC] = True

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is True
    assert resultado["goal_verified"] is True
    assert entorno.llamadas == [("open_application", BLOC)]
    assert resultado["world_state"]["bloc_de_notas_open"] is True


def test_cerrar_una_aplicacion_abierta_ejecuta_su_accion_de_cierre(entorno):
    entorno.abiertas[BLOC] = True

    resultado = entorno.ejecutar(_cerrar())

    assert resultado["success"] is True
    assert entorno.llamadas == [("close_application", BLOC)]
    estado = resultado["world_state"]
    assert (estado["bloc_de_notas_open"], estado["bloc_de_notas_closed"]) == (False, True)


def test_cerrar_una_aplicacion_que_nunca_se_observo_y_esta_cerrada_no_ejecuta_nada(entorno):
    resultado = entorno.ejecutar(_cerrar(CALCULADORA))

    assert resultado["success"] is True
    assert resultado["plan"] == []
    assert entorno.llamadas == []
    assert entorno.executor.current_state.application_states[CALCULADORA]["open"] is False


def test_solo_se_actua_sobre_la_aplicacion_pedida(entorno):
    entorno.ejecutar(_abrir(CALCULADORA))

    assert entorno.llamadas == [("open_application", CALCULADORA)]
    assert entorno.abiertas == {BLOC: False, CALCULADORA: True}


def test_un_alias_del_catalogo_abre_la_misma_aplicacion(entorno):
    resultado = entorno.ejecutar(_abrir("notepad"))

    assert resultado["success"] is True
    assert entorno.llamadas == [("open_application", BLOC)]


# ---------------------------------------------------------------------------
# Lo que dice la accion frente a lo que muestra el sistema
# ---------------------------------------------------------------------------


def test_si_la_accion_dice_ok_pero_el_sistema_no_lo_muestra_el_objetivo_no_se_cumple(entorno):
    entorno.el_sistema_obedece = False

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is False
    assert resultado["goal_verified"] is False
    assert resultado["execution_status"] == "success"
    assert resultado["error"]
    # El estado se queda con lo que muestra el sistema, no con lo que dijo la accion.
    assert entorno.executor.current_state.application_states[BLOC]["open"] is False
    assert resultado["world_state"]["bloc_de_notas_open"] is False


def test_si_la_accion_falla_el_error_llega_al_resultado(entorno):
    entorno.fallo = RuntimeError("no se pudo lanzar")

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is False
    assert "no se pudo lanzar" in resultado["error"]
    assert resultado["goal_verified"] is None
    assert entorno.llamadas == [("open_application", BLOC)]
    assert resultado["world_state"]["bloc_de_notas_open"] is False


def test_una_aplicacion_desconocida_no_tiene_plan_y_no_ejecuta_nada(entorno):
    resultado = entorno.ejecutar(_abrir("Aplicacion desconocida"))

    assert resultado["success"] is False
    assert resultado["plan"] is None
    assert resultado["warnings"]
    assert entorno.llamadas == []


def test_sin_grafo_se_planifica_igual_en_determinista(entorno):
    def sin_grafo(**_opciones: Any) -> None:
        raise RuntimeError("no se pudo construir el grafo")

    entorno.executor.planner.configure_astar_planning = sin_grafo

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is True
    assert entorno.llamadas == [("open_application", BLOC)]


def test_el_grafo_se_construye_antes_de_planificar(entorno):
    orden: List[str] = []
    planner = entorno.executor.planner
    configurar, planificar = planner.configure_astar_planning, planner.plan

    def configurar_anotando(**opciones: Any) -> None:
        orden.append("grafo")
        configurar(**opciones)

    def planificar_anotando(**opciones: Any) -> Any:
        orden.append("plan")
        return planificar(**opciones)

    planner.configure_astar_planning = configurar_anotando
    planner.plan = planificar_anotando

    entorno.ejecutar(_abrir())

    assert orden == ["grafo", "plan"]
    assert planner.graph_diagnostics["graph_type"] == "application"


# ---------------------------------------------------------------------------
# Objetivo bloqueado por una condicion previa y reanudado (11.6)
# ---------------------------------------------------------------------------


class _Coordenadas:
    """Gestor de coordenadas: que recursos de interfaz estan calibrados."""

    def __init__(self) -> None:
        self.calibrados: set = set()

    def has_resource(self, resource_id: str) -> bool:
        return resource_id in self.calibrados

    def can_calibrate_element(self, app: str, element: str) -> bool:
        del app, element
        return True

    def get_fallback_strategies(self, resource_id: str) -> List[Any]:
        del resource_id
        return []

    def get_resource_alternatives(self, resource_id: str) -> List[Any]:
        del resource_id
        return []


def test_un_paso_sin_su_recurso_de_interfaz_calibrado_bloquea_el_objetivo_y_luego_se_reanuda(entorno):
    coordenadas = _Coordenadas()
    planner = entorno.executor.planner
    planner.coordinate_manager = cast(Any, coordenadas)
    planner.available_nodes["bloc_de_notas_open"].ui_element = "boton_abrir"
    entorno.executor.action_registry.register_action(
        name="calibrate_application_ui", description="Calibra una aplicacion")(lambda app_name: app_name)
    objetivo = _abrir()

    bloqueado = entorno.ejecutar(objetivo)

    assert (bloqueado["success"], bloqueado["blocked"]) == (False, True)
    assert bloqueado["blocked_reason"] == "ui_resources_missing"
    assert bloqueado["missing"] == [f"{BLOC}.boton_abrir"]
    assert bloqueado["preparation"] == [{"action": "calibrate_application_ui", "parameters": {"app_name": BLOC}}]
    assert entorno.llamadas == []  # no se ha ejecutado nada
    assert objetivo.status == "blocked"
    assert (objetivo.metadata or {})["blocked"]["missing"] == [f"{BLOC}.boton_abrir"]

    coordenadas.calibrados.add(f"{BLOC}.boton_abrir")
    reanudado = entorno.ejecutar(objetivo)

    assert reanudado["success"] is True
    assert entorno.llamadas == [("open_application", BLOC)]
    assert objetivo.status == "completed"
    assert "blocked" not in (objetivo.metadata or {})


def test_sin_plan_por_una_precondicion_que_falta_el_objetivo_queda_bloqueado_y_dice_cual(entorno):
    entorno.executor.planner.available_nodes["bloc_de_notas_open"].preconditions.append("licencia_aceptada")
    objetivo = _abrir()

    bloqueado = entorno.ejecutar(objetivo)

    assert bloqueado["blocked"] is True
    assert bloqueado["blocked_reason"] == "preconditions_unmet"
    assert bloqueado["missing"] == ["licencia_aceptada"]
    assert bloqueado["preparation"] == []
    assert entorno.llamadas == []
    assert objetivo.status == "blocked"

    entorno.executor.update_state({"licencia_aceptada": True})
    reanudado = entorno.ejecutar(objetivo)

    assert reanudado["success"] is True
    assert entorno.llamadas == [("open_application", BLOC)]
    assert objetivo.status == "completed"


def test_un_objetivo_que_falla_al_ejecutar_queda_fallido_y_no_bloqueado(entorno):
    entorno.fallo = RuntimeError("no se pudo abrir")
    objetivo = _abrir()

    resultado = entorno.ejecutar(objetivo)

    assert resultado["success"] is False
    assert "blocked" not in resultado
    assert objetivo.status == "failed"


# ---------------------------------------------------------------------------
# Calibracion insertada en el plan cuando hace falta (12.7)
# ---------------------------------------------------------------------------


def _con_calibracion_pendiente(entorno: _Entorno, calibrar: Any) -> _Coordenadas:
    """Deja el Bloc de notas con un paso que necesita un recurso sin calibrar y una accion de calibrar."""
    coordenadas = _Coordenadas()
    planner = entorno.executor.planner
    planner.coordinate_manager = cast(Any, coordenadas)
    planner.available_nodes["bloc_de_notas_open"].ui_element = "boton_abrir"
    catalogo = planner.application_integrator.application_manager
    catalogo.get_calibration_status = lambda app_name: {
        "application": app_name, "registered": True,
        "calibration_required": f"{app_name}.boton_abrir" not in coordenadas.calibrados,
    }
    entorno.executor.action_registry.register_action(
        name="calibrate_application_ui", description="Calibra una aplicacion")(calibrar)
    return coordenadas


def test_si_falta_la_calibracion_el_plan_calibra_antes_del_paso_que_la_necesita(entorno):
    calibradas: List[str] = []

    def calibrar(app_name: str) -> str:
        calibradas.append(app_name)
        coordenadas.calibrados.add(f"{app_name}.boton_abrir")
        return "calibrada"

    coordenadas = _con_calibracion_pendiente(entorno, calibrar)

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is True
    assert [paso["id"] for paso in resultado["plan"]] == ["calibrate_bloc_de_notas", "bloc_de_notas_open"]
    assert calibradas == [BLOC]
    assert entorno.llamadas == [("open_application", BLOC)]


def test_si_la_calibracion_falla_el_paso_que_dependia_de_ella_no_se_ejecuta(entorno):
    def calibrar(app_name: str) -> str:
        raise RuntimeError(f"no se pudo calibrar {app_name}")

    _con_calibracion_pendiente(entorno, calibrar)

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is False
    assert "calibrate_bloc_de_notas" in resultado["error"]
    assert entorno.llamadas == []


def test_con_la_aplicacion_ya_calibrada_el_plan_no_calibra(entorno):
    calibradas: List[str] = []

    def calibrar(app_name: str) -> str:
        calibradas.append(app_name)
        return "calibrada"

    coordenadas = _con_calibracion_pendiente(entorno, calibrar)
    coordenadas.calibrados.add(f"{BLOC}.boton_abrir")

    resultado = entorno.ejecutar(_abrir())

    assert resultado["success"] is True
    assert [paso["id"] for paso in resultado["plan"]] == ["bloc_de_notas_open"]
    assert calibradas == []
