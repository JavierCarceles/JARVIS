"""
Orden explicita de automejora: "jarvis mejorate <explicacion>" (19.1).

Solo vale la frase que empieza exactamente por esas dos palabras. Se compara
palabra a palabra, sin expresiones regulares: una frase parecida ("jarvis
mejora el brillo", "oye jarvis mejorate") no es la orden.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

from src.core.operation_errors import REDACTED, redact_text

WAKE_WORD = "jarvis"
ORDER_WORD = "mejorate"
# Con menos palabras no hay nada que pedir al proveedor.
MIN_EXPLANATION_WORDS = 3
# Un secreto dictado: la palabra y, detras, algo con alguna cifra ("la clave es hunter2", no "la clave es que funcione").
_SPOKEN_SECRET = re.compile(
    r"\b(clave|contrase[n\u00f1]a|secreto)\b((?:\s{1,3}es\b)?[\s:=]{1,4})(?=\S{0,80}\d)\S+", re.IGNORECASE)

_EDGE_PUNCTUATION = " \t\r\n.,;:!?\u00a1\u00bf\"'()[]-"


def _plain(word: str) -> str:
    """Palabra en minusculas, sin acentos y sin signos en los extremos."""
    text = unicodedata.normalize("NFKD", word.lower())
    text = "".join(character for character in text if not unicodedata.combining(character))
    return text.strip(_EDGE_PUNCTUATION)


def parse_improvement_order(text: Optional[str]) -> Optional[str]:
    """Explicacion que acompana a la orden; None si la frase no es la orden.

    Devuelve ``""`` cuando la orden llega sola ("jarvis mejorate").
    """
    words = str(text or "").split()
    if len(words) < 2 or _plain(words[0]) != WAKE_WORD or _plain(words[1]) != ORDER_WORD:
        return None
    return " ".join(words[2:]).strip(_EDGE_PUNCTUATION)


def without_private_data(explanation: str) -> str:
    """La explicacion sin rutas personales ni secretos: se guarda, puede acabar en el roadmap y sale hacia el proveedor."""
    return _SPOKEN_SECRET.sub(lambda found: found.group(1) + found.group(2) + REDACTED, redact_text(explanation))


def has_explanation(explanation: Optional[str]) -> bool:
    """True si la explicacion dice lo suficiente como para pedir una mejora."""
    return len(str(explanation or "").split()) >= MIN_EXPLANATION_WORDS


__all__ = ["WAKE_WORD", "ORDER_WORD", "MIN_EXPLANATION_WORDS", "parse_improvement_order", "without_private_data",
           "has_explanation"]
