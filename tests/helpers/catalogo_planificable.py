# -*- coding: ascii -*-
"""Catalogo doble de aplicaciones planificables para pruebas del Planner y del Executor.

Dos aplicaciones ("Bloc de notas" y "Calculadora"), cada una con su nodo de
aplicacion y sus capacidades de abrir y cerrar enlazadas a la accion registrada
(``open_application`` / ``close_application``), mas un paso propio sin accion
registrada. No consulta el catalogo real ni el sistema operativo.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict

from src.hands.planner.node import Node, NodeType, application_state_key

BLOC = "Bloc de notas"
CALCULADORA = "Calculadora"
PASO_SIN_ACCION = "calculadora.activate"


class CatalogoDeAplicaciones:
    """Catalogo: nombre o alias, sin distinguir mayusculas."""

    def __init__(self) -> None:
        bloc = SimpleNamespace(name=BLOC)
        self.apps = {"bloc de notas": bloc, "notepad": bloc, "calculadora": SimpleNamespace(name=CALCULADORA)}

    def get_application(self, name: Any) -> Any:
        return self.apps.get(str(name).strip().lower())


class IntegradorPlanificable:
    """Integrador que da por planificable todo lo que recibe."""

    def __init__(self) -> None:
        self.application_manager = CatalogoDeAplicaciones()

    def split_plannable_nodes(self, nodes: Dict[str, Node]) -> Any:
        return dict(nodes), []


def nodos_de(app: str, coste_abrir: float = 5.0) -> Dict[str, Node]:
    """Nodo de la aplicacion y sus capacidades de abrir y cerrar, con su accion registrada."""
    clave = application_state_key(app)

    def capacidad(nombre: str, accion: str, exige: str, deja: str, coste: float) -> Node:
        return Node(
            id=f"{clave}_{nombre}", type=NodeType.ACTION, name=f"{nombre} {app}",
            preconditions=[f"{clave}_{exige}"], effects=[f"{clave}_{deja}"], cost=coste,
            application=app, parent=f"app_{clave}",
            metadata={"source": "application_knowledge", "capability": nombre, "application": app,
                      "plannable": True, "action": accion, "action_parameters": {"app_name": app}},
        )

    return {
        f"app_{clave}": Node(id=f"app_{clave}", type=NodeType.APPLICATION, name=app, application=app,
                             children=[f"{clave}_open", f"{clave}_close"]),
        f"{clave}_open": capacidad("open", "open_application", "closed", "open", coste_abrir),
        f"{clave}_close": capacidad("close", "close_application", "open", "closed", 2.0),
    }


def catalogo_de_nodos() -> Dict[str, Node]:
    """Nodos de las dos aplicaciones mas un paso propio sin accion registrada."""
    nodos = {**nodos_de(BLOC), **nodos_de(CALCULADORA, coste_abrir=1.0)}
    nodos[PASO_SIN_ACCION] = Node(
        id=PASO_SIN_ACCION, type=NodeType.ACTION, name="Activar Calculadora",
        preconditions=["calculadora_open"], effects=["calculadora_active"], application=CALCULADORA,
    )
    return nodos
