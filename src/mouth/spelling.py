"""
Del texto en espanol a los sonidos que entiende Kokoro.

Su vocabulario no tiene cifras y lo que no conoce lo descarta sin decir nada:
"He hecho 1 de 3 pasos" se oia "he hecho de pasos", la enie sonaba como una ene
y la jota no sonaba. Todo son reglas de ortografia, tambien donde va el acento:
con el al principio de cada palabra, "manana" se entendia "imagina".
"""

from __future__ import annotations

import re
import unicodedata

_SMALL = (
    "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince diecis\u00e9is diecisiete "
    "dieciocho diecinueve veinte veintiuno veintid\u00f3s veintitr\u00e9s veinticuatro veinticinco veintis\u00e9is veintisiete "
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

# Grafia -> sonido, en este orden: las de dos letras antes que las sueltas, y la equis antes de que la jota sea "x".
_SOUNDS = (
    ("ch", "\u02a7"), ("h", ""), ("qu", "k"), ("ce", "\u03b8e"), ("ci", "\u03b8i"), ("c", "k"), ("z", "\u03b8"),
    ("v", "b"), ("x", "ks"), ("gue", "\u0261e"), ("gui", "\u0261i"), ("ge", "xe"), ("gi", "xi"), ("g", "\u0261"),
    ("j", "x"), ("ll", "j"), ("y", "j"), ("\u00bf", ""), ("\u00a1", ""),
)
# La erre suave: una sola, detras de una letra que no sea ene, ele ni ese ("pero", "tres"; no "rojo", "perro" ni "Enrique").
_SOFT_R = re.compile("(?:(?<=[^\\Wnlsr])|(?<=\u0301))r(?!r)")
_ACUTE, _STRESS = "\u0301", "\u02c8"
# El centro de cada silaba: una vocal abierta con las cerradas que la acompanan, o las cerradas solas.
_NUCLEUS = re.compile(r"[iu]?[aeo][iu]?|[iu]{1,2}")
# "cierra" y "bueno" son dos silabas: ahi la i y la u no son vocales enteras.
_GLIDE_I = re.compile("(?<!%s)i(?=%s?[aeou])" % (_STRESS, _STRESS))
_GLIDE_U = re.compile("(?<!%s)u(?=%s?[aeio])" % (_STRESS, _STRESS))
# Se dicen pegadas a la palabra siguiente, sin acento propio. La "i" es la "y" suelta.
_UNSTRESSED = frozenset(
    "a al con de del e el en i la las le les lo los me mi mis ni nos o os para pero por que se si sin su sus te tu tus "
    "u un una unos unas".split()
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
    """Delante de "mil" y "millones", "uno" pierde la o: "treinta y un mil"."""
    words = _below_thousand(value).replace("veintiuno", "veinti\u00fan")
    return words[:-1] if words.endswith("uno") else words


def number_in_words(value: int) -> str:
    """Un entero de 0 a 999.999.999 en palabras."""
    millions, rest = divmod(int(value), 1_000_000)
    thousands, units = divmod(rest, 1000)
    words = []
    if millions:
        words.append("un mill\u00f3n" if millions == 1 else _shortened(millions) + " millones")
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


def _stressed(sounds: str) -> str:
    """Pone la marca delante de la vocal que lleva el acento: la de la tilde o, sin ella, la que dicen las reglas."""
    if _ACUTE in sounds:
        return re.sub("([aeiou])" + _ACUTE, _STRESS + r"\1", sounds)
    nuclei = list(_NUCLEUS.finditer(sounds))
    if not nuclei:
        return sounds
    letters = sounds.rstrip(",.;:!?)\u2026\"'")
    # Llana si acaba en vocal, ene o ese ("notas"); si no, aguda ("feliz"). La equis no es una ese.
    second_to_last = len(nuclei) > 1 and letters[-1:] in "aeiouns" and not letters.endswith("ks")
    nucleus = nuclei[-2 if second_to_last else -1]
    open_vowel = re.search("[aeo]", nucleus.group())
    place = nucleus.start() + open_vowel.start() if open_vowel else nucleus.end() - 1
    return sounds[:place] + _STRESS + sounds[place:]


def _word_sounds(word: str) -> str:
    sounds = _SOFT_R.sub("\u027e", word.replace("chr", "kr")).replace("rr", "r")
    for written, sound in _SOUNDS:
        sounds = sounds.replace(written, sound)
    if word.strip(",.;:!?()\u00bf\u00a1\u2026\"'") not in _UNSTRESSED:
        sounds = _stressed(sounds)
    return _GLIDE_U.sub("w", _GLIDE_I.sub("j", sounds))


def spanish_sounds(text: str) -> str:
    """El texto en minusculas con cada letra cambiada por el simbolo de su sonido y el acento en su vocal."""
    text = unicodedata.normalize("NFC", text.lower())
    # Antes de separar los acentos: con ellos se irian la tilde de la enie y la dieresis.
    text = text.replace("\u00f1", "\u0272").replace("g\u00fc", "\u0261w")
    text = "".join(mark for mark in unicodedata.normalize("NFD", text) if mark == _ACUTE or unicodedata.category(mark) != "Mn")
    return " ".join(_word_sounds(word) for word in _LONE_Y.sub("i", text).split())


__all__ = ["number_in_words", "spell_numbers", "spanish_sounds"]
