# -*- coding: ascii -*-
"""
Pantallas cuyo contenido cambia solo (3.8.6.14.10).

La portada de Configuracion de Windows ensena otras tarjetas cada vez que se
carga. La exploracion la daba por perdida al volver: probaba uno a uno todos los
apartados, reiniciaba la aplicacion y acababa parandose. El apartado elegido
dice que es la misma pantalla. Multiplataforma.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.desktop.accessibility_model import normalize_uia_element
from src.hands.calibration.ui_exploration import DeepUIExplorer, ExplorationBudget, ExplorationSafetyPolicy
from src.hands.calibration.ui_navigation_map import UINavigator, build_navigation_map, verify_all_paths
from src.hands.detection.ui_automation_adapter import SELECTION_ITEM_IS_SELECTED, UIAutomationElement, _is_selected
from tests.fixtures.simulated_chat_desktop import SimulatedChatDesktop

APARTADOS = ("Inicio", "Sistema", "Red")


class _Ajustes(SimulatedChatDesktop):
    """Tres apartados; de los 18 elementos de la portada, 3 son tarjetas que cambian en cada carga."""

    def __init__(self, abre_en: str = "Inicio", inicio_responde: bool = True, dice_el_elegido: bool = True) -> None:
        self.cargas = 0
        self.abre_en = abre_en
        self.inicio_responde = inicio_responde
        self.dice_el_elegido = dice_el_elegido
        super().__init__()
        self.nav = "Inicio"

    def _reset_state(self) -> None:
        super()._reset_state()
        self._cargar(self.abre_en)

    def _cargar(self, apartado: str) -> None:
        self.nav = apartado
        self.cargas += 1

    def _controls(self):
        controles = [{"id": "nav", "role": "List", "name": "Apartados", "actions": [], "box": (0, 0, 200, 700),
                      "parent": "root"}]
        for i, apartado in enumerate(APARTADOS):
            controles.append({"id": "nav_" + apartado.lower(), "role": "ListItem", "name": apartado,
                              "actions": ["select"], "box": (10, 10 + 50 * i, 190, 50 + 50 * i), "parent": "nav"})
        textos = ["%s, dato %d" % (self.nav, i) for i in range(10)]
        if self.nav == "Inicio":
            textos += ["Tarjeta %d de la carga %d" % (i, self.cargas) for i in range(3)]
        for i, texto in enumerate(textos):
            controles.append({"id": "texto_%d" % i, "role": "Text", "name": texto, "actions": [],
                              "box": (210, 10 + 20 * i, 900, 28 + 20 * i), "parent": "root"})
        return controles

    def _activate(self, control) -> None:
        if control["id"].startswith("nav_") and (control["name"] != "Inicio" or self.inicio_responde):
            self._cargar(control["name"])

    def get_accessibility_tree(self, window_id, pid=None):
        resultado = super().get_accessibility_tree(window_id, pid)
        if resultado.ok:
            for nodo in resultado.value.nodes:
                nodo.raw["is_selected"] = self.dice_el_elegido and nodo.name == self.nav
        return resultado

    @property
    def pulsados(self):
        return [evento["control"] for evento in self.events if evento["tipo"] == "clic"]


def _explorar(escritorio):
    explorador = DeepUIExplorer(
        adapter=escritorio, policy=ExplorationSafetyPolicy(allow_navigation=True),
        budget=ExplorationBudget(max_depth=1, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="ajustes", interaction="click", reset_root=escritorio.restart,
    )
    return explorador, explorador.explore(escritorio.window_id, escritorio.pid)


def test_vuelve_con_un_clic_al_apartado_en_que_estaba():
    escritorio = _Ajustes()

    _, resultado = _explorar(escritorio)

    assert not resultado.aborted, resultado.abort_reason
    assert escritorio.pulsados == ["nav_sistema", "nav_inicio", "nav_red", "nav_inicio"]
    assert resultado.resets == 0
    mapa = resultado.state_map
    assert len(mapa.states) == 3, "la portada con otras tarjetas no es otra pantalla"
    assert [(t.from_state, t.return_action, t.verified_return) for t in mapa.transitions] == [
        (mapa.root_state_id, "select_previous_tab", True)] * 2


def test_al_reiniciar_reconoce_la_portada_y_los_caminos_se_repiten():
    escritorio = _Ajustes(inicio_responde=False)

    explorador, resultado = _explorar(escritorio)

    assert not resultado.aborted, resultado.abort_reason
    assert resultado.resets == 2
    assert all(t.verified_return for t in resultado.state_map.transitions)
    datos = build_navigation_map(resultado, "ajustes", "maquina-prueba")
    informe = verify_all_paths(UINavigator(explorador, datos, escritorio.window_id, escritorio.pid))
    assert (informe["ok"], informe["failed"]) == (2, 0), informe


@pytest.mark.parametrize("opciones", [
    {"abre_en": "Sistema"},  # reabre donde se dejo
    {"dice_el_elegido": False},  # dos conversaciones tambien se parecen: sin esa prueba, tiene que ser casi identica
])
def test_si_no_consta_que_sea_la_portada_se_para(opciones):
    _, resultado = _explorar(_Ajustes(inicio_responde=False, **opciones))

    assert resultado.aborted
    assert "no esta en el estado raiz" in resultado.abort_reason


@pytest.mark.parametrize("patrones, dice_windows, elegido", [
    (["SelectionItem"], True, True),
    (["SelectionItem"], False, False),
    (["Invoke"], True, False),
])
def test_lee_de_windows_si_un_elemento_esta_elegido(patrones, dice_windows, elegido):
    elemento = SimpleNamespace(
        GetCurrentPropertyValue=lambda propiedad: propiedad == SELECTION_ITEM_IS_SELECTED and dice_windows)

    assert _is_selected(elemento, patrones) is elegido


def test_si_windows_no_contesta_no_consta_como_elegido():
    assert _is_selected(SimpleNamespace(), ["SelectionItem"]) is False


@pytest.mark.parametrize("elegido", [True, False])
def test_el_modelo_comun_conserva_si_esta_elegido(elegido):
    nodo = normalize_uia_element(UIAutomationElement(control_type="ListItem", is_selected=elegido), 1)

    assert nodo.raw["is_selected"] is elegido
