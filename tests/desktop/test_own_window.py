# -*- coding: ascii -*-
"""
La ventana desde la que corre JARVIS (src/desktop/own_window.py): los procesos
que lo han lanzado son los de verdad. Que se hace con ella lo prueba el teclado
(tests/hands/input/keyboard/test_teclado_contrato.py). Vale en Windows y en macOS.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

from src.desktop import own_window


def test_el_proceso_que_lanzo_estas_pruebas_es_un_antepasado():
    antepasados = own_window._ancestors()

    assert os.getppid() in antepasados
    assert os.getpid() not in antepasados
    assert all(nombre == nombre.lower() for nombre in antepasados.values())


def test_la_ventana_de_otro_programa_no_es_la_de_jarvis():
    assert own_window.runs_jarvis(SimpleNamespace(window_id=1, pid=999_999_999), closing=True) is False
    assert own_window.runs_jarvis(None, closing=True) is False
