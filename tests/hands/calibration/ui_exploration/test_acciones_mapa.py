# -*- coding: ascii -*-
"""
Pulsar un elemento de una aplicacion calibrada a fondo (3.8.7.3, 3.8.10.1.2).

``MapInteraction`` sobre el escritorio de chat simulado: abre o reutiliza la
aplicacion por el lanzador, usa el mapa guardado, localiza el elemento en vivo y
lo pulsa con clic verificado. Comprueba tambien lo que NO hace: pulsar "Enviar",
elegir entre repetidos, usar un mapa de otra version o dar por bueno un clic sin
efecto. Multiplataforma, sin tocar data/.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.hands.calibration.ui_exploration import DeepUIExplorer, ExplorationBudget, ExplorationSafetyPolicy
from src.hands.calibration.ui_map_actions import (
    STATUS_ACTIVATED,
    STATUS_AMBIGUOUS,
    STATUS_APP_UNAVAILABLE,
    STATUS_FORBIDDEN,
    STATUS_MAP_MISSING,
    STATUS_MAP_OBSOLETE,
    STATUS_MAP_VISUAL,
    STATUS_NO_CHANGE,
    STATUS_NOT_FOUND,
    MapActionResult,
    MapInteraction,
)
from src.hands.calibration.ui_navigation_map import build_navigation_map, map_path, save_navigation_map
from tests.fixtures.simulated_chat_desktop import SimulatedChatDesktop

MAQUINA = "maquina-prueba"


class _Lanzador:
    """Lanzador de produccion sustituido: devuelve la ventana del escritorio simulado."""

    def __init__(self, escritorio, version="", abre=True):
        self.escritorio = escritorio
        self.version = version
        self.abre = abre
        self.aperturas = []

    def open(self, name, timeout=15.0):
        self.aperturas.append(name)
        if not self.abre:
            return SimpleNamespace(success=False, window=None, target=None,
                                   error=SimpleNamespace(message="Chat no esta instalada"))
        return SimpleNamespace(success=True, window=self.escritorio._window(), error=None,
                               target=SimpleNamespace(evidence={"version": self.version}))


def _montar(tmp_path, guardar_mapa=True, version_mapa=None, visual=False, **lanzador):
    escritorio = SimulatedChatDesktop()
    explorador = DeepUIExplorer(
        adapter=escritorio, policy=ExplorationSafetyPolicy(allow_navigation=True),
        budget=ExplorationBudget(max_depth=3, max_states=20, max_seconds=60, settle_timeout=0.05, settle_poll=0.01),
        app_id="chat", interaction="click", reset_root=escritorio.restart,
    )
    datos = build_navigation_map(explorador.explore(escritorio.window_id, escritorio.pid), "chat", MAQUINA)
    if version_mapa is not None:
        datos["environment"]["app_version"] = version_mapa
    if visual:
        datos["visual"] = True
    if guardar_mapa:
        save_navigation_map(datos, base_dir=tmp_path)
    escritorio.restart()
    escritorio.events.clear()
    interaccion = MapInteraction(
        launcher=_Lanzador(escritorio, **lanzador), adapter=escritorio, maps_dir=tmp_path, machine_id=MAQUINA,
    )
    return SimpleNamespace(escritorio=escritorio, interaccion=interaccion)


def _clics(escritorio):
    return [e["control"] for e in escritorio.events if e["tipo"] == "clic"]


def test_pulsa_lo_que_esta_a_la_vista(tmp_path):
    chat = _montar(tmp_path)

    resultado = chat.interaccion.activate("Chat", "LUCIA")

    assert resultado.success, resultado.reason
    assert resultado.status == STATUS_ACTIVATED
    assert chat.escritorio.contact == "Lucia"
    assert _clics(chat.escritorio) == ["contacto_lucia"]
    assert resultado.click_point is not None


def test_si_esta_en_otro_estado_navega_por_el_mapa_y_lo_pulsa(tmp_path):
    chat = _montar(tmp_path)

    resultado = chat.interaccion.activate({"name": "Chat", "app_key": "chat"}, "avisos")

    assert resultado.success, resultado.reason
    assert chat.escritorio.tab == "Avisos"
    assert _clics(chat.escritorio) == ["nav_ajustes", "tab_avisos"]
    assert len(resultado.steps) == 2


def test_no_pulsa_un_boton_con_efecto(tmp_path):
    chat = _montar(tmp_path)
    chat.escritorio.contact = "Lucia"
    chat.escritorio.draft = "hola"

    resultado = chat.interaccion.activate("Chat", "Enviar")

    assert not resultado.success
    assert resultado.status == STATUS_FORBIDDEN
    assert "enviar" in resultado.reason
    assert chat.escritorio.events == []


def test_con_repetidos_pregunta_y_la_respuesta_elige(tmp_path):
    chat = _montar(tmp_path)
    chat.escritorio.contactos.append("Lucia")

    duda = chat.interaccion.activate("Chat", "Lucia")

    assert duda.status == STATUS_AMBIGUOUS
    assert len(duda.candidates) == 2
    assert duda.question
    assert _clics(chat.escritorio) == []

    elegido = chat.interaccion.activate("Chat", "Lucia", choice=2)

    assert elegido.success, elegido.reason
    assert chat.escritorio.events[-1] == {"tipo": "contacto_seleccionado", "contacto": "Lucia"}
    assert elegido.click_point[1] > duda.candidates[0]["bbox"][3]


def test_lo_que_no_existe_no_se_inventa(tmp_path):
    chat = _montar(tmp_path)

    resultado = chat.interaccion.activate("Chat", "Pedro")

    assert resultado.status == STATUS_NOT_FOUND
    assert not resultado.success
    assert "contacto_seleccionado" not in [e["tipo"] for e in chat.escritorio.events]


def test_un_clic_sin_efecto_no_se_da_por_hecho(tmp_path):
    chat = _montar(tmp_path)

    resultado = chat.interaccion.activate("Chat", "Chats")

    assert _clics(chat.escritorio) == ["nav_chats"]
    assert resultado.status == STATUS_NO_CHANGE
    assert not resultado.success


def test_sin_mapa_pide_calibrar_y_no_toca_nada(tmp_path):
    chat = _montar(tmp_path, guardar_mapa=False)

    resultado = chat.interaccion.activate("Chat", "Lucia")

    assert resultado.status == STATUS_MAP_MISSING
    assert resultado.needs_calibration
    assert chat.escritorio.events == []


@pytest.mark.parametrize("contenido", ["{ esto no es json", "[]", '{"schema": "abc"}'])
def test_un_mapa_ilegible_cuenta_como_no_tenerlo(tmp_path, contenido):
    chat = _montar(tmp_path)
    map_path("chat", MAQUINA, tmp_path).write_text(contenido, encoding="utf-8")

    resultado = chat.interaccion.activate("Chat", "Lucia")

    assert resultado.status == STATUS_MAP_MISSING
    assert resultado.needs_calibration
    assert chat.escritorio.events == []


def test_un_mapa_de_otra_version_de_la_aplicacion_no_se_usa(tmp_path):
    chat = _montar(tmp_path, version_mapa="1.0", version="2.0")

    resultado = chat.interaccion.activate("Chat", "Lucia")

    assert resultado.status == STATUS_MAP_OBSOLETE
    assert resultado.needs_calibration
    assert "app_version" in resultado.reason
    assert chat.escritorio.events == []


def test_un_mapa_hecho_mirando_la_pantalla_no_sirve_para_pulsar_por_nombre(tmp_path):
    chat = _montar(tmp_path, visual=True)

    resultado = chat.interaccion.activate("Chat", "Lucia")

    assert resultado.status == STATUS_MAP_VISUAL
    assert not resultado.needs_calibration, "volver a calibrar daria lo mismo"
    assert chat.escritorio.events == []


def test_un_camino_que_fallo_una_vez_se_vuelve_a_probar(tmp_path):
    """Un aviso delante o una carga lenta no pueden dejarlo muerto hasta recalibrar."""
    chat = _montar(tmp_path)
    original = chat.escritorio._activate
    chat.escritorio._activate = lambda control: None  # nada responde
    assert not chat.interaccion.activate("Chat", "avisos").success

    chat.escritorio._activate = original
    resultado = chat.interaccion.activate("Chat", "avisos")

    assert resultado.success, resultado.reason
    assert chat.escritorio.tab == "Avisos"


def test_si_la_aplicacion_no_se_abre_lo_dice(tmp_path):
    chat = _montar(tmp_path, abre=False)

    resultado = chat.interaccion.activate("Chat", "Lucia")

    assert resultado.status == STATUS_APP_UNAVAILABLE
    assert resultado.reason == "Chat no esta instalada"
    assert chat.interaccion.launcher.aperturas == ["Chat"]


def test_sin_aplicacion_no_se_abre_nada(tmp_path):
    chat = _montar(tmp_path)

    resultado = chat.interaccion.activate("  ", "Lucia")

    assert resultado.status == STATUS_APP_UNAVAILABLE
    assert chat.interaccion.launcher.aperturas == []


# ---------------------------------------------------------------------------
# Entrada unica: CalibrationManager y accion registrada
# ---------------------------------------------------------------------------


def test_el_gestor_usa_el_lanzador_y_el_adaptador_del_pipeline_unico(monkeypatch):
    from src.hands.calibration import ui_map_actions
    from src.hands.calibration.calibration_manager import CalibrationManager

    creadas = []

    class _Interaccion:
        def __init__(self, **opciones):
            self.opciones = opciones
            self.llamada = None
            creadas.append(self)

        def activate(self, app, element, choice=None, allow_text=False):
            self.llamada = (app, element, choice, allow_text)
            return MapActionResult(True, STATUS_ACTIVATED, app["name"], element)

    monkeypatch.setattr(ui_map_actions, "MapInteraction", _Interaccion)
    gestor = CalibrationManager.__new__(CalibrationManager)
    gestor._calibration_pipeline = SimpleNamespace(
        launcher="lanzador", adapter="adaptador", store=SimpleNamespace(machine_id="equipo-1"),
        launch_timeout=7.0, navigation_containers=None,
    )

    resultado = gestor.activate_application_element({"name": "Bloc de notas"}, "Ver", choice=2, allow_text=True)

    assert resultado.success
    assert creadas[0].opciones == {
        "launcher": "lanzador", "adapter": "adaptador", "machine_id": "equipo-1", "launch_timeout": 7.0,
    }
    app, elemento, eleccion, permiso = creadas[0].llamada
    assert app["name"] == "Bloc de notas"
    assert app["app_key"] == "notepad"
    assert (elemento, eleccion, permiso) == ("Ver", 2, True)


@pytest.mark.parametrize("exito, error", [(True, None), (False, "no pulso 'Enviar': prohibido")])
def test_la_accion_registrada_devuelve_el_resultado_con_su_error(monkeypatch, exito, error):
    from src.hands.apps import applications_core

    pedidos = []

    class _Gestor:
        def activate_application_element(self, application, element, choice=None, allow_text=False):
            pedidos.append((application, element, choice, allow_text))
            estado = STATUS_ACTIVATED if exito else STATUS_FORBIDDEN
            return MapActionResult(exito, estado, application["name"], element, reason=error or "")

    monkeypatch.setattr(applications_core, "get_calibration_manager", _Gestor)

    salida = applications_core.activar_elemento_aplicacion("WhatsApp", "Enviar")

    assert pedidos == [({"name": "WhatsApp"}, "Enviar", None, False)]
    assert salida["success"] is exito
    assert salida["error"] == error
    assert salida["application"] == "WhatsApp"
