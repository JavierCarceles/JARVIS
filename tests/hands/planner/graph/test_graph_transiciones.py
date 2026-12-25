# -*- coding: ascii -*-
"""
Transiciones del grafo de estados: efectos, busqueda y constructor (6.1-6.3, 6.7, 7.2, 8.4).

Grafos pequenos construidos a mano, sin planificador ni acciones: un efecto
declarado como texto se aplica al recorrer la arista (con sus hechos contrarios
si es un estado de aplicacion), una transicion se aplica entera o no se aplica,
la busqueda termina con ciclos, costes cero y limite de iteraciones, devuelve la
ruta que corresponde a su coste y el constructor comun enlaza los efectos que
declaran los nodos.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from src.hands.planner.graph import (
    AdvancedStateGraph,
    GraphBuilder,
    GraphEdge,
    StateGraph,
    effects_from_declared,
)
from src.hands.planner.heuristic import Heuristic, HeuristicType
from src.hands.planner.node import Node, NodeType


def _grafo(*ids: str, heuristica: Any = None) -> StateGraph:
    grafo = StateGraph(heuristica)
    for node_id in ids:
        grafo.add_node(Node(id=node_id, type=NodeType.STATE, name=node_id))
    return grafo


class _Falla:
    """Efecto que lanza al aplicarse."""

    def apply(self, state: Dict[str, Any]) -> Dict[str, Any]:
        raise RuntimeError("efecto roto")


# ---------------------------------------------------------------------------
# Efectos declarados como texto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("declarados, esperado", [
    (["ready"], {"ready": True}),
    (["chrome_open"], {"chrome_open": True, "chrome_closed": False}),
    (["chrome_closed"], {"chrome_closed": True, "chrome_open": False, "chrome_active": False}),
    (["app_active"], {"app_active": True, "app_inactive": False}),
    (["  ready  ", "", "   "], {"ready": True}),
    (["_open"], {"_open": True}),
    (None, {}),
])
def test_un_efecto_de_texto_pasa_a_ser_un_efecto_aplicable(declarados, esperado):
    efectos = effects_from_declared(declarados)

    assert {efecto.key: efecto.value for efecto in efectos} == esperado


def test_los_efectos_que_no_son_texto_se_conservan():
    propio = {"type": "state_set", "key": "x", "value": 3}

    assert effects_from_declared([propio, 42]) == [propio, 42]


def test_la_arista_guarda_el_efecto_de_texto_y_no_se_duplica():
    grafo = _grafo("a", "b")

    assert grafo.add_edge("a", "b", 1.0, effects=["ready"]) is True
    assert grafo.add_edge("a", "b", 1.0, effects=["ready"]) is True

    assert len(grafo.edges) == 1
    assert [(efecto.key, efecto.value) for efecto in grafo.edges[0].effects] == [("ready", True)]


def test_un_efecto_de_texto_hace_transitable_el_salto_siguiente():
    grafo = _grafo("a", "b", "c")
    grafo.add_edge("a", "b", 1.0, effects=["ready"])
    grafo.add_edge("b", "c", 1.0, conditions=["ready"])

    ruta = grafo.find_route("a", "c", {})

    assert ruta.success is True
    assert ruta.path == ["a", "b", "c"]
    assert ruta.final_state["ready"] is True
    assert ruta.total_cost == pytest.approx(2.1)  # 1 + 0.1 del efecto + 1


def test_sin_el_efecto_no_hay_ruta_y_el_error_no_habla_de_limite():
    grafo = _grafo("a", "b", "c")
    grafo.add_edge("a", "b", 1.0)
    grafo.add_edge("b", "c", 1.0, conditions=["ready"])

    ruta = grafo.find_route("a", "c", {})

    assert ruta.success is False
    assert ruta.error
    assert "iteraciones" not in ruta.error


def test_abrir_una_aplicacion_deja_de_darla_por_cerrada():
    grafo = _grafo("cerrada", "abierta", "otra_vez")
    grafo.add_edge("cerrada", "abierta", 1.0, conditions=["chrome_closed"], effects=["chrome_open"])
    grafo.add_edge("abierta", "otra_vez", 1.0, conditions=["chrome_closed"])

    assert grafo.find_route("cerrada", "abierta", {"chrome_closed": True}).final_state == {
        "chrome_closed": False, "chrome_open": True,
    }
    assert grafo.find_route("cerrada", "otra_vez", {"chrome_closed": True}).success is False


def test_el_efecto_se_conserva_al_exportar_e_importar():
    grafo = _grafo("a", "b", "c")
    grafo.add_edge("a", "b", 1.0, effects=["ready"])
    grafo.add_edge("b", "c", 1.0, conditions=["ready"])
    documento = json.loads(json.dumps(grafo.export_to_json()))

    copia = StateGraph()
    copia.import_from_json(documento)

    assert copia.find_route("a", "c", {}).path == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# Una transicion se aplica entera o no se aplica
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("efectos", [
    [{"type": "state_set", "key": "hecho", "value": True}, _Falla()],
    [_Falla(), {"type": "state_set", "key": "hecho", "value": True}],
    [{"type": "composite", "parameters": {"effects": [
        {"type": "state_set", "key": "hecho", "value": True}, _Falla(),
    ]}}],
])
def test_si_un_efecto_falla_no_se_aplica_ninguno(efectos: List[Any]):
    arista = GraphEdge(source_id="a", target_id="b", cost=1.0, effects=efectos)
    estado = {"previo": 1}

    resultado = arista.apply_effects(estado)

    assert resultado == {"previo": 1}
    assert resultado is not estado
    assert estado == {"previo": 1}


def test_los_efectos_validos_se_aplican_en_orden():
    arista = GraphEdge(source_id="a", target_id="b", cost=1.0, effects=[
        {"type": "state_set", "key": "n", "value": 1},
        {"type": "state_increment", "key": "n", "value": 2},
        {"type": "state_append", "key": "lista", "value": "x"},
    ])

    assert arista.apply_effects({}) == {"n": 3.0, "lista": ["x"]}


# ---------------------------------------------------------------------------
# Busqueda: ciclos, coste cero, limite, empates
# ---------------------------------------------------------------------------


def test_un_ciclo_con_meta_inalcanzable_termina():
    grafo = _grafo("a", "b", "c")
    grafo.add_edge("a", "b", 1.0)
    grafo.add_edge("b", "a", 1.0)

    ruta = grafo.find_route("a", "c", {})

    assert ruta.success is False
    assert ruta.iterations <= 3


def test_un_ciclo_no_impide_llegar_a_la_meta():
    grafo = _grafo("a", "b", "c")
    grafo.add_edge("a", "b", 1.0)
    grafo.add_edge("b", "a", 1.0)
    grafo.add_edge("b", "c", 1.0)

    assert grafo.find_route("a", "c", {}).path == ["a", "b", "c"]


def test_aristas_y_ciclos_de_coste_cero():
    grafo = _grafo("a", "b", "c")
    grafo.add_edge("a", "b", 0.0)
    grafo.add_edge("b", "a", 0.0)
    grafo.add_edge("b", "c", 0.0)

    ruta = grafo.find_route("a", "c", {})

    assert ruta.path == ["a", "b", "c"]
    assert ruta.total_cost == pytest.approx(0.0)


def test_el_limite_de_iteraciones_se_dice_en_el_error():
    grafo = _grafo("a", "b", "c", "d")
    for origen, destino in (("a", "b"), ("b", "c"), ("c", "d")):
        grafo.add_edge(origen, destino, 1.0)

    corta = grafo.find_route("a", "d", {}, max_iterations=2)
    larga = grafo.find_route("a", "d", {}, max_iterations=1000)

    assert corta.success is False
    assert corta.iterations == 2
    assert "2 iteraciones" in str(corta.error)
    assert larga.path == ["a", "b", "c", "d"]


def test_un_empate_se_resuelve_siempre_igual():
    grafo = _grafo("a", "b", "c", "d")
    for origen, destino in (("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")):
        grafo.add_edge(origen, destino, 1.0)

    rutas = {tuple(grafo.find_route("a", "d", {}).path) for _ in range(20)}

    assert rutas == {("a", "b", "d")}


@pytest.mark.parametrize("tipo", [HeuristicType.ZERO, HeuristicType.UNIFORM, HeuristicType.GOAL_DISTANCE])
def test_con_cualquier_heuristica_la_ruta_es_la_de_menor_coste(tipo):
    grafo = _grafo("a", "b", "c", "d", heuristica=Heuristic(tipo))
    grafo.add_edge("a", "b", 5.0)
    grafo.add_edge("b", "d", 5.0)
    grafo.add_edge("a", "c", 1.0)
    grafo.add_edge("c", "d", 1.0)

    ruta = grafo.find_route("a", "d", {})

    assert ruta.path == ["a", "c", "d"]
    assert ruta.total_cost == pytest.approx(2.0)
    assert ruta.total_cost == pytest.approx(grafo.find_route("a", "d", {}, strategy="dijkstra").total_cost)


def test_con_una_heuristica_no_consistente_la_ruta_corresponde_a_su_coste():
    # h(B) alto hace que A se expanda antes con un coste peor; despues se llega a
    # A mas barato por B y hay que volver a expandirlo.
    heuristica = Heuristic(HeuristicType.ZERO, 1.0, lambda *argumentos: 1.5 if argumentos[0] == "B" else 0.0)
    grafo = _grafo("S", "A", "B", "G", heuristica=heuristica)
    grafo.add_edge("S", "A", 2.0)
    grafo.add_edge("S", "B", 1.0)
    grafo.add_edge("B", "A", 0.5)
    grafo.add_edge("A", "G", 1.0)

    ruta = grafo.find_route("S", "G", {})

    assert ruta.path == ["S", "B", "A", "G"]
    assert ruta.total_cost == pytest.approx(2.5)


def test_con_aristas_paralelas_los_saltos_y_el_estado_son_los_de_la_mas_barata():
    grafo = _grafo("a", "b")
    grafo.add_edge("a", "b", 5.0, transition_type="normal", effects=["lenta"])
    grafo.add_edge("a", "b", 1.0, transition_type="alternative", effects=["rapida"])

    ruta = grafo.find_route("a", "b", {})

    assert ruta.total_cost == pytest.approx(1.1)
    assert [arista.transition_type for arista in ruta.edges] == ["alternative"]
    assert ruta.final_state == {"rapida": True}


@pytest.mark.parametrize("clase", [StateGraph, AdvancedStateGraph])
def test_un_identificador_que_no_puede_ser_clave_da_un_error_y_no_una_excepcion(clase):
    grafo = clase()
    for node_id in ("a", "b"):
        grafo.add_node(Node(id=node_id, type=NodeType.STATE, name=node_id))

    assert grafo.add_edge(["a"], "b", 1.0) is False
    ruta = grafo.find_route(["a"], "b", {})

    assert ruta.success is False
    assert ruta.error


# ---------------------------------------------------------------------------
# Constructor comun
# ---------------------------------------------------------------------------


EFECTOS = {
    "chrome.closed": [],
    "chrome.open": ["chrome_open"],
    "chrome.activate": ["chrome_active"],
    "focus_address_bar": ["address_bar_focused"],
    "type_url": ["url_typed"],
    "press_enter": ["destination_loaded"],
    "destination.loaded": [],
}


def _nodos_de_navegacion() -> Dict[str, Node]:
    return {
        node_id: Node(id=node_id, type=NodeType.STATE, name=node_id, effects=list(efectos))
        for node_id, efectos in EFECTOS.items()
    }


def test_un_grafo_sin_nodos_esta_vacio():
    grafo = GraphBuilder.build({}, "application")

    assert (len(grafo.nodes), len(grafo.edges)) == (0, 0)


def test_la_heuristica_configurada_llega_al_grafo():
    heuristica = Heuristic(HeuristicType.ZERO)

    assert GraphBuilder.build(_nodos_de_navegacion(), "navigation", heuristica).heuristic is heuristica


def test_con_los_efectos_de_los_nodos_la_ruta_se_recorre_de_principio_a_fin():
    grafo = GraphBuilder.build(_nodos_de_navegacion(), "navigation")

    ruta = grafo.find_route("chrome.closed", "press_enter", {"chrome_closed": True})

    assert ruta.path == [
        "chrome.closed", "chrome.open", "chrome.activate", "focus_address_bar", "type_url", "press_enter",
    ]
    assert ruta.final_state["destination_loaded"] is True
    assert ruta.final_state["chrome_closed"] is False


def test_sin_efectos_declarados_solo_la_transicion_de_entrada_deja_su_hecho():
    nodos = {node_id: Node(id=node_id, type=NodeType.STATE, name=node_id) for node_id in EFECTOS}
    grafo = GraphBuilder.build(nodos, "navigation")

    entrada = grafo.get_edge("chrome.closed", "chrome.open")

    assert [(efecto.key, efecto.value) for efecto in entrada.effects] == [("chrome_open", True)]
    assert grafo.get_edge("chrome.open", "chrome.activate").effects == []


def test_el_grafo_trabaja_con_copias_y_reconstruirlo_no_deja_relaciones_viejas():
    nodos = _nodos_de_navegacion()

    GraphBuilder.build(nodos, "navigation")
    segundo = GraphBuilder.build(nodos, "navigation")

    assert segundo.validate_graph() == []
    assert all(nodo.out_edges == [] and nodo.in_edges == [] for nodo in nodos.values())
    assert segundo.nodes["chrome.open"] is not nodos["chrome.open"]
    assert segundo.nodes["chrome.open"].out_edges == ["chrome.activate"]


def test_las_transiciones_declaradas_se_suman_a_las_del_dominio():
    def declaradas(grafo: StateGraph, propios: Dict[str, Node]) -> None:
        assert set(propios) == set(EFECTOS)
        grafo.add_edge("destination.loaded", "chrome.closed", 1.0)

    grafo = GraphBuilder.build(_nodos_de_navegacion(), "navigation", None, declaradas)

    assert grafo.get_edge("destination.loaded", "chrome.closed") is not None
    assert grafo.get_edge("chrome.closed", "chrome.open") is not None


def test_un_dominio_sin_tabla_solo_tiene_las_transiciones_declaradas():
    grafo = GraphBuilder.build(
        _nodos_de_navegacion(), "declared", None,
        lambda grafo, propios: grafo.add_edge("chrome.closed", "chrome.open", 2.0),
    )

    assert [(arista.source_id, arista.target_id) for arista in grafo.edges] == [("chrome.closed", "chrome.open")]
