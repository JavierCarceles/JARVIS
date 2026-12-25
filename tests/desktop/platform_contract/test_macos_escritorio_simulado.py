# -*- coding: ascii -*-
"""
Contrato del adaptador macOS sobre un escritorio simulado (3.8.6.13.5).

Cubre lo que en un Mac real rompe una comprobacion solo geometrica: el Dock
(ventana a pantalla completa que deja pasar el raton), las ventanas de tamano
fijo, la sesion desbloqueada y la aplicacion en primer plano sin run loop.
Multiplataforma: la frontera nativa esta simulada.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import src.desktop.platform_macos as platform_macos
from src.desktop.platform_contract import Rect
from src.desktop.platform_macos import MacNativeBoundary, MacOSDesktopAdapter
from tests.fixtures.simulated_mac_desktop import (
    ALTO,
    ANCHO,
    BARRA_MENUS,
    DOCK,
    PID_APP,
    VENTANA_APP,
    VENTANA_DOCK,
    calculadora,
    textedit,
)

AREA_UTIL = Rect(0.0, BARRA_MENUS, ANCHO, ALTO - DOCK)


@pytest.fixture
def escritorio():
    return textedit()


@pytest.fixture
def adaptador(escritorio):
    adaptador = MacOSDesktopAdapter(boundary=escritorio, poll_timeout=0.2, poll_interval=0.01)
    assert adaptador.activate_window(VENTANA_APP).ok
    return adaptador


def test_el_dock_no_cuenta_como_superposicion(adaptador):
    entorno = adaptador.check_interaction_environment(VENTANA_APP).value

    assert entorno.overlay_windows == []
    assert entorno.unknown_checks == []


def test_la_ventana_bajo_el_punto_es_la_que_recibe_el_raton(adaptador):
    en_la_ventana = adaptador.window_at_point(300.0, 300.0).value
    en_el_dock = adaptador.window_at_point(300.0, ALTO - 10.0).value

    assert en_la_ventana.window_id == VENTANA_APP
    assert en_el_dock.window_id == VENTANA_DOCK


def test_una_superposicion_de_verdad_si_bloquea(escritorio, adaptador):
    escritorio.superponer(77, 900, (100.0, 100.0, 700.0, 500.0))

    entorno = adaptador.check_interaction_environment(VENTANA_APP).value

    assert entorno.overlay_windows == [77]
    assert adaptador.window_at_point(300.0, 300.0).value.window_id == 77


def test_maximizar_ocupa_el_area_util_y_restaurar_la_devuelve(escritorio, adaptador):
    original = escritorio.bounds

    maximizada = adaptador.maximize_window(VENTANA_APP)

    assert maximizada.ok
    assert maximizada.value.bounds == AREA_UTIL
    assert adaptador.restore_window(VENTANA_APP).ok
    assert escritorio.bounds == original


def test_una_ventana_de_tamano_fijo_se_coloca_dentro_del_area_util():
    escritorio = calculadora()
    original = escritorio.bounds
    adaptador = MacOSDesktopAdapter(boundary=escritorio, poll_timeout=0.2, poll_interval=0.01)

    colocada = adaptador.maximize_window(VENTANA_APP)

    assert colocada.ok
    assert colocada.details["resizable"] is False
    assert colocada.value.is_maximized is False
    assert AREA_UTIL.contains_rect(colocada.value.bounds)
    assert escritorio.bounds[2:] == original[2:]
    assert adaptador.restore_window(VENTANA_APP).ok
    assert escritorio.bounds == original


def test_una_ventana_que_solo_crece_hasta_su_limite_se_usa_asi(escritorio, adaptador, monkeypatch):
    """Ajustes del Sistema solo crece a lo alto: no maximizarse del todo no es un fallo."""
    ajustar = escritorio.ax_set_size
    monkeypatch.setattr(
        escritorio, "ax_set_size", lambda ventana, ancho, alto: ajustar(ventana, min(ancho, 700.0), alto))

    colocada = adaptador.maximize_window(VENTANA_APP)

    assert colocada.ok
    assert colocada.details["resizable"] is False
    assert colocada.value.bounds.width == pytest.approx(700.0)
    assert colocada.value.is_maximized is False


# ---------------------------------------------------------------------------
# Frontera nativa con frameworks falsos
# ---------------------------------------------------------------------------


@pytest.fixture
def frameworks(monkeypatch):
    """Sustituye los modulos de pyobjc por los que registre el test."""
    modulos = {}
    monkeypatch.setattr(platform_macos, "_import", lambda nombre: modulos[nombre])
    return modulos


@pytest.mark.parametrize(("diccionario", "bloqueada"), [
    ({"kCGSSessionOnConsoleKey": True}, False),
    ({"kCGSSessionOnConsoleKey": True, "CGSSessionScreenIsLocked": 1}, True),
])
def test_la_pantalla_solo_esta_bloqueada_si_macos_lo_dice(frameworks, diccionario, bloqueada):
    frameworks["Quartz"] = SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: diccionario)

    sesion = MacNativeBoundary().session_info()

    assert sesion == {"on_console": True, "screen_locked": bloqueada}


def _aplicacion(pid, bundle_id):
    return SimpleNamespace(
        processIdentifier=lambda: pid, bundleIdentifier=lambda: bundle_id, localizedName=lambda: bundle_id)


def _appkit(aplicacion_por_pid, aplicacion_del_workspace):
    return SimpleNamespace(
        NSRunningApplication=SimpleNamespace(
            runningApplicationWithProcessIdentifier_=aplicacion_por_pid),
        NSWorkspace=SimpleNamespace(
            sharedWorkspace=lambda: SimpleNamespace(frontmostApplication=lambda: aplicacion_del_workspace)),
    )


@pytest.mark.parametrize(("error_ax", "esperada"), [
    (0, "com.apple.TextEdit"),
    (platform_macos.AX_ERROR_CANNOT_COMPLETE, "com.apple.Terminal"),
])
def test_el_primer_plano_se_pregunta_a_ax_y_si_no_al_workspace(frameworks, error_ax, esperada):
    """Sin run loop, NSWorkspace se queda con la aplicacion que habia al empezar."""
    frameworks["ApplicationServices"] = SimpleNamespace(
        AXUIElementCreateSystemWide=lambda: "sistema",
        AXUIElementCopyAttributeValue=lambda elemento, atributo, _: (error_ax, "app"),
        AXUIElementGetPid=lambda elemento, _: (0, PID_APP),
    )
    frameworks["AppKit"] = _appkit(
        lambda pid: _aplicacion(pid, "com.apple.TextEdit"), _aplicacion(1, "com.apple.Terminal"))

    assert MacNativeBoundary().frontmost_application()["bundle_id"] == esperada


def test_si_ax_no_contesta_el_primer_plano_es_el_de_la_primera_ventana(frameworks):
    """Con la aplicacion de delante colgada, "cierra la ventana" iba a por la Terminal de JARVIS."""
    frameworks["ApplicationServices"] = SimpleNamespace(
        AXUIElementCreateSystemWide=lambda: "sistema",
        AXUIElementCopyAttributeValue=lambda elemento, atributo, _: (platform_macos.AX_ERROR_CANNOT_COMPLETE, None),
    )
    frameworks["Quartz"] = SimpleNamespace(CGWindowListCopyWindowInfo=lambda opcion, relativa: [
        {"kCGWindowNumber": 1, "kCGWindowOwnerPID": 1, "kCGWindowLayer": 25},  # la barra de menus
        {"kCGWindowNumber": 2, "kCGWindowOwnerPID": PID_APP, "kCGWindowLayer": 0},
    ])
    frameworks["AppKit"] = _appkit(
        lambda pid: _aplicacion(pid, "com.apple.TextEdit"), _aplicacion(1, "com.apple.Terminal"))

    delante = MacNativeBoundary().frontmost_application()

    assert (delante["pid"], delante["bundle_id"]) == (PID_APP, "com.apple.TextEdit")


# ---------------------------------------------------------------------------
# Arrastre (14.2.6)
# ---------------------------------------------------------------------------


def test_arrastrar_pulsa_en_el_origen_se_mueve_con_el_boton_y_suelta_en_el_destino(escritorio, adaptador):
    escritorio.puntero = (ANCHO - 20.0, 100.0)  # fuera de la ventana: pulsar ahi no activa nada

    resultado = adaptador.drag_pointer(ANCHO - 20.0, 400.0)

    assert resultado.ok, resultado.error
    assert escritorio.raton == [
        ("pulsar", ANCHO - 20.0, 100.0, "left"),
        ("arrastrar", ANCHO - 20.0, 200.0, "left"),
        ("arrastrar", ANCHO - 20.0, 300.0, "left"),
        ("arrastrar", ANCHO - 20.0, 400.0, "left"),
        ("soltar", ANCHO - 20.0, 400.0, "left"),
    ]


def test_si_el_arrastre_falla_a_medias_el_boton_se_suelta(escritorio, adaptador):
    escritorio.puntero = (ANCHO - 20.0, 100.0)

    def falla(x, y, button):
        raise RuntimeError("evento rechazado")

    escritorio.post_mouse_drag = falla

    resultado = adaptador.drag_pointer(ANCHO - 20.0, 400.0)

    assert not resultado.ok
    assert [evento[0] for evento in escritorio.raton] == ["pulsar", "soltar"]


@pytest.mark.parametrize("x, y, boton", [(ANCHO + 500.0, 100.0, "left"), (100.0, 100.0, "otro"), ("a", 100.0, "left")])
def test_un_arrastre_con_destino_o_boton_que_no_valen_no_pulsa_nada(escritorio, adaptador, x, y, boton):
    resultado = adaptador.drag_pointer(x, y, boton)

    assert not resultado.ok
    assert escritorio.raton == []


def test_sin_permiso_de_accesibilidad_no_se_arrastra():
    sin_permiso = textedit(accesibilidad=False)
    adaptador_sin_permiso = MacOSDesktopAdapter(boundary=sin_permiso, poll_timeout=0.2, poll_interval=0.01)

    resultado = adaptador_sin_permiso.drag_pointer(300.0, 300.0)

    assert not resultado.ok
    assert sin_permiso.raton == []
