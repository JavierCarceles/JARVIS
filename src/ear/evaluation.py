"""Medicion del reconocimiento de voz contra un corpus local (4.5.6.2).

El corpus es un fichero JSON que solo vive en este equipo (``data/ear/corpus``,
fuera de git): una lista de frases reales del usuario con el texto de
referencia, lo que transcribio el ASR y, si se sabe, la aplicacion y el verbo de
orden esperados. ``evaluate_corpus`` mide la transcripcion tal cual (WER, acierto
de aplicacion y de intencion) y lo que cambia la correccion determinista, para
comparar antes y despues de cada ajuste. No llama a ningun LLM ni ejecuta nada.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from src.ear.correction import correct_transcript, normalize_text
from src.ear.vocabulary import KIND_APPLICATION, KIND_COMMAND, VocabularyEntry


@dataclass
class CorpusEntry:
    """Una frase del corpus."""

    reference: str  # lo que dijo el usuario
    transcript: str  # lo que entendio el ASR
    application: str = ""  # nombre canonico esperado, si la frase nombra una aplicacion
    intent: str = ""  # verbo de orden canonico esperado ("abre", "cierra"...)


def load_corpus(path: Path) -> List[CorpusEntry]:
    """Lee el manifiesto: lista de ``{referencia, transcrito, aplicacion?, intencion?}``."""
    with open(path, "r", encoding="utf-8-sig") as handle:  # el usuario lo escribe a mano: con o sin BOM
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError("El corpus debe ser una lista de frases")
    return [
        CorpusEntry(
            str(item.get("referencia") or ""), str(item.get("transcrito") or ""),
            str(item.get("aplicacion") or ""), str(item.get("intencion") or ""),
        )
        for item in data if isinstance(item, dict) and item.get("referencia")
    ]


def word_error_rate(reference: Optional[str], hypothesis: Optional[str]) -> float:
    """Ediciones de palabras (normalizadas) entre las palabras de la referencia.

    Puede pasar de 1.0 si la hipotesis anade palabras. Sin referencia: 0.0 si
    la hipotesis tambien esta vacia y 1.0 si no.
    """
    expected = normalize_text(reference).split()
    heard = normalize_text(hypothesis).split()
    if not expected:
        return 1.0 if heard else 0.0
    previous = list(range(len(heard) + 1))
    for row, word in enumerate(expected, 1):
        current = [row]
        for column, other in enumerate(heard, 1):
            current.append(min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (word != other)))
        previous = current
    return previous[-1] / len(expected)


def _forms(vocabulary: Sequence[VocabularyEntry], kind: str, canonical: str) -> List[str]:
    """Formas normalizadas (nombre y aliases) del termino esperado."""
    wanted = normalize_text(canonical)
    for entry in vocabulary:
        if entry.kind == kind and normalize_text(entry.canonical) == wanted:
            return [normalize_text(form) for form in entry.forms]
    return [wanted]


def _says(text: str, forms: Iterable[str]) -> bool:
    padded = " %s " % normalize_text(text)
    return any(form and " %s " % form in padded for form in forms)


def evaluate_corpus(
    entries: Sequence[CorpusEntry],
    vocabulary: Sequence[VocabularyEntry],
    learned: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Metricas del corpus antes (``asr``) y despues (``corregida``) de la correccion.

    ``sin_resolver`` cuenta las frases en las que la correccion deja una duda
    (se preguntaria al usuario).
    """
    report: Dict[str, Any] = {
        "frases": len(entries), "wer": 0.0, "sin_resolver": 0,
        "aplicacion": {"esperadas": 0, "asr": 0, "corregida": 0},
        "intencion": {"esperadas": 0, "asr": 0, "corregida": 0},
    }
    for entry in entries:
        correction = correct_transcript(entry.transcript, vocabulary, learned=dict(learned or {}))
        report["wer"] += word_error_rate(entry.reference, entry.transcript)
        report["sin_resolver"] += bool(correction.ambiguous)
        for key, kind, expected in (
            ("aplicacion", KIND_APPLICATION, entry.application), ("intencion", KIND_COMMAND, entry.intent),
        ):
            if not expected:
                continue
            forms = _forms(vocabulary, kind, expected)
            report[key]["esperadas"] += 1
            report[key]["asr"] += _says(entry.transcript, forms)
            report[key]["corregida"] += _says(correction.corrected_text, forms)
    if entries:
        report["wer"] = round(report["wer"] / len(entries), 4)
    return report


__all__ = ["CorpusEntry", "evaluate_corpus", "load_corpus", "word_error_rate"]
