# -*- coding: utf-8 -*-
"""
Del texto a los sonidos de Kokoro (``src/mouth/spelling.py``): cifras en palabras
y cada grafia del espanol con un simbolo que este en el vocabulario del modelo.
Lo que no esta en el se descarta sin avisar, asi que no se oia.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from src.mouth.spelling import number_in_words, spanish_sounds, spell_numbers

RAIZ = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("numero, palabras", [
    (0, "cero"), (1, "uno"), (16, "dieciseis"), (21, "veintiuno"), (30, "treinta"), (31, "treinta y uno"),
    (100, "cien"), (101, "ciento uno"), (555, "quinientos cincuenta y cinco"), (1000, "mil"),
    (2026, "dos mil veintiseis"), (21_000, "veintiun mil"), (31_500, "treinta y un mil quinientos"),
    (100_000, "cien mil"), (1_000_000, "un millon"), (2_000_001, "dos millones uno"),
    (999_999_999, "novecientos noventa y nueve millones novecientos noventa y nueve mil novecientos noventa y nueve"),
])
def test_un_numero_se_dice_en_palabras(numero, palabras):
    assert number_in_words(numero) == palabras


@pytest.mark.parametrize("texto, dicho", [
    ("He hecho 1 de 3 pasos", "He hecho uno de tres pasos"),
    ("Queda un 12.5% libre", "Queda un doce punto cinco por ciento libre"),
    ("Mide 2,5 metros", "Mide dos coma cinco metros"),
    ("Hay 1.500 ficheros", "Hay mil quinientos ficheros"),
    ("Python 3.14.2", "Python tres punto catorce punto dos"),
    ("Son las 23:45.", "Son las veintitres : cuarenta y cinco ."),
    ("Codigo 007", "Codigo cero cero siete"),
    ("Llama al 1234567890", "Llama al uno dos tres cuatro cinco seis siete ocho nueve cero"),
    ("Sin cifras", "Sin cifras"),
])
def test_las_cifras_de_una_frase_se_dicen(texto, dicho):
    assert " ".join(spell_numbers(texto).split()) == dicho


@pytest.mark.parametrize("palabra, sonidos", [
    ("a\u00f1o", "a\u0272o"), ("ano", "ano"), ("man\u0303ana", "ma\u0272ana"),  # tambien con la tilde suelta
    ("trabajo", "t\u0279abaho"), ("hola", "ola"), ("mucho", "mu\u02a7o"), ("Chrome", "k\u0279ome"),
    ("gente", "hente"), ("guerra", "\u0261e\u0279\u0279a"), ("ping\u00fcino", "pin\u0261wino"), ("gato", "\u0261ato"),
    ("queso", "keso"), ("cinco", "sinko"), ("calle", "kaje"), ("pan y agua", "pan i a\u0261ua"), ("\u00bfqu\u00e9?", "ke?"),
])
def test_cada_grafia_da_su_sonido(palabra, sonidos):
    assert spanish_sounds(palabra) == sonidos


def test_todos_los_sonidos_estan_en_el_vocabulario_del_modelo():
    vocabulario = json.loads((RAIZ / "models" / "tokenizer.json").read_text(encoding="utf-8"))["model"]["vocab"]
    frase = spell_numbers(
        "El veloz murci\u00e9lago hind\u00fa com\u00eda feliz cardillo y kiwi; la cig\u00fce\u00f1a tocaba el saxof\u00f3n "
        "detr\u00e1s del palenque de paja, chico: 1.234.567 veces y un 50%")

    assert {simbolo for simbolo in spanish_sounds(frase) if simbolo not in vocabulario} == set()


@pytest.mark.parametrize("texto", ["1" * 100_000, "1.111." * 17_000, "9 " * 50_000], ids=["seguidas", "millares", "sueltas"])
def test_un_texto_enorme_no_tarda(texto):
    inicio = time.perf_counter()
    spanish_sounds(spell_numbers(texto))
    assert time.perf_counter() - inicio < 5.0
