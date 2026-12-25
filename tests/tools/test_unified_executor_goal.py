# -*- coding: ascii -*-
"""
Del objetivo a lo que se dice: ``UnifiedExecutor.execute_goal`` (15.7).

``Executor`` y ``Planner`` reales con un registro de acciones propio (abrir,
cerrar, mover, maximizar y navegar son dobles que anotan la llamada), el
catalogo doble de ``tests/helpers`` y el "sistema operativo" simulado con un
diccionario. Se comprueba que cada orden se ejecuta una sola vez, que lo que
se dice corresponde a lo que paso (hecho, ya estaba, pregunta, fallo parcial,
error) y que solo se devuelve None cuando no se ha ejecutado nada. No se abre
ninguna aplicacion ni ninguna pagina real.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple, cast

import pytest

from src.brain.clarification import get_clarification_channel
from src.core.operation_errors import ErrorCode, OperationError, OperationFailed, OperationStage
from src.hands.actions import executor as executor_module
from src.hands.actions.action_registry import ActionRegistry
from src.hands.actions.executor import Executor
from src.hands.apps import applications_core
from src.hands.planner.node import Goal
from src.tools.executor import UnifiedExecutor
from tests.helpers.catalogo_planificable import (
    BLOC,
    CatalogoDeAplicaciones,
    IntegradorPlanificable,
    catalogo_de_nodos,
)

# En el catalogo, pero sin capacidades declaradas (como una aplicacion descubierta).
PAINT = "Paint"
URL = "https://www.twitch.tv/nissaxter"


class _Entorno:
    """Fachada de voz y ejecutor de planes con sus dobles."""

    def __init__(self, monkeypatch: Any) -> None:
        self.abiertas: Dict[str, bool] = {BLOC: False, PAINT: False}
        self.llamadas: List[Tuple[Any, ...]] = []
        self.fallos: Dict[str, Exception] = {}
        self.cancelar_tras_abrir = False
        registro = ActionRegistry()

        # Funciones sueltas: el registro anota la accion en la funcion, y en un
        # metodo ligado no se pueden poner atributos.
        def abrir(app_name: str) -> str:
            return self._abrir(app_name)

        def cerrar(app_name: str) -> str:
            return self._cerrar(app_name)

        def mover(app_name: str, monitor_num: int) -> Dict[str, Any]:
            return self._mover(app_name, monitor_num)

        def maximizar(app_name: str, maximize: bool = True) -> Dict[str, Any]:
            return self._maximizar(app_name, maximize)

        def navegar(url: str) -> str:
            return self._navegar(url)

        registro.register_action(name="open_application", description="Abre una aplicacion")(abrir)
        registro.register_action(name="close_application", description="Cerrar una aplicacion",
                                 tags=["aplicacion", "destructive"])(cerrar)
        registro.register_action(name="move_application_to_monitor", description="Mueve una ventana")(mover)
        registro.register_action(name="maximize_or_restore_application", description="Maximiza")(maximizar)
        registro.register_action(name="navigate_to_url", description="Navega", effects=["url_changed"])(navegar)
        self.registro = registro
        self.executor = Executor(registro)
        catalogo = CatalogoDeAplicaciones()
        catalogo.apps["paint"] = SimpleNamespace(name=PAINT)
        monkeypatch.setattr(applications_core, "is_application_open", lambda name: self.abiertas.get(name, False))
        monkeypatch.setattr(applications_core, "has_application_window", lambda name: False)
        monkeypatch.setattr(applications_core, "get_application_manager", lambda: catalogo)
        monkeypatch.setattr(executor_module, "_browser_available", lambda: True)
        monkeypatch.setattr(executor_module, "get_executor", lambda: self.executor)
        planner = self.executor.planner
        integrador = IntegradorPlanificable()
        integrador.application_manager = catalogo
        planner.application_integrator = cast(Any, integrador)
        planner.coordinate_manager = None
        planner.available_nodes = catalogo_de_nodos()
        fachada = UnifiedExecutor.__new__(UnifiedExecutor)  # sin el registro global
        fachada.registry = registro
        fachada.command_history = []
        fachada.state = {}
        fachada.last_outcome = None
        self.fachada = fachada

    def _accion(self, *llamada: Any) -> None:
        self.llamadas.append(llamada)
        fallo = self.fallos.get(llamada[0])
        if fallo is not None:
            raise fallo

    def _abrir(self, app_name: str) -> str:
        self._accion("open_application", app_name)
        self.abiertas[app_name] = True
        if self.cancelar_tras_abrir:
            self.executor.cancel()
        return f"He abierto {app_name}"

    def _cerrar(self, app_name: str) -> str:
        self._accion("close_application", app_name)
        self.abiertas[app_name] = False
        return f"He cerrado {app_name}"

    def _mover(self, app_name: str, monitor_num: int) -> Dict[str, Any]:
        self._accion("move_application_to_monitor", app_name, monitor_num)
        return {"success": True, "message": f"{app_name} en la pantalla {monitor_num}"}

    def _maximizar(self, app_name: str, maximize: bool = True) -> Dict[str, Any]:
        self._accion("maximize_or_restore_application", app_name, maximize)
        return {"success": True, "message": f"{app_name} maximizada"}

    def _navegar(self, url: str) -> str:
        self._accion("navigate_to_url", url)
        return f"Abriendo {url}"

    def decir(self, objetivo: Goal) -> Optional[str]:
        return self.fachada.execute_goal(objetivo)


@pytest.fixture
def entorno(monkeypatch) -> _Entorno:
    return _Entorno(monkeypatch)


@pytest.fixture(autouse=True)
def canal():
    """El canal de produccion es unico: ningun test deja una solicitud pendiente."""
    get_clarification_channel().cancel_pending("inicio de test")
    yield get_clarification_channel()
    get_clarification_channel().cancel_pending("fin de test")


def _abrir(app: str = BLOC, restricciones: Any = ()) -> Goal:
    return Goal(id="abrir", type="open_application", target=app, description=f"Abrir {app}",
                constraints=list(restricciones))


def _cerrar(app: str = BLOC) -> Goal:
    return Goal(id="cerrar", type="close_application", target=app, description=f"Cerrar {app}")


def _navegar(url: str = URL) -> Goal:
    return Goal(id="navegar", type="navigate_stream", target=url, description="Abrir stream de Nissaxter")


# ---------------------------------------------------------------------------
# El objetivo se cumple: una sola ejecucion y se dice lo que paso
# ---------------------------------------------------------------------------


def test_abrir_una_aplicacion_conocida_la_abre_una_vez_y_dice_el_mensaje_de_la_accion(entorno):
    dicho = entorno.decir(_abrir())

    assert dicho == f"He abierto {BLOC}"
    assert entorno.llamadas == [("open_application", BLOC)]
    assert entorno.fachada.last_outcome["success"] is True
    assert entorno.fachada.command_history[-1]["command"] == "open_application"


def test_una_aplicacion_del_catalogo_sin_capacidades_declaradas_se_abre_por_su_metodo_htn(entorno):
    dicho = entorno.decir(_abrir(PAINT))

    assert dicho == f"He abierto {PAINT}"
    assert entorno.llamadas == [("open_application", PAINT)]


def test_abrir_lo_que_ya_esta_abierto_lo_decide_la_accion(entorno):
    entorno.abiertas[BLOC] = True

    assert entorno.decir(_abrir()) == f"He abierto {BLOC}"
    assert entorno.llamadas == [("open_application", BLOC)]


def test_cerrar_lo_que_ya_estaba_cerrado_no_pregunta_ni_ejecuta_nada(entorno, canal):
    dicho = entorno.decir(_cerrar())

    assert dicho == "Ya estaba hecho: cerrar bloc de notas."
    assert not canal.has_pending
    assert entorno.llamadas == []
    assert entorno.fachada.last_outcome["success"] is True


def test_navegar_abre_la_direccion_una_vez(entorno):
    dicho = entorno.decir(_navegar())

    assert dicho == f"Abriendo {URL}"
    assert entorno.llamadas == [("navigate_to_url", URL)]


def test_las_restricciones_del_objetivo_son_pasos_despues_de_abrir(entorno):
    dicho = entorno.decir(_abrir(restricciones=["monitor=2", "window=maximized"]))

    assert entorno.llamadas == [
        ("open_application", BLOC),
        ("move_application_to_monitor", BLOC, 2),
        ("maximize_or_restore_application", BLOC, True),
    ]
    assert dicho == f"{BLOC} maximizada"  # el mensaje del ultimo paso


def test_con_la_aplicacion_ya_abierta_se_trae_al_frente_antes_de_moverla(entorno):
    entorno.abiertas[BLOC] = True

    entorno.decir(_abrir(restricciones=["monitor=2"]))

    assert entorno.llamadas == [("open_application", BLOC), ("move_application_to_monitor", BLOC, 2)]


# ---------------------------------------------------------------------------
# No se llega a ejecutar nada
# ---------------------------------------------------------------------------


def test_una_aplicacion_que_el_catalogo_no_conoce_no_tiene_plan_y_devuelve_none(entorno):
    assert entorno.decir(_abrir("Aplicacion desconocida")) is None
    assert entorno.llamadas == []
    assert entorno.fachada.last_outcome is None


def test_si_la_accion_del_plan_no_esta_registrada_no_hay_plan(entorno):
    del entorno.registro.actions["open_application"]

    assert entorno.decir(_abrir()) is None
    assert entorno.llamadas == []


def test_cerrar_pide_confirmacion_y_no_cierra_hasta_que_se_acepta(entorno, canal):
    entorno.abiertas[BLOC] = True

    dicho = entorno.decir(_cerrar())

    assert dicho == f"Cerrar una aplicacion: {BLOC}. Se puede perder lo que no est\u00e9 guardado. \u00bfLo hago?"
    assert entorno.llamadas == []
    assert canal.has_pending
    assert entorno.fachada.last_outcome is None


def test_al_aceptar_la_confirmacion_se_cierra_una_sola_vez_por_el_comando_directo(entorno, canal):
    from src.brain.llm import Brain

    entorno.abiertas[BLOC] = True
    entorno.decir(_cerrar())

    comando, _ = Brain.__new__(Brain)._clarification_step("vale")
    final = entorno.fachada.process_and_execute(comando)

    assert comando == "[CMD: close_application({'app_name': 'Bloc de notas'})]"
    assert final == f"He cerrado {BLOC}"
    assert entorno.llamadas == [("close_application", BLOC)]


# ---------------------------------------------------------------------------
# Fallos: se dice el motivo y no se repite nada
# ---------------------------------------------------------------------------


def test_un_nombre_ambiguo_pregunta_y_no_reintenta(entorno, canal):
    entorno.fallos["open_application"] = OperationFailed(OperationError(
        OperationStage.RESOLUTION, ErrorCode.AMBIGUOUS, "Hay varias aplicaciones con ese nombre",
        needs_clarification=True, candidates=["Visual Studio Code", "Visual Studio 2022"],
    ))

    dicho = entorno.decir(_abrir())

    assert dicho == "Te refieres a Visual Studio Code o Visual Studio 2022?"
    assert entorno.llamadas == [("open_application", BLOC)]
    assert canal.has_pending
    assert entorno.fachada.last_outcome["success"] is False


def test_un_preflight_que_bloquea_la_accion_se_dice_y_la_accion_no_se_llama(entorno, canal):
    motivo = OperationError(OperationStage.PREFLIGHT, ErrorCode.PREFLIGHT_BLOCKED, "No se puede ahora")

    def puerta(info: Any, parametros: Any) -> Any:
        del info, parametros  # bloquea cualquier accion
        return motivo

    entorno.registro.set_preflight_gate(puerta)

    dicho = entorno.decir(_abrir())

    assert dicho == "Error en la ejecuci\u00f3n: No se puede ahora"
    assert entorno.llamadas == []
    assert not canal.has_pending
    assert entorno.fachada.last_outcome["success"] is False


def test_si_la_accion_falla_se_dice_el_error_y_no_se_devuelve_none(entorno):
    entorno.fallos["open_application"] = RuntimeError("no se pudo lanzar")

    dicho = entorno.decir(_abrir())

    assert dicho == "Error en la ejecuci\u00f3n: no se pudo lanzar"
    assert entorno.llamadas == [("open_application", BLOC)]


def test_un_fallo_en_el_segundo_paso_dice_cuantos_se_hicieron_y_no_sigue(entorno):
    entorno.fallos["move_application_to_monitor"] = RuntimeError("no existe el monitor 2")

    dicho = entorno.decir(_abrir(restricciones=["monitor=2", "window=maximized"]))

    assert dicho == "He hecho 1 de 3 pasos y despu\u00e9s ha fallado: no existe el monitor 2"
    assert entorno.llamadas == [("open_application", BLOC), ("move_application_to_monitor", BLOC, 2)]


def test_cancelar_a_mitad_no_empieza_el_paso_siguiente(entorno):
    entorno.cancelar_tras_abrir = True

    dicho = entorno.decir(_abrir(restricciones=["monitor=2"]))

    assert dicho == "He hecho 1 de 2 pasos y despu\u00e9s ha fallado: Plan cancelado antes de este paso"
    assert entorno.llamadas == [("open_application", BLOC)]


def test_si_las_acciones_dicen_ok_pero_el_sistema_no_lo_muestra_no_se_dice_que_esta_hecho(entorno, monkeypatch):
    monkeypatch.setattr(applications_core, "is_application_open", lambda name: False)

    dicho = entorno.decir(_abrir())

    assert dicho == "He hecho los pasos, pero el sistema no muestra que se haya cumplido: abrir bloc de notas."
    assert entorno.fachada.last_outcome["success"] is False
