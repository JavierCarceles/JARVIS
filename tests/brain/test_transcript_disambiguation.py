# -*- coding: ascii -*-
"""
Segunda inferencia LLM para transcripciones dudosas (4.5.6.9, 4.5.6.11).

El LLM solo puede devolver uno de los candidatos o "desconocida": una entidad
inventada, un JSON invalido, un modelo caido o un timeout dan ``None`` con su
motivo, y quien llama vuelve a la correccion determinista o pregunta. El modelo
se sustituye por una funcion; no se llama a Ollama.
"""

from __future__ import annotations

import json
import time

import pytest

from src.brain.transcript_disambiguation import (
    UNKNOWN_ENTITY,
    build_prompt,
    disambiguate,
    llm_reasons,
    parse_response,
)

CANDIDATOS = ["Google Chrome", "Chromium"]


def _respuesta(**campos):
    datos = {"intent": "abrir", "entity": "Google Chrome", "parameters": {}, "ambiguities": []}
    datos.update(campos)
    return json.dumps(datos)


# ---------------------------------------------------------------------------
# Cuando hace falta la segunda inferencia
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("texto, confianza, baja, candidatos, concluyente, motivos", [
    ("abre chrome", None, None, ["Google Chrome"], True, []),
    ("abre chrome", 0.2, 0.5, ["Google Chrome"], True, ["confianza_baja"]),
    ("abre chrome", 0.2, None, ["Google Chrome"], True, []),
    ("abre crom", None, None, ["Google Chrome", "Chromium"], False,
     ["varios_candidatos", "correccion_no_concluyente"]),
    ("abre chrome y luego spotify", None, None, [], True, ["orden_compuesta"]),
    ("abre el", None, None, [], True, ["texto_incompleto"]),
    ("chrome", None, None, [], True, ["texto_incompleto"]),
    ("", 0.1, 0.5, ["A", "B"], False, []),
])
def test_motivos_para_preguntar_al_llm(texto, confianza, baja, candidatos, concluyente, motivos):
    assert llm_reasons(texto, confianza, baja, candidatos, concluyente) == motivos


# ---------------------------------------------------------------------------
# Validacion de la salida
# ---------------------------------------------------------------------------


def test_una_respuesta_valida_devuelve_el_candidato_tal_como_esta_escrito():
    resultado = parse_response("Claro: " + _respuesta(entity="google chrome", parameters={"monitor": "2"}), CANDIDATOS)

    assert resultado.entity == "Google Chrome"
    assert resultado.intent == "abrir"
    assert resultado.parameters == {"monitor": "2"}
    assert resultado.resolved


def test_desconocida_es_una_respuesta_valida_sin_resolver():
    resultado = parse_response(_respuesta(entity="Desconocida"), CANDIDATOS)

    assert resultado.entity == UNKNOWN_ENTITY
    assert not resultado.resolved


@pytest.mark.parametrize("salida", [
    _respuesta(entity="Firefox"),
    _respuesta(intent="formatear"),
    "no tengo ni idea",
    "{entity: Google Chrome}",
    "[1, 2]",
    "",
    None,
])
def test_entidad_inventada_intencion_desconocida_o_json_invalido_se_rechazan(salida):
    assert parse_response(salida, CANDIDATOS) is None


def test_el_prompt_lleva_el_texto_los_candidatos_y_prohibe_ejecutar():
    prompt = build_prompt("abre crom", CANDIDATOS, ["Google Chrome", "Chromium", "Spotify"])

    assert "NO ejecutes nada" in prompt
    assert '"texto_original": "abre crom"' in prompt
    assert '"candidatos": ["Google Chrome", "Chromium"]' in prompt


# ---------------------------------------------------------------------------
# Limite de tiempo y fallos del modelo
# ---------------------------------------------------------------------------


def test_respuesta_correcta():
    resultado = disambiguate("abre crom", CANDIDATOS, CANDIDATOS, generate=lambda prompt: _respuesta())

    assert resultado["status"] == "ok"
    assert resultado["result"].entity == "Google Chrome"


def test_sin_candidatos_no_se_llama_al_modelo():
    llamadas = []

    resultado = disambiguate("abre crom", [], CANDIDATOS, generate=llamadas.append)

    assert resultado == {"result": None, "status": "sin_candidatos"}
    assert llamadas == []


def _modelo_caido(prompt):
    raise ConnectionError("ollama no responde")


def _modelo_lento(prompt):
    time.sleep(1.0)
    return _respuesta()


# El limite corto solo para el modelo lento: los demas tienen margen aunque el equipo vaya cargado.
@pytest.mark.parametrize("modelo, estado, limite", [
    (_modelo_caido, "no_disponible", 5.0),
    (lambda prompt: _respuesta(entity="Firefox"), "salida_invalida", 5.0),
    (lambda prompt: "sin json", "salida_invalida", 5.0),
    (_modelo_lento, "timeout", 0.1),
])
def test_un_fallo_del_modelo_devuelve_su_motivo_y_ningun_resultado(modelo, estado, limite):
    resultado = disambiguate("abre crom", CANDIDATOS, CANDIDATOS, generate=modelo, timeout_seconds=limite)

    assert resultado == {"result": None, "status": estado}
