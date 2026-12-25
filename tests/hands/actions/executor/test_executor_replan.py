# -*- coding: ascii -*-
"""
Fallos, alternativas, cancelacion y reanudacion de un plan (9.1-9.6).

``Executor`` real con un registro de acciones propio y pasos cuya funcion es un
doble que anota la llamada: cada fallo dice de que tipo es, una alternativa ya
probada no se vuelve a proponer, el limite de replanificaciones se respeta, un
resultado dudoso (verificacion o tiempo agotado) no se reintenta por otra via,
un plan se puede cancelar y se reanuda por el paso siguiente al ultimo correcto.
Cuando no hay alternativa local, el plan nuevo del planificador (un cambio
local o un plan entero desde el estado actual) sustituye a lo que quedaba sin
repetir lo ya hecho. No se ejecuta ninguna accion real.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, cast

import pytest

from src.hands.actions.action_registry import ActionRegistry
from src.hands.actions.executor import ActionVerificationError, ExecutionStatus, Executor


class _Llamadas:
    """Dobles de accion que anotan su nombre al ejecutarse.

    Son funciones sueltas y no metodos: el plan se copia en profundidad y un
    metodo copiaria tambien este objeto.
    """

    def __init__(self) -> None:
        self.orden: List[str] = []

    def ok(self, nombre: str) -> Callable[..., Any]:
        orden = self.orden

        def accion(**_argumentos: Any) -> Dict[str, Any]:
            orden.append(nombre)
            return {"success": True}

        return accion

    def falla(self, nombre: str, error: Optional[BaseException] = None) -> Callable[..., Any]:
        orden = self.orden

        def accion(**_argumentos: Any) -> Dict[str, Any]:
            orden.append(nombre)
            raise error or RuntimeError("fallo de la accion")

        return accion

    def falla_veces(self, nombre: str, veces: int) -> Callable[..., Any]:
        orden = self.orden

        def accion(**_argumentos: Any) -> Dict[str, Any]:
            orden.append(nombre)
            if orden.count(nombre) <= veces:
                raise RuntimeError("todavia no")
            return {"success": True}

        return accion


def _paso(node_id: str, funcion: Any = None, **campos: Any) -> Dict[str, Any]:
    paso: Dict[str, Any] = {"id": node_id, "action": node_id, "parameters": {}, "preconditions": [],
                            "effects": [], "cost": 1.0, "alternatives": [], "metadata": {}}
    if funcion is not None:
        paso["metadata"]["execute_callback"] = funcion
    paso.update(campos)
    return paso


class _PlanificadorDoble:
    """Planificador que devuelve el plan que se le prepara y anota como se le llamo."""

    def __init__(self, plan: List[Any], local: bool = False, estado: str = "completed") -> None:
        self.plan = plan
        self.local = local
        self.estado = estado
        self.peticiones: List[Dict[str, Any]] = []

    def replan(self, goal: Any, current_state: Dict[str, Any], failed_plan: List[Any], failed_node_index: int) -> Any:
        self.peticiones.append({"goal": goal, "estado": dict(current_state), "indice": failed_node_index,
                                "pasos": [paso["id"] for paso in failed_plan]})
        return SimpleNamespace(status=SimpleNamespace(value=self.estado), plan=self.plan,
                               metadata={"partial_replan": self.local})


OBJETIVO = SimpleNamespace(id="objetivo", type="personalizado", target=None, metadata={})


@pytest.fixture
def llamadas() -> _Llamadas:
    return _Llamadas()


@pytest.fixture
def executor() -> Executor:
    return Executor(ActionRegistry())


# ---------------------------------------------------------------------------
# Tipo de fallo
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("paso, tipo", [
    (_paso("sin_accion"), "action"),                                   # accion no registrada
    (_paso("precondicion", preconditions=["nadie_lo_cumple"]), "precondition"),
    (_paso("devuelve_none", lambda **_argumentos: None), "action"),
    (_paso("no_verifica", lambda **_argumentos: {"success": False}), "verification"),
    (_paso("tiempo", _Llamadas().falla("tiempo", TimeoutError("tardo demasiado"))), "timeout"),
    (_paso("verificador", _Llamadas().falla("verificador", ActionVerificationError("no verificada"))), "verification"),
])
def test_cada_fallo_dice_de_que_tipo_es(executor, paso, tipo):
    resultado = executor.execute_plan([paso])

    assert resultado.status is ExecutionStatus.FAILED
    assert resultado.failure_kind == tipo
    assert resultado.failed_nodes[0]["kind"] == tipo
    assert resultado.step_results[0]["failure_kind"] == tipo
    assert resultado.step_results[0]["index"] == 0
    assert "failure_kind" not in resultado.to_dict()


def test_el_resultado_de_cada_paso_queda_en_orden_y_el_fallo_tras_un_paso_es_parcial(executor, llamadas):
    plan = [_paso("uno", llamadas.ok("uno")), _paso("dos", llamadas.falla("dos")), _paso("tres", llamadas.ok("tres"))]

    resultado = executor.execute_plan(plan)

    assert llamadas.orden == ["uno", "dos"]
    assert [(paso["index"], paso["status"]) for paso in resultado.step_results] == [(0, "success"), (1, "failed")]
    assert resultado.partial_success is True
    assert resultado.successful_nodes == ["uno"]


def test_un_plan_correcto_no_es_un_exito_parcial(executor, llamadas):
    resultado = executor.execute_plan([_paso("uno", llamadas.ok("uno"))])

    assert resultado.status is ExecutionStatus.SUCCESS
    assert resultado.partial_success is False
    assert resultado.failure_kind is None


# ---------------------------------------------------------------------------
# Reintentos seguros
# ---------------------------------------------------------------------------


def test_un_paso_seguro_se_reintenta_hasta_que_funciona(executor, llamadas, monkeypatch):
    monkeypatch.setattr("src.hands.actions.executor.time.sleep", lambda _segundos: None)
    paso = _paso("seguro", llamadas.falla_veces("seguro", 2), retry_safe=True)

    resultado = executor.execute_plan([paso], max_retries=3)

    assert resultado.status is ExecutionStatus.SUCCESS
    assert llamadas.orden == ["seguro", "seguro", "seguro"]
    assert resultado.step_results[0]["retries"] == 2


@pytest.mark.parametrize("seguro, error", [
    (False, RuntimeError("fallo")),                 # el paso no se declara seguro
    (True, TimeoutError("tardo demasiado")),        # seguro, pero el resultado quedo en duda
])
def test_no_se_reintenta_un_paso_no_seguro_ni_un_tiempo_agotado(executor, llamadas, monkeypatch, seguro, error):
    monkeypatch.setattr("src.hands.actions.executor.time.sleep", lambda _segundos: None)
    paso = _paso("una_vez", llamadas.falla("una_vez", error), retry_safe=seguro)

    resultado = executor.execute_plan([paso], max_retries=3)

    assert resultado.status is ExecutionStatus.FAILED
    assert llamadas.orden == ["una_vez"]


# ---------------------------------------------------------------------------
# Alternativas y replanificacion
# ---------------------------------------------------------------------------


def test_si_la_primera_alternativa_falla_se_prueba_la_segunda(executor, llamadas):
    plan = [_paso("original", llamadas.falla("original"), alternatives=[
        _paso("x", llamadas.falla("x")), _paso("y", llamadas.ok("y")),
    ])]

    resultado = executor.execute_plan_with_replan(plan, max_replan_attempts=2)

    assert resultado["success"] is True
    assert llamadas.orden == ["original", "x", "y"]
    assert resultado["alternatives_used"] == ["y"]
    assert resultado["replan_attempts"] == 2
    assert resultado["stop_reason"] == "completed"
    assert [fallo["id"] for fallo in resultado["failed_nodes"]] == ["original", "x"]


def test_el_limite_de_replanificaciones_se_respeta(executor, llamadas):
    plan = [_paso("original", llamadas.falla("original"), alternatives=[
        _paso("a1", llamadas.falla("a1")), _paso("a2", llamadas.falla("a2")), _paso("a3", llamadas.ok("a3")),
    ])]

    resultado = executor.execute_plan_with_replan(plan, max_replan_attempts=1)

    assert resultado["success"] is False
    assert llamadas.orden == ["original", "a1"]
    assert resultado["stop_reason"] == "replan_limit"
    assert resultado["replan_attempts"] == 1


def test_una_accion_ya_probada_no_se_vuelve_a_proponer(llamadas):
    # Dos acciones registradas con la misma capacidad que fallan: antes se
    # alternaba entre una y otra hasta agotar el limite.
    registro = ActionRegistry()
    for nombre in ("focus_address_bar", "click_address_bar"):
        registro.register_action(name=nombre, description=nombre, capability="focus_element")(llamadas.falla(nombre))
    executor = Executor(registro)

    resultado = executor.execute_plan_with_replan([_paso("focus_address_bar")], max_replan_attempts=5)

    assert resultado["success"] is False
    assert llamadas.orden == ["focus_address_bar", "click_address_bar"]
    assert resultado["stop_reason"] == "no_alternative"
    assert resultado["replan_attempts"] == 1


def test_un_plan_con_un_paso_sustituido_ejecuta_cada_paso_una_sola_vez(executor, llamadas):
    plan = [
        _paso("uno", llamadas.ok("uno")),
        _paso("dos", llamadas.falla("dos"), alternatives=[_paso("dos_bis", llamadas.ok("dos_bis"))]),
        _paso("tres", llamadas.ok("tres")),
    ]

    resultado = executor.execute_plan_with_replan(plan)

    assert resultado["success"] is True
    assert llamadas.orden == ["uno", "dos", "dos_bis", "tres"]
    assert resultado["successful_nodes"] == ["uno", "dos_bis", "tres"]
    assert resultado["alternatives_used"] == ["dos_bis"]
    assert [paso["id"] for paso in plan] == ["uno", "dos", "tres"]  # el plan de entrada no se toca


@pytest.mark.parametrize("coste", [None, "2", float("nan"), "caro"])
def test_un_coste_ausente_o_no_numerico_no_rompe_la_replanificacion(executor, llamadas, coste):
    resultado = executor.execute_plan_with_replan([_paso("uno", llamadas.falla("uno"), cost=coste)])

    assert resultado["success"] is False
    assert resultado["stop_reason"] == "no_alternative"


@pytest.mark.parametrize("ejecutar", ["execute_plan", "execute_plan_with_replan"])
def test_un_resultado_dudoso_no_se_intenta_por_otra_via(executor, llamadas, ejecutar):
    # La accion se ejecuto pero no se pudo verificar: pudo tener efecto.
    paso = _paso("dudoso", llamadas.ok("dudoso"), alternatives=[_paso("otra", llamadas.ok("otra"))])
    paso["metadata"]["success_checker"] = lambda _resultado: False

    resultado = getattr(executor, ejecutar)([paso])

    assert llamadas.orden == ["dudoso"]
    if ejecutar == "execute_plan":
        assert (resultado.status, resultado.failure_kind) == (ExecutionStatus.FAILED, "verification")
    else:
        assert (resultado["success"], resultado["stop_reason"]) == (False, "not_replannable")
        assert resultado["failed_nodes"][0]["kind"] == "verification"


def test_los_efectos_que_cuentan_son_los_de_la_alternativa_ejecutada(executor, llamadas):
    paso = _paso("original", llamadas.falla("original"), application="Chrome", effects=["chrome_open"], alternatives=[
        _paso("otra", llamadas.ok("otra"), effects=["chrome_closed"]),
    ])

    resultado = executor.execute_plan([paso])

    assert resultado.status is ExecutionStatus.SUCCESS
    assert executor.current_state.application_states["Chrome"]["open"] is False


# ---------------------------------------------------------------------------
# Plan nuevo del planificador
# ---------------------------------------------------------------------------


def test_un_paso_confirmado_deja_sus_efectos_como_hechos_y_uno_fallido_no(executor, llamadas):
    plan = [
        _paso("uno", llamadas.ok("uno"), effects=["menu_abierto", {"key": "pagina", "value": 3}]),
        _paso("dos", llamadas.falla("dos"), effects=["texto_escrito"]),
    ]

    executor.execute_plan(plan)

    estado = executor._get_state_for_planning()
    assert estado["menu_abierto"] is True
    assert estado["pagina"] == 3
    assert "texto_escrito" not in estado


def test_el_plan_entero_del_planificador_sustituye_a_lo_que_quedaba(executor, llamadas):
    plan = [
        _paso("uno", llamadas.ok("uno"), effects=["uno_hecho"]),
        _paso("dos", llamadas.falla("dos")),
        _paso("tres", llamadas.ok("tres")),
    ]
    planificador = _PlanificadorDoble([_paso("nuevo", llamadas.ok("nuevo")), _paso("cuatro", llamadas.ok("cuatro"))])
    executor.planner = cast(Any, planificador)

    resultado = executor.execute_plan_with_replan(plan, goal=cast(Any, OBJETIVO))

    assert resultado["success"] is True
    # Lo hecho no se repite y lo que quedaba del plan viejo ("tres") no se ejecuta.
    assert llamadas.orden == ["uno", "dos", "nuevo", "cuatro"]
    assert resultado["successful_nodes"] == ["uno", "nuevo", "cuatro"]
    assert resultado["alternatives_used"] == ["nuevo"]
    assert (resultado["replan_attempts"], resultado["total_nodes"]) == (1, 3)
    peticion = planificador.peticiones[0]
    assert (peticion["goal"], peticion["indice"], peticion["pasos"]) == (OBJETIVO, 1, ["uno", "dos", "tres"])
    assert peticion["estado"]["uno_hecho"] is True  # el planificador parte de lo ya confirmado


def test_el_cambio_local_del_planificador_conserva_lo_que_quedaba(executor, llamadas):
    plan = [_paso("uno", llamadas.ok("uno")), _paso("dos", llamadas.falla("dos")), _paso("tres", llamadas.ok("tres"))]
    cambiado = [_paso("uno", llamadas.ok("uno")), _paso("dos_bis", llamadas.ok("dos_bis")), _paso("tres", llamadas.ok("tres"))]
    executor.planner = cast(Any, _PlanificadorDoble(cambiado, local=True))

    resultado = executor.execute_plan_with_replan(plan, goal=cast(Any, OBJETIVO))

    assert resultado["success"] is True
    assert llamadas.orden == ["uno", "dos", "dos_bis", "tres"]
    assert resultado["alternatives_used"] == ["dos_bis"]


@pytest.mark.parametrize("propuesta, estado", [
    ([_paso("dos")], "completed"),            # empieza por la accion que acaba de fallar
    ([_paso("otro")], "failed"),              # el planificador no encontro plan
    ([], "completed"),                        # plan vacio
    (["no es un paso"], "completed"),         # paso con formato no valido
])
def test_una_propuesta_del_planificador_que_no_vale_no_se_ejecuta(executor, llamadas, propuesta, estado):
    plan = [_paso("uno", llamadas.ok("uno")), _paso("dos", llamadas.falla("dos"))]
    executor.planner = cast(Any, _PlanificadorDoble(propuesta, estado=estado))

    resultado = executor.execute_plan_with_replan(plan, goal=cast(Any, OBJETIVO))

    assert (resultado["success"], resultado["stop_reason"]) == (False, "no_alternative")
    assert llamadas.orden == ["uno", "dos"]
    assert resultado["replan_attempts"] == 0


def test_sin_objetivo_no_se_consulta_al_planificador(executor, llamadas):
    planificador = _PlanificadorDoble([_paso("nuevo", llamadas.ok("nuevo"))])
    executor.planner = cast(Any, planificador)

    resultado = executor.execute_plan_with_replan([_paso("uno", llamadas.falla("uno"))])

    assert resultado["stop_reason"] == "no_alternative"
    assert planificador.peticiones == []


# ---------------------------------------------------------------------------
# Cancelacion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ejecutar", ["execute_plan", "execute_plan_with_replan"])
def test_un_plan_cancelado_antes_de_empezar_no_ejecuta_nada_y_el_siguiente_no_lo_hereda(executor, llamadas, ejecutar):
    plan = [_paso("uno", llamadas.ok("uno"))]
    executor.cancel()
    assert executor.is_cancelled is True

    cancelado = getattr(executor, ejecutar)(plan)
    siguiente = getattr(executor, ejecutar)(plan)

    assert llamadas.orden == ["uno"]  # solo el segundo plan
    assert executor.is_cancelled is False
    if ejecutar == "execute_plan":
        assert (cancelado.status, cancelado.failure_kind) == (ExecutionStatus.FAILED, "cancelled")
        assert cancelado.result == {"cancelled": True}
        assert siguiente.status is ExecutionStatus.SUCCESS
    else:
        assert (cancelado["success"], cancelado["stop_reason"]) == (False, "cancelled")
        assert siguiente["success"] is True


@pytest.mark.parametrize("ejecutar", ["execute_plan", "execute_plan_with_replan"])
def test_cancelar_durante_un_paso_deja_terminar_ese_paso_y_no_ejecuta_el_siguiente(executor, llamadas, ejecutar):
    def cancela(**_argumentos: Any) -> Dict[str, Any]:
        llamadas.orden.append("uno")
        executor.cancel()
        return {"success": True}

    plan = [_paso("uno", cancela), _paso("dos", llamadas.ok("dos"))]

    resultado = getattr(executor, ejecutar)(plan)

    assert llamadas.orden == ["uno"]
    completados = resultado.successful_nodes if ejecutar == "execute_plan" else resultado["successful_nodes"]
    assert completados == ["uno"]
    assert executor.is_cancelled is False


def test_clear_cancellation_retira_la_peticion(executor, llamadas):
    executor.cancel()
    executor.clear_cancellation()

    assert executor.execute_plan([_paso("uno", llamadas.ok("uno"))]).status is ExecutionStatus.SUCCESS


# ---------------------------------------------------------------------------
# Punto de reanudacion
# ---------------------------------------------------------------------------


def test_el_plan_se_reanuda_por_el_paso_siguiente_al_ultimo_correcto(executor, llamadas):
    plan = [_paso("uno", llamadas.ok("uno")), _paso("dos", llamadas.falla_veces("dos", 1)), _paso("tres", llamadas.ok("tres"))]
    primero = executor.execute_plan_with_replan(plan, max_replan_attempts=0, plan_id="plan_a")
    assert (primero["success"], primero["stop_reason"]) == (False, "replan_limit")

    indice = executor.checkpoint_index(plan, "plan_a")
    segundo = executor.execute_plan_with_replan(plan, max_replan_attempts=0, plan_id="plan_a", start_index=indice)

    assert indice == 1
    assert segundo["success"] is True
    assert llamadas.orden == ["uno", "dos", "dos", "tres"]  # "uno" no se repite
    assert segundo["successful_nodes"] == ["dos", "tres"]
    assert executor.checkpoint_index(plan, "plan_a") == 3


def test_un_fallo_no_mueve_el_punto_de_reanudacion(executor, llamadas):
    plan = [_paso("uno", llamadas.ok("uno")), _paso("dos", llamadas.falla("dos"))]

    executor.execute_plan(plan, plan_id="plan_b")

    guardado = executor.memory_manager.get_world_state().system_info["last_execution"]
    assert (guardado["node_id"], guardado["plan_id"], guardado["step_index"]) == ("uno", "plan_b", 0)
    assert executor.checkpoint_index(plan, "plan_b") == 1


@pytest.mark.parametrize("plan_id, plan", [
    ("otro_plan", [_paso("uno"), _paso("dos")]),              # no es el plan guardado
    ("plan_c", [_paso("distinto"), _paso("dos")]),            # el paso de esa posicion es otro
    ("plan_c", []),                                           # el plan ya no tiene ese paso
])
def test_sin_un_punto_fiable_se_empieza_de_nuevo(executor, llamadas, plan_id, plan):
    executor.execute_plan([_paso("uno", llamadas.ok("uno"))], plan_id="plan_c")

    assert executor.checkpoint_index(plan, plan_id) == 0


def test_sin_nada_guardado_se_empieza_de_nuevo(executor):
    assert executor.checkpoint_index([_paso("uno")], "plan_d") == 0
