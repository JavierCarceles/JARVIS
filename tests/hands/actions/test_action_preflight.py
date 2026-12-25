# -*- coding: ascii -*-
"""
Preflight antes de despachar una accion registrada (11.7).

``ActionRegistry`` real con acciones de prueba que anotan si se las llama, y
un escritorio simulado que declara el estado del permiso de entrada. La puerta
se consulta antes que la funcion: un rechazo impide la llamada y viaja como
error estructurado; aprobada, la accion se ejecuta una sola vez. La puerta de
produccion (``preflight_action``) bloquea teclado y raton sin permiso del
sistema y cualquier accion sobre una herramienta administrativa. No se pulsa
ninguna tecla ni se toca ninguna aplicacion real.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

import src.desktop.platform_contract as contrato
from src.core.operation_errors import ErrorCode, OperationError, OperationFailed, OperationStage
from src.desktop.platform_contract import (
    Capability,
    CapabilityReport,
    CapabilityStatus,
    DesktopPlatformAdapter,
    set_desktop_platform,
)
from src.hands.actions.action_preflight import preflight_action
from src.hands.actions.action_registry import ActionRegistry, ActionType
from src.tools.executor import UnifiedExecutor

INSTRUCCIONES = "Activa JARVIS en Privacidad y seguridad > Accesibilidad"


class _Escritorio(DesktopPlatformAdapter):
    """Escritorio que solo declara el estado del control de teclado y raton."""

    def __init__(self, estado: CapabilityStatus) -> None:
        self.estado = estado
        self.consultas = 0

    def capabilities(self) -> Dict[Capability, CapabilityReport]:
        self.consultas += 1
        return {Capability.INPUT_CONTROL: CapabilityReport(
            Capability.INPUT_CONTROL, self.estado, "simulado", INSTRUCCIONES)}


@pytest.fixture
def escritorio():
    """Pone un escritorio con el estado pedido y deja despues el adaptador que hubiera."""
    previo = contrato._ADAPTER
    creados: List[_Escritorio] = []

    def poner(estado: CapabilityStatus) -> _Escritorio:
        creados.append(_Escritorio(estado))
        set_desktop_platform(creados[-1])
        return creados[-1]

    yield poner
    set_desktop_platform(previo)


@pytest.fixture
def registro() -> Any:
    """Registro con una accion de teclado y dos de aplicacion que anotan cada llamada."""
    registro = ActionRegistry()
    llamadas: List[Any] = []

    def teclear(text: str) -> str:
        llamadas.append(("teclear", text))
        return "tecleado"

    def cerrar(app_name: str) -> str:
        llamadas.append(("cerrar", app_name))
        return "cerrada"

    registro.register_action(name="teclear", description="Teclea", action_type=ActionType.INTERACTION)(teclear)
    registro.register_action(name="cerrar", description="Cierra una aplicacion")(cerrar)
    registro.llamadas = llamadas  # type: ignore[attr-defined]
    return registro


# ---------------------------------------------------------------------------
# La puerta del registro
# ---------------------------------------------------------------------------


def test_sin_puerta_el_registro_despacha_como_siempre(registro):
    assert registro.execute_action("teclear", {"text": "hola"}) == "tecleado"
    assert registro.llamadas == [("teclear", "hola")]


def test_la_puerta_se_consulta_antes_que_la_funcion_y_aprobada_se_ejecuta_una_vez(registro):
    vistas: List[Any] = []

    def puerta(info: Any, parametros: Dict[str, Any]) -> None:
        # Lo que ya se habia ejecutado cuando se consulto la puerta.
        vistas.append((info.name, dict(parametros), list(registro.llamadas)))

    registro.set_preflight_gate(puerta)

    assert registro.execute_action("teclear", {"text": "hola"}) == "tecleado"
    assert vistas == [("teclear", {"text": "hola"}, [])]
    assert registro.llamadas == [("teclear", "hola")]


def test_un_rechazo_impide_la_llamada_y_viaja_como_error_estructurado(registro):
    motivo = OperationError(OperationStage.PREFLIGHT, ErrorCode.PREFLIGHT_BLOCKED, "No se puede ahora")
    registro.set_preflight_gate(lambda info, parametros: motivo)

    with pytest.raises(OperationFailed) as lanzado:
        registro.execute_action("teclear", {"text": "hola"})

    assert registro.llamadas == []
    assert lanzado.value.operation_error is motivo
    assert registro.get_optimization_stats()["total_errors"] == 1


def test_una_puerta_que_falla_no_decide_y_quitarla_vuelve_a_despachar(registro):
    def rota(info: Any, parametros: Dict[str, Any]) -> None:
        del info, parametros
        raise RuntimeError("puerta rota")

    registro.set_preflight_gate(rota)
    assert registro.execute_action("teclear", {"text": "uno"}) == "tecleado"

    registro.set_preflight_gate(None)
    assert registro.execute_action("teclear", {"text": "dos"}) == "tecleado"
    assert registro.llamadas == [("teclear", "uno"), ("teclear", "dos")]


# ---------------------------------------------------------------------------
# La puerta de produccion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("estado, codigo", [
    (CapabilityStatus.SIN_PERMISO, ErrorCode.PERMISSION_DENIED),
    (CapabilityStatus.NO_SOPORTADO, ErrorCode.NOT_SUPPORTED),
])
def test_teclado_y_raton_no_se_despachan_si_el_sistema_no_deja_controlarlos(registro, escritorio, estado, codigo):
    escritorio(estado)
    registro.set_preflight_gate(preflight_action)

    with pytest.raises(OperationFailed) as lanzado:
        registro.execute_action("teclear", {"text": "hola"})

    error = lanzado.value.operation_error
    assert registro.llamadas == []
    assert (error.stage, error.code) == (OperationStage.PERMISSION, codigo)
    assert error.instructions == INSTRUCCIONES
    assert INSTRUCCIONES in str(lanzado.value)  # el usuario oye que tiene que hacer


@pytest.mark.parametrize("estado", [CapabilityStatus.DISPONIBLE, CapabilityStatus.NO_VERIFICADO])
def test_con_permiso_o_sin_saberlo_la_accion_de_teclado_se_ejecuta(registro, escritorio, estado):
    escritorio(estado)
    registro.set_preflight_gate(preflight_action)

    assert registro.execute_action("teclear", {"text": "hola"}) == "tecleado"


def test_una_accion_que_no_es_de_entrada_no_consulta_el_permiso(registro, escritorio):
    simulado = escritorio(CapabilityStatus.SIN_PERMISO)
    registro.set_preflight_gate(preflight_action)

    assert registro.execute_action("cerrar", {"app_name": "Bloc de notas"}) == "cerrada"
    assert simulado.consultas == 0


@pytest.mark.parametrize("nombre", ["Editor del Registro", "Task Scheduler", "administrador de dispositivos"])
def test_ninguna_accion_actua_sobre_una_herramienta_administrativa(registro, escritorio, nombre):
    escritorio(CapabilityStatus.DISPONIBLE)
    registro.set_preflight_gate(preflight_action)

    with pytest.raises(OperationFailed) as lanzado:
        registro.execute_action("cerrar", {"app_name": nombre})

    error = lanzado.value.operation_error
    assert registro.llamadas == []
    assert (error.stage, error.code) == (OperationStage.PREFLIGHT, ErrorCode.PREFLIGHT_BLOCKED)
    assert error.evidence["blocked_by"] == "blocked_name"


def test_sin_nombre_de_aplicacion_la_politica_no_opina(registro):
    info = registro.get_action("cerrar")

    assert preflight_action(info, {}) is None
    assert preflight_action(info, {"app_name": ""}) is None
    assert preflight_action(info, {"app_name": 7}) is None


# ---------------------------------------------------------------------------
# Flujo de main.py
# ---------------------------------------------------------------------------


def test_main_dice_el_motivo_y_las_instrucciones_sin_ejecutar_la_accion(registro, escritorio):
    escritorio(CapabilityStatus.SIN_PERMISO)
    registro.set_preflight_gate(preflight_action)
    ejecutor = UnifiedExecutor()
    ejecutor.registry = registro

    respuesta = ejecutor.process_and_execute("[CMD: teclear('hola')]")

    assert registro.llamadas == []
    assert respuesta.startswith("Error en la ejecuci")
    assert INSTRUCCIONES in respuesta
    assert ejecutor.state == {}
