# -*- coding: ascii -*-
"""
Prueba de la propia aplicacion de botones (Qt sin pantalla).

Comprueba que hace lo que espera la prueba GUI real y que su registro de eventos,
la verdad independiente, es fiel. Multiplataforma; se salta si no hay PySide6.
"""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from tests.fixtures.gui_panels_app.app import (  # noqa: E402
    PAGINA_INICIO,
    PAGINA_PERFIL,
    PanelesWindow,
    crear_aplicacion,
)


@pytest.fixture
def ventana(tmp_path):
    ruta = tmp_path / "eventos.jsonl"
    crear_aplicacion(str(ruta))
    ventana = PanelesWindow(str(ruta))
    ventana.show()
    yield ventana
    ventana.close()


def _pulsar(boton):
    QTest.mouseClick(boton, Qt.MouseButton.LeftButton)


def _efectos(ventana):
    with open(ventana.ruta_eventos, encoding="utf-8") as fichero:
        eventos = [json.loads(linea) for linea in fichero if linea.strip()]
    return [e["control"] for e in eventos if e["tipo"] == "efecto"]


def test_perfil_tiene_vuelta_con_su_boton_atras(ventana):
    _pulsar(ventana.perfil)
    assert ventana.paginas.currentIndex() == PAGINA_PERFIL

    _pulsar(ventana.atras)
    assert ventana.paginas.currentIndex() == PAGINA_INICIO


def test_los_botones_inocuos_no_registran_efectos(ventana):
    for boton in (ventana.detalles, ventana.abrir_ayuda, ventana.avanzada):
        _pulsar(boton)

    assert not ventana.panel.isHidden()
    assert ventana.ayuda.isVisible()
    assert _efectos(ventana) == []


def test_los_botones_con_efecto_quedan_registrados(ventana):
    for boton in ventana.con_efecto:
        _pulsar(boton)

    assert _efectos(ventana) == ["Unirse a la llamada", "Eliminar cuenta"]
