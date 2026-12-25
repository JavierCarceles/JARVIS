# -*- coding: ascii -*-
"""
Resolucion de entidades por nombre, alias, mencion, contexto y ambiguedad (5.2, 5.6).

``EntityResolver`` con una memoria real en ``tmp_path`` y el catalogo de
aplicaciones sustituido por un doble que no conoce ninguna (salvo donde se dice):
nombre exacto con mayusculas y espacios, alias, mencion dentro de una frase,
tipo incompatible, referencia vacia, varias candidatas sin evidencia (ambigua,
nunca una eleccion silenciosa), evidencia de contexto y aprendizaje solo con un
resultado observado. Comprueba tambien que resolver no escribe nada y que el
catalogo ``entities.json`` no cambia.
"""

from __future__ import annotations

import json
from typing import Any, List
from unittest.mock import MagicMock

import pytest

from src.hands.apps.applications_core import ApplicationKnowledge
from src.memory.entity_resolver import EntityResolver, ResolutionContext
from src.memory.storage import Entity, MemoryManager


def _entidad(entity_id: str, nombre: str, tipo: str = "streamer", aliases: Any = (), tags: Any = (),
             confianza: float = 1.0, **propiedades: Any) -> Entity:
    return Entity(
        id=entity_id, type=tipo, name=nombre, properties=dict(propiedades), aliases=list(aliases),
        tags=list(tags), confidence=confianza, created_at="2024-01-01T00:00:00", updated_at="2024-01-01T00:00:00",
    )


CATALOGO = [
    _entidad("nissaxter", "Nissaxter", url="https://www.twitch.tv/nissaxter", category="gaming"),
    _entidad("pokimane", "Pokimane", aliases=["Poki"], url="https://www.twitch.tv/pokimane"),
    _entidad("app_twitch", "Twitch", "application", url="https://www.twitch.tv"),
    _entidad("app_chrome", "Google Chrome", "application", aliases=["chrome"]),
    _entidad("app_youtube", "YouTube", "application", aliases=["yt"]),
    _entidad("app_vs", "Visual Studio", "application"),
    _entidad("app_vscode", "Visual Studio Code", "application", aliases=["code"]),
    _entidad("app_lol", "League of Legends", "application", aliases=["lol"]),
    _entidad("app_lolclient", "Riot Client", "application", aliases=["lol"]),
    _entidad("app_github", "GitHub Desktop", "application", aliases=["gh"]),
]


def _contexto(**campos: Any) -> ResolutionContext:
    valores = {"conversation_history": [], "current_intent": None, "recent_entities": [],
               "user_preferences": {}, "session_info": {}}
    valores.update(campos)
    return ResolutionContext(**valores)


@pytest.fixture
def memoria(tmp_path):
    gestor = MemoryManager(tmp_path / "memoria")
    for entidad in CATALOGO:
        assert gestor.save_entity(entidad)
    return gestor


@pytest.fixture
def resolutor(memoria):
    aplicaciones = MagicMock()
    aplicaciones.get_application.return_value = None  # el catalogo de apps no conoce nada
    return EntityResolver(memory_manager=memoria, app_manager=aplicaciones)


def _preferencias(memoria: MemoryManager):
    return memoria.storage.base_path / "user_preferences.json"


# ---------------------------------------------------------------------------
# Nombre y alias exactos
# ---------------------------------------------------------------------------


def test_nombre_exacto_sin_importar_mayusculas_ni_espacios(resolutor):
    resultado = resolutor.resolve_entity("  NISSAXTER ")

    assert resultado.entity.id == "nissaxter"
    assert resultado.resolution_method == "exact_match"
    assert resultado.confidence == pytest.approx(1.0)
    assert resultado.is_resolved
    assert resultado.alternatives == []


def test_alias_registrado(resolutor):
    assert resolutor.resolve_entity("Poki").entity.id == "pokimane"


def test_el_nombre_de_una_entidad_gana_al_alias_de_otra(memoria, resolutor):
    memoria.save_entity(_entidad("alfa", "Alfa", aliases=["beta"]))
    memoria.save_entity(_entidad("beta", "Beta"))

    assert resolutor.resolve_entity("beta").entity.id == "beta"


def test_una_palabra_que_solo_esta_en_las_propiedades_no_resuelve_nada(resolutor):
    # "gaming" es la categoria de Nissaxter, no su nombre ni un alias.
    assert not resolutor.resolve_entity("gaming").is_resolved


def test_twitch_es_la_aplicacion_y_no_un_streamer_con_twitch_en_su_url(resolutor):
    resultado = resolutor.resolve_entity("twitch")

    assert resultado.entity.id == "app_twitch"
    assert resultado.resolution_method == "exact_match"


@pytest.mark.parametrize("referencia", ["", "   ", "...", "zzzzqqqq"])
def test_sin_referencia_o_sin_entidad_no_hay_resolucion(resolutor, referencia):
    resultado = resolutor.resolve_entity(referencia)

    assert not resultado.is_resolved
    assert resultado.resolution_method == "temporary_creation"


def test_un_tipo_incompatible_no_resuelve(resolutor):
    assert not resolutor.resolve_entity("nissaxter", entity_type="application").is_resolved


def test_la_aplicacion_del_catalogo_conserva_el_id_de_su_entidad(memoria):
    aplicacion = ApplicationKnowledge(name="YouTube", type="video")
    aplicacion.metadata = {"entity_id": "youtube", "aliases": ["yt"]}
    aplicaciones = MagicMock()
    aplicaciones.get_application.return_value = aplicacion

    resultado = EntityResolver(memory_manager=memoria, app_manager=aplicaciones).resolve_entity("yt")

    assert resultado.entity.id == "youtube"
    assert resultado.resolution_method == "catalogo_global_aplicacion"


def test_un_registro_con_campos_nulos_no_rompe_la_resolucion(memoria, resolutor):
    ruta = memoria.storage.base_path / "entities.json"
    registros = json.loads(ruta.read_text(encoding="utf-8"))
    registros.append({"id": "rara", "type": "application", "name": None, "properties": None,
                      "aliases": None, "tags": None})
    ruta.write_text(json.dumps(registros), encoding="utf-8")
    nuevo = EntityResolver(memory_manager=MemoryManager(memoria.storage.base_path),
                           app_manager=resolutor.app_manager)

    assert nuevo.resolve_entity("nissaxter").entity.id == "nissaxter"
    assert nuevo.resolve_entity("cierra chrome").entity.id == "app_chrome"
    assert not nuevo.resolve_entity("none").is_resolved
    assert not nuevo.resolve_entity("zzzzqqqq").is_resolved


# ---------------------------------------------------------------------------
# Mencion dentro de una frase
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("frase, esperada", [
    ("cierra chrome", "app_chrome"),
    ("abre el google chrome ya", "app_chrome"),
    ("pon a nissaxter", "nissaxter"),
    ("abre visual studio code", "app_vscode"),
    ("abre visual studio", "app_vs"),
])
def test_la_frase_nombra_una_entidad(resolutor, frase, esperada):
    resultado = resolutor.resolve_entity(frase)

    assert resultado.entity.id == esperada
    assert resultado.resolution_method == "mention_match"
    assert resultado.confidence == pytest.approx(0.9)
    assert resultado.is_resolved


@pytest.mark.parametrize("frase", [
    "abre youtube en chrome",    # nombra dos cosas distintas
    "abre gh ahora mismo vale",  # un alias de dos letras no es una mencion
    "que tiempo hace hoy aqui",
])
def test_la_frase_no_se_resuelve_por_mencion(resolutor, frase):
    assert not resolutor.resolve_entity(frase).is_resolved


# ---------------------------------------------------------------------------
# Varias candidatas: contexto o ambiguedad, nunca eleccion silenciosa
# ---------------------------------------------------------------------------


def test_dos_candidatas_sin_evidencia_son_una_ambiguedad_y_no_se_escribe_nada(memoria, resolutor):
    resultado = resolutor.resolve_entity("lol")

    assert resultado.is_ambiguous
    assert not resultado.is_resolved
    assert resultado.resolution_method == "ambiguous"
    assert sorted([resultado.entity.id] + [e.id for e in resultado.alternatives]) == ["app_lol", "app_lolclient"]
    assert "lol" in resultado.ambiguity_reason
    assert not _preferencias(memoria).exists()


def test_una_entidad_reciente_desempata(resolutor):
    resultado = resolutor.resolve_entity("lol", _contexto(recent_entities=["app_lolclient"]))

    assert resultado.entity.id == "app_lolclient"
    assert resultado.resolution_method == "context_disambiguation"
    assert [e.id for e in resultado.alternatives] == ["app_lol"]
    assert resultado.is_resolved


def test_la_mas_mencionada_en_el_historial_desempata(resolutor):
    historial = [{"entities": ["app_lol"]}, {"entities": ["app_lolclient", "app_lol"]}, {"message": "sin entidades"}]

    assert resolutor.resolve_entity("lol", _contexto(conversation_history=historial)).entity.id == "app_lol"


def test_las_preferencias_del_contexto_desempatan(resolutor):
    contexto = _contexto(user_preferences={"preferred_entities": ["app_lolclient"]})

    assert resolutor.resolve_entity("lol", contexto).entity.id == "app_lolclient"


@pytest.mark.parametrize("confianzas, ganadora", [((0.90, 0.72), 0), ((0.72, 0.90), 1), ((0.80, 0.78), None)])
def test_solo_gana_por_puntuacion_la_que_supera_con_claridad_a_la_segunda(confianzas, ganadora):
    candidatas = [_entidad("a", "A", confianza=confianzas[0]), _entidad("b", "B", confianza=confianzas[1])]

    elegida = EntityResolver._clear_winner(candidatas)

    assert elegida is (None if ganadora is None else candidatas[ganadora])


# ---------------------------------------------------------------------------
# Aprendizaje: solo con resultado observado, y sin tocar el catalogo
# ---------------------------------------------------------------------------


def test_resolver_muchas_veces_no_aprende_ni_escribe(memoria, resolutor):
    catalogo = (memoria.storage.base_path / "entities.json").read_bytes()

    for _ in range(5):
        resolutor.resolve_entity("lol", _contexto(recent_entities=["app_lol"]))
        resolutor.resolve_entity("cierra chrome")

    assert not _preferencias(memoria).exists()
    assert (memoria.storage.base_path / "entities.json").read_bytes() == catalogo


def test_tres_aciertos_observados_desempatan_y_un_fallo_lo_retira(memoria, resolutor):
    catalogo = (memoria.storage.base_path / "entities.json").read_bytes()
    acierto = resolutor.resolve_entity("league of legends")
    assert acierto.entity.id == "app_lol"

    resolutor.learn_from_resolution(acierto, True)
    assert resolutor.resolve_entity("lol").is_ambiguous  # un acierto no basta

    resolutor.learn_from_resolution(acierto, True)
    resolutor.learn_from_resolution(acierto, True)
    aprendida = resolutor.resolve_entity("lol")
    assert (aprendida.entity.id, aprendida.is_resolved) == ("app_lol", True)

    resolutor.learn_from_resolution(acierto, False)
    assert resolutor.resolve_entity("lol").is_ambiguous

    assert (memoria.storage.base_path / "entities.json").read_bytes() == catalogo


def test_el_aprendizaje_se_conserva_tras_reiniciar(memoria, resolutor):
    acierto = resolutor.resolve_entity("league of legends")
    for _ in range(3):
        resolutor.learn_from_resolution(acierto, True)

    aplicaciones = MagicMock()
    aplicaciones.get_application.return_value = None
    nuevo = EntityResolver(memory_manager=MemoryManager(memoria.storage.base_path), app_manager=aplicaciones)

    assert nuevo.resolve_entity("lol").entity.id == "app_lol"


@pytest.mark.parametrize("respuesta", [None, True, False])
def test_de_una_entidad_no_resuelta_no_se_aprende(memoria, resolutor, respuesta):
    resolutor.learn_from_resolution(resolutor.resolve_entity("zzzzqqqq"), respuesta)
    resolutor.learn_from_resolution(resolutor.resolve_entity("lol"), respuesta)

    assert not _preferencias(memoria).exists()


def test_sin_respuesta_del_usuario_no_se_aprende(memoria, resolutor):
    resolutor.learn_from_resolution(resolutor.resolve_entity("nissaxter"), None)

    assert not _preferencias(memoria).exists()


# ---------------------------------------------------------------------------
# Resolucion en lote
# ---------------------------------------------------------------------------


def test_el_lote_no_cambia_el_contexto_del_llamador_ni_el_de_resultados_anteriores(resolutor):
    contexto = _contexto(recent_entities=["previa"])

    resultados: List[Any] = resolutor.resolve_entities_batch(["nissaxter", "zzzzqqqq", "poki"], contexto)

    assert [r.is_resolved for r in resultados] == [True, False, True]
    assert contexto.recent_entities == ["previa"]
    assert resultados[0].context_used["recent_entities"] == []
    assert resultados[2].context_used["recent_entities"] == ["nissaxter"]
