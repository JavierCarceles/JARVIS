# -*- coding: ascii -*-
"""
Heuristica de la busqueda A*: valores, robustez y cache (8.2).

``Heuristic`` sola, sin grafo: para el objetivo "alcanzar un nodo" que usa el
grafo cada tipo da un valor constante que no depende del nodo (A* ordena como
Dijkstra); una funcion propia que lanza o devuelve un valor no valido cuenta
como 0 y no puede cambiar el estado de quien llama; el peso no valido pasa a 1;
y la estimacion de navegacion es 0 cuando ya se esta en la URL destino.
"""

from __future__ import annotations

import math
from typing import Any, List

import pytest

from src.hands.planner.heuristic import Heuristic, HeuristicFactory, HeuristicType
from src.hands.planner.node import Goal, Node, NodeType

NODOS = {node_id: Node(id=node_id, type=NodeType.STATE, name=node_id) for node_id in ("a", "b")}


def _alcanzar(node_id: str = "b") -> Goal:
    return Goal(id=f"goal_{node_id}", type="reach_node", target=node_id, description=f"Alcanzar {node_id}")


def _navegar(url: str = "https://example.com/a") -> Goal:
    return Goal(id="ir", type="navigate", target=url, description="Ir a la pagina")


# ---------------------------------------------------------------------------
# Objetivo "alcanzar un nodo": valor constante
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tipo, esperado", [
    (HeuristicType.ZERO, 0.0),
    (HeuristicType.UNIFORM, 1.0),
    (HeuristicType.MANHATTAN, 1.0),
    (HeuristicType.EUCLIDEAN, 0.70710678118),
    (HeuristicType.GOAL_DISTANCE, 0.0),
    (HeuristicType.CAPABILITY_BASED, 0.0),
    (HeuristicType.STATE_SIMILARITY, 0.0),
])
def test_para_alcanzar_un_nodo_la_estimacion_es_constante_y_no_depende_del_nodo(tipo, esperado):
    heuristica = Heuristic(tipo)

    en_a = heuristica.estimate_cost("a", {"x": 1}, _alcanzar(), NODOS)
    en_b = heuristica.estimate_cost("b", {"x": 1}, _alcanzar(), NODOS)

    assert math.isfinite(en_a)
    assert en_a == pytest.approx(esperado)
    assert en_b == pytest.approx(esperado)


@pytest.mark.parametrize("peso, esperado", [(2.5, 2.5), (0, 0.0), (-1, 1.0), (float("nan"), 1.0), ("x", 1.0), (None, 1.0)])
def test_el_peso_multiplica_y_uno_no_valido_pasa_a_uno(peso, esperado):
    heuristica = Heuristic(HeuristicType.UNIFORM, peso)

    assert heuristica.estimate_cost("a", {}, _alcanzar(), NODOS) == pytest.approx(esperado)


@pytest.mark.parametrize("estado, nodos", [(None, None), ("no es un estado", NODOS), ({}, "no son nodos")])
def test_sin_estado_o_sin_nodos_no_falla(estado, nodos):
    assert Heuristic(HeuristicType.GOAL_DISTANCE).estimate_cost("a", estado, _alcanzar(), nodos) == pytest.approx(0.0)


@pytest.mark.parametrize("nombre, tipo", [
    ("uniform_cost", HeuristicType.UNIFORM),
    ("ZERO", HeuristicType.ZERO),
    ("goal-distance", HeuristicType.GOAL_DISTANCE),
    ("no_existe", HeuristicType.GOAL_DISTANCE),
])
def test_el_tipo_admite_nombres_y_uno_desconocido_es_distancia_al_objetivo(nombre, tipo):
    assert Heuristic(nombre).heuristic_type is tipo


# ---------------------------------------------------------------------------
# Funcion propia
# ---------------------------------------------------------------------------


def _lanza(*_argumentos: Any) -> float:
    raise RuntimeError("heuristica rota")


def _devuelve(valor: Any) -> Any:
    """Funcion de heuristica que ignora sus argumentos y devuelve ``valor``."""
    return lambda *_argumentos: valor


@pytest.mark.parametrize("funcion", [
    _lanza, _devuelve(float("nan")), _devuelve(float("inf")), _devuelve(-1), _devuelve("x"), _devuelve(None),
])
def test_una_funcion_propia_que_falla_o_devuelve_un_valor_no_valido_cuenta_como_cero(funcion):
    heuristica = HeuristicFactory.create_custom_heuristic(funcion)

    assert heuristica.estimate_cost("a", {}, _alcanzar(), NODOS) == pytest.approx(0.0)


def test_la_funcion_propia_no_puede_cambiar_el_estado_de_quien_llama():
    def ensucia(*argumentos: Any) -> float:
        state = argumentos[1]
        state["nuevo"] = True
        state["lista"].append("x")
        return 2.0

    estado = {"lista": ["a"]}

    assert HeuristicFactory.create_custom_heuristic(ensucia, 2.0).estimate_cost("a", estado, _alcanzar(), NODOS) \
        == pytest.approx(4.0)
    assert estado == {"lista": ["a"]}


def test_la_funcion_propia_debe_ser_invocable():
    no_es_funcion: Any = "no es una funcion"

    with pytest.raises(TypeError):
        HeuristicFactory.create_custom_heuristic(no_es_funcion)


def test_la_misma_consulta_se_responde_de_la_cache_y_sin_cache_se_recalcula():
    llamadas: List[str] = []

    def cuenta(*argumentos: Any) -> float:
        llamadas.append(argumentos[0])
        return 1.0

    objetivo = _alcanzar()
    con_cache = Heuristic(HeuristicType.ZERO, 1.0, cuenta)
    sin_cache = Heuristic(HeuristicType.ZERO, 1.0, cuenta, max_cache_size=0)
    for heuristica in (con_cache, con_cache, sin_cache, sin_cache):
        heuristica.estimate_cost("a", {"x": 1}, objetivo, NODOS)

    assert llamadas == ["a", "a", "a"]
    con_cache.estimate_cost("a", {"x": 2}, objetivo, NODOS)  # otro estado, otra entrada
    assert len(llamadas) == 4


# ---------------------------------------------------------------------------
# Objetivo de navegacion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url_actual", ["https://example.com/a", "https://example.com/a/"])
def test_ya_en_la_url_destino_no_queda_nada_por_hacer(url_actual):
    heuristica = Heuristic(HeuristicType.GOAL_DISTANCE)

    assert heuristica.estimate_cost("a", {"current_url": url_actual}, _navegar(), NODOS) == pytest.approx(0.0)


@pytest.mark.parametrize("estado", [{}, {"current_url": "https://otra.example"}])
def test_fuera_de_la_url_destino_queda_trabajo(estado):
    heuristica = Heuristic(HeuristicType.GOAL_DISTANCE)

    assert heuristica.estimate_cost("a", estado, _navegar(), NODOS) > 0.0
