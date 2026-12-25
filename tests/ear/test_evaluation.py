# -*- coding: ascii -*-
"""
Medicion del corpus de voz (4.5.6.2): WER por palabras y acierto de aplicacion
e intencion antes y despues de la correccion determinista. Corpus y vocabulario
sinteticos; no se usa microfono, modelo ni data/.
"""

from __future__ import annotations

import json

import pytest

from src.ear.evaluation import CorpusEntry, evaluate_corpus, load_corpus, word_error_rate
from src.ear.vocabulary import KIND_APPLICATION, KIND_COMMAND, VocabularyEntry

VOCABULARIO = [
    VocabularyEntry("Google Chrome", KIND_APPLICATION, ["chrome"]),
    VocabularyEntry("Spotify", KIND_APPLICATION, []),
    VocabularyEntry("abre", KIND_COMMAND, ["abrir"]),
]


@pytest.mark.parametrize("referencia, hipotesis, wer", [
    ("abre chrome", "abre chrome", 0.0),
    ("Abre Chrome.", "abre chrome", 0.0),
    ("abre chrome", "abre crom", 0.5),
    ("abre chrome", "abre", 0.5),
    ("abre chrome", "abre el chrome ya", 1.0),
    ("abre chrome", "", 1.0),
    ("", "", 0.0),
    ("", "ruido", 1.0),
    (None, None, 0.0),
])
def test_wer_por_palabras_normalizadas(referencia, hipotesis, wer):
    assert word_error_rate(referencia, hipotesis) == pytest.approx(wer)


def test_la_correccion_recupera_la_aplicacion_que_el_asr_deformo():
    corpus = [
        CorpusEntry("abre chrome", "abre chrome", "Google Chrome", "abre"),
        CorpusEntry("abre spotify", "abre espotifai", "Spotify", "abre"),
        CorpusEntry("que hora es", "que hora es"),
    ]

    informe = evaluate_corpus(corpus, VOCABULARIO, learned={"espotifai": "Spotify"})

    assert informe["frases"] == 3
    assert informe["wer"] == pytest.approx(round(0.5 / 3, 4))
    assert informe["aplicacion"] == {"esperadas": 2, "asr": 1, "corregida": 2}
    assert informe["intencion"] == {"esperadas": 2, "asr": 2, "corregida": 2}
    assert informe["sin_resolver"] == 0


def test_un_corpus_vacio_no_divide_por_cero():
    assert evaluate_corpus([], VOCABULARIO)["wer"] == pytest.approx(0.0)


def test_el_manifiesto_se_lee_y_se_saltan_las_entradas_sin_referencia(tmp_path):
    ruta = tmp_path / "manifiesto.json"
    ruta.write_text(json.dumps([
        {"referencia": "abre chrome", "transcrito": "abre crom", "aplicacion": "Google Chrome", "intencion": "abre"},
        {"transcrito": "sin referencia"},
        "no es una frase",
    ]), encoding="utf-8")

    assert load_corpus(ruta) == [CorpusEntry("abre chrome", "abre crom", "Google Chrome", "abre")]


def test_un_manifiesto_que_no_es_una_lista_se_rechaza(tmp_path):
    ruta = tmp_path / "manifiesto.json"
    ruta.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="lista"):
        load_corpus(ruta)
