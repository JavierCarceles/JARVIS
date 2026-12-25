# -*- coding: ascii -*-
"""
Monitores de ``ScreenManager`` fuera de Windows: los que hay, numerados como al mover
una ventana. Antes solo se sabian los de ``config.json``, que no define ninguno, y en
macOS quedaba uno de un pixel: "abre chrome en la otra pantalla" fallaba siempre.
El contrato de escritorio esta doblado: vale igual en Windows y en macOS.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.desktop.platform_contract import DESKTOP_POINTS, DisplayInfo, Rect
from src.desktop.screen_manager import ScreenManager


def _pantalla(display_id: str, izquierda: float, ancho: float, principal: bool = False) -> DisplayInfo:
    caja = Rect(izquierda, 0.0, izquierda + ancho, 900.0)
    return DisplayInfo(display_id=display_id, name="", bounds=caja, work_area=caja, pixel_width=int(ancho) * 2,
                       pixel_height=1800, scale_factor=2.0, is_primary=principal, coordinate_space=DESKTOP_POINTS)


@pytest.fixture
def gestor(monkeypatch) -> Any:
    nuevo = ScreenManager.__new__(ScreenManager)  # sin mirar los monitores de este equipo
    monkeypatch.setattr(nuevo, "get_platform_displays", lambda: [
        _pantalla("portatil", 0.0, 1440.0, principal=True), _pantalla("externa", -1920.0, 1920.0)])
    return nuevo


def test_son_los_del_sistema_de_izquierda_a_derecha_y_en_puntos(gestor):
    monitores = gestor._load_monitors_from_platform()

    assert [(m.monitor_id, m.device_name, m.left, m.right, m.width, m.is_primary) for m in monitores] == [
        (1, "externa", -1920, 0, 1920, False), (2, "portatil", 0, 1440, 1440, True)]
    # En puntos no hay nada que escalar: una captura del monitor mide lo mismo que el.
    assert {(m.scale_factor, m.coordinate_system) for m in monitores} == {(1.0, DESKTOP_POINTS)}


def test_sin_monitores_del_sistema_no_se_inventa_ninguno(gestor, monkeypatch):
    monkeypatch.setattr(gestor, "get_platform_displays", list)

    assert gestor._load_monitors_from_platform() == []
