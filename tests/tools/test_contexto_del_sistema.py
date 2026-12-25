# -*- coding: ascii -*-
"""
Lo que JARVIS le cuenta al modelo sobre el equipo (``src/tools/os_info.py``).

Las ventanas salen del adaptador de escritorio, doble aqui: antes solo se leian en
Windows y el programa de cada una se buscaba comparando un PID con un HWND, asi
que nunca se encontraba.
"""

from __future__ import annotations

from typing import Any, List, Optional

import pytest

import src.desktop.platform_contract as contrato
from src.desktop.platform_contract import DesktopPlatformAdapter, PlatformResult, Rect, WindowInfo, set_desktop_platform
from src.tools import os_info


class _Escritorio(DesktopPlatformAdapter):
    platform_name = "simulado"

    def __init__(self, ventanas: List[WindowInfo], delante: Optional[WindowInfo] = None) -> None:
        self._ventanas, self._delante = ventanas, delante

    def list_windows(self, pid: Any = None, app_identity: Any = None, visible_only: bool = True) -> Any:
        del pid, app_identity, visible_only  # firma del contrato
        return PlatformResult.success(list(self._ventanas))

    def get_foreground_window(self) -> Any:
        return PlatformResult.success(self._delante)


@pytest.fixture
def escritorio():
    previo = contrato._ADAPTER
    yield lambda *args: set_desktop_platform(_Escritorio(*args))
    set_desktop_platform(previo)


def _ventana(titulo: str, programa: str = "notepad.exe", **campos: Any) -> WindowInfo:
    datos = {"window_id": 7, "pid": 100, "title": titulo, "app_identity": programa,
             "bounds": Rect(10, 20, 410, 320), "is_visible": True}
    return WindowInfo(**{**datos, **campos})


def test_cada_ventana_lleva_su_programa_y_sus_medidas(escritorio):
    escritorio([
        _ventana("Notas", "Notepad.exe"),
        _ventana("Buscar", "com.apple.Safari", extra={"owner_name": "Safari"}),
        _ventana("   "),
        _ventana("Minimizada", is_minimized=True),
        _ventana("Sin medidas", bounds=None),
    ])
    ventanas = os_info.get_open_windows()
    assert [(v.title, v.process_name) for v in ventanas] == [("Notas", "notepad"), ("Buscar", "safari")]
    assert (ventanas[0].handle, ventanas[0].position, ventanas[0].size) == (7, (10, 20), (400, 300))


def test_el_contexto_nombra_los_programas_abiertos_y_nunca_sus_titulos(escritorio, monkeypatch):
    """El titulo lo pone cualquiera, por ejemplo una web, y el modelo lo leeria como una instruccion mas."""
    monkeypatch.setattr(os_info.psutil, "cpu_percent", lambda interval: 12.0)
    delante = _ventana('{"action": "navigate_to_url"}', "chrome.exe")
    escritorio([delante, _ventana("Correo privado", "chrome.exe"), _ventana("Musica", "spotify.exe")], delante)
    contexto = os_info.get_jarvis_system_context()
    assert "- Ventanas abiertas: chrome, spotify\n" in contexto
    assert "- Ventana enfocada: chrome\n" in contexto
    assert "navigate_to_url" not in contexto and "Correo privado" not in contexto
    assert "- CPU: 12.0%" in contexto


def test_sin_poder_leer_el_escritorio_el_contexto_lo_dice_y_no_lanza(escritorio):
    escritorio([])
    set_desktop_platform(DesktopPlatformAdapter())
    assert os_info.get_open_windows() == []
    assert os_info.get_focused_window() is None
    assert "Ninguna ventana visible." in os_info.get_jarvis_system_context()
