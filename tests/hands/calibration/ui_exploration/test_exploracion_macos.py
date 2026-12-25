# -*- coding: ascii -*-
"""
Exploracion en profundidad en macOS sobre el escritorio simulado (3.8.6.16.1).

AX no tiene un patron de seleccion: una pestana es un ``AXRadioButton`` que se
pulsa y una fila (``AXRow``) no tiene nombre propio. Comprueba que el adaptador
los da al explorador como en Windows y que una opcion de un ajuste, que tambien
es un ``AXRadioButton``, no se toca. Multiplataforma.
"""

from __future__ import annotations

import pytest

from src.desktop.platform_macos import MacOSDesktopAdapter
from src.hands.calibration.ui_exploration import (
    ACTION_NAVIGATE,
    ACTION_SELECT_TAB,
    LEVEL_NAVIGATION,
    LEVEL_SAFE,
    DeepUIExplorer,
    ExplorationBudget,
    ExplorationSafetyPolicy,
)
from tests.fixtures.simulated_mac_desktop import PID_APP, VENTANA_APP, ajustes


@pytest.fixture
def escritorio():
    return ajustes()


@pytest.fixture
def adaptador(escritorio):
    adaptador = MacOSDesktopAdapter(boundary=escritorio, poll_timeout=0.2, poll_interval=0.01)
    assert adaptador.activate_window(VENTANA_APP).ok
    return adaptador


def _explorar(adaptador, nivel):
    explorador = DeepUIExplorer(
        adapter=adaptador,
        policy=ExplorationSafetyPolicy.for_level(nivel, navigation_containers=["barra lateral"]),
        budget=ExplorationBudget(max_depth=1, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="ajustes", interaction="click",
    )
    return explorador.explore(VENTANA_APP, PID_APP)


def _acciones(resultado):
    return {(t.action, t.element_ref["name"]) for t in resultado.state_map.transitions}


def test_el_arbol_da_nombre_a_las_filas_y_seleccion_a_las_pestanas(adaptador):
    nodos = adaptador.get_accessibility_tree(VENTANA_APP).value.nodes
    seleccionables = {n.name for n in nodos if "select" in n.actions}
    rotulos = [n.name for n in nodos if n.native_role == "AXStaticText"]

    assert seleccionables == {"General", "Sonido", "Primera", "Segunda"}
    assert "General, primera pestana" in rotulos


def test_en_segura_se_recorren_las_pestanas_y_se_vuelve(escritorio, adaptador):
    resultado = _explorar(adaptador, LEVEL_SAFE)

    assert not resultado.aborted, resultado.abort_reason
    assert _acciones(resultado) == {(ACTION_SELECT_TAB, "Primera"), (ACTION_SELECT_TAB, "Segunda")}
    assert escritorio.eventos[-1] == "primera"


def test_en_navegacion_se_recorre_tambien_la_barra_lateral(escritorio, adaptador):
    resultado = _explorar(adaptador, LEVEL_NAVIGATION)

    assert not resultado.aborted, resultado.abort_reason
    assert {(ACTION_NAVIGATE, "General"), (ACTION_NAVIGATE, "Sonido")} <= _acciones(resultado)


@pytest.mark.parametrize("nivel", [LEVEL_SAFE, LEVEL_NAVIGATION])
def test_una_opcion_de_un_ajuste_no_se_toca(escritorio, adaptador, nivel):
    _explorar(adaptador, nivel)

    assert "aspecto cambiado" not in escritorio.eventos
