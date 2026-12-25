# -*- coding: ascii -*-
"""
Uso y calibracion de un elemento por ``EnhancedCalibrator`` (12.1.4).

Distingue un elemento que se puede usar ya, uno que hay que calibrar y uno que
no se debe tocar; y al calibrar respeta la politica del elemento, salta las
estrategias que no le valen y cae a la alternativa por teclado. Las estrategias
son dobles que anotan lo que calibran: no se abre ni se captura nada.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import pytest

from src.hands.calibration.calibrator import (
    CalibrationElement,
    CalibrationPolicy,
    CalibrationStatus,
    CalibrationStrategy,
    EnhancedCalibrator,
    KeyboardShortcutStrategy,
)

ELEMENTO = "app.boton"


class _Estrategia(CalibrationStrategy):
    """Estrategia doble: anota los elementos que calibra y devuelve lo que se le prepara."""

    def __init__(self, puede: bool = True, resultado: Optional[Dict[str, Any]] = None) -> None:
        self.puede = puede
        self.resultado = resultado or {"success": True, "strategy": "doble"}
        self.calibrados: List[str] = []

    def can_calibrate(self, element: CalibrationElement) -> bool:
        del element
        return self.puede

    def calibrate(self, element: CalibrationElement) -> Dict[str, Any]:
        self.calibrados.append(element.id)
        return dict(self.resultado)

    def get_applicable_applications(self) -> List[str]:
        return []


def _calibrador(*estrategias: CalibrationStrategy, **campos: Any) -> EnhancedCalibrator:
    """Calibrador con un elemento y solo las estrategias dadas."""
    calibrador = EnhancedCalibrator()
    calibrador.strategies = list(estrategias)
    calibrador.elements[ELEMENTO] = CalibrationElement(
        id=ELEMENTO, name="boton", application="app", element_type="button", **campos)
    return calibrador


# ---------------------------------------------------------------------------
# Se puede usar el elemento?
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("campos, estado, se_puede", [
    ({"calibration_status": CalibrationStatus.CALIBRATED, "last_calibrated": time.time() + 86400}, {}, True),
    # Calibrado hace mas de una hora: caducado, solo si quien llama lo admite.
    ({"calibration_status": CalibrationStatus.CALIBRATED, "last_calibrated": time.time() - 7200}, {}, False),
    ({"calibration_status": CalibrationStatus.CALIBRATED, "last_calibrated": time.time() - 7200},
     {"allow_outdated_calibration": True}, True),
    ({"calibration_status": CalibrationStatus.NOT_CALIBRATED, "policy": CalibrationPolicy.AUTOMATIC}, {}, True),
    ({"calibration_status": CalibrationStatus.NOT_CALIBRATED, "policy": CalibrationPolicy.ASK}, {}, False),
    ({"calibration_status": CalibrationStatus.INVALID}, {}, False),
])
def test_un_elemento_se_puede_usar_segun_su_calibracion_y_su_politica(campos, estado, se_puede):
    assert _calibrador(**campos).can_use_element(ELEMENTO, estado) is se_puede


def test_un_elemento_desconocido_no_se_puede_usar():
    assert _calibrador().can_use_element("otra.cosa", {}) is False


# ---------------------------------------------------------------------------
# Calibrar si hace falta
# ---------------------------------------------------------------------------


def test_un_elemento_desconocido_no_se_calibra():
    estrategia = _Estrategia()

    resultado = _calibrador(estrategia).calibrate_element_if_needed("otra.cosa", {})

    assert resultado == {"success": False, "error": "Elemento no encontrado", "element_id": "otra.cosa"}
    assert estrategia.calibrados == []


def test_un_elemento_ya_calibrado_no_se_vuelve_a_calibrar():
    estrategia = _Estrategia()
    calibrador = _calibrador(
        estrategia, calibration_status=CalibrationStatus.CALIBRATED, last_calibrated=time.time())

    resultado = calibrador.calibrate_element_if_needed(ELEMENTO, {})

    assert resultado["success"] is True
    assert resultado["status"] == "calibrated"
    assert estrategia.calibrados == []


@pytest.mark.parametrize("politica, estado, campo", [
    (CalibrationPolicy.NEVER, {"allow_auto_calibration": True}, "requires_alternative"),
    (CalibrationPolicy.ASK, {}, "requires_confirmation"),
])
def test_la_politica_del_elemento_impide_calibrarlo(politica, estado, campo):
    estrategia = _Estrategia()

    resultado = _calibrador(estrategia, policy=politica).calibrate_element_if_needed(ELEMENTO, estado)

    assert resultado["success"] is False
    assert resultado[campo] is True
    assert estrategia.calibrados == []


def test_con_permiso_se_calibra_con_la_primera_estrategia_que_le_vale():
    no_vale, vale, sobra = _Estrategia(puede=False), _Estrategia(), _Estrategia()
    calibrador = _calibrador(no_vale, vale, sobra, policy=CalibrationPolicy.ASK)

    resultado = calibrador.calibrate_element_if_needed(ELEMENTO, {"allow_auto_calibration": True})

    assert resultado == {"success": True, "strategy": "doble"}
    assert (no_vale.calibrados, vale.calibrados, sobra.calibrados) == ([], [ELEMENTO], [])


def test_si_una_estrategia_falla_se_prueba_la_siguiente():
    falla, acierta = _Estrategia(resultado={"success": False, "error": "sin ventana"}), _Estrategia()
    calibrador = _calibrador(falla, acierta, policy=CalibrationPolicy.AUTOMATIC)

    resultado = calibrador.calibrate_element_if_needed(ELEMENTO, {})

    assert resultado["success"] is True
    assert (falla.calibrados, acierta.calibrados) == ([ELEMENTO], [ELEMENTO])


def test_sin_estrategia_que_acierte_ni_alternativa_el_elemento_queda_invalido():
    falla = _Estrategia(resultado={"success": False})
    calibrador = _calibrador(falla, policy=CalibrationPolicy.AUTOMATIC)

    resultado = calibrador.calibrate_element_if_needed(ELEMENTO, {})

    assert resultado["success"] is False
    assert resultado["requires_alternative"] is True
    assert calibrador.elements[ELEMENTO].calibration_status is CalibrationStatus.INVALID


def test_con_un_atajo_declarado_la_alternativa_es_el_teclado():
    falla = _Estrategia(puede=False)
    calibrador = _calibrador(
        falla, KeyboardShortcutStrategy(), policy=CalibrationPolicy.AUTOMATIC, alternatives=["ctrl+l"])

    resultado = calibrador.calibrate_element_if_needed(ELEMENTO, {})

    assert resultado["success"] is True
    assert resultado["strategy"] == "keyboard_shortcut"
    assert resultado["alternatives"] == ["ctrl+l"]
    assert falla.calibrados == []
