# -*- coding: utf-8 -*-
"""
Que dice la verificacion del puntero sobre el elemento que hay debajo: es el
control, no lo es, o no se puede saber. El escritorio es un doble que coloca el
puntero donde se le pide.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.desktop.platform_contract import Rect
from src.hands.calibration.coordinate_spaces import CoordinateSpace, PointerVerifier, SpaceBox, SpacePoint

ESPACIO = CoordinateSpace.DESKTOP_PIXELS
CONTROL = SpaceBox(100.0, 100.0, 160.0, 130.0, ESPACIO)
CENTRO = SpacePoint(130.0, 115.0, ESPACIO)


class _Escritorio:
    desktop_space = ESPACIO

    def __init__(self, caja_debajo: Rect) -> None:
        self.nodo = SimpleNamespace(bbox=caja_debajo, native_role="Button")
        self.punto = (0.0, 0.0)

    @staticmethod
    def _bien(valor: Any) -> Any:
        return SimpleNamespace(ok=True, value=valor, error=None)

    def is_foreground(self, window_id: int) -> bool:
        return True

    def move_pointer(self, x: float, y: float) -> Any:
        self.punto = (x, y)
        return self._bien(True)

    def get_pointer_position(self) -> Any:
        return self._bien(SimpleNamespace(x=self.punto[0], y=self.punto[1], coordinate_space=ESPACIO.value))

    def window_at_point(self, x: float, y: float) -> Any:
        return self._bien(SimpleNamespace(window_id=7, pid=1))

    def element_at_point(self, x: float, y: float) -> Any:
        return self._bien(self.nodo)


@pytest.mark.parametrize("debajo, elemento, seguro", [
    (Rect(100.0, 100.0, 160.0, 130.0), True, True),      # el propio control
    (Rect(115.0, 105.0, 145.0, 125.0), True, True),      # el icono que lleva dentro
    (Rect(0.0, 0.0, 1200.0, 800.0), None, True),         # el panel entero: no dice nada del control
    (Rect(125.0, 112.0, 400.0, 400.0), False, False),    # otro control encima
])
def test_un_contenedor_no_confirma_que_el_control_siga_ahi(debajo, elemento, seguro):
    resultado = PointerVerifier(adapter=_Escritorio(debajo)).move_and_verify(CENTRO, 7, expected_box=CONTROL)
    assert resultado.element_ok is elemento
    assert resultado.ok is seguro
