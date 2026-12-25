# -*- coding: ascii -*-
"""
Resolucion de la coordenada calibrada y del monitor (12.3).

``CoordinateManager`` con recursos en memoria: con un monitor pedido solo vale
el punto de ese monitor, sin monitor se usa el activo y, si no esta calibrado,
el primero que lo este (el unico fallback que tiene el codigo); un recurso que
no se puede usar o que no existe no da punto, y una calibracion sin
coordenadas no se guarda. No se lee ``macros_coords.json`` ni el escritorio.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Tuple

import pytest

from src.hands.calibration import coordinate_manager as modulo
from src.hands.calibration.coordinate_manager import (
    CalibrationStrategy,
    CoordinateManager,
    ResourceType,
    UIResource,
)

RECURSO = "app.boton"


def _recurso(coordenadas: Dict[int, Tuple[int, int]]) -> UIResource:
    return UIResource(
        id=RECURSO, name="boton", resource_type=ResourceType.ELEMENT, application="app",
        element_type="button", calibration_strategy=CalibrationStrategy.VISUAL_DETECTION,
        calibrated_coordinates=coordenadas, calibrated_regions={}, confidence=1.0,
        is_available=bool(coordenadas), is_calibrated=bool(coordenadas),
    )


def _gestor(*recursos: UIResource) -> CoordinateManager:
    gestor = CoordinateManager.__new__(CoordinateManager)  # sin leer macros_coords.json
    gestor.ui_resources = {recurso.id: recurso for recurso in recursos}
    return gestor


@pytest.fixture
def monitor_activo(monkeypatch):
    """Fija que monitor dice el sistema que esta activo."""
    def fijar(clave: Any) -> None:
        pantallas = SimpleNamespace(get_active_monitor=lambda: SimpleNamespace(screen_key=clave))
        monkeypatch.setattr(modulo, "get_screen_manager", lambda: pantallas)

    return fijar


@pytest.mark.parametrize("pedido, esperado", [
    (1, (10, 20)),
    (2, None),        # antes devolvia el punto del monitor 1
    ("2", None),
    ("no es un monitor", None),
])
def test_con_un_monitor_pedido_solo_vale_el_punto_de_ese_monitor(pedido, esperado):
    gestor = _gestor(_recurso({1: (10, 20)}))

    assert gestor.get_resource_coordinates(RECURSO, pedido) == esperado


def test_sin_monitor_pedido_se_usa_el_del_monitor_activo(monitor_activo):
    monitor_activo("s2")
    gestor = _gestor(_recurso({1: (10, 20), 2: (30, 40)}))

    assert gestor.get_resource_coordinates(RECURSO) == (30, 40)


def test_si_el_monitor_activo_no_esta_calibrado_se_usa_el_primero_que_lo_este(monitor_activo):
    monitor_activo("s3")
    gestor = _gestor(_recurso({2: (30, 40), 1: (10, 20)}))

    assert gestor.get_resource_coordinates(RECURSO) == (10, 20)


def test_un_recurso_sin_calibrar_o_desconocido_no_da_punto(monitor_activo):
    monitor_activo("s1")
    gestor = _gestor(_recurso({}))

    assert gestor.get_resource_coordinates(RECURSO) is None
    assert gestor.get_resource_coordinates(RECURSO, 1) is None
    assert gestor.get_resource_coordinates("app.otro") is None


def test_un_recurso_marcado_como_no_disponible_no_da_punto():
    recurso = _recurso({1: (10, 20)})
    recurso.is_available = False

    assert _gestor(recurso).get_resource_coordinates(RECURSO, 1) is None


@pytest.mark.parametrize("coordenadas", [{}, {"x": 5}, {"y": 5}, {"x": "a", "y": 2}, {"x": None, "y": 2}, None])
def test_una_calibracion_sin_coordenadas_no_se_guarda(monkeypatch, coordenadas):
    gestor = _gestor()
    monkeypatch.setattr(modulo, "get_coordinate_manager", lambda: gestor)

    assert modulo.save_calibration("boton", coordenadas) is False
    assert gestor.ui_resources == {}


def test_una_calibracion_con_su_punto_se_guarda(monkeypatch):
    gestor = _gestor()
    monkeypatch.setattr(modulo, "get_coordinate_manager", lambda: gestor)

    assert modulo.save_calibration("boton", {"application": "app", "x": 7, "y": 9}) is True
    assert gestor.get_resource_coordinates(RECURSO, 1) == (7, 9)
