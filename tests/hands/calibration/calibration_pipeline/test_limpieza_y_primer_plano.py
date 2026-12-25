# -*- coding: ascii -*-
"""
Limpieza de la calibracion: ventanas propias, reutilizadas y primer plano (12.6.4, 12.6.5).

Al terminar, ``UICalibrationPipeline`` cierra solo la ventana que abrio JARVIS,
deja como estaba la que reutilizo y devuelve el primer plano a la ventana que
el usuario tenia delante. El adaptador de escritorio es un doble que anota las
llamadas: no se abre, mueve ni cierra ninguna ventana real.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

import pytest

from src.desktop.platform_contract import Rect, WindowInfo
from src.hands.calibration.calibration_pipeline import (
    CalibrationReport,
    UICalibrationPipeline,
    _RunContext,
)

CALIBRADA = 5
ANTERIOR = 9
LIMITES = Rect(10.0, 20.0, 810.0, 620.0)


def _ventana(window_id: int, **campos: Any) -> WindowInfo:
    return WindowInfo(window_id=window_id, pid=100 + window_id, is_visible=True, **campos)


def _resultado(valor: Any = None, ok: bool = True) -> Any:
    return SimpleNamespace(ok=ok, value=valor, error=None if ok else "fallo simulado")


def _adaptador(anterior_existe: bool = True) -> MagicMock:
    adaptador = MagicMock(name="adaptador")
    adaptador.get_window.side_effect = lambda window_id: (
        _resultado(_ventana(window_id)) if window_id != ANTERIOR or anterior_existe else _resultado(ok=False)
    )
    for metodo in ("close_window", "activate_window", "restore_window", "set_window_bounds", "maximize_window"):
        getattr(adaptador, metodo).return_value = _resultado()
    return adaptador


def _limpiar(adaptador: Any, lanzador: Any = None, **contexto: Any) -> CalibrationReport:
    informe = CalibrationReport(app_id="app", app_name="App")
    pipeline = UICalibrationPipeline(
        adapter=adaptador, launcher=lanzador or SimpleNamespace(), store=MagicMock())
    pipeline._cleanup(_RunContext(**contexto), informe)
    return informe


def test_la_ventana_que_abrio_jarvis_se_cierra_y_el_primer_plano_vuelve_a_la_anterior():
    adaptador = _adaptador()

    informe = _limpiar(
        adaptador, window=_ventana(CALIBRADA), owned=True, previous_foreground=_ventana(ANTERIOR))

    adaptador.close_window.assert_called_once_with(CALIBRADA)
    assert adaptador.method_calls[-1] == call.activate_window(ANTERIOR)
    assert informe.warnings == []


@pytest.mark.parametrize("abierta_por_jarvis", [True, False])
def test_se_sale_solo_de_lo_que_abrio_jarvis(abierta_por_jarvis):
    """En macOS, tras calibrar un catalogo entero quedarian todas las aplicaciones en el Dock."""
    salidas: list = []

    _limpiar(_adaptador(), SimpleNamespace(quit_own=salidas.append), window=_ventana(CALIBRADA),
             owned=abierta_por_jarvis)

    assert salidas == (["App"] if abierta_por_jarvis else [])


def test_la_ventana_reutilizada_no_se_cierra_y_vuelve_a_su_sitio():
    adaptador = _adaptador()
    original = _ventana(CALIBRADA, bounds=LIMITES)

    informe = _limpiar(
        adaptador, window=_ventana(CALIBRADA, is_maximized=True), owned=False,
        original_window=original, previous_foreground=_ventana(ANTERIOR),
    )

    adaptador.close_window.assert_not_called()
    adaptador.restore_window.assert_called_once_with(CALIBRADA)
    adaptador.set_window_bounds.assert_called_once_with(CALIBRADA, LIMITES)
    assert adaptador.method_calls[-1] == call.activate_window(ANTERIOR)
    assert informe.warnings == []


def test_si_la_ventana_anterior_ya_no_existe_queda_un_aviso_y_no_se_activa_nada():
    adaptador = _adaptador(anterior_existe=False)

    informe = _limpiar(
        adaptador, window=_ventana(CALIBRADA), owned=True, previous_foreground=_ventana(ANTERIOR))

    adaptador.activate_window.assert_not_called()
    assert informe.warnings == ["la ventana que estaba en primer plano ya no existe"]


def test_si_la_ventana_calibrada_ya_estaba_delante_no_hay_nada_que_devolver():
    adaptador = _adaptador()

    _limpiar(
        adaptador, window=_ventana(CALIBRADA), owned=False,
        original_window=_ventana(CALIBRADA, bounds=LIMITES), previous_foreground=_ventana(CALIBRADA),
    )

    adaptador.activate_window.assert_not_called()


def test_un_fallo_al_activar_la_ventana_anterior_es_un_aviso_no_un_error():
    adaptador = _adaptador()
    adaptador.activate_window.return_value = _resultado(ok=False)

    informe = _limpiar(
        adaptador, window=_ventana(CALIBRADA), owned=True, previous_foreground=_ventana(ANTERIOR))

    assert len(informe.warnings) == 1
    assert "primer plano" in informe.warnings[0]


def test_la_ventana_en_primer_plano_se_anota_antes_de_abrir():
    delante = _ventana(ANTERIOR)
    con_ventana = SimpleNamespace(get_foreground_window=lambda: _resultado(delante))
    sin_nada_delante = SimpleNamespace(get_foreground_window=lambda: _resultado(None))
    no_sabe = SimpleNamespace(get_foreground_window=lambda: _resultado(ok=False))
    sin_metodo = SimpleNamespace()

    def antes_de_abrir(adaptador: Any) -> Any:
        pipeline = UICalibrationPipeline(adapter=adaptador, launcher=SimpleNamespace(), store=MagicMock())
        return pipeline._foreground_before_launch()

    assert antes_de_abrir(con_ventana) is delante
    assert antes_de_abrir(sin_nada_delante) is None
    assert antes_de_abrir(no_sabe) is None
    assert antes_de_abrir(sin_metodo) is None


def test_una_ventana_que_estaba_minimizada_no_se_manda_fuera_de_la_pantalla():
    """Windows da (-32000, -32000) como posicion de una ventana minimizada."""
    adaptador = _adaptador()
    original = _ventana(CALIBRADA, bounds=Rect(-32000.0, -32000.0, -31840.0, -31972.0), is_minimized=True)

    informe = _limpiar(adaptador, window=_ventana(CALIBRADA), owned=False, original_window=original)

    adaptador.set_window_bounds.assert_not_called()
    assert any("minimizada" in aviso for aviso in informe.warnings)


# ---------------------------------------------------------------------------
# Navegador del usuario: pestana temporal
# ---------------------------------------------------------------------------


def _navegador(titulo: str) -> MagicMock:
    adaptador = _adaptador()
    adaptador.get_window.side_effect = lambda window_id: _resultado(_ventana(window_id, title=titulo))
    adaptador.is_foreground.return_value = True
    return adaptador


def test_la_pestana_temporal_se_cierra_solo_si_es_la_que_esta_delante():
    contexto = {"window": _ventana(CALIBRADA), "owned": False, "browser_tab_open": True,
                "user_tab_title": "Correo - Chrome"}

    temporal = _navegador("Nueva pesta\u00f1a - Chrome")
    _limpiar(temporal, **contexto)
    temporal.press_keys.assert_called_once_with(["primary_modifier", "w"])

    del_usuario = _navegador("Correo - Chrome")
    informe = _limpiar(del_usuario, **contexto)
    del_usuario.press_keys.assert_not_called()
    assert any("pestana del usuario" in aviso for aviso in informe.warnings)


def test_un_nombre_que_contiene_el_de_un_navegador_no_es_un_navegador():
    es_navegador = UICalibrationPipeline._is_browser
    assert es_navegador("Google Chrome") and es_navegador("Microsoft Edge") and es_navegador("Safari")
    assert not es_navegador("Knowledge Base")
    assert not es_navegador("Operaciones 2026")


def test_el_cambio_de_titulo_dice_si_se_abrio_la_pestana():
    pipeline = UICalibrationPipeline(adapter=MagicMock(), launcher=SimpleNamespace(), store=MagicMock())
    adaptador = _navegador("Nueva pesta\u00f1a")
    assert pipeline._title_changed(adaptador, _ventana(CALIBRADA), "Correo", timeout=0.0) is True
    assert pipeline._title_changed(adaptador, _ventana(CALIBRADA), "Nueva pesta\u00f1a", timeout=0.0) is False
