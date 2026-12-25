# -*- coding: ascii -*-
"""
Exploracion visual de aplicaciones sin accesibilidad (3.8.6.16.3).

La misma aplicacion de botones, dibujada en un lienzo: los controles salen de la
captura y el efecto de cada clic se comprueba comparando capturas. Un boton que
solo se resalta no cuenta como cambio y nada con efecto llega a pulsarse.
Multiplataforma, sin modelos de vision.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from src.hands.calibration.calibration_pipeline import CalibrationReport, UICalibrationPipeline
from src.hands.calibration.ui_exploration import (
    LEVEL_BROAD,
    LEVEL_NAVIGATION,
    DeepUIExplorer,
    ExplorationBudget,
    ExplorationSafetyPolicy,
)
from src.hands.calibration.ui_navigation_map import UINavigator, build_navigation_map, verify_all_paths
from src.hands.calibration.visual_exploration import (
    TILE_PIXELS,
    VisualTreeAdapter,
    changed_box,
    changed_tiles,
)
from tests.fixtures.simulated_canvas_desktop import SimulatedCanvasDesktop
from tests.fixtures.simulated_panels_desktop import INOCUOS


def _adaptador(escritorio):
    return VisualTreeAdapter(escritorio, escritorio.ver, sleeper=lambda _segundos: None)


@pytest.fixture(scope="module")
def lienzo():
    escritorio = SimulatedCanvasDesktop()
    explorador = DeepUIExplorer(
        adapter=_adaptador(escritorio), policy=ExplorationSafetyPolicy.for_level(LEVEL_BROAD),
        budget=ExplorationBudget(max_depth=1, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01,
                                 return_similarity=1.0),
        app_id="lienzo", interaction="click", reset_root=escritorio.restart,
    )
    resultado = explorador.explore(escritorio.window_id, escritorio.pid)
    return SimpleNamespace(
        escritorio=escritorio, explorador=explorador, resultado=resultado,
        transiciones={t.element_ref["name"]: t for t in resultado.state_map.transitions},
    )


def test_explora_lo_que_solo_se_ve_en_la_captura(lienzo):
    assert not lienzo.resultado.aborted, lienzo.resultado.abort_reason
    assert set(lienzo.transiciones) == set(INOCUOS) | {"Adorno"}
    assert all(t.verified_return for t in lienzo.transiciones.values())


def test_nada_con_efecto_se_pulsa(lienzo):
    assert [e for e in lienzo.escritorio.events if e["tipo"] == "efecto"] == []


def test_la_evidencia_dice_donde_y_que_ha_cambiado(lienzo):
    cambio = lienzo.transiciones["Perfil"].evidence["visual_change"]

    assert cambio["appeared"] == ["Atras"]
    assert "Detalles" in cambio["disappeared"]
    assert len(cambio["box"]) == 4


def test_un_boton_que_solo_se_resalta_no_tiene_efecto(lienzo):
    adorno = lienzo.transiciones["Adorno"]

    assert adorno.evidence["changed"] is False
    assert "visual_change" not in adorno.evidence
    assert "Adorno" in {e["element_ref"]["name"] for e in lienzo.resultado.no_effect}


def test_el_mapa_del_catalogo_no_lleva_la_zona_del_cambio(lienzo):
    logico = lienzo.resultado.state_map.to_logical_dict()
    perfil = next(t for t in logico["transitions"] if t["element_ref"]["name"] == "Perfil")

    assert "box" not in perfil["evidence"]["visual_change"]


def test_los_caminos_se_reproducen_con_las_coordenadas_guardadas(lienzo):
    escritorio = lienzo.escritorio
    datos = build_navigation_map(lienzo.resultado, "lienzo", "maquina-prueba")

    informe = verify_all_paths(UINavigator(lienzo.explorador, datos, escritorio.window_id, escritorio.pid))

    assert informe["failed"] == 0, informe


def test_los_detectores_solo_se_usan_con_cada_vista_nueva():
    escritorio = SimulatedCanvasDesktop()
    adaptador = _adaptador(escritorio)

    raices = {adaptador.get_accessibility_tree(escritorio.window_id).value.root_id for _ in range(4)}

    assert len(raices) == 1
    assert escritorio.detecciones == 1


def test_una_animacion_no_es_un_estado_nuevo():
    escritorio = SimulatedCanvasDesktop(animado=True)
    adaptador = _adaptador(escritorio)

    raices = {adaptador.get_accessibility_tree(escritorio.window_id).value.root_id for _ in range(4)}

    assert len(raices) == 1


# ---------------------------------------------------------------------------
# Comparacion de capturas
# ---------------------------------------------------------------------------


def _imagen():
    return np.full((TILE_PIXELS * 4, TILE_PIXELS * 5, 3), 200, dtype=np.uint8)


def test_capturas_iguales_no_tienen_cambios():
    assert not changed_tiles(_imagen(), _imagen()).any()


def test_el_cursor_de_texto_no_llega_a_ser_un_cambio():
    con_cursor = _imagen()
    con_cursor[2:20, 30:31] = 0

    assert not changed_tiles(_imagen(), con_cursor).any()


def test_la_caja_del_cambio_encierra_la_zona_afectada():
    con_panel = _imagen()
    con_panel[TILE_PIXELS:TILE_PIXELS * 2, TILE_PIXELS * 2:TILE_PIXELS * 4] = 0

    zonas = changed_tiles(_imagen(), con_panel)

    assert changed_box(zonas) == (TILE_PIXELS * 2, TILE_PIXELS, TILE_PIXELS * 4, TILE_PIXELS * 2)


def test_sin_cambios_no_hay_caja():
    assert changed_box(np.zeros((2, 2), dtype=bool)) is None


# ---------------------------------------------------------------------------
# Decision del pipeline
# ---------------------------------------------------------------------------


def _informe(accionables, nivel=LEVEL_BROAD, captura=True):
    informe = CalibrationReport(app_id="x", app_name="x")
    informe.metrics = {"visual_detection": {"accessible_actionable": accionables}, "exploration_level": nivel}
    if captura:
        informe.metrics["capture"] = {}
    return informe


@pytest.mark.parametrize(("accionables", "captura", "detectores", "esperado"), [
    (0, True, "auto", True),
    (20, True, "auto", False),
    (0, False, "auto", False),
    (0, True, "never", False),
])
def test_solo_se_mira_la_captura_si_la_accesibilidad_no_basta(accionables, captura, detectores, esperado):
    pipeline = UICalibrationPipeline(visual_detectors=detectores)

    assert pipeline._explores_visually(True, _informe(accionables, captura=captura)) is esperado


def test_la_exploracion_visual_pide_el_nivel_amplia():
    motivo = UICalibrationPipeline._exploration_blocked(False, True, _informe(0, nivel=LEVEL_NAVIGATION))

    assert LEVEL_BROAD in motivo
    assert UICalibrationPipeline._exploration_blocked(False, True, _informe(0)) == ""
    assert "accesibilidad" in UICalibrationPipeline._exploration_blocked(False, False, _informe(0))
