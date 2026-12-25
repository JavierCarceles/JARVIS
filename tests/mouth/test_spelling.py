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
ACENTO = "\u02c8"  # delante de la vocal; aqui, para que se lea, un apostrofo


@pytest.mark.parametrize("numero, palabras", [
    (0, "cero"), (1, "uno"), (16, "diecis\u00e9is"), (21, "veintiuno"), (30, "treinta"), (31, "treinta y uno"),
    (100, "cien"), (101, "ciento uno"), (555, "quinientos cincuenta y cinco"), (1000, "mil"),
    (2026, "dos mil veintis\u00e9is"), (21_000, "veinti\u00fan mil"), (31_500, "treinta y un mil quinientos"),
    (100_000, "cien mil"), (1_000_000, "un mill\u00f3n"), (2_000_001, "dos millones uno"),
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
    ("Son las 23:45.", "Son las veintitr\u00e9s : cuarenta y cinco ."),
    ("Codigo 007", "Codigo cero cero siete"),
    ("Llama al 1234567890", "Llama al uno dos tres cuatro cinco seis siete ocho nueve cero"),
    ("Sin cifras", "Sin cifras"),
])
def test_las_cifras_de_una_frase_se_dicen(texto, dicho):
    assert " ".join(spell_numbers(texto).split()) == dicho


@pytest.mark.parametrize("palabra, sonidos", [
    ("a\u00f1o", "'a\u0272o"), ("ano", "'ano"), ("man\u0303ana", "ma\u0272'ana"),  # tambien con la tilde suelta
    ("trabajo", "t\u027eab'axo"), ("hola", "'ola"), ("mucho", "m'u\u02a7o"), ("Chrome", "k\u027e'ome"),
    ("gente", "x'ente"), ("guerra", "\u0261'era"), ("ping\u00fcino", "pin\u0261w'ino"), ("gato", "\u0261'ato"),
    ("queso", "k'eso"), ("cinco", "\u03b8'inko"), ("calle", "k'aje"), ("pan y agua", "p'an i 'a\u0261wa"), ("\u00bfqu\u00e9?", "k'e?"),
    ("pero", "pe\u027eo"), ("perro", "p'ero"), ("rojo", "r'oxo"), ("Enrique", "enr'ike"), ("\u00e1rbol", "'a\u027ebol"),
])
def test_cada_grafia_da_su_sonido(palabra, sonidos):
    assert spanish_sounds(palabra) == sonidos.replace("'", ACENTO)


@pytest.mark.parametrize("frase, sonidos", [
    ("cierra el bloc de notas", "\u03b8j'era el bl'ok de n'otas"),  # llana, sin acento, monosilaba
    ("aplicaci\u00f3n abierta", "aplika\u03b8j'on abj'e\u027eta"), ("feliz ciudad", "fel'i\u03b8 \u03b8jud'ad"),  # agudas
    ("los correos nuevos", "los kor'eos nw'ebos"), ("el d\u00eda", "el d'ia"), ("leer un rato", "le'e\u027e un r'ato"),
    ("estoy muy bien", "est'oj m'uj bj'en"), ("cuidado, viuda", "kwid'ado, bj'uda"), ("Xbox", "ksb'oks"),
    ("\u00bfsi o s\u00ed?", "si o s'i?"), ("km", "km"),
])
def test_el_acento_va_en_su_vocal(frase, sonidos):
    """Iba al principio de todas las palabras, tambien de "el" y "de": "manana" se entendia "imagina"."""
    assert spanish_sounds(frase) == sonidos.replace("'", ACENTO)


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
