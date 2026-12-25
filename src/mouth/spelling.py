"""
Del texto en espanol a los sonidos que entiende Kokoro.

Su vocabulario no tiene cifras y lo que no conoce lo descarta sin decir nada:
"He hecho 1 de 3 pasos" se oia "he hecho de pasos", la enie sonaba como una ene
y la jota no sonaba. Todo son reglas de ortografia; el acento de cada palabra
lo pone quien llama.
"""

from __future__ import annotations

import re
import unicodedata

_SMALL = (
    "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete "
    "dieciocho diecinueve veinte veintiuno veintidos veintitres veinticuatro veinticinco veintiseis veintisiete "
    "veintiocho veintinueve"
).split()
_TENS = "treinta cuarenta cincuenta sesenta setenta ochenta noventa".split()
_HUNDREDS = (
    "ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos"
).split()
# Con mas cifras no es una cantidad (un telefono, una marca de tiempo): se dicen una a una.
_MAX_DIGITS = 9

# "1.500" y "2.000.000", pero no "3.14.2" (una version).
_THOUSANDS = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{3})+(?![\d.])")
_POINT, _COMMA = re.compile(r"(?<=\d)\.(?=\d)"), re.compile(r"(?<=\d),(?=\d)")
_DIGITS = re.compile(r"\d+")
_LONE_Y = re.compile(r"\by\b")

# Grafia -> sonido, en este orden: las de dos letras antes que las sueltas, y la hache muda antes de que la jota sea "h".
_SOUNDS = (
    ("chr", "kr"), ("ch", "\u02a7"), ("h", ""), ("qu", "k"), ("ce", "se"), ("ci", "si"), ("c", "k"), ("z", "s"), ("v", "b"), ("x", "ks"),
    ("gue", "\u0261e"), ("gui", "\u0261i"), ("ge", "he"), ("gi", "hi"), ("g", "\u0261"),
    ("j", "h"), ("ll", "j"), ("y", "j"), ("r", "\u0279"), ("\u00bf", ""), ("\u00a1", ""),
)


def _below_thousand(value: int) -> str:
    if value < len(_SMALL):
        return _SMALL[value]
    if value < 100:
        tens, unit = divmod(value, 10)
        return _TENS[tens - 3] + (f" y {_SMALL[unit]}" if unit else "")
    if value == 100:
        return "cien"
    hundreds, rest = divmod(value, 100)
    return _HUNDREDS[hundreds - 1] + (f" {_below_thousand(rest)}" if rest else "")


def _shortened(value: int) -> str:
    """Delante de "mil" y "millones", "uno" pierde la o: "veintiun mil"."""
    words = _below_thousand(value)
    return words[:-1] if words.endswith("uno") else words


def number_in_words(value: int) -> str:
    """Un entero de 0 a 999.999.999 en palabras, sin acentos."""
    millions, rest = divmod(int(value), 1_000_000)
    thousands, units = divmod(rest, 1000)
    words = []
    if millions:
        words.append("un millon" if millions == 1 else _shortened(millions) + " millones")
    if thousands:
        words.append("mil" if thousands == 1 else _shortened(thousands) + " mil")
    if units or not words:
        words.append(_below_thousand(units))
    return " ".join(words)


def _digits_in_words(digits: str) -> str:
    if len(digits) > _MAX_DIGITS or (len(digits) > 1 and digits.startswith("0")):
        return " ".join(_SMALL[int(digit)] for digit in digits)
    return number_in_words(int(digits))


def spell_numbers(text: str) -> str:
    """El texto con sus cifras en palabras: "12.5%" -> "doce punto cinco por ciento"."""
    text = _THOUSANDS.sub(lambda found: found.group().replace(".", ""), text).replace("%", " por ciento")
    text = _COMMA.sub(" coma ", _POINT.sub(" punto ", text))
    return _DIGITS.sub(lambda found: f" {_digits_in_words(found.group())} ", text)


def spanish_sounds(text: str) -> str:
    """El texto en minusculas con cada letra cambiada por el simbolo de su sonido."""
    text = unicodedata.normalize("NFC", text.lower())
    # Antes de quitar los acentos: con ellos se irian la tilde de la enie y la dieresis.
    text = text.replace("\u00f1", "\u0272").replace("g\u00fc", "\u0261w")
    text = "".join(mark for mark in unicodedata.normalize("NFD", text) if unicodedata.category(mark) != "Mn")
    text = _LONE_Y.sub("i", text)
    for written, sound in _SOUNDS:
        text = text.replace(written, sound)
    return text


__all__ = ["number_in_words", "spell_numbers", "spanish_sounds"]
