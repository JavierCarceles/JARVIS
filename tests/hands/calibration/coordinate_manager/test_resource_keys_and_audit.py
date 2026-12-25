# -*- coding: ascii -*-
"""
Claves de recursos, estado de un elemento y auditoria de lo heredado (13.2, 13.4).

``CoordinateManager`` con recursos en memoria y monitores dobles: la misma
clave vale con cualquier forma de nombrar la aplicacion, un elemento
desconocido se distingue de uno sin calibrar, y la auditoria dice que
calibraciones heredadas no encajan con este equipo sin tocar nada. No se lee
``macros_coords.json`` ni el escritorio.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from src.desktop.screen_manager import MonitorInfo
from src.hands.calibration.coordinate_manager import (
    ELEMENT_CALIBRATED,
    ELEMENT_KNOWN,
    ELEMENT_UNKNOWN,
    CalibrationStrategy,
    CoordinateManager,
    ResourceType,
    UIResource,
)


def _recurso(clave: str, coordenadas: Dict[int, Tuple[int, int]], **metadata: Any) -> UIResource:
    aplicacion, _, elemento = clave.rpartition(".")
    return UIResource(
        id=clave, name=elemento, resource_type=ResourceType.ELEMENT, application=aplicacion,
        element_type="button", calibration_strategy=CalibrationStrategy.VISUAL_DETECTION,
        calibrated_coordinates=coordenadas, calibrated_regions={}, confidence=1.0,
        is_available=bool(coordenadas), is_calibrated=bool(coordenadas), metadata=metadata,
    )


def _monitor(numero: int, izquierda: int) -> MonitorInfo:
    return MonitorInfo(
        handle=numero, left=izquierda, top=0, right=izquierda + 1920, bottom=1080,
        width=1920, height=1080, monitor_id=numero, index=numero,
    )


def _gestor(recursos: List[UIResource], monitores: Any = ()) -> CoordinateManager:
    gestor = CoordinateManager.__new__(CoordinateManager)  # sin leer macros_coords.json
    gestor.ui_resources = {recurso.id: recurso for recurso in recursos}
    gestor.screen_manager = SimpleNamespace(monitors=list(monitores))
    return gestor


# ---------------------------------------------------------------------------
# Claves
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("clave", [
    "chrome.address_bar", "Chrome.address_bar", "Google Chrome.address_bar",
    "app_chrome.address_bar", "CHROME.Address_Bar", "  chrome.address_bar  ",
])
def test_cualquier_forma_de_nombrar_la_aplicacion_da_el_mismo_recurso(clave):
    barra = _recurso("chrome.address_bar", {1: (10, 20)})
    gestor = _gestor([barra, _recurso("notepad.menu", {1: (1, 1)})])

    assert gestor.get_ui_resource(clave) is barra
    assert gestor.has_resource(clave) is True


@pytest.mark.parametrize("clave", ["", "address_bar", ".address_bar", "edge.address_bar", "chrome.otro"])
def test_una_clave_que_no_es_de_ese_recurso_no_lo_devuelve(clave):
    gestor = _gestor([_recurso("chrome.address_bar", {1: (10, 20)})])

    assert gestor.get_ui_resource(clave) is None


def test_la_clave_exacta_gana_a_la_normalizada():
    exacta = _recurso("Chrome.address_bar", {1: (5, 5)})
    gestor = _gestor([exacta, _recurso("chrome.address_bar", {1: (10, 20)})])

    assert gestor.get_ui_resource("Chrome.address_bar") is exacta


def test_el_nombre_en_espanol_de_una_aplicacion_resuelve_su_clave_guardada():
    menu = _recurso("notepad.menu", {1: (1, 1)})

    assert _gestor([menu]).get_ui_resource("Bloc de notas.menu") is menu


# ---------------------------------------------------------------------------
# Estado de un elemento
# ---------------------------------------------------------------------------


def test_se_distingue_calibrado_conocido_y_desconocido():
    gestor = _gestor([
        _recurso("chrome.address_bar", {1: (10, 20)}),
        _recurso("chrome.search_button", {}),
    ])

    assert gestor.element_status("Google Chrome", "address_bar") == ELEMENT_CALIBRATED
    assert gestor.element_status("Google Chrome", "search_button") == ELEMENT_KNOWN
    assert gestor.element_status("Google Chrome", "no_existe") == ELEMENT_UNKNOWN
    assert gestor.element_status("Otra", "address_bar") == ELEMENT_UNKNOWN


# ---------------------------------------------------------------------------
# Auditoria de lo heredado
# ---------------------------------------------------------------------------


def _problemas(gestor: CoordinateManager) -> List[Tuple[str, str]]:
    return [(hallazgo["resource_id"], hallazgo["problem"]) for hallazgo in gestor.audit_legacy_calibrations()]


def test_sin_nada_que_objetar_la_auditoria_no_dice_nada():
    gestor = _gestor(
        [_recurso("chrome.address_bar", {1: (100, 200), 2: (2000, 200)}, type="input")],
        monitores=[_monitor(1, 0), _monitor(2, 1920)],
    )

    assert gestor.audit_legacy_calibrations() == []


def test_una_coordenada_de_un_monitor_que_no_existe():
    gestor = _gestor(
        [_recurso("chrome.address_bar", {1: (100, 200), 2: (2000, 200)}, type="input")],
        monitores=[_monitor(1, 0)],
    )

    assert gestor.audit_legacy_calibrations() == [{
        "resource_id": "chrome.address_bar", "problem": "monitor_missing",
        "detail": "s2 no existe en este equipo",
    }]


def test_un_punto_que_queda_fuera_de_su_monitor():
    gestor = _gestor(
        [_recurso("chrome.address_bar", {1: (3582, 339)}, type="input")],
        monitores=[_monitor(1, 0), _monitor(2, 1920)],
    )

    assert gestor.audit_legacy_calibrations() == [{
        "resource_id": "chrome.address_bar", "problem": "point_outside_monitor",
        "detail": "(3582, 339) queda fuera de s1",
    }]


def test_lo_conocido_sin_coordenadas_y_las_coordenadas_de_algo_desconocido():
    gestor = _gestor(
        [
            _recurso("chrome.search_button", {}, type="button"),
            _recurso("supercomplete.chat", {1: (10, 10)}, source="macros_coords.json"),
        ],
        monitores=[_monitor(1, 0)],
    )

    assert _problemas(gestor) == [
        ("chrome.search_button", "uncalibrated"),
        ("supercomplete.chat", "unknown_element"),
    ]


def test_sin_monitores_enumerados_no_se_juzga_la_posicion():
    gestor = _gestor([_recurso("chrome.address_bar", {7: (99999, 99999)}, type="input")])

    assert gestor.audit_legacy_calibrations() == []


def test_los_recursos_de_los_perfiles_locales_no_se_auditan():
    del_almacen = _recurso("chrome.boton", {5: (1, 1)}, source=CoordinateManager.STORE_RESOURCE_SOURCE)

    assert _gestor([del_almacen], monitores=[_monitor(1, 0)]).audit_legacy_calibrations() == []


def test_la_auditoria_no_cambia_ningun_recurso():
    recursos = [
        _recurso("chrome.address_bar", {2: (1, 1)}, type="input"),
        _recurso("supercomplete.chat", {1: (-5, 10)}, source="macros_coords.json"),
    ]
    gestor = _gestor(recursos, monitores=[_monitor(1, 0)])
    antes = copy.deepcopy(gestor.ui_resources)

    assert len(gestor.audit_legacy_calibrations()) == 3
    assert gestor.ui_resources == antes
