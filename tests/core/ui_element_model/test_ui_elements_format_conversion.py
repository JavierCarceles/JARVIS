# -*- coding: ascii -*-
"""
Conversion de lectura de los formatos de ``ui_elements`` que conviven (13.3).

``ui_elements_from_any`` lleva a ``UIElementData`` el diccionario por nombre
(``data/knowledge/applications.json`` y ``ui_knowledge`` de
``macros_coords.json``), la lista de diccionarios de las entidades y la lista
de ``UIElement`` del catalogo, sin perder campos y sin tocar el origen.
``ApplicationManager._reconstruct_ui_elements`` sigue rechazando lo que no es
su formato, pero ahora lo dice. Solo se leen ficheros del repositorio.
"""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path

import pytest

from src.core.ui_element_model import UIElementData, ui_elements_from_any
from src.hands.apps.applications_core import ApplicationCapability, ApplicationManager, UIElement

RAIZ = Path(__file__).resolve().parents[3]
APLICACIONES = RAIZ / "data" / "knowledge" / "applications.json"
MACROS = RAIZ / "tests" / "hands" / "calibration" / "fixtures" / "macros_coords_formato_oficial.json"


def _elementos_de_chrome() -> dict:
    return json.loads(APLICACIONES.read_text(encoding="utf-8"))["chrome"]["ui_elements"]


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


def test_el_diccionario_por_nombre_de_applications_json():
    antes = APLICACIONES.read_bytes()

    elementos = ui_elements_from_any(_elementos_de_chrome())

    assert all(isinstance(elemento, UIElementData) for elemento in elementos)
    assert [elemento.name for elemento in elementos] == [
        "address_bar", "new_tab_button", "refresh_button", "back_button", "forward_button"]
    assert (elementos[0].type, elementos[0].description) == ("input", "Barra de direcciones del navegador")
    assert APLICACIONES.read_bytes() == antes


def test_la_lista_de_diccionarios_de_las_entidades():
    datos = [
        {"name": "address_bar", "type": "input", "description": "Barra", "required_capability": "navigate"},
        {"name": "sin_tipo"},
        {"type": "button"},  # sin nombre no es un elemento
        "texto", 7, None,
    ]
    copia = copy.deepcopy(datos)

    elementos = ui_elements_from_any(datos)

    assert [(e.name, e.type, e.required_capability) for e in elementos] == [
        ("address_bar", "input", "navigate"),
        ("sin_tipo", "unknown", None),
    ]
    assert datos == copia


def test_la_lista_de_elementos_del_catalogo():
    elementos = ui_elements_from_any([
        UIElement(
            name="boton", type="button", description="Un boton",
            required_capability=ApplicationCapability.CLICK, coordinates={"x": 1, "y": 2}, screen=2,
        ),
        UIElement(name="campo", type="input"),
    ])

    assert [(e.name, e.type, e.required_capability) for e in elementos] == [
        ("boton", "button", "click"),
        ("campo", "input", None),
    ]
    assert (elementos[0].coordinates, elementos[0].screen) == ({"x": 1, "y": 2}, 2)
    assert elementos[0].is_calibrated() is True
    assert elementos[1].is_calibrated() is False


def test_el_conocimiento_de_macros_coords_conserva_lo_que_el_modelo_no_tiene():
    conocimiento = json.loads(MACROS.read_text(encoding="utf-8"))["ui_knowledge"]["chrome"]

    barra = ui_elements_from_any(conocimiento)[0]

    assert (barra.name, barra.type) == ("address_bar", "input")
    assert barra.confidence == pytest.approx(0.9)
    assert barra.calibration_data == {
        "calibration_strategy": "visual_detection",
        "alternatives": ["chrome.hotkey_ctrl_l"],
    }


def test_lo_que_ya_traia_datos_de_calibracion_los_conserva_junto_a_lo_demas():
    elemento = ui_elements_from_any([
        {"name": "boton", "type": "button", "calibration_data": {"s1": [1, 2]}, "alternatives": ["otro"]},
    ])[0]

    assert elemento.calibration_data == {"s1": [1, 2], "alternatives": ["otro"]}


@pytest.mark.parametrize("dato", [None, "address_bar", 7, 3.5, True, {"address_bar": "no es un objeto"}])
def test_lo_que_no_es_ningun_formato_no_da_elementos(dato):
    assert ui_elements_from_any(dato) == []


# ---------------------------------------------------------------------------
# El catalogo dice lo que rechaza
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("logging_habilitado")
class TestElRechazoSeDice:
    def test_un_formato_que_no_es_una_lista_se_rechaza_con_aviso(self, caplog):
        caplog.set_level(logging.WARNING)

        elementos = ApplicationManager._reconstruct_ui_elements(_elementos_de_chrome())

        assert elementos == []
        assert "formato dict no admitido" in caplog.text

    def test_un_elemento_sin_nombre_o_sin_tipo_se_descarta_con_aviso(self, caplog):
        caplog.set_level(logging.WARNING)

        elementos = ApplicationManager._reconstruct_ui_elements([
            {"name": "boton", "type": "button"},
            {"name": "sin_tipo"},
            "texto",
        ])

        assert [elemento.name for elemento in elementos] == ["boton"]
        avisos = [registro.getMessage() for registro in caplog.records if registro.levelno == logging.WARNING]
        assert len(avisos) == 2
        assert all("Elemento UI descartado" in aviso for aviso in avisos)

    def test_sin_elementos_guardados_no_hay_aviso(self, caplog):
        caplog.set_level(logging.WARNING)

        assert ApplicationManager._reconstruct_ui_elements(None) == []
        assert ApplicationManager._reconstruct_ui_elements([]) == []
        assert [registro for registro in caplog.records if registro.levelno == logging.WARNING] == []
