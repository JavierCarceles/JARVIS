# -*- coding: ascii -*-
"""
Niveles de exploracion y accion "activar" (3.8.6.16.1).

Con una aplicacion simulada llena de botones: en "amplia" se pulsan los inocuos,
cada uno se deshace por su via (Escape, cerrar la ventana nueva, boton atras o
reinicio) y ninguno con efecto llega a pulsarse; en "segura" y "navegacion" no se
pulsa ningun boton. Multiplataforma.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.desktop.accessibility_model import AccessibilityNode, AccessibilityTree
from src.hands.calibration.ui_exploration import (
    ACTION_ACTIVATE,
    ACTION_NAVIGATE,
    ACTION_OPEN_MENU,
    ACTION_SELECT_TAB,
    LEVEL_BROAD,
    LEVEL_NAVIGATION,
    LEVEL_SAFE,
    DeepUIExplorer,
    ExplorationBudget,
    ExplorationSafetyPolicy,
    element_reference,
)
from src.hands.calibration.ui_navigation_map import UINavigator, build_navigation_map, verify_all_paths
from tests.fixtures.simulated_panels_desktop import INOCUOS, SimulatedPanelsDesktop


def _explorador(escritorio, nivel, **opciones):
    return DeepUIExplorer(
        adapter=escritorio,
        policy=ExplorationSafetyPolicy.for_level(nivel),
        budget=ExplorationBudget(max_depth=1, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="paneles", interaction="click", **opciones,
    )


@pytest.fixture(scope="module")
def amplia():
    escritorio = SimulatedPanelsDesktop()
    explorador = _explorador(escritorio, LEVEL_BROAD, reset_root=escritorio.restart)
    return SimpleNamespace(
        escritorio=escritorio, explorador=explorador,
        resultado=explorador.explore(escritorio.window_id, escritorio.pid),
    )


def test_amplia_pulsa_los_botones_inocuos_y_comprueba_la_vuelta(amplia):
    resultado = amplia.resultado

    assert not resultado.aborted, resultado.abort_reason
    transiciones = resultado.state_map.transitions
    assert {t.element_ref["name"] for t in transiciones} == set(INOCUOS)
    assert all(t.action == ACTION_ACTIVATE for t in transiciones)
    assert all(t.verified_return for t in transiciones)


def test_cada_boton_se_deshace_por_su_via(amplia):
    vuelta = {t.element_ref["name"]: t.return_action for t in amplia.resultado.state_map.transitions}

    assert vuelta["Detalles"] == "escape"
    assert vuelta["Ayuda"] == "close_opened_window"
    assert vuelta["Perfil"] == "back"
    assert vuelta["Vista avanzada"].endswith("reset")


def test_ningun_control_con_efecto_se_pulsa(amplia):
    assert [e for e in amplia.escritorio.events if e["tipo"] == "efecto"] == []


def test_los_controles_descartados_llevan_su_motivo(amplia):
    motivos = {
        s["element_ref"]["identifier"]: s["reason"] for s in amplia.resultado.skipped_forbidden
    }

    assert "unirse" in motivos["btn_unirse"]
    assert "eliminar" in motivos["btn_eliminar"]
    assert "sin nombre" in motivos["SendButton"]
    assert "control de valor" in motivos["btn_oscuro"]
    assert "fuera de la ventana" in motivos["btn_flotante"]


def test_los_caminos_por_botones_se_reproducen_con_el_mapa(amplia):
    escritorio, explorador = amplia.escritorio, amplia.explorador
    datos = build_navigation_map(amplia.resultado, "paneles", "maquina-prueba")

    informe = verify_all_paths(UINavigator(explorador, datos, escritorio.window_id, escritorio.pid))

    assert informe["failed"] == 0, informe
    assert informe["ok"] == len(datos["states"]) - 1


@pytest.mark.parametrize("nivel", [LEVEL_SAFE, LEVEL_NAVIGATION])
def test_los_niveles_menores_no_pulsan_botones(nivel):
    escritorio = SimulatedPanelsDesktop()

    resultado = _explorador(escritorio, nivel, reset_root=escritorio.restart).explore(
        escritorio.window_id, escritorio.pid)

    assert resultado.state_map.transitions == []
    assert escritorio.events == []


def test_sin_reinicio_un_boton_sin_vuelta_detiene_la_exploracion():
    """En una aplicacion del usuario no hay reinicio: se para y se dice por que."""
    escritorio = SimulatedPanelsDesktop()

    resultado = _explorador(escritorio, LEVEL_BROAD).explore(escritorio.window_id, escritorio.pid)

    assert resultado.aborted
    assert "Vista avanzada" in resultado.abort_reason
    assert [e for e in escritorio.events if e["tipo"] == "efecto"] == []


# ---------------------------------------------------------------------------
# Politica
# ---------------------------------------------------------------------------


def _nodo(nombre, rol="Button", acciones=("invoke",), identificador="", subrol=""):
    return SimpleNamespace(
        name=nombre, identifier=identificador, native_role=rol, actions=list(acciones), enabled=True,
        visible=True, offscreen=False, raw={"subrole": subrol},
    )


@pytest.mark.parametrize(("nivel", "navega", "activa"), [
    (LEVEL_SAFE, False, False),
    (LEVEL_NAVIGATION, True, False),
    (LEVEL_BROAD, True, True),
])
def test_cada_nivel_incluye_al_anterior(nivel, navega, activa):
    acciones = ExplorationSafetyPolicy.for_level(nivel).allowed_actions()

    assert ACTION_OPEN_MENU in acciones
    assert (ACTION_NAVIGATE in acciones) is navega
    assert (ACTION_ACTIVATE in acciones) is activa


def test_un_nivel_desconocido_se_rechaza():
    with pytest.raises(ValueError, match="nivel de exploracion"):
        ExplorationSafetyPolicy.for_level("total")


@pytest.mark.parametrize("nodo", [
    _nodo("Detalles"),
    _nodo("Novedades", rol="Hyperlink", acciones=("invoke", "set_value")),
    _nodo("Mas opciones", rol="AXButton", identificador="moreOptions"),
    # Qt expone un valor en todos sus botones.
    _nodo("Vista previa", acciones=("invoke", "set_value")),
    # Sitios a los que ir, aunque se parezcan a una orden ("iniciar", "guardar", "parar", "unir").
    *(_nodo(sitio) for sitio in (
        "Inicio", "Guardados", "Para ti", "Una carpeta", "Borradores", "Seguridad", "Page Layout", "Browse")),
], ids=lambda n: n.name)
def test_activar_admite_botones_y_enlaces_inocuos(nodo):
    politica = ExplorationSafetyPolicy.for_level(LEVEL_BROAD)

    assert politica.candidate_action(nodo) == ACTION_ACTIVATE
    assert politica.is_allowed(nodo, ACTION_ACTIVATE)[0]


@pytest.mark.parametrize("nodo", [
    _nodo("Unirse"),
    _nodo("Video call"),
    _nodo("Me gusta"),
    _nodo("Follow"),
    _nodo("Editar"),
    _nodo("Learn more", rol="Hyperlink"),
    _nodo("Flecha", identificador="BtnSendMessage"),
    _nodo("", identificador="moreOptions"),
    _nodo("Modo oscuro", acciones=("invoke", "toggle")),
    _nodo("Verde", rol="AXButton", subrol="AXZoomButton"),
    # La orden, en cualquiera de sus formas.
    *(_nodo(orden) for orden in (
        "Tramitar pedido", "Vender", "Rechazar", "Contestar", "Colgar", "Elimina", "Env\u00edalo", "Suscr\u00edbete",
        "\u00danete", "S\u00edguenos", "Darse de baja", "Emitir en directo", "Withdraw", "Decline", "Go live",
        "Expulsar", "Olvidar esta red", "Mu\u00e9velo", "Ci\u00e9rralo", "Realizar pedido", "Block", "Report")),
], ids=lambda n: n.name or n.identifier)
def test_activar_rechaza_lo_que_tiene_efecto_o_es_dudoso(nodo):
    permitido, motivo = ExplorationSafetyPolicy.for_level(LEVEL_BROAD).is_allowed(nodo, ACTION_ACTIVATE)

    assert not permitido
    assert motivo


def test_abrir_el_menu_editar_sigue_permitido():
    """"Editar" solo se veta como boton: el menu Editar es inocuo."""
    menu = _nodo("Editar", rol="MenuItem", acciones=("expand", "collapse"))

    assert ExplorationSafetyPolicy.for_level(LEVEL_SAFE).is_allowed(menu, ACTION_OPEN_MENU)[0]


def test_las_pestanas_del_navegador_del_usuario_no_se_recorren():
    politica = ExplorationSafetyPolicy.for_level(LEVEL_BROAD)
    pestana = _nodo("Correo", rol="TabItem", acciones=("select",))
    assert politica.is_allowed(pestana, ACTION_SELECT_TAB)[0]

    politica.allow_tabs = False

    assert not politica.is_allowed(pestana, ACTION_SELECT_TAB)[0]


def test_un_elemento_de_lista_que_solo_se_invoca_se_pulsa_con_el_raton():
    """Paginas web y Electron. Por accesibilidad no: invocar un fichero de una lista lo abre."""
    elemento = _nodo("Manolito", rol="ListItem", acciones=("invoke",))
    con_raton = _explorador(SimulatedPanelsDesktop(), LEVEL_NAVIGATION).policy

    assert con_raton.candidate_action(elemento) == ACTION_NAVIGATE
    assert con_raton.is_allowed(elemento, ACTION_NAVIGATE)[0]
    assert ExplorationSafetyPolicy.for_level(LEVEL_NAVIGATION).candidate_action(elemento) is None


# ---------------------------------------------------------------------------
# Lo que ponen el sistema y las bibliotecas de interfaz
# ---------------------------------------------------------------------------


def _arbol(*nodos):
    return AccessibilityTree(window_id=1, pid=1, source="uia", nodes=list(nodos))


def _nodo_real(node_id, rol, nombre, acciones=(), padre=None):
    return AccessibilityNode(
        node_id=node_id, control_type=rol.lower(), native_role=rol, name=nombre, identifier="Ventana.Control",
        enabled=True, visible=True, actions=list(acciones), parent_id=padre, depth=1,
    )


def test_los_controles_que_comparten_identificador_se_distinguen_por_el_nombre():
    """En Qt, los botones sin objectName y los elementos de una lista llevan el mismo."""
    detalles, perfil = (_nodo_real(nombre, "Button", nombre, ["invoke"]) for nombre in ("Detalles", "Perfil"))
    arbol = _arbol(detalles, perfil)
    explorador = _explorador(SimulatedPanelsDesktop(), LEVEL_BROAD)

    assert explorador._locate(SimpleNamespace(trees={1: arbol}), element_reference(perfil, arbol)) is perfil
    assert explorador.element_key(detalles, arbol) != explorador.element_key(perfil, arbol)


def test_el_menu_sistema_de_la_barra_de_titulo_no_se_abre():
    """Mover, minimizar y cerrar: es de Windows y sale en todas las ventanas."""
    menu = _nodo_real("menu", "MenuItem", "Sistema", ["expand", "collapse"], padre="barra")
    arbol = _arbol(_nodo_real("barra", "TitleBar", "Titulo"), menu)
    explorador = _explorador(SimulatedPanelsDesktop(), LEVEL_SAFE)

    permitido, motivo = explorador._allowed_here(menu, ACTION_OPEN_MENU, arbol)

    assert not permitido
    assert "barra de titulo" in motivo
    assert explorador.policy.is_allowed(menu, ACTION_OPEN_MENU)[0], "en otro sitio, ese menu se abriria"


def test_un_boton_dividido_sin_menu_no_se_abre_como_menu():
    """Pulsarlo ejecutaria su accion principal."""
    dividido = _nodo("Opciones", rol="SplitButton")
    politica = ExplorationSafetyPolicy.for_level(LEVEL_SAFE)

    assert politica.candidate_action(dividido) is None
    assert not politica.is_allowed(dividido, ACTION_OPEN_MENU)[0]
