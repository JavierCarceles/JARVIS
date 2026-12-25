# -*- coding: ascii -*-
"""
Calibracion de TextEdit y Calculadora en macOS via contrato (3.8.6.13.5).

Recorre ``UICalibrationPipeline`` entero sobre ``MacOSDesktopAdapter`` con el
escritorio simulado: monitor, ventana, estabilidad, entorno, accesibilidad,
puerta de calidad, transformacion, verificacion del puntero, perfil en SQLite y
cierre. Solo se sustituyen la frontera nativa y el lanzador (que tiene sus
propios tests en ``tests/hands/apps/test_launch_macos.py``). Multiplataforma.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.desktop.platform_macos import MacOSDesktopAdapter
from src.hands.apps.platform_launch import LaunchOutcome
from src.hands.calibration.calibration_pipeline import (
    STAGE_CAPABILITIES,
    STAGE_ENVIRONMENT,
    STAGE_LAUNCH,
    UICalibrationPipeline,
)
from src.hands.calibration.calibration_profile_storage import CalibrationProfileStore
from tests.fixtures.simulated_mac_desktop import (
    ESCALA,
    PID_APP,
    VENTANA_APP,
    calculadora,
    textedit,
)

MACHINE_ID = "mac-simulado"


@pytest.fixture
def almacen(tmp_path):
    almacen = CalibrationProfileStore(db_path=tmp_path / "inventario.sqlite3", machine_id=MACHINE_ID)
    assert almacen.initialize()
    yield almacen
    almacen.close()


def _pipeline(escritorio, almacen, al_abrir=None):
    """Pipeline sobre el escritorio simulado; ``al_abrir(pipeline)`` se llama cuando lanza."""
    adaptador = MacOSDesktopAdapter(boundary=escritorio, poll_timeout=0.5, poll_interval=0.01)
    creado = {}

    def abrir(nombre, timeout):
        del nombre, timeout  # firma del lanzador
        if al_abrir is not None:
            al_abrir(creado["pipeline"])
        return LaunchOutcome(
            True, pid=PID_APP, window=adaptador.get_window(VENTANA_APP).value, launched=True,
            process_verified=True, window_verified=True,
        )

    creado["pipeline"] = UICalibrationPipeline(
        adapter=adaptador, launcher=SimpleNamespace(open=abrir), store=almacen,
        visual_detectors="never", use_optional_detectors=False,
    )
    return creado["pipeline"]


def _calibrar(escritorio, almacen):
    return _pipeline(escritorio, almacen).calibrate(escritorio.nombre)


def _nombres_validados(informe):
    return {elemento.name for elemento in informe.validated_elements()}


def test_textedit_se_calibra_sin_permiso_de_grabacion_de_pantalla(almacen):
    escritorio = textedit()

    informe = _calibrar(escritorio, almacen)

    assert informe.success, (informe.stage_failed, informe.error)
    assert {"Negrita", "Cursiva", "Familia tipografica"} <= _nombres_validados(informe)
    assert informe.window["is_maximized"] is True
    assert any("solo con accesibilidad" in aviso for aviso in informe.warnings)
    assert almacen.get_active_profile("textedit").platform == "macos"


def test_calibrar_no_pulsa_nada_y_deja_el_escritorio_como_estaba(almacen):
    escritorio = textedit()
    puntero = escritorio.puntero

    _calibrar(escritorio, almacen)

    assert escritorio.clics == []
    assert escritorio.puntero == puntero
    assert escritorio.cerrada is True


def test_calculadora_se_calibra_aunque_no_se_pueda_maximizar(almacen):
    escritorio = calculadora()

    informe = _calibrar(escritorio, almacen)

    assert informe.success, (informe.stage_failed, informe.error)
    assert set("123456789") <= _nombres_validados(informe)
    assert informe.window["is_maximized"] is False


def test_con_grabacion_de_pantalla_la_captura_va_en_pixeles_retina(almacen):
    informe = _calibrar(textedit(grabacion=True), almacen)

    assert informe.success, (informe.stage_failed, informe.error)
    assert informe.metrics["capture"]["pixels_per_unit_x"] == pytest.approx(ESCALA)
    assert "Negrita" in _nombres_validados(informe)


def test_sin_accesibilidad_se_detiene_y_dice_como_concederla(almacen):
    informe = _calibrar(textedit(accesibilidad=False), almacen)

    assert informe.success is False
    assert informe.stage_failed == STAGE_CAPABILITIES
    detalles = informe.evidence[STAGE_CAPABILITIES]["capabilities"]
    assert "Accesibilidad" in detalles["window_control"]["instructions"]


def test_una_ventana_encima_sigue_bloqueando(almacen):
    escritorio = textedit()
    escritorio.superponer(77, 900, (0.0, 0.0, 1000.0, 700.0))

    informe = _calibrar(escritorio, almacen)

    assert informe.success is False
    assert informe.stage_failed == STAGE_ENVIRONMENT
    assert "overlay_present" in informe.evidence[STAGE_ENVIRONMENT]["reasons"]


# ---------------------------------------------------------------------------
# Cancelacion (12.2.5)
# ---------------------------------------------------------------------------


def test_cancelar_mientras_se_abre_detiene_la_calibracion_y_no_deja_perfil(almacen):
    escritorio = textedit()
    puntero = escritorio.puntero
    pipeline = _pipeline(escritorio, almacen, al_abrir=lambda en_curso: en_curso.cancel())

    informe = pipeline.calibrate(escritorio.nombre)

    assert informe.success is False
    assert (informe.stage_failed, informe.error) == (STAGE_LAUNCH, "calibracion cancelada")
    assert escritorio.clics == []
    assert escritorio.puntero == puntero
    assert escritorio.cerrada is True  # la ventana que abrio JARVIS se cierra
    assert almacen.get_active_profile("textedit") is None


def test_cancelar_sin_calibracion_en_curso_no_afecta_a_la_siguiente(almacen):
    escritorio = textedit()
    pipeline = _pipeline(escritorio, almacen)

    pipeline.cancel()
    informe = pipeline.calibrate(escritorio.nombre)

    assert informe.success, (informe.stage_failed, informe.error)
    assert almacen.get_active_profile("textedit") is not None
