# -*- coding: ascii -*-
"""
Configuracion del reconocimiento de voz (4.5.6.3, 4.5.6.10).

Sin fichero o sin seccion valen los valores por defecto; un valor invalido o
``null`` en un campo que no es opcional conserva el valor por defecto (antes
``beam_size: null`` rompia ``transcribe_kwargs`` con ``int(None)``).
"""

from __future__ import annotations

import json

import pytest

from src.ear.asr_config import (
    ASRConfig,
    load_asr_config,
    load_voice_understanding_config,
    transcribe_kwargs,
)


def _config(tmp_path, contenido):
    ruta = tmp_path / "config.json"
    ruta.write_text(json.dumps(contenido), encoding="utf-8")
    return ruta


def test_sin_fichero_valen_los_valores_por_defecto(tmp_path):
    assert load_asr_config(tmp_path / "no_existe.json") == ASRConfig()
    assert load_voice_understanding_config(tmp_path / "no_existe.json").enabled is False


def test_la_seccion_cambia_solo_lo_que_trae(tmp_path):
    config = load_asr_config(_config(tmp_path, {"asr": {"beam_size": "3", "vad_filter": 1, "language": "en"}}))

    assert (config.beam_size, config.vad_filter, config.language) == (3, True, "en")
    assert config.model_size == ASRConfig().model_size


@pytest.mark.parametrize("campo", ["beam_size", "word_timestamps", "language", "initial_prompt_max_chars"])
def test_null_en_un_campo_no_opcional_conserva_el_valor_por_defecto(tmp_path, campo):
    config = load_asr_config(_config(tmp_path, {"asr": {campo: None}}))

    assert getattr(config, campo) == getattr(ASRConfig(), campo)
    assert transcribe_kwargs(config, None)["beam_size"] == ASRConfig().beam_size


def test_null_en_un_campo_opcional_es_sin_valor(tmp_path):
    config = load_asr_config(_config(tmp_path, {"asr": {"temperature": None, "condition_on_previous_text": None}}))

    assert config.temperature is None
    assert "temperature" not in transcribe_kwargs(config, None)


def test_un_valor_invalido_conserva_el_valor_por_defecto(tmp_path):
    config = load_asr_config(_config(tmp_path, {"asr": {"beam_size": "muchos"}}))

    assert config.beam_size == ASRConfig().beam_size


def test_umbrales_de_confianza_incoherentes_se_ignoran(tmp_path):
    config = load_voice_understanding_config(_config(tmp_path, {
        "voice_understanding": {"enabled": True, "high_confidence": 0.4, "low_confidence": 0.9},
    }))

    assert config.enabled is True
    assert config.high_confidence is None


def test_un_fichero_ilegible_no_rompe(tmp_path):
    ruta = tmp_path / "config.json"
    ruta.write_text("{esto no es json", encoding="utf-8")

    assert load_asr_config(ruta) == ASRConfig()
