# -*- coding: ascii -*-
"""
Correccion determinista de transcripciones (4.5.6.7) y sus sustituciones.

``correct_transcript`` solo propone lo que esta en el vocabulario, no altera
una forma ya correcta, aplica lo aprendido y deja como dudoso lo que tiene dos
candidatos cercanos. ``apply_replacements`` pone las sustituciones sobre la frase
ORIGINAL: lo que no se corrige (una direccion web, un signo) conserva su forma.
Vocabulario sintetico; no se lee el catalogo ni data/.
"""

from __future__ import annotations

import pytest

from src.ear.correction import apply_replacements, correct_transcript, normalize_text, phonetic_key
from src.ear.vocabulary import KIND_APPLICATION, KIND_COMMAND, VocabularyEntry

VOCABULARIO = [
    VocabularyEntry("Google Chrome", KIND_APPLICATION, ["chrome"]),
    VocabularyEntry("Spotify", KIND_APPLICATION, []),
    VocabularyEntry("abre", KIND_COMMAND, ["abrir"]),
]
# "krom" suena igual que "crom": dos aplicaciones para la misma forma oida.
CON_DOS_PARECIDAS = VOCABULARIO + [VocabularyEntry("Chromium", KIND_APPLICATION, ["krom"])]


# ---------------------------------------------------------------------------
# Sustituciones sobre la frase original
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("texto, sustituciones, esperado", [
    ("abre crom", {1: (2, "Google Chrome")}, "abre Google Chrome"),
    ("abre crom y discor", {1: (2, "Google Chrome"), 3: (4, "Discord")}, "abre Google Chrome y Discord"),
    ("pon visual estudio code ahora", {1: (4, "Visual Studio Code")}, "pon Visual Studio Code ahora"),
    ("Abre crom y ve a youtube.com", {1: (2, "Google Chrome")}, "Abre Google Chrome y ve a youtube.com"),
    ("abre !!! crom", {1: (2, "Google Chrome")}, "abre !!! Google Chrome"),
    ("abre crom", {}, "abre crom"),
    ("abre crom", {7: (8, "Nada")}, "abre crom"),
    ("", {0: (1, "Nada")}, ""),
    (None, {}, ""),
])
def test_las_sustituciones_respetan_lo_que_no_se_corrige(texto, sustituciones, esperado):
    assert apply_replacements(texto, sustituciones) == esperado


def test_los_indices_son_del_texto_normalizado_aunque_una_palabra_tenga_varios_tokens():
    # "youtube.com" son dos tokens normalizados: "crom" es el token 5 aunque sea la palabra 4.
    assert apply_replacements("ve a youtube.com y crom", {5: (6, "Google Chrome")}) == (
        "ve a youtube.com y Google Chrome")


# ---------------------------------------------------------------------------
# Correccion
# ---------------------------------------------------------------------------


def test_una_frase_correcta_no_se_toca():
    resultado = correct_transcript("Abre Chrome", VOCABULARIO)

    assert resultado.normalized_text == "abre chrome"
    assert resultado.corrected_text == "abre chrome"
    assert not resultado.changed
    assert resultado.conclusive
    assert resultado.replacements == {}


def test_lo_aprendido_se_aplica_y_queda_como_sustitucion():
    resultado = correct_transcript("abre espotifai", VOCABULARIO, learned={"Espotifai": "Spotify"})

    assert resultado.corrected_text == "abre Spotify"
    assert resultado.replacements == {1: (2, "Spotify")}
    assert [(c.canonical, c.method) for c in resultado.applied if c.method != "exact"] == [("Spotify", "learned")]


def test_una_forma_que_suena_igual_se_corrige_sin_dudas():
    # "crom" y "chrome" tienen la misma clave fonetica y no hay otro candidato.
    assert phonetic_key("crom") == phonetic_key("chrome")

    resultado = correct_transcript("abre crom", VOCABULARIO, accept_score=0.8)

    assert resultado.corrected_text == "abre Google Chrome"
    assert resultado.conclusive
    assert resultado.replacements == {1: (2, "Google Chrome")}


def test_dos_candidatos_cercanos_quedan_como_duda_y_no_se_corrige():
    resultado = correct_transcript("abre crom", CON_DOS_PARECIDAS, ambiguity_gap=0.2)

    assert not resultado.conclusive
    assert resultado.corrected_text == "abre crom"
    assert sorted(c.canonical for c in resultado.ambiguous[0]) == ["Chromium", "Google Chrome"]
    assert resultado.ambiguous[0][0].span == (1, 2)


def test_lo_que_no_esta_en_el_vocabulario_no_se_inventa():
    resultado = correct_transcript("abre la zzzzzz", VOCABULARIO)

    assert resultado.corrected_text == "abre la zzzzzz"
    assert resultado.replacements == {}
    assert resultado.ambiguous == []


@pytest.mark.parametrize("texto", ["", "   ", None, "...!"])
def test_sin_palabras_no_hay_nada_que_corregir(texto):
    resultado = correct_transcript(texto, VOCABULARIO)

    assert resultado.corrected_text == ""
    assert resultado.candidates == []


def test_normalizar_quita_tildes_mayusculas_y_signos():
    assert normalize_text("\u00a1Abre  M\u00fasica, YA!") == "abre musica ya"
    assert normalize_text("pon dos", numbers=True) == "pon 2"
