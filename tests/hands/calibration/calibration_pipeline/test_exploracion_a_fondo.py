# -*- coding: ascii -*-
"""
Lo que decide el pipeline alrededor de la exploracion a fondo.

Que mira (accesibilidad o captura), que hace al reiniciar la aplicacion que abrio,
que mapa se queda guardado y que pestana del navegador del usuario cierra.
Multiplataforma, con escritorios simulados y los mapas en una carpeta temporal.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List
from unittest.mock import MagicMock

import pytest

from src.desktop.platform_contract import WindowInfo
from src.hands.calibration.calibration_pipeline import (
    DEPTH_BRANCH,
    DEPTH_DEEP,
    CalibrationReport,
    UICalibrationPipeline,
    _is_blank_tab,
    _RunContext,
    _StageFailure,
)
from src.hands.calibration.ui_exploration import (
    ACTION_SELECT_TAB,
    LEVEL_BROAD,
    LEVEL_NAVIGATION,
    DeepUIExplorer,
    ExplorationBudget,
    ExplorationResult,
    ExplorationSafetyPolicy,
    UIStateMap,
    UIStateNode,
)
from src.hands.calibration.ui_navigation_map import load_navigation_map, merge_navigation_map
from tests.fixtures.simulated_chat_desktop import SimulatedChatDesktop

EQUIPO = "equipo-prueba"
APP = {"name": "Chat", "app_key": "chat"}


def _pipeline(**dependencias: Any) -> UICalibrationPipeline:
    dependencias.setdefault("adapter", MagicMock())
    dependencias.setdefault("launcher", SimpleNamespace())
    return UICalibrationPipeline(store=SimpleNamespace(machine_id=EQUIPO), **dependencias)


def _informe(nivel: str = LEVEL_BROAD, accionables: int = 0) -> CalibrationReport:
    informe = CalibrationReport(app_id="chat", app_name="Chat")
    informe.metrics = {
        "exploration_level": nivel, "capture": {}, "visual_detection": {"accessible_actionable": accionables},
        "timings": {},
    }
    informe.exploration = {"visual": False}
    return informe


# ---------------------------------------------------------------------------
# Que mapa se queda guardado
# ---------------------------------------------------------------------------


@pytest.fixture
def explorado(monkeypatch, tmp_path):
    """Chat explorado entero, con su mapa ya guardado."""
    monkeypatch.setattr("src.hands.calibration.ui_navigation_map.default_maps_dir", lambda: tmp_path)
    escritorio = SimulatedChatDesktop()
    explorador = DeepUIExplorer(
        adapter=escritorio, policy=ExplorationSafetyPolicy(allow_navigation=True),
        budget=ExplorationBudget(max_depth=3, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="chat", interaction="click", reset_root=escritorio.restart,
    )
    completo = explorador.explore(escritorio.window_id, escritorio.pid)
    pipeline = _pipeline(adapter=escritorio)

    def guardar(resultado, profundidad=DEPTH_DEEP, version="1.0"):
        informe = _informe()
        ctx = _RunContext(window=escritorio._window(), app_version=version)
        se_queda_el_anterior = pipeline._save_ui_map(APP, resultado, explorador, ctx, None, profundidad, informe)
        return se_queda_el_anterior, informe

    se_queda_el_anterior, informe = guardar(completo)
    assert not se_queda_el_anterior
    assert informe.exploration["path_verification"]["failed"] == 0
    return SimpleNamespace(guardar=guardar, estados=len(completo.state_map.states))


def _a_medias(abortada: bool = True) -> ExplorationResult:
    """Una exploracion que solo ha visto la pantalla inicial."""
    mapa = UIStateMap("chat")
    mapa.add_state(UIStateNode(state_id="raiz", window_fingerprint="v", tree_hash="a"))
    mapa.root_state_id = "raiz"
    return ExplorationResult(state_map=mapa, aborted=abortada, abort_reason="se paro" if abortada else "")


def _estados_guardados() -> int:
    datos = load_navigation_map("chat", EQUIPO)
    assert datos is not None
    return len(datos["states"])


@pytest.mark.parametrize(("resultado", "profundidad"), [
    (_a_medias(), DEPTH_DEEP),
    (_a_medias(abortada=False), DEPTH_BRANCH),
], ids=["abortada", "solo una rama"])
def test_una_exploracion_a_medias_no_pisa_el_mapa_completo(explorado, resultado, profundidad):
    se_queda_el_anterior, informe = explorado.guardar(resultado, profundidad)

    assert se_queda_el_anterior
    assert _estados_guardados() == explorado.estados
    assert any("se conserva el mapa anterior" in aviso for aviso in informe.warnings)


def test_lo_nuevo_que_ve_una_exploracion_a_medias_se_anade_al_mapa():
    def mapa(raiz: str, otro: str) -> dict:
        return {"root_state_id": raiz, "states": {raiz: {"depth": 0}, otro: {"depth": 1}},
                "transitions": [{"from_state": raiz, "to_state": otro}]}

    anterior = mapa("raiz", "ajustes")

    assert merge_navigation_map(anterior, mapa("raiz", "perfil")) == 1
    assert set(anterior["states"]) == {"raiz", "ajustes", "perfil"}
    assert [t["to_state"] for t in anterior["transitions"]] == ["ajustes", "perfil"]
    # Desde otra pantalla inicial, sus caminos no valen.
    assert merge_navigation_map(anterior, mapa("otra", "ayuda")) == 0
    assert "ayuda" not in anterior["states"]


def test_una_exploracion_que_no_vio_nada_no_deja_un_mapa_vacio(explorado):
    nada = ExplorationResult(state_map=UIStateMap("chat"), aborted=True, abort_reason="sin ventana")

    explorado.guardar(nada, version="2.0")

    assert _estados_guardados() == explorado.estados


def test_de_otra_version_de_la_aplicacion_si_lo_pisa(explorado):
    """El mapa completo era de una interfaz que ya no existe."""
    se_queda_el_anterior, _ = explorado.guardar(_a_medias(), version="2.0")

    assert not se_queda_el_anterior
    assert _estados_guardados() == 1


# ---------------------------------------------------------------------------
# Reinicio de la aplicacion que abrio JARVIS
# ---------------------------------------------------------------------------


def _ventana(window_id: int) -> WindowInfo:
    return WindowInfo(window_id=window_id, pid=100 + window_id, is_visible=True)


@pytest.mark.parametrize("reutilizada", [True, False])
def test_al_reiniciar_solo_se_queda_con_una_ventana_nueva(reutilizada):
    """Una reutilizada es del usuario (la abrio mientras tanto): ni se maximiza ni se cerrara luego."""
    salidas: List[str] = []
    abierta = SimpleNamespace(success=True, window=_ventana(8), reused_existing=reutilizada)
    adaptador = MagicMock()
    adaptador.get_window.return_value = SimpleNamespace(ok=False, value=None)
    pipeline = _pipeline(
        adapter=adaptador, launcher=SimpleNamespace(open=lambda name, timeout: abierta, quit_own=salidas.append))
    pipeline._stage_prepare_window = lambda adapter, window, display, topology: window
    ctx = _RunContext(window=_ventana(5), owned=True)

    resultado = pipeline._reset_owned_app(APP, ctx, None, None)()

    adaptador.close_window.assert_called_once_with(5)
    assert salidas == ["Chat"], "en macOS cerrar la ventana no sale del programa"
    assert resultado == (None if reutilizada else (8, 108))
    assert ctx.window is (None if reutilizada else abierta.window)


# ---------------------------------------------------------------------------
# Navegador del usuario
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("titulo", [
    "Nueva pesta\u00f1a - Google Chrome",
    "Nueva pesta\u00f1a y 3 p\u00e1ginas m\u00e1s - Personal: Microsoft Edge",
    "New Tab - Google Chrome",
    "Mozilla Firefox",
    "P\u00e1gina de inicio",
])
def test_una_pestana_en_blanco_se_puede_cerrar(titulo):
    assert _is_blank_tab(titulo)


@pytest.mark.parametrize("titulo", [
    "(2) WhatsApp - Google Chrome",
    "Correo - Mozilla Firefox",
    "P\u00e1gina de inicio - Mi banco - Google Chrome",
    "New tablet deals - Google Chrome",
    "Inicio r\u00e1pido: primeros pasos - Google Chrome",
    "",
])
def test_una_pagina_del_usuario_no_se_cierra(titulo):
    assert not _is_blank_tab(titulo)


@pytest.mark.parametrize("del_usuario", [True, False])
def test_en_el_navegador_del_usuario_no_se_recorren_sus_pestanas(del_usuario):
    politica = _pipeline()._exploration_policy(LEVEL_BROAD, del_usuario)

    assert (ACTION_SELECT_TAB in politica.allowed_actions()) is not del_usuario


# ---------------------------------------------------------------------------
# Accesibilidad o captura
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("nivel", "validados", "mira_la_captura"), [
    (LEVEL_BROAD, ["Archivo"], True),
    (LEVEL_NAVIGATION, ["Archivo"], False),
])
def test_con_pocos_controles_accesibles_los_menus_se_exploran_igual(nivel, validados, mira_la_captura):
    """Antes, sin pedir el modo amplio, una aplicacion con pocos controles no se exploraba nada."""
    class _Parada(Exception):
        pass

    usados: List[bool] = []

    def medios(visual: bool, *_resto: Any) -> Any:
        usados.append(visual)
        raise _Parada

    pipeline = _pipeline()
    pipeline._exploration_means = medios
    informe = _informe(nivel, accionables=2)
    informe.validated_elements = lambda: validados

    with pytest.raises(_Parada):
        pipeline._stage_exploration(APP, _ventana(5), DEPTH_DEEP, None, True, informe, ctx=_RunContext())

    assert usados == [mira_la_captura]


def test_si_se_acaba_el_tiempo_mirando_la_captura_se_dice():
    pipeline = _pipeline()
    informe = _informe()

    def sin_tiempo(*_args: Any, **_kwargs: Any) -> None:
        informe.exploration = {"budget_exhausted": "presupuesto de tiempo agotado", "state_map": {"transitions": []}}

    pipeline._stage_exploration = sin_tiempo

    with pytest.raises(_StageFailure, match="presupuesto de tiempo agotado"):
        pipeline._calibrate_by_visual_exploration(
            APP, _ventana(5), DEPTH_DEEP, None, False, informe, _RunContext(), None, None)
