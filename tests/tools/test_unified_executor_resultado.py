# -*- coding: utf-8 -*-
"""
Como acaba un comando en la fachada (16.2.4, 16.2.5): una sola ejecucion, lo que
se dice y ``last_outcome``, que es de donde ``main.py`` saca si salio bien.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from src.brain.clarification import get_clarification_channel
from src.hands.actions.action_registry import ActionRegistry, ActionType
from src.tools.executor import UnifiedExecutor


@pytest.fixture(autouse=True)
def _sin_preguntas_pendientes():
    get_clarification_channel().cancel_pending()
    yield
    get_clarification_channel().cancel_pending()


@pytest.fixture
def ejecutor():
    """Fachada sobre un registro propio; ``registrar(resultado)`` anade la accion ``probar``."""
    fachada = UnifiedExecutor()
    fachada.registry = ActionRegistry()
    fachada.llamadas = []  # type: ignore[attr-defined]

    def registrar(resultado: Any, **campos: Any) -> None:
        llamadas: List[Any] = fachada.llamadas  # type: ignore[attr-defined]

        def probar(texto: str = "") -> Any:
            llamadas.append(texto)
            if isinstance(resultado, Exception):
                raise resultado
            return resultado

        fachada.registry.register_action(
            name="probar", description="Accion de prueba", action_type=ActionType.SYSTEM,
            parameters={"texto": {"type": "str", "required": False}}, **campos)(probar)

    fachada.registrar = registrar  # type: ignore[attr-defined]
    return fachada


@pytest.mark.parametrize("resultado, dicho, exito", [
    ("Ventana maximizada", "Ventana maximizada", True),
    (True, "", True),
    ({"success": True, "message": "Listo"}, "Listo", True),
    ({"success": False, "error": "no hay ventana"}, "no hay ventana", False),
    (False, "", False),
    (RuntimeError("se ha roto"), "se ha roto", False),
])
def test_cada_final_se_dice_y_se_anota_una_vez(ejecutor, resultado, dicho, exito):
    ejecutor.registrar(resultado)

    texto = ejecutor.process_and_execute("[CMD: probar('hola')]")

    assert dicho in texto
    assert ejecutor.last_outcome["success"] is exito
    assert ejecutor.last_outcome["command"] == "probar"
    assert ejecutor.llamadas == ["hola"]


def test_un_texto_sin_comando_no_deja_resultado(ejecutor):
    ejecutor.registrar("x")
    ejecutor.process_and_execute("[CMD: probar]")
    assert ejecutor.process_and_execute("Hola, dime.") == "Hola, dime."
    assert ejecutor.last_outcome is None


def test_una_accion_destructiva_pregunta_antes_y_no_cuenta_como_ejecutada(ejecutor):
    ejecutor.registrar("Borrado", tags=["destructive"])
    texto = ejecutor.process_and_execute("[CMD: probar]")
    assert texto.endswith("?")
    assert ejecutor.last_outcome is None
    assert ejecutor.llamadas == []


def test_un_comando_que_no_existe_se_dice_y_es_un_fallo(ejecutor):
    assert "no encontrado" in ejecutor.process_and_execute("[CMD: volar_a_la_luna]")
    assert ejecutor.last_outcome["success"] is False
