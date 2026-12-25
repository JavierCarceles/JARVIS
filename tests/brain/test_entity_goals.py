# -*- coding: ascii -*-
"""
Objetivos creados desde entidades de la memoria de dominio (5.2, 5.3, 5.5, 5.6).

``Brain`` con una memoria real en ``tmp_path`` y el modelo sustituido: "abre X"
y "cierra X" dan un objetivo que ``think`` convierte en la accion registrada;
una frase que pide algo mas la decide el modelo; un streamer sin URL valida, una
entidad desconocida o ambigua no dan objetivo; las preferencias y el historial
desempatan; y el resultado observado de un objetivo se aprende.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.brain.htn_integration import HTNBrainIntegration
from src.brain.llm import Brain
from src.hands.planner.node import build_goal
from src.memory.entity_resolver import EntityResolver
from src.memory.storage import DEFAULT_USER_ID, Entity, MemoryManager

URL_NISSAXTER = "https://www.twitch.tv/nissaxter"
RESPUESTA_DEL_MODELO = {"message": {"content": '{"action": "abrir_chrome", "parameters": {}}'}}


def _entidad(entity_id: str, nombre: str, tipo: str, aliases: Any = (), **propiedades: Any) -> Entity:
    return Entity(
        id=entity_id, type=tipo, name=nombre, properties=dict(propiedades), aliases=list(aliases),
        created_at="2024-01-01T00:00:00", updated_at="2024-01-01T00:00:00",
    )


CATALOGO = [
    _entidad("nissaxter", "Nissaxter", "streamer", url=URL_NISSAXTER),
    _entidad("shroud", "Shroud", "streamer"),
    _entidad("malaurl", "Malaurl", "streamer", url="notaurl"),
    # La misma aplicacion en dos registros, como en el catalogo real.
    _entidad("google_chrome", "Google Chrome", "application", aliases=["chrome"]),
    _entidad("app_chrome", "Chrome", "application"),
    _entidad("app_lol", "League of Legends", "application", aliases=["lol"]),
    _entidad("app_lolclient", "Riot Client", "application", aliases=["lol"]),
]


@pytest.fixture
def memoria(tmp_path):
    gestor = MemoryManager(tmp_path / "memoria")
    for entidad in CATALOGO:
        assert gestor.save_entity(entidad)
    return gestor


@pytest.fixture
def cerebro(memoria):
    aplicaciones = MagicMock()
    aplicaciones.get_application.return_value = None  # solo la memoria de dominio
    brain = Brain(model="llama3")
    brain.memory_manager = memoria
    brain.entity_resolver = EntityResolver(memory_manager=memoria, app_manager=aplicaciones)
    return brain


def _interpretar(cerebro: Brain, frase: str):
    """Interpreta ``frase`` con el modelo sustituido; devuelve el resultado y el doble."""
    with patch("src.brain.llm.ollama.chat", return_value=RESPUESTA_DEL_MODELO) as modelo:
        return cerebro.interpret_intent(frase), modelo


# ---------------------------------------------------------------------------
# Abrir y cerrar una aplicacion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("frase, tipo, destino, entidad", [
    ("abre chrome", "open_application", "Google Chrome", "google_chrome"),
    ("cierra chrome", "close_application", "Google Chrome", "google_chrome"),
    ("abre el google chrome por favor", "open_application", "Google Chrome", "google_chrome"),
    ("jarvis cierra el chrome", "close_application", "Google Chrome", "google_chrome"),
    ("chrome", "open_application", "Chrome", "app_chrome"),
])
def test_la_frase_con_una_aplicacion_crea_su_objetivo_sin_consultar_al_modelo(cerebro, frase, tipo, destino, entidad):
    resultado, modelo = _interpretar(cerebro, frase)

    assert resultado["type"] == "goal"
    objetivo = resultado["goal"]
    assert (objetivo.type, objetivo.target) == (tipo, destino)
    assert objetivo.metadata["entity_id"] == entidad
    modelo.assert_not_called()


@pytest.mark.parametrize("frase, comando", [
    ("abre chrome", "[CMD: open_application('Google Chrome')]"),
    ("cierra chrome", "[CMD: close_application('Google Chrome')]"),
])
def test_think_devuelve_la_accion_registrada_para_abrir_y_cerrar(cerebro, frase, comando):
    with patch.object(cerebro, "_before_interpreting", side_effect=lambda texto: (None, texto)), \
            patch("src.brain.llm.ollama.chat", return_value=RESPUESTA_DEL_MODELO):
        assert cerebro.think(frase) == comando


@pytest.mark.parametrize("objetivo, comando", [
    (SimpleNamespace(type="open_application", target=" Bloc de notas "), "[CMD: open_application('Bloc de notas')]"),
    (SimpleNamespace(type="close_application", target="Spotify"), "[CMD: close_application('Spotify')]"),
    (SimpleNamespace(type="open_application", target="Chrome'); otra("), None),
    (SimpleNamespace(type="open_application", target=""), None),
    (SimpleNamespace(type="open_application", target={"name": "Chrome"}), None),
    (SimpleNamespace(type="navigate_stream", target=URL_NISSAXTER),
     "[CMD: navigate_to_url({'url': 'https://www.twitch.tv/nissaxter'})]"),
    (SimpleNamespace(type="navigate", target="notaurl"), None),
    (SimpleNamespace(type="search", target="gatos"), None),
    (None, None),
])
def test_solo_abrir_cerrar_y_navegar_con_un_destino_seguro_dan_comando(cerebro, objetivo, comando):
    assert cerebro._goal_command(objetivo) == comando


# ---------------------------------------------------------------------------
# Frases que piden algo mas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("frase", [
    "abre chrome y escribe hola",
    "abre chrome en la pantalla 2",
    "abre y cierra chrome",
    "que opinas de chrome",
    "maximiza chrome",
    "conversar con nissaxter",
    "busca info de nissaxter",
])
def test_una_frase_que_pide_algo_mas_que_abrir_o_cerrar_la_decide_el_modelo(cerebro, memoria, frase):
    resultado, modelo = _interpretar(cerebro, frase)

    assert resultado["type"] == "action"
    modelo.assert_called()
    assert memoria.get_conversational_memory() == []


# ---------------------------------------------------------------------------
# Navegacion a la URL de una entidad
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("frase", ["pon a nissaxter", "abre el stream de nissaxter", "nissaxter"])
def test_un_streamer_con_url_valida_da_un_objetivo_de_navegacion(cerebro, frase):
    resultado, modelo = _interpretar(cerebro, frase)

    objetivo = resultado["goal"]
    assert (objetivo.type, objetivo.target) == ("navigate_stream", URL_NISSAXTER)
    assert objetivo.metadata["entity_data"]["entity_url"] == URL_NISSAXTER
    modelo.assert_not_called()


@pytest.mark.parametrize("frase", ["pon a shroud", "pon a malaurl"])
def test_sin_url_valida_no_hay_objetivo_ni_url_inventada(cerebro, memoria, frase):
    resultado, _ = _interpretar(cerebro, frase)

    assert resultado["type"] == "action"
    assert cerebro.create_goal_from_user_input(frase) is None
    assert memoria.get_conversational_memory() == []


# ---------------------------------------------------------------------------
# Entidad desconocida o ambigua
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("frase", ["abre zzzzqqqq", "...", "abre lol"])
def test_una_entidad_desconocida_o_ambigua_no_crea_objetivo(cerebro, memoria, frase):
    resultado, _ = _interpretar(cerebro, frase)

    assert resultado["type"] != "goal"
    assert cerebro.create_goal_from_user_input(frase) is None
    assert memoria.get_conversational_memory() == []
    assert not (memoria.storage.base_path / "user_preferences.json").exists()


def test_las_preferencias_generales_del_usuario_desempatan(cerebro, memoria):
    assert memoria.update_user_preference(DEFAULT_USER_ID, "general", "preferred_entities", ["app_lolclient"])

    resultado, _ = _interpretar(cerebro, "abre lol")

    objetivo = resultado["goal"]
    assert (objetivo.type, objetivo.target) == ("open_application", "Riot Client")
    assert [alternativa["id"] for alternativa in objetivo.metadata["entity_alternatives"]] == ["app_lol"]


def test_la_entidad_del_historial_reciente_desempata(cerebro, memoria):
    assert memoria.add_conversational_memory("abre league of legends", "hecho", entities=["app_lol"])

    resultado, _ = _interpretar(cerebro, "abre lol")

    assert resultado["goal"].target == "League of Legends"


# ---------------------------------------------------------------------------
# Aprendizaje del resultado observado
# ---------------------------------------------------------------------------


def _integracion(memoria: MemoryManager) -> HTNBrainIntegration:
    integracion = HTNBrainIntegration.__new__(HTNBrainIntegration)
    integracion.memory_manager = memoria
    return integracion


def _resultado_de_ejecucion() -> SimpleNamespace:
    return SimpleNamespace(result=None, error_message=None, execution_time=0.5)


def test_el_resultado_de_un_objetivo_de_entidad_se_aprende_y_queda_en_el_historial(memoria):
    integracion = _integracion(memoria)
    objetivo = build_goal("open_application", "League of Legends", "Abrir League of Legends",
                          metadata={"entity_id": "app_lol"})
    assert objetivo is not None
    catalogo = (memoria.storage.base_path / "entities.json").read_bytes()

    integracion._register_goal_completion(objetivo, _resultado_de_ejecucion())
    integracion._register_goal_failure(objetivo, _resultado_de_ejecucion())

    historial = memoria.get_conversational_memory()
    assert [(entrada.entities, entrada.success) for entrada in historial] == [(["app_lol"], True), (["app_lol"], False)]
    aprendida = memoria.get_user_preferences(DEFAULT_USER_ID, "entity_resolution")
    assert [(p.preference_value, p.usage_count) for p in aprendida] == [("app_lol", 1)]
    assert aprendida[0].confidence == pytest.approx(0.5)
    assert (memoria.storage.base_path / "entities.json").read_bytes() == catalogo


def test_un_objetivo_sin_entidad_no_aprende_nada(memoria):
    objetivo = build_goal("navigate", "https://example.com", "Navegar")
    assert objetivo is not None

    _integracion(memoria)._register_goal_completion(objetivo, _resultado_de_ejecucion())

    assert [entrada.entities for entrada in memoria.get_conversational_memory()] == [[]]
    assert not (memoria.storage.base_path / "user_preferences.json").exists()
