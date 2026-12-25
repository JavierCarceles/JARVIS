# -*- coding: ascii -*-
"""
El puntero en Windows no siempre va a la primera (3.8.6.14.2).

En la prueba real del 25-12-2026 quedo a 2281 px de donde se pidio: un
movimiento del raton que estaba en cola lo devolvio a su sitio. Multiplataforma.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.desktop.platform_contract import PointerPosition
from src.desktop.platform_windows import WindowsDesktopAdapter


@pytest.mark.parametrize("posiciones, intentos, error", [
    ([(500, 400)], 1, 0),
    ([(9, 9), (500, 401)], 2, 1),
    ([(9, 9), (9, 9), (9, 9)], 3, 491),  # no hay manera: se dice, y quien llama no pulsa
])
def test_si_no_ha_llegado_se_vuelve_a_llevar(posiciones, intentos, error):
    adaptador = WindowsDesktopAdapter()
    adaptador._api = MagicMock()
    adaptador._display_for_point = lambda api, x, y: SimpleNamespace(display_id="1")
    adaptador._pointer = MagicMock(side_effect=[PointerPosition(x=x, y=y) for x, y in posiciones])

    resultado = adaptador.move_pointer(500, 400)

    assert resultado.ok
    assert adaptador._api.SetCursorPos.call_count == intentos
    assert resultado.details["error_px"] == error
