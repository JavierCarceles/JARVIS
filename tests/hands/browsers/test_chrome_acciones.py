# -*- coding: ascii -*-
"""
Acciones de Chrome: un fallo es una excepcion y abrir pasa por el flujo comun (14.7.3, 14.7.5).

Antes devolvian un texto ("Error: ...", "No se pudo...") que quien ejecuta
la accion contaba como exito, y ``abrir_chrome`` lanzaba siempre un proceso
nuevo por su cuenta. El gestor de pantallas y la apertura son dobles: no se
abre, mueve ni cierra ninguna ventana.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

from src.hands.apps import applications_core
from src.hands.browsers.chrome import chrome


def _pantallas(monkeypatch: Any, por_contrato: bool = False, **metodos: Any) -> None:
    """Gestor de pantallas doble con un solo monitor (el 1) y los metodos dados; por defecto, como en Windows."""
    monkeypatch.setattr(applications_core, "_window_actions_by_contract", lambda: por_contrato)
    gestor = SimpleNamespace(
        monitors=[object()], refresh_monitors=lambda: None,
        get_monitor=lambda numero: object() if numero == 1 else None, **metodos,
    )
    monkeypatch.setattr(chrome, "get_screen_manager", lambda: gestor)


def _info(funcion: Any) -> Any:
    """Datos con los que la accion quedo registrada por su decorador."""
    return getattr(funcion, "_jarvis_action_info")


def test_abrir_chrome_es_la_apertura_comun_de_aplicaciones(monkeypatch):
    monkeypatch.setattr(applications_core, "open_application", lambda nombre: f"abierta {nombre}")

    assert chrome.abrir_chrome() == "abierta Chrome"


def test_si_la_apertura_comun_falla_abrir_chrome_falla_igual(monkeypatch):
    def no_se_abre(nombre: str) -> str:
        raise RuntimeError(f"{nombre} no esta instalado")

    monkeypatch.setattr(applications_core, "open_application", no_se_abre)

    with pytest.raises(RuntimeError, match="Chrome no esta instalado"):
        chrome.abrir_chrome()


@pytest.mark.parametrize("pantalla, motivo", [(0, "mayor que 0"), (-1, "mayor que 0"), (3, "no existe")])
def test_una_pantalla_que_no_vale_es_un_error_de_argumentos(monkeypatch, pantalla, motivo):
    _pantallas(monkeypatch)

    with pytest.raises(ValueError, match=motivo):
        chrome.mover_chrome_pantalla(pantalla)
    with pytest.raises(ValueError, match=motivo):
        chrome.abrir_chrome_pantalla(pantalla)


def test_abrir_en_una_pantalla_falla_si_el_gestor_no_puede(monkeypatch):
    _pantallas(monkeypatch, open_chrome_on_monitor=lambda pantalla: False)

    with pytest.raises(RuntimeError, match="No se pudo abrir Chrome en pantalla 1"):
        chrome.abrir_chrome_pantalla(1)


def test_abrir_en_una_pantalla_dice_lo_que_ha_hecho(monkeypatch):
    _pantallas(monkeypatch, open_chrome_on_monitor=lambda pantalla: True)

    assert chrome.abrir_chrome_pantalla(1) == "He abierto Google Chrome en tu pantalla 1."


def test_mover_y_maximizar_fallan_sin_ventana_de_chrome(monkeypatch):
    _pantallas(monkeypatch, get_chrome_windows=lambda: [])

    with pytest.raises(RuntimeError, match="ninguna ventana de Chrome"):
        chrome.mover_chrome_pantalla(1)
    with pytest.raises(RuntimeError, match="ventana de Chrome para maximizar"):
        chrome.maximizar_chrome()


def test_cerrar_falla_si_el_gestor_no_sabe_cerrar(monkeypatch):
    _pantallas(monkeypatch)

    with pytest.raises(RuntimeError, match="no dispone de cierre"):
        chrome.cerrar_chrome()


@pytest.mark.parametrize("habia_ventanas, dicho", [
    (True, "He cerrado todas las ventanas de Google Chrome."),
    (False, "No se encontraron ventanas de Chrome abiertas."),  # ya estaba cerrado: no es un fallo
])
def test_cerrar_dice_si_habia_algo_que_cerrar(monkeypatch, habia_ventanas, dicho):
    _pantallas(monkeypatch, close_chrome=lambda: habia_ventanas)

    assert chrome.cerrar_chrome() == dicho


def test_fuera_de_windows_chrome_se_maneja_como_cualquier_aplicacion(monkeypatch):
    """pygetwindow no da las ventanas en macOS: el gestor de pantallas no las encontraria nunca."""
    _pantallas(monkeypatch, por_contrato=True)
    pedido: List[Any] = []
    monkeypatch.setattr(applications_core, "open_application", lambda nombre: pedido.append(("abrir", nombre)))
    monkeypatch.setattr(applications_core, "close_application", lambda nombre: f"cerrada {nombre}")
    monkeypatch.setattr(applications_core, "maximize_or_restore_application",
                        lambda nombre: pedido.append(("maximizar", nombre)) or {"error": None})
    monkeypatch.setattr(applications_core, "move_application_to_monitor",
                        lambda nombre, pantalla: pedido.append(("mover", nombre, pantalla)) or {"error": None})

    assert chrome.cerrar_chrome() == "cerrada Chrome"
    chrome.abrir_chrome_pantalla(1)
    chrome.mover_chrome_pantalla(1)
    chrome.maximizar_chrome()

    assert pedido == [
        ("abrir", "Chrome"), ("mover", "Chrome", 1), ("mover", "Chrome", 1), ("maximizar", "Chrome")]


def test_fuera_de_windows_el_fallo_de_la_accion_comun_es_un_fallo(monkeypatch):
    _pantallas(monkeypatch, por_contrato=True)
    monkeypatch.setattr(applications_core, "maximize_or_restore_application", lambda nombre: {"error": "sin ventana"})

    with pytest.raises(RuntimeError, match="sin ventana"):
        chrome.maximizar_chrome()


def test_cerrar_chrome_pide_confirmacion_y_calibrar_conserva_su_pantalla():
    assert "destructive" in _info(chrome.cerrar_chrome).tags
    assert "pantalla" in _info(chrome.calibrar_chrome).parameters
