# -*- coding: ascii -*-
"""
Resultado comun de una accion: el mismo veredicto en los tres ejecutores (14.7.1-14.7.3).

``normalize_action_result`` decide si lo que devuelve una accion es un exito.
Lo usan ``Executor`` (planes), ``TaskExecutor`` (HTN) y ``UnifiedExecutor``
(flujo de voz): antes cada uno tenia su criterio y el de voz daba por bueno un
``False`` o un diccionario con error, anotaba sus efectos y lo decia tal cual.
Las acciones son dobles: no se abre ni se pulsa nada.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

from src.hands.actions.action_registry import ActionRegistry, normalize_action_result
from src.hands.actions.executor import Executor
from src.hands.planner.task_executor import TaskExecutor
from src.tools.executor import UnifiedExecutor

EXITOS: List[Any] = [
    "Aplicacion abierta",
    True,
    {},
    {"monitor": 2},
    {"success": True},
    {"success": 1},
    {"success": "ok"},
    {"status": "completed"},
    {"verified": True, "monitor": 2},
    SimpleNamespace(status="success"),
    SimpleNamespace(dato=1),
    0,
    [],
]

FALLOS: List[Any] = [
    None,
    False,
    {"error": "sin ventana"},
    {"error_message": "sin ventana"},
    {"success": False},
    {"success": 0},
    {"success": "no"},
    {"success": True, "error": "a medias"},
    {"status": "failed"},
    {"verified": False, "monitor": 2},
    SimpleNamespace(status="failed"),
    SimpleNamespace(success=False),
]


# ---------------------------------------------------------------------------
# El veredicto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("resultado", EXITOS)
def test_lo_que_no_dice_que_ha_fallado_es_un_exito(resultado):
    comun = normalize_action_result(resultado)

    assert (comun["success"], comun["error"]) == (True, None)
    assert comun["data"] is resultado


@pytest.mark.parametrize("resultado", FALLOS)
def test_un_fallo_trae_su_motivo(resultado):
    comun = normalize_action_result(resultado)

    assert comun["success"] is False
    assert isinstance(comun["error"], str) and comun["error"]


def test_el_motivo_es_el_error_que_da_la_accion():
    assert normalize_action_result({"error": "sin ventana"})["error"] == "sin ventana"
    assert normalize_action_result({"status": "failed"})["error"] == "Estado final: failed"


@pytest.mark.parametrize("resultado, mensaje", [
    ("He abierto Chrome", "He abierto Chrome"),
    ({"success": True, "message": "Hecho"}, "Hecho"),
    ({"success": True, "message": 7}, ""),
    (True, ""),
])
def test_el_mensaje_es_el_texto_para_el_usuario(resultado, mensaje):
    assert normalize_action_result(resultado)["message"] == mensaje


# ---------------------------------------------------------------------------
# Los tres ejecutores dicen lo mismo
# ---------------------------------------------------------------------------


def _unificado(resultado: Any, **campos: Any) -> UnifiedExecutor:
    """Fachada del flujo de voz con una sola accion ``probar`` que devuelve ``resultado``."""
    registro = ActionRegistry()
    registro.register_action(name="probar", description="Accion de prueba", **campos)(lambda: resultado)
    fachada = UnifiedExecutor()
    fachada.registry = registro
    return fachada


@pytest.fixture(scope="module")
def de_planes() -> Executor:
    """Ejecutor de planes con un registro vacio: solo se usa su veredicto."""
    return Executor(ActionRegistry())


def _veredictos(de_planes: Executor, resultado: Any) -> List[Any]:
    """Veredicto comun, del ejecutor de planes, del de tareas HTN y del flujo de voz."""
    fachada = _unificado(resultado)
    fachada.process_and_execute("[CMD: probar()]")
    return [
        normalize_action_result(resultado)["success"],
        de_planes._verify_node_success({"id": "paso"}, resultado),
        TaskExecutor._normalize_registered_result(resultado)["success"],
        (fachada.last_outcome or {}).get("success"),
    ]


@pytest.mark.parametrize("resultado", EXITOS)
def test_un_exito_lo_es_para_los_tres_ejecutores(de_planes, resultado):
    assert _veredictos(de_planes, resultado) == [True, True, True, True]


@pytest.mark.parametrize("resultado", FALLOS)
def test_un_fallo_lo_es_para_los_tres_ejecutores(de_planes, resultado):
    assert _veredictos(de_planes, resultado) == [False, False, False, False]


# ---------------------------------------------------------------------------
# Flujo de voz
# ---------------------------------------------------------------------------


def test_un_resultado_falso_se_dice_como_error_y_no_deja_efectos():
    fachada = _unificado(False, effects=["luz_encendida"])

    dicho = fachada.process_and_execute("Voy. [CMD: probar()]")

    assert dicho == "Error en la ejecuci\u00f3n: La acci\u00f3n devolvi\u00f3 falso"
    assert fachada.state == {}
    assert fachada.last_outcome == {"command": "probar", "success": False, "result": False}
    assert fachada.get_command_history()[-1]["success"] is False


def test_un_diccionario_con_error_dice_su_motivo_y_no_el_diccionario():
    fachada = _unificado({"error": "no hay ventana", "monitor": 2}, effects=["hecho"])

    assert fachada.process_and_execute("[CMD: probar()]") == "Error en la ejecuci\u00f3n: no hay ventana"
    assert fachada.state == {}


@pytest.mark.parametrize("respuesta, dicho", [
    ("Listo, copiado. [CMD: probar()]", "Listo, copiado."),
    ("[CMD: probar()]", ""),
])
def test_un_exito_sin_texto_no_dice_true_y_deja_sus_efectos(respuesta, dicho):
    fachada = _unificado(True, effects=["luz_encendida"])

    assert fachada.process_and_execute(respuesta) == dicho
    assert fachada.state == {"luz_encendida": True}
    assert (fachada.last_outcome or {}).get("success") is True


def test_sin_comando_no_hay_resultado_de_comando():
    fachada = _unificado("hecho")
    fachada.process_and_execute("[CMD: probar()]")

    assert fachada.process_and_execute("Solo conversacion") == "Solo conversacion"
    assert fachada.last_outcome is None


def test_un_comando_que_no_existe_no_cuenta_como_ejecutado():
    fachada = _unificado("hecho")

    dicho = fachada.process_and_execute("[CMD: no_existe()]")

    assert dicho.startswith("Error")
    assert (fachada.last_outcome or {}).get("success") is False
