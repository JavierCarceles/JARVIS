# -*- coding: ascii -*-
"""
Consolas y descubrimiento de aplicaciones en macOS del gestor de calibracion (12.2, 12.8).

Una consola se puede descubrir y abrir, pero no se calibra: lo que se escribe
en ella se ejecuta. En macOS las aplicaciones salen de los bundles ``.app``
(no hay PowerShell ni menu Inicio). El limite con el sistema es un doble: no
se lee ninguna carpeta ni se lanza ningun proceso.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from src.hands.calibration import calibration_manager
from src.hands.calibration.calibration_manager import CalibrationManager


@pytest.fixture
def manager() -> CalibrationManager:
    with patch.object(calibration_manager, "get_screen_manager", return_value=MagicMock()), \
         patch.object(calibration_manager, "get_calibration_config", return_value=MagicMock()), \
         patch("src.hands.calibration.universal_visual_calibrator.UniversalVisualCalibrator",
               return_value=MagicMock()):
        gestor = CalibrationManager()
    # Sin metadatos de instalacion: no se consulta PowerShell al filtrar nombres.
    gestor._application_metadata_loaded = True
    return gestor


class _Bundles:
    """Limite con macOS: carpetas ``.app`` y su Info.plist, sin leer el disco."""

    def __init__(self, bundles: Dict[str, Dict[str, Any]]) -> None:
        self.bundles = bundles

    def list_application_bundles(self) -> List[str]:
        return list(self.bundles)

    def read_info_plist(self, bundle_path: str) -> Dict[str, Any]:
        return self.bundles[bundle_path]


# ---------------------------------------------------------------------------
# Consolas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("nombre", [
    "cmd", "Command Prompt", "S\u00edmbolo del sistema", "Windows Terminal", "Terminal",
    "PowerShell 7 (x64)", "iTerm",
])
def test_una_consola_no_se_calibra(manager, nombre):
    decision = manager._calibration_policy_check({"name": nombre, "app_id": ""})

    assert decision.allowed is False
    assert decision.checks == {"console": True}
    assert decision.reason == "Las consolas no se calibran"


@pytest.mark.parametrize("nombre", ["cmd", "Command Prompt", "Windows Terminal", "Terminal"])
def test_una_consola_si_se_descubre_para_poder_abrirla(manager, nombre):
    assert manager._should_ignore_application(nombre) is False


@pytest.mark.parametrize("nombre", ["Notepad", "Calculadora", "Safari", "Terminator Pro"])
def test_una_aplicacion_normal_no_pasa_por_consola(manager, nombre):
    assert manager._is_console_application(nombre) is False
    assert manager._calibration_policy_check({"name": nombre, "app_id": ""}).allowed is True


# ---------------------------------------------------------------------------
# Descubrimiento en macOS
# ---------------------------------------------------------------------------


def test_en_macos_las_aplicaciones_salen_de_los_bundles(manager):
    limite = _Bundles({
        "/Applications/Safari.app": {"CFBundleName": "Safari", "CFBundleIdentifier": "com.apple.Safari"},
        "/Applications/Notes.app": {
            "CFBundleDisplayName": "Notas", "CFBundleName": "Notes", "CFBundleIdentifier": "com.apple.Notes"},
        "/Applications/Sin plist.app": {},
        # Repetida en otra carpeta: sale una sola vez.
        "/System/Applications/Safari.app": {"CFBundleName": "Safari", "CFBundleIdentifier": "com.apple.Safari"},
        # Herramientas sobre las que no se actua y el editor de desarrollo.
        "/System/Applications/Utilities/Keychain Access.app": {"CFBundleName": "Keychain Access"},
        "/System/Applications/Utilities/Activity Monitor.app": {"CFBundleName": "Activity Monitor"},
        "/Applications/Visual Studio Code.app": {
            "CFBundleName": "Code", "CFBundleIdentifier": "com.microsoft.VSCode"},
    })

    aplicaciones = manager._discover_macos_applications(limite)

    assert aplicaciones == [
        {"name": "Notas", "app_id": "com.apple.Notes", "path": "/Applications/Notes.app", "source": "bundle"},
        {"name": "Safari", "app_id": "com.apple.Safari", "path": "/Applications/Safari.app", "source": "bundle"},
        {"name": "Sin plist", "app_id": "", "path": "/Applications/Sin plist.app", "source": "bundle"},
    ]


def test_en_macos_el_descubrimiento_no_lanza_powershell(manager, monkeypatch):
    def no_debe_llamarse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("en macOS no se lanza ningun proceso para descubrir aplicaciones")

    monkeypatch.setattr(calibration_manager, "_sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(calibration_manager.subprocess, "run", no_debe_llamarse)
    monkeypatch.setattr(manager, "_discover_macos_applications", lambda: [{"name": "Notas"}])

    assert manager.discover_applications() == [{"name": "Notas"}]


def test_calibrar_todo_sin_aplicaciones_dice_por_que(manager, monkeypatch):
    monkeypatch.setattr(manager, "discover_applications", lambda: [])

    informe = manager.calibrate_all_applications()

    assert informe["success"] is False
    assert informe["error"] == "No se encontraron aplicaciones para calibrar"
