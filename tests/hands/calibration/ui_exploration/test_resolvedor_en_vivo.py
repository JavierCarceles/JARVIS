# -*- coding: ascii -*-
"""
Resolvedor en vivo de elementos pedidos por el usuario (3.8.6.16.2).

El contenido cambia despues de calibrar: un contacto nuevo, desplazado, borrado o
repetido. El resolvedor usa el mapa para saber donde mirar y el arbol actual para
saber que hay; con varios candidatos pregunta y no elige. Multiplataforma.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.hands.calibration.ui_element_resolver import (
    STATUS_AMBIGUOUS,
    STATUS_FOUND,
    STATUS_NOT_FOUND,
    LiveElementResolver,
    equivalent_labels,
)
from src.hands.calibration.ui_exploration import DeepUIExplorer, ExplorationBudget, ExplorationSafetyPolicy
from src.hands.calibration.ui_navigation_map import UINavigator, build_navigation_map
from tests.fixtures.simulated_chat_desktop import SimulatedChatDesktop


class _ChatConBuscador(SimulatedChatDesktop):
    """Un contacto que solo aparece al escribir su nombre en el buscador."""

    oculto = "Zacarias"

    def _reset_state(self) -> None:
        super()._reset_state()
        self.filtro = ""

    def _controls(self):
        visibles = self.contactos
        if self.filtro and self.filtro.casefold() in self.oculto.casefold():
            self.contactos = [self.oculto]
        try:
            controles = super()._controls()
        finally:
            self.contactos = visibles
        controles.append({"id": "buscador", "role": "Edit", "name": "Buscar contacto",
                          "actions": ["set_value", "focus"], "box": (210, 650, 450, 690), "parent": "root"})
        return controles

    def _activate(self, control):
        if control["id"] == "buscador":
            self.focused = "buscador"
        else:
            super()._activate(control)

    def type_text(self, text):
        if self.focused != "buscador":
            return super().type_text(text)
        self.filtro = text
        return self.press_keys([])


def _montar(clase=SimulatedChatDesktop, reinicio=True):
    escritorio = clase()
    explorador = DeepUIExplorer(
        adapter=escritorio, policy=ExplorationSafetyPolicy(allow_navigation=True),
        budget=ExplorationBudget(max_depth=3, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="chat", interaction="click", reset_root=escritorio.restart,
    )
    resultado = explorador.explore(escritorio.window_id, escritorio.pid)
    datos = build_navigation_map(resultado, "chat", "maquina-prueba")
    if not reinicio:
        explorador.reset_root = None
    escritorio.events.clear()
    navegador = UINavigator(explorador, datos, escritorio.window_id, escritorio.pid)
    return SimpleNamespace(escritorio=escritorio, navegador=navegador, resolvedor=LiveElementResolver(navegador))


@pytest.fixture
def chat():
    return _montar()


def _clics(escritorio):
    return [e["control"] for e in escritorio.events if e["tipo"] == "clic"]


def test_lo_que_ya_se_ve_se_encuentra_sin_tocar_nada(chat):
    chat.escritorio.contactos[1] = "Luc\u00eda"

    encontrado = chat.resolvedor.resolve("LUCIA")

    assert encontrado.status == STATUS_FOUND
    assert encontrado.element_ref["name"] == "Luc\u00eda"
    assert encontrado.steps == []
    assert _clics(chat.escritorio) == []


def test_un_elemento_desplazado_da_su_caja_actual(chat):
    antes = chat.resolvedor.resolve("Manolito").bbox
    chat.escritorio.contactos.insert(0, "Ana")

    despues = chat.resolvedor.resolve("Manolito").bbox

    assert despues[1] == antes[1] + 50


def test_si_esta_en_otro_estado_va_hasta_alli_con_evidencia(chat):
    encontrado = chat.resolvedor.resolve("avisos")

    assert encontrado.found
    assert encontrado.element_ref["name"] == "Avisos"
    assert [paso["reached"] for paso in encontrado.steps] == [True]
    assert _clics(chat.escritorio) == ["nav_ajustes"]


def test_el_nombre_en_el_otro_idioma_tambien_vale(chat):
    assert chat.resolvedor.resolve("settings").element_ref["name"] == "Ajustes"
    assert "settings" in equivalent_labels("ajustes")


def test_un_contacto_nuevo_se_busca_en_la_lista_que_dice_el_mapa(chat):
    """Desde Ajustes no se ven los contactos y Ana no estaba al calibrar."""
    chat.escritorio.nav = "Ajustes"
    chat.escritorio.contactos.append("Ana")

    encontrado = chat.resolvedor.resolve("Ana")

    assert encontrado.found
    assert encontrado.element_ref["parent_name"] == "Contactos"


def test_lo_que_no_existe_no_se_inventa_ni_se_pulsa(chat):
    resultado = chat.resolvedor.resolve("Pepe")

    assert resultado.status == STATUS_NOT_FOUND
    assert resultado.reason
    assert _clics(chat.escritorio) == []


def test_un_contacto_borrado_no_hace_recorrer_los_demas_chats(chat):
    """Pedro estaba en la lista al calibrar, que se ve desde la raiz y desde cada
    chat, y ya no existe: basta con mirar la raiz, sin abrir ningun chat."""
    fantasma = {"key": "contacto_pedro|ListItem|Contactos", "name": "Pedro", "native_role": "ListItem"}
    for estado in chat.navegador.data["states"].values():
        if any(elemento["name"] == "Manolito" for elemento in estado["elements"]):
            estado["elements"].append(dict(fantasma))

    assert chat.resolvedor.resolve("Pedro").status == STATUS_NOT_FOUND
    assert _clics(chat.escritorio) == []


def test_sin_forma_de_volver_a_la_raiz_lo_dice():
    """En una aplicacion del usuario no hay reinicio: no se navega a ciegas."""
    chat = _montar(reinicio=False)
    chat.escritorio.nav = "Ajustes"

    resultado = chat.resolvedor.resolve("Manolito")

    assert resultado.status == STATUS_NOT_FOUND
    assert _clics(chat.escritorio) == []


def test_con_varios_candidatos_pregunta_y_no_elige(chat):
    chat.escritorio.contactos.append("Lucia")

    duda = chat.resolvedor.resolve("lucia")

    assert duda.status == STATUS_AMBIGUOUS
    assert [c["container"] for c in duda.candidates] == ["Contactos", "Contactos"]
    assert "2) Lucia (en Contactos)" in duda.question
    assert _clics(chat.escritorio) == []


def test_la_respuesta_a_la_pregunta_elige_el_candidato(chat):
    chat.escritorio.contactos.append("Lucia")
    segunda = chat.resolvedor.resolve("lucia").candidates[1]

    elegida = chat.resolvedor.resolve("lucia", choice=2)

    assert elegida.found
    assert elegida.bbox == segunda["bbox"]


def test_el_buscador_de_la_aplicacion_exige_permiso():
    chat = _montar(_ChatConBuscador)

    resultado = chat.resolvedor.resolve("Zacarias")

    assert resultado.status == STATUS_NOT_FOUND
    assert resultado.needs_text_permission
    assert "buscador" in resultado.question
    assert chat.escritorio.filtro == ""


def test_con_permiso_usa_el_buscador_de_la_aplicacion():
    chat = _montar(_ChatConBuscador)

    resultado = LiveElementResolver(chat.navegador, allow_search_text=True).resolve("Zacarias")

    assert resultado.found, resultado.to_dict()
    assert resultado.element_ref["name"] == "Zacarias"
    assert resultado.steps[-1]["pointer_ok"] is True


def test_un_texto_vacio_no_busca(chat):
    assert chat.resolvedor.resolve("  ").status == STATUS_NOT_FOUND
