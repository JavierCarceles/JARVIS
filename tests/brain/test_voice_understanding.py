# -*- coding: ascii -*-
"""
Comprension robusta de ordenes de voz (4.5.6.10 - 4.5.6.12, 4.5.6.16).

Cadena completa con vocabulario sintetico, correcciones aprendidas en ``tmp_path``,
un canal de aclaracion propio y el LLM sustituido por una funcion: corrige sin
tocar lo demas, pregunta cuando hay dos candidatos, confirma uno dudoso, aprende
de la respuesta ("no, Spotify"), no deja una segunda duda sin preguntar y nunca
ejecuta nada ni toca el catalogo.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, List

import pytest

from src.brain.clarification import OUTCOME_MESSAGES, ClarificationChannel
from src.brain.voice_understanding import (
    DECISION_CLARIFY,
    DECISION_CONFIRM,
    DECISION_CONTINUE,
    DECISION_DROPPED,
    DECISION_EMPTY,
    VoiceUnderstanding,
)
from src.ear.asr_config import VoiceUnderstandingConfig
from src.ear.learned_corrections import LearnedCorrections
from src.ear.vocabulary import KIND_APPLICATION, KIND_COMMAND, VocabularyEntry

CHROME = VocabularyEntry("Google Chrome", KIND_APPLICATION, ["chrome"])
# "krom" suena igual que "crom": con Chromium hay dos candidatos cercanos.
CHROMIUM = VocabularyEntry("Chromium", KIND_APPLICATION, ["krom"])
SPOTIFY = VocabularyEntry("Spotify", KIND_APPLICATION, [])
DISCORD = VocabularyEntry("Discord", KIND_APPLICATION, [])
ABRE = VocabularyEntry("abre", KIND_COMMAND, ["abrir"])


def _montar(tmp_path, vocabulario: List[VocabularyEntry], llm: Any = None, **config: Any) -> Any:
    # ambiguity_gap ancho: dos candidatos parecidos son siempre una duda en estos tests.
    opciones = {"enabled": True, "use_llm": llm is not None, "ambiguity_gap": 0.2}
    opciones.update(config)
    aprendidas = LearnedCorrections(tmp_path / "aprendidas.json", min_evidence=1)
    canal = ClarificationChannel()
    voz = VoiceUnderstanding(
        config=VoiceUnderstandingConfig(**opciones), vocabulary_provider=lambda: list(vocabulario),
        learned=aprendidas, channel=canal, llm_generate=llm,
    )
    return SimpleNamespace(voz=voz, canal=canal, aprendidas=aprendidas)


@pytest.fixture(autouse=True)
def ninguna_accion_se_ejecuta(monkeypatch):
    """4.5.6.16: comprender una frase nunca ejecuta una accion."""
    from src.hands.actions.action_registry import ActionRegistry

    def prohibido(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("la comprension de voz no debe ejecutar acciones")

    monkeypatch.setattr(ActionRegistry, "execute_action", prohibido)


# ---------------------------------------------------------------------------
# Sin dudas
# ---------------------------------------------------------------------------


def test_una_frase_correcta_sigue_igual_y_no_pregunta(tmp_path):
    montaje = _montar(tmp_path, [CHROME, SPOTIFY, ABRE])

    resultado = montaje.voz.process("Abre Chrome")

    assert resultado.decision == DECISION_CONTINUE
    assert resultado.text == "Abre Chrome"
    assert resultado.reply is None
    assert not montaje.canal.has_pending


def test_corrige_la_aplicacion_y_conserva_el_resto_de_la_frase(tmp_path):
    montaje = _montar(tmp_path, [CHROME, SPOTIFY, ABRE], accept_score=0.8)
    frase = "Abre crom y ve a youtube.es"
    registro = SimpleNamespace(
        text=frase, confidence=None,
        with_derivation=lambda texto, fuente, detalle: SimpleNamespace(texto=texto, fuente=fuente),
    )

    resultado = montaje.voz.process(frase, registro)

    assert resultado.decision == DECISION_CONTINUE
    assert resultado.text == "Abre Google Chrome y ve a youtube.es"
    assert resultado.original_text == frase
    assert (resultado.record.texto, resultado.record.fuente) == (resultado.text, "correccion_determinista")


@pytest.mark.parametrize("frase", ["", "   ", "...", None])
def test_una_frase_vacia_no_pasa_por_el_vocabulario(tmp_path, frase):
    montaje = _montar(tmp_path, [CHROME])

    assert montaje.voz.process(frase).decision == DECISION_EMPTY


def test_sin_vocabulario_sigue_con_la_frase_original(tmp_path):
    montaje = _montar(tmp_path, [CHROME])
    montaje.voz._vocabulary_provider = lambda: 1 / 0

    resultado = montaje.voz.process("abre crom")

    assert (resultado.decision, resultado.text) == (DECISION_CONTINUE, "abre crom")


# ---------------------------------------------------------------------------
# Dos candidatos: aclaracion
# ---------------------------------------------------------------------------


def test_dos_candidatos_cercanos_se_preguntan_y_la_respuesta_elige_y_aprende(tmp_path):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE])

    duda = montaje.voz.process("abre crom")

    assert duda.decision == DECISION_CLARIFY
    assert duda.reply == "Te refieres a Chromium o Google Chrome?"
    assert duda.text == ""
    assert montaje.canal.get_pending().candidates == ["Chromium", "Google Chrome"]

    resuelta = montaje.voz.handle_answer("google chrome")

    assert resuelta.decision == DECISION_CONTINUE
    assert resuelta.text == "abre Google Chrome"
    assert resuelta.original_text == "abre crom"
    assert montaje.aprendidas.active_mapping() == {"crom": "Google Chrome"}
    assert not montaje.canal.has_pending


def test_lo_aprendido_evita_la_pregunta_la_siguiente_vez(tmp_path):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE])
    montaje.aprendidas.record("crom", "Google Chrome")

    resultado = montaje.voz.process("abre crom")

    assert (resultado.decision, resultado.text) == (DECISION_CONTINUE, "abre Google Chrome")


def test_dos_dudas_en_la_misma_frase_se_preguntan_una_tras_otra(tmp_path):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, DISCORD, ABRE], accept_score=0.95)

    primera = montaje.voz.process("abre crom y discor")
    segunda = montaje.voz.handle_answer("google chrome")
    final = montaje.voz.handle_answer("si")

    assert primera.reply == "Te refieres a Chromium o Google Chrome?"
    assert (segunda.decision, segunda.reply) == (DECISION_CONFIRM, "Discord?")
    assert (final.decision, final.text) == (DECISION_CONTINUE, "abre Google Chrome y Discord")
    assert montaje.aprendidas.active_mapping() == {"crom": "Google Chrome", "discor": "Discord"}


def test_una_respuesta_que_no_elige_repite_la_pregunta_y_luego_lo_deja(tmp_path):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE])
    montaje.voz.process("abre crom")

    primera = montaje.voz.handle_answer("eh")
    segunda = montaje.voz.handle_answer("eh")

    assert (primera.decision, primera.reply) == (DECISION_CLARIFY, "Te refieres a Chromium o Google Chrome?")
    assert (segunda.decision, segunda.reply) == (DECISION_DROPPED, OUTCOME_MESSAGES["exhausted"])
    assert montaje.aprendidas.active_mapping() == {}


def test_una_orden_nueva_no_es_una_respuesta(tmp_path):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE])
    montaje.voz.process("abre crom")

    assert montaje.voz.handle_answer("pon la musica de siempre") is None
    assert not montaje.canal.has_pending


def test_sin_pregunta_pendiente_no_hay_respuesta_que_interpretar(tmp_path):
    assert _montar(tmp_path, [CHROME]).voz.handle_answer("si") is None


# ---------------------------------------------------------------------------
# Un candidato dudoso: confirmacion y "no, Spotify"
# ---------------------------------------------------------------------------


def _duda_con_un_candidato(tmp_path) -> Any:
    montaje = _montar(tmp_path, [CHROME, SPOTIFY, ABRE], accept_score=1.5)
    duda = montaje.voz.process("abre crom")
    assert (duda.decision, duda.reply) == (DECISION_CONFIRM, "Google Chrome?")
    return montaje


def test_aceptar_el_candidato_dudoso_lo_usa_y_lo_aprende(tmp_path):
    montaje = _duda_con_un_candidato(tmp_path)

    resultado = montaje.voz.handle_answer("s\u00ed")

    assert (resultado.decision, resultado.text) == (DECISION_CONTINUE, "abre Google Chrome")
    assert montaje.aprendidas.active_mapping() == {"crom": "Google Chrome"}


def test_no_spotify_usa_la_aplicacion_que_dice_el_usuario_y_la_aprende(tmp_path):
    montaje = _duda_con_un_candidato(tmp_path)

    resultado = montaje.voz.handle_answer("no, Spotify")

    assert (resultado.decision, resultado.text) == (DECISION_CONTINUE, "abre Spotify")
    assert montaje.aprendidas.active_mapping() == {"crom": "Spotify"}


def test_una_orden_nueva_al_rechazar_se_atiende_sin_el_no(tmp_path):
    montaje = _duda_con_un_candidato(tmp_path)

    resultado = montaje.voz.handle_answer("no, abre Spotify")

    assert (resultado.decision, resultado.text) == (DECISION_CONTINUE, "abre Spotify")
    assert not montaje.canal.has_pending


@pytest.mark.parametrize("respuesta", ["no", "no gracias", "no, zzzzzz"])
def test_un_rechazo_sin_aplicacion_conocida_no_hace_ni_aprende_nada(tmp_path, respuesta):
    montaje = _duda_con_un_candidato(tmp_path)

    resultado = montaje.voz.handle_answer(respuesta)

    assert resultado.decision == DECISION_DROPPED
    assert resultado.reply == OUTCOME_MESSAGES["rejected"]
    assert resultado.text == ""
    assert montaje.aprendidas.active_mapping() == {}
    assert not montaje.canal.has_pending


# ---------------------------------------------------------------------------
# Confianza de la transcripcion
# ---------------------------------------------------------------------------


def _con_umbrales(tmp_path) -> Any:
    return _montar(tmp_path, [CHROME, SPOTIFY, ABRE], accept_score=0.8, high_confidence=0.8, low_confidence=0.5)


def _registro(frase: str, confianza: float) -> Any:
    return SimpleNamespace(text=frase, confidence=confianza)


@pytest.mark.parametrize("frase, confianza", [("abre chrome", 0.9), ("abre chrome", 0.6), ("abre crom", 0.9)])
def test_con_confianza_suficiente_no_se_confirma(tmp_path, frase, confianza):
    montaje = _con_umbrales(tmp_path)

    assert montaje.voz.process(frase, _registro(frase, confianza)).decision == DECISION_CONTINUE


def test_con_confianza_baja_se_confirma_la_frase_entera(tmp_path):
    montaje = _con_umbrales(tmp_path)

    duda = montaje.voz.process("abre chrome", _registro("abre chrome", 0.3))
    aceptada = montaje.voz.handle_answer("vale")

    assert (duda.decision, duda.reply) == (DECISION_CONFIRM, "abre chrome?")
    assert (aceptada.decision, aceptada.text) == (DECISION_CONTINUE, "abre chrome")


def test_con_confianza_media_solo_se_confirma_lo_corregido(tmp_path):
    montaje = _con_umbrales(tmp_path)

    duda = montaje.voz.process("abre crom", _registro("abre crom", 0.6))

    assert (duda.decision, duda.reply) == (DECISION_CONFIRM, "Google Chrome?")


def test_rechazar_la_frase_entera_con_otra_propuesta_no_la_reanuda(tmp_path):
    montaje = _con_umbrales(tmp_path)
    montaje.voz.process("abre chrome", _registro("abre chrome", 0.3))

    resultado = montaje.voz.handle_answer("no, Spotify")

    assert (resultado.decision, resultado.text) == (DECISION_DROPPED, "")
    assert montaje.aprendidas.active_mapping() == {}


# ---------------------------------------------------------------------------
# Segunda inferencia LLM y sus fallos
# ---------------------------------------------------------------------------


def _llm(entidad: str) -> Any:
    return lambda prompt: json.dumps({"intent": "abrir", "entity": entidad, "parameters": {}, "ambiguities": []})


def test_el_llm_elige_entre_los_candidatos_y_no_se_pregunta(tmp_path):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE], llm=_llm("Google Chrome"))

    resultado = montaje.voz.process("abre crom")

    assert (resultado.decision, resultado.text) == (DECISION_CONTINUE, "abre Google Chrome")
    assert resultado.llm_status == "ok"
    assert not montaje.canal.has_pending


def _llm_caido(prompt: str) -> str:
    raise ConnectionError("ollama no responde")


@pytest.mark.parametrize("llm, estado", [
    (_llm("Firefox"), "salida_invalida"),
    (_llm("desconocida"), "ok"),
    (lambda prompt: "no lo se", "salida_invalida"),
    (_llm_caido, "no_disponible"),
])
def test_si_el_llm_no_resuelve_se_pregunta_al_usuario(tmp_path, llm, estado):
    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE], llm=llm)

    resultado = montaje.voz.process("abre crom")

    assert resultado.decision == DECISION_CLARIFY
    assert resultado.llm_status == estado
    assert montaje.canal.get_pending().candidates == ["Chromium", "Google Chrome"]


def test_desactivada_no_cambia_nada_en_el_brain(tmp_path):
    from src.brain.llm import Brain

    montaje = _montar(tmp_path, [CHROME, CHROMIUM, ABRE], enabled=False)
    brain = Brain.__new__(Brain)
    brain._voice_understanding = montaje.voz

    assert brain._voice_understanding_step("abre crom") == (None, "abre crom")
    assert not montaje.canal.has_pending
