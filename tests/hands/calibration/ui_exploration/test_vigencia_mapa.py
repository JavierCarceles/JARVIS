# -*- coding: ascii -*-
"""
Vigencia del mapa navegable (3.8.6.16.4).

Un mapa guarda el entorno en que se tomo. Si cambia el tamano o la escala de la
ventana caducan las coordenadas (la estructura sigue valiendo); si cambia la
version o el estado inicial, la estructura. Un camino que deja de reproducirse
queda invalidado hasta volver a verificarlo. Multiplataforma.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.desktop.platform_contract import Rect
from src.hands.calibration.ui_exploration import DeepUIExplorer, ExplorationBudget, ExplorationSafetyPolicy
from src.hands.calibration.ui_map_validity import (
    PART_COORDINATES,
    PART_STRUCTURE,
    assess_map_validity,
    refresh_map,
    revalidate_paths,
)
from src.hands.calibration.ui_navigation_map import (
    COORDS_STORED,
    UINavigator,
    build_navigation_map,
    same_geometry,
)
from tests.fixtures.simulated_chat_desktop import SimulatedChatDesktop


class _ChatEscalable(SimulatedChatDesktop):
    """La ventana se puede agrandar: los controles siguen en su sitio en pixeles,
    asi que su posicion relativa al area cliente cambia."""

    def __init__(self) -> None:
        super().__init__()
        self.ampliacion = 0.0
        self.escala = 1.0

    def _window(self):
        ventana = super()._window()
        caja = ventana.bounds
        grande = Rect(caja.left, caja.top, caja.right + self.ampliacion, caja.bottom + self.ampliacion)
        ventana.bounds = ventana.client_bounds = ventana.frame_bounds = grande
        ventana.scale_factor = self.escala
        ventana.display_id = "1"
        return ventana


def _montar(reinicio=True):
    escritorio = _ChatEscalable()
    explorador = DeepUIExplorer(
        adapter=escritorio, policy=ExplorationSafetyPolicy(allow_navigation=True),
        budget=ExplorationBudget(max_depth=3, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="chat", interaction="click", reset_root=escritorio.restart,
    )
    resultado = explorador.explore(escritorio.window_id, escritorio.pid)
    datos = build_navigation_map(
        resultado, "chat", "maquina-prueba", window=escritorio._window(), app_version="1.0")
    if not reinicio:
        explorador.reset_root = None
    escritorio.events.clear()
    navegador = UINavigator(explorador, datos, escritorio.window_id, escritorio.pid)
    return SimpleNamespace(escritorio=escritorio, navegador=navegador, datos=datos)


@pytest.fixture
def chat():
    return _montar()


def _chat_de(datos, nombre):
    return next(sid for sid, estado in datos["states"].items()
                if estado["path_from_root"] and estado["path_from_root"][-1]["element_ref"]["name"] == nombre)


def _vigencia(chat, **cambios):
    opciones = {"app_version": "1.0", **cambios}
    return assess_map_validity(chat.datos, chat.escritorio._window(), **opciones)


# ---------------------------------------------------------------------------
# Que caduca con cada cambio
# ---------------------------------------------------------------------------


def test_sin_cambios_el_mapa_vale(chat):
    vigencia = _vigencia(chat, root_matches=True)

    assert vigencia.valid
    assert vigencia.changes == []


def test_otro_tamano_de_ventana_caduca_solo_las_coordenadas(chat):
    chat.escritorio.ampliacion = 300.0

    vigencia = _vigencia(chat)

    assert vigencia.obsolete == [PART_COORDINATES]
    assert any(cambio.startswith("client_size") for cambio in vigencia.changes)
    assert not vigencia.needs_exploration


def test_otra_escala_caduca_las_coordenadas(chat):
    chat.escritorio.escala = 1.5

    assert _vigencia(chat).obsolete == [PART_COORDINATES]


def test_otro_monitor_con_la_misma_escala_no_caduca_nada(chat):
    otro = SimpleNamespace(display_id="2")

    vigencia = _vigencia(chat, display=otro)

    assert vigencia.valid
    assert any("display_id" in cambio for cambio in vigencia.changes)


def test_otra_version_de_la_aplicacion_caduca_la_estructura(chat):
    vigencia = _vigencia(chat, app_version="2.0")

    assert vigencia.obsolete == [PART_STRUCTURE]
    assert vigencia.needs_exploration


def test_una_actualizacion_menor_se_anota_y_no_caduca_nada(chat):
    """Los navegadores tienen una casi cada semana."""
    vigencia = _vigencia(chat, app_version="1.4.7")

    assert vigencia.valid
    assert any("app_version" in cambio for cambio in vigencia.changes)


def test_una_version_desconocida_no_cuenta_como_cambio(chat):
    assert _vigencia(chat, app_version="").valid


def test_otro_estado_inicial_caduca_la_estructura(chat):
    assert _vigencia(chat, root_matches=False).needs_exploration


def test_un_mapa_antiguo_sin_entorno_no_caduca_por_no_saber():
    """Los mapas guardados antes de esta unidad no llevan entorno."""
    ventana = SimpleNamespace(client_bounds=Rect(0, 0, 10, 10), scale_factor=2.0, dpi=None, display_id="1")

    assert assess_map_validity({"states": {}}, ventana).valid
    assert same_geometry(None, {"scale_factor": 2.0, "dpi": None, "client_size": [10.0, 10.0]})


# ---------------------------------------------------------------------------
# Uso de un mapa con coordenadas caducadas
# ---------------------------------------------------------------------------


def test_las_cajas_caducadas_no_se_usan(chat):
    chat.escritorio.ampliacion = 300.0
    chat.navegador.coordinates = COORDS_STORED

    resultado = chat.navegador.go_to(_chat_de(chat.datos, "Manolito"))

    assert not resultado.ok
    assert "caja guardada" in resultado.reason
    assert [e for e in chat.escritorio.events if e["tipo"] == "clic"] == []
    assert chat.datos["invalid_edges"] == [], "que caduque una caja no invalida el camino"


def test_en_vivo_la_estructura_sigue_sirviendo(chat):
    chat.escritorio.ampliacion = 300.0

    resultado = chat.navegador.go_to(_chat_de(chat.datos, "Manolito"))

    assert resultado.ok, resultado.to_dict()
    assert resultado.steps[-1].stored_offset_px is None


def test_refrescar_vuelve_a_tomar_las_cajas_y_deja_el_mapa_vigente(chat):
    chat.escritorio.ampliacion = 300.0

    vigencia = refresh_map(chat.navegador, app_version="1.0")

    assert vigencia.valid, vigencia.to_dict()
    chat.navegador.coordinates = COORDS_STORED
    assert chat.navegador.go_to(_chat_de(chat.datos, "Lucia")).ok


def test_refrescar_no_arregla_una_estructura_caducada(chat):
    chat.escritorio.contactos.remove("Lucia")

    vigencia = refresh_map(chat.navegador, app_version="1.0")

    assert vigencia.needs_exploration
    assert [e for e in chat.escritorio.events if e["tipo"] == "clic"] == []


def test_sin_reinicio_solo_se_refresca_lo_que_se_ve():
    """Aplicacion del usuario: no se navega para refrescar; en vivo sigue valiendo."""
    chat = _montar(reinicio=False)
    chat.escritorio.ampliacion = 300.0

    vigencia = refresh_map(chat.navegador, app_version="1.0")

    assert vigencia.obsolete == [PART_COORDINATES]
    assert chat.navegador.stored_boxes_valid(chat.datos["root_state_id"])
    assert [e for e in chat.escritorio.events if e["tipo"] == "clic"] == []


# ---------------------------------------------------------------------------
# Caminos que dejan de reproducirse
# ---------------------------------------------------------------------------


def _romper_ajustes(chat):
    """El boton de Ajustes deja de llevar a Ajustes."""
    original = chat.escritorio._activate

    def sin_ajustes(control):
        if control["id"] != "nav_ajustes":
            original(control)

    chat.escritorio._activate = sin_ajustes
    return lambda: setattr(chat.escritorio, "_activate", original)


def _avisos(datos):
    return next(sid for sid, estado in datos["states"].items()
                if [p["element_ref"]["name"] for p in estado["path_from_root"] or []] == ["Ajustes", "Avisos"])


def test_un_camino_que_no_llega_invalida_su_tramo(chat):
    _romper_ajustes(chat)

    resultado = chat.navegador.go_to(_avisos(chat.datos))

    assert not resultado.ok
    assert [tramo["element_key"].split("|")[0] for tramo in chat.datos["invalid_edges"]] == ["nav_ajustes"]
    assert not _vigencia(chat).valid


def test_un_tramo_invalidado_no_se_vuelve_a_intentar(chat):
    _romper_ajustes(chat)
    chat.navegador.go_to(_avisos(chat.datos))
    chat.escritorio.events.clear()

    resultado = chat.navegador.go_to(_avisos(chat.datos))

    assert "invalidado" in resultado.reason
    assert chat.escritorio.events == []


def test_los_caminos_que_no_pasan_por_el_tramo_siguen_valiendo(chat):
    _romper_ajustes(chat)
    chat.navegador.go_to(_avisos(chat.datos))

    assert chat.navegador.go_to(_chat_de(chat.datos, "Manolito")).ok


def test_reverificar_recupera_el_tramo_cuando_vuelve_a_funcionar(chat):
    arreglar = _romper_ajustes(chat)
    chat.navegador.go_to(_avisos(chat.datos))

    sigue_roto = revalidate_paths(chat.navegador)
    arreglar()
    recuperado = revalidate_paths(chat.navegador)

    assert sigue_roto["recovered"] == 0
    assert sigue_roto["still_invalid"] == 1
    assert recuperado["still_invalid"] == 0
    assert chat.navegador.go_to(_avisos(chat.datos)).ok


def test_reverificar_solo_repite_los_caminos_afectados(chat):
    _romper_ajustes(chat)()
    chat.navegador.go_to(_avisos(chat.datos))  # sano: no invalida nada

    informe = revalidate_paths(chat.navegador)

    assert informe == {"checked": 0, "recovered": 0, "pending": 0, "still_invalid": 0}


def test_sin_presupuesto_los_caminos_quedan_pendientes(chat):
    _romper_ajustes(chat)
    chat.navegador.go_to(_avisos(chat.datos))

    informe = revalidate_paths(chat.navegador, max_seconds=0.0)

    assert informe["checked"] == 0
    assert informe["pending"] >= 1
