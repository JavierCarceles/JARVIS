# -*- coding: utf-8 -*-
"""Nombres y firmas que otros modulos y scripts usan desde fuera: no cambian sin querer (16.4.5)."""

from __future__ import annotations

import inspect

import pytest

import src.hands.planner as planificador
import src.tools as herramientas
from src.brain.llm import Brain
from src.hands.actions import action_registry
from src.hands.actions.executor import Executor
from src.tools.executor import UnifiedExecutor, get_executor


@pytest.mark.parametrize("nombre", sorted(planificador._LAZY_EXPORTS))
def test_lo_que_exporta_el_planificador_existe(nombre):
    assert getattr(planificador, nombre) is not None


@pytest.mark.parametrize("nombre", sorted(herramientas.__all__))
def test_lo_que_exportan_las_herramientas_existe(nombre):
    assert getattr(herramientas, nombre) is not None


def test_solo_hay_un_registro_de_acciones():
    assert herramientas.get_action_registry() is action_registry.get_action_registry()
    assert herramientas.ActionRegistry is action_registry.ActionRegistry
    assert get_executor().registry is action_registry.get_action_registry()


@pytest.mark.parametrize("funcion, parametros", [
    (UnifiedExecutor.process_and_execute, ["self", "llm_response", "state"]),
    (UnifiedExecutor.execute_goal, ["self", "goal"]),
    (Executor.process_and_execute, ["self", "llm_response"]),
    (Brain.think, ["self", "prompt", "use_legacy_execution"]),
    (Brain.process_action_response, ["self", "llm_response"]),
    (get_executor, []),
])
def test_las_firmas_de_siempre(funcion, parametros):
    assert list(inspect.signature(funcion).parameters) == parametros


def test_la_ejecucion_heredada_del_cerebro_pasa_por_la_fachada(monkeypatch):
    """Sin esa via unica, ``use_legacy_execution`` se saltaba la confirmacion y la puerta de preflight."""
    import src.tools.executor as fachada

    pedidos = []
    monkeypatch.setattr(fachada, "get_executor", lambda: type(
        "Fachada", (), {"process_and_execute": lambda self, comando: pedidos.append(comando) or "Cerrada."})())
    cerebro = Brain.__new__(Brain)
    cerebro.action_registry = action_registry.get_action_registry()

    assert cerebro.process_action_response(
        '{"action": "close_application", "parameters": {"app_name": "Spotify"}}') == "Cerrada."
    assert pedidos == ["[CMD: close_application({'app_name': 'Spotify'})]"]
