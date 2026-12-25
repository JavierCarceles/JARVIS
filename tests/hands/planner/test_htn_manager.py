# -*- coding: ascii -*-
"""
HTNManager de extremo a extremo con el TaskExecutor real (FASE 4: 4.3, 4.4, 4.7).

Un Goal se descompone, sus hojas se ejecutan por el ``ActionRegistry`` y el
resultado vuelve al Goal y al estado. El registro de acciones se sustituye por
uno con acciones de prueba (``ActionInfo`` reales con una funcion que anota lo
que recibe); la descomposicion, la validacion de hojas, las dependencias, la
cancelacion y la propagacion de resultados son las de produccion.

Cubre: abrir una aplicacion como una sola hoja con accion real, fallo de la
accion con su error estructurado, Goal sin metodo, precondiciones no cumplidas,
destino que no es texto, descomposicion iterativa, cancelacion a mitad y que el
objetivo siguiente no la herede.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.hands.actions.action_registry import ActionInfo, ActionType
from src.hands.planner.htn_manager import HTNDecompositionRule, HTNManager, TaskDecompositionStrategy
from src.hands.planner.node import Task, TaskStatus, build_goal
from src.hands.planner.task_executor import TaskExecutor

ESTADO = {"applications_known": True}
PARAMETRO_APP = {"app_name": {"type": "str", "required": True}}


def _accion(nombre: str, funcion: Any, parametros: Optional[Dict[str, Any]] = None,
            efectos: Optional[List[str]] = None) -> ActionInfo:
    return ActionInfo(
        name=nombre, description=nombre, action_type=ActionType.APPLICATION, function=funcion,
        parameters=parametros or {}, module="prueba", category="prueba", tags=[],
        confidence_threshold=0.5, preconditions=[], effects=efectos or [],
    )


class _Registro:
    """ActionRegistry con las acciones de la prueba; anota cada ejecucion."""

    def __init__(self, *acciones: ActionInfo) -> None:
        self.acciones = {accion.name: accion for accion in acciones}
        self.ejecutadas: List[Any] = []

    def get_action(self, nombre: str) -> Any:
        return self.acciones.get(nombre)

    def get_action_cost(self, nombre: str) -> float:
        return self.acciones[nombre].cost

    def can_execute(self, nombre: str, parametros: Any = None, state: Any = None) -> bool:
        return state is None or self.acciones[nombre].matches_preconditions(state)

    def execute_action(self, nombre: str, parametros: Dict[str, Any]) -> Any:
        self.ejecutadas.append((nombre, dict(parametros)))
        funcion = self.acciones[nombre].function
        assert funcion is not None
        return funcion(**parametros)


@pytest.fixture
def htn(monkeypatch):
    def montar(*acciones: ActionInfo) -> Any:
        registro = _Registro(*acciones)
        monkeypatch.setattr("src.hands.planner.task_executor.get_action_registry", lambda: registro)
        gestor = HTNManager()
        gestor._task_executor = TaskExecutor()  # propio: el global guardaria la cancelacion
        return SimpleNamespace(gestor=gestor, registro=registro, ejecutor=gestor._task_executor)

    return montar


def _abrir(funcion: Any = None) -> ActionInfo:
    return _accion("open_application", funcion or (lambda app_name: "Aplicacion %s abierta" % app_name),
                   PARAMETRO_APP, efectos=["application_open"])


def _objetivo_abrir(destino: Any = "Bloc de notas") -> Any:
    return build_goal("open_application", destino, "Abrir una aplicacion")


# ---------------------------------------------------------------------------
# Abrir una aplicacion
# ---------------------------------------------------------------------------


def test_abrir_una_aplicacion_se_descompone_en_una_hoja_con_su_accion(htn):
    objetivo = _objetivo_abrir()

    tareas = htn(_abrir()).gestor.decompose_goal(objetivo, ESTADO)

    assert [tarea.id for tarea in tareas] == [objetivo.id, objetivo.id + "_open_application"]
    hoja = tareas[1].metadata
    assert hoja["action"] == "open_application"
    assert hoja["parameters"] == {"app_name": "Bloc de notas"}
    assert hoja["timeout_seconds"] == pytest.approx(60.0)
    assert "action_unmapped" not in hoja


def test_abrir_una_aplicacion_ejecuta_la_accion_y_completa_el_objetivo(htn):
    montaje = htn(_abrir())
    objetivo = _objetivo_abrir()

    resultado = montaje.gestor.execute_goal_hierarchy(objetivo, ESTADO)

    assert resultado.status == TaskStatus.COMPLETED, resultado.error_message
    assert montaje.registro.ejecutadas == [("open_application", {"app_name": "Bloc de notas"})]
    assert resultado.new_state["application_open"] is True
    assert objetivo.metadata["status"] == "completed"


def test_si_la_accion_falla_el_objetivo_falla_con_la_hoja_y_el_error(htn):
    def no_abre(app_name: str) -> str:
        error = RuntimeError("no se pudo abrir %s" % app_name)
        setattr(error, "operation_error", SimpleNamespace(to_dict=lambda: {"code": "launch_failed"}))
        raise error

    montaje = htn(_abrir(no_abre))
    objetivo = _objetivo_abrir()

    resultado = montaje.gestor.execute_goal_hierarchy(objetivo, ESTADO)

    assert resultado.status == TaskStatus.FAILED
    assert resultado.result["failed_task_id"] == objetivo.id + "_open_application"
    assert resultado.result["operation_error"] == {"code": "launch_failed"}
    assert "application_open" not in resultado.new_state
    assert objetivo.metadata["status"] == "failed"
    assert objetivo.metadata["last_result"]["failed_task_id"] == objetivo.id + "_open_application"


def test_un_destino_que_no_es_texto_no_se_delega_por_el_id_de_la_tarea(htn):
    montaje = htn(_abrir())
    objetivo = _objetivo_abrir({"nombre": "Bloc de notas"})

    resultado = montaje.gestor.execute_goal_hierarchy(objetivo, ESTADO)

    assert resultado.status == TaskStatus.FAILED
    assert "destino de texto" in resultado.error_message
    assert montaje.registro.ejecutadas == []


def test_la_accion_real_de_abrir_no_exige_un_estado_que_nadie_escribe():
    from src.hands.actions.action_registry import get_action_registry
    from src.hands.apps import applications_core

    del applications_core  # importarlo registra open_application
    assert get_action_registry().can_execute("open_application", {"app_name": "Bloc de notas"}, state={})


# ---------------------------------------------------------------------------
# Seleccion de metodo
# ---------------------------------------------------------------------------


def test_un_tipo_sin_regla_dice_que_no_hay_metodo(htn):
    montaje = htn()
    objetivo = build_goal("bailar", "salsa", "Bailar")

    resultado = montaje.gestor.execute_goal_hierarchy(objetivo, ESTADO)

    assert resultado.status == TaskStatus.FAILED
    assert resultado.result["decomposition_failure"]["reason"] == "no_rule_for_type"
    assert objetivo.metadata["status"] == "failed"


@pytest.mark.parametrize("tipo", ["navigate", "navigate_stream"])
def test_navegar_se_descompone_en_una_hoja_con_la_accion_que_abre_la_direccion(htn, tipo):
    objetivo = build_goal(tipo, "https://example.com", "Navegar")

    tareas = htn().gestor.decompose_goal(objetivo, {"browser_available": True})

    assert [tarea.id for tarea in tareas] == [objetivo.id, objetivo.id + "_navigate_to_target"]
    hoja = tareas[1].metadata
    assert (hoja["action"], hoja["parameters"]) == ("navigate_to_url", {"url": "https://example.com"})
    assert "action_unmapped" not in hoja


def test_cerrar_una_aplicacion_se_descompone_en_una_hoja_con_su_accion(htn):
    objetivo = build_goal("close_application", "Bloc de notas", "Cerrar una aplicacion")

    tareas = htn().gestor.decompose_goal(objetivo, ESTADO)

    assert [tarea.id for tarea in tareas] == [objetivo.id, objetivo.id + "_close_application"]
    hoja = tareas[1].metadata
    assert (hoja["action"], hoja["parameters"]) == ("close_application", {"app_name": "Bloc de notas"})


def test_las_precondiciones_no_cumplidas_se_nombran(htn):
    montaje = htn()

    tareas = montaje.gestor.decompose_goal(build_goal("navigate", "https://example.com", "Navegar"), {})

    assert tareas == []
    fallo = montaje.gestor.last_decomposition_failure
    assert fallo["reason"] == "preconditions_unmet"
    assert fallo["rules_evaluated"][0]["unmet_preconditions"] == ["browser_available"]


def test_un_objetivo_al_que_le_faltan_precondiciones_queda_bloqueado_y_no_fallido(htn):
    montaje = htn()
    objetivo = build_goal("navigate", "https://example.com", "Navegar")

    resultado = montaje.gestor.execute_goal_hierarchy(objetivo, {})

    assert resultado.status == TaskStatus.FAILED
    assert resultado.result["blocked"] is True
    assert resultado.result["missing"] == ["browser_available"]
    assert objetivo.status == "blocked"
    bloqueo = objetivo.metadata["blocked"]
    assert (bloqueo["reason"], bloqueo["missing"]) == ("preconditions_unmet", ["browser_available"])
    assert "last_result" not in (objetivo.metadata or {})  # no se ha ejecutado nada


def test_al_volver_a_pedirlo_con_la_condicion_cumplida_el_objetivo_sale_del_bloqueo(htn):
    # Con la accion de navegar doblada: sin ella la hoja se delegaria en el Executor real.
    montaje = htn(_accion("navigate_to_url", lambda url: "ok", {"url": {"type": "str", "required": True}}))
    objetivo = build_goal("navigate", "https://example.com", "Navegar")
    montaje.gestor.execute_goal_hierarchy(objetivo, {})

    montaje.gestor.execute_goal_hierarchy(objetivo, {"browser_available": True})

    assert objetivo.status != "blocked"
    assert "blocked" not in (objetivo.metadata or {})


# ---------------------------------------------------------------------------
# Varias hojas: orden, descomposicion iterativa y cancelacion
# ---------------------------------------------------------------------------


def _dos_pasos(montaje: Any, estrategia: TaskDecompositionStrategy) -> Any:
    """Regla de prueba ``doble`` -> primero, segundo (cada uno con su accion)."""
    montaje.gestor.decomposition_rules = [
        HTNDecompositionRule("dos_pasos", "doble", estrategia, ["primero", "segundo"]),
    ]
    montaje.gestor.available_tasks = {
        nombre: Task(nombre, nombre, nombre, metadata={"action": nombre}) for nombre in ("primero", "segundo")
    }
    return build_goal("doble", "algo", "Dos pasos")


@pytest.mark.parametrize("estrategia", [TaskDecompositionStrategy.SEQUENTIAL, TaskDecompositionStrategy.ITERATIVE])
def test_las_hojas_se_ejecutan_en_orden(htn, estrategia):
    montaje = htn(_accion("primero", lambda: "uno"), _accion("segundo", lambda: "dos"))

    resultado = montaje.gestor.execute_goal_hierarchy(_dos_pasos(montaje, estrategia), ESTADO)

    assert resultado.status == TaskStatus.COMPLETED, resultado.error_message
    assert [nombre for nombre, _ in montaje.registro.ejecutadas] == ["primero", "segundo"]


def test_cancelar_durante_una_hoja_conserva_su_resultado_y_aborta_la_siguiente(htn):
    def primero() -> str:
        montaje.ejecutor.cancel("prueba")  # el usuario cancela mientras se ejecuta
        return "uno"

    montaje = htn(_accion("primero", primero), _accion("segundo", lambda: "dos"))
    objetivo = _dos_pasos(montaje, TaskDecompositionStrategy.SEQUENTIAL)

    resultado = montaje.gestor.execute_goal_hierarchy(objetivo, ESTADO)

    assert [nombre for nombre, _ in montaje.registro.ejecutadas] == ["primero"]
    assert resultado.status == TaskStatus.FAILED
    assert resultado.result["aborted"] is True
    assert objetivo.metadata["status"] == "aborted"


def test_el_objetivo_siguiente_no_hereda_la_cancelacion(htn):
    montaje = htn(_abrir())
    montaje.ejecutor.cancel("orden anterior")

    resultado = montaje.gestor.execute_goal_hierarchy(_objetivo_abrir(), ESTADO)

    assert resultado.status == TaskStatus.COMPLETED, resultado.error_message
    assert not montaje.ejecutor.is_cancelled


# ---------------------------------------------------------------------------
# TaskExecutor: resultado sin campo de exito, limite propio y tarea nula
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("resultado, exito", [
    ({"verified": True, "monitor": 2}, True),
    ({"monitor": 2}, True),
    ({"verified": False, "monitor": 2}, False),
    ({"error": "sin monitor"}, False),
    ({"success": False, "verified": True}, False),
    ({"status": "failed"}, False),
    ("Aplicacion abierta", True),
])
def test_un_resultado_sin_campo_de_exito_solo_falla_con_error_o_sin_verificar(resultado, exito):
    assert TaskExecutor._normalize_registered_result(resultado)["success"] is exito


@pytest.mark.parametrize("propio, esperado", [
    (60.0, 60.0), (45, 45.0), (0, 30.0), (-5, 30.0), ("60", 30.0), (True, 30.0), (float("inf"), 30.0), (None, 30.0),
])
def test_el_limite_de_la_tarea_solo_vale_si_es_un_numero_positivo(propio, esperado):
    tarea = Task("t", "t", "t", metadata={"timeout_seconds": propio})

    assert TaskExecutor()._timeout_for(tarea) == esperado


def test_una_tarea_nula_se_rechaza_sin_lanzar():
    resultado = TaskExecutor().execute_task(None, {})

    assert resultado.status == TaskStatus.FAILED
    assert resultado.task_id == "unknown"
