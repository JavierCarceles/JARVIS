# -*- coding: ascii -*-
"""
Clave con la que se guarda la calibracion de cada aplicacion.

Los nombres de una misma aplicacion dan la misma clave y los de aplicaciones
distintas no la comparten: con una comparacion por trozos, Notepad++ usaba la
calibracion del Bloc de notas y "Knowledge Base" la de Edge. Multiplataforma.
"""

from __future__ import annotations

import pytest

from src.hands.calibration.calibration_manager import CalibrationManager

_clave = CalibrationManager._get_storage_application_key


@pytest.mark.parametrize(("nombres", "clave"), [
    (("Chrome", "Google Chrome", "el Chrome"), "chrome"),
    (("Edge", "Microsoft Edge"), "edge"),
    (("Notepad", "Bloc de notas", "el bloc de notas"), "notepad"),
    (("Calculadora", "la calculadora", "Windows Calculator"), "calculator"),
    (("S\u00edmbolo del sistema", "cmd"), "cmd"),
    (("Discord", "el discord"), "discord"),
])
def test_los_nombres_de_una_aplicacion_dan_la_misma_clave(nombres, clave):
    assert {_clave(nombre) for nombre in nombres} == {clave}


@pytest.mark.parametrize(("nombre", "de_otra"), [
    ("Notepad++", "notepad"),
    ("Paint.NET", "paint"),
    ("Knowledge Base", "edge"),
    ("Hedgewars", "edge"),
    ("Internet Explorer", "explorer"),
])
def test_una_aplicacion_no_usa_la_calibracion_de_otra_por_parecerse_el_nombre(nombre, de_otra):
    assert _clave(nombre) != de_otra
    assert _clave(nombre)


def test_sin_nombre_no_hay_clave():
    assert _clave("") == ""
    assert _clave(None) == ""


def test_un_articulo_solo_no_deja_el_nombre_vacio():
    assert _clave("La") == "la"
