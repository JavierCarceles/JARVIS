# -*- coding: utf-8 -*-
"""
Reproduccion de la voz en cada sistema: ``winsound`` en Windows y ``afplay`` en
macOS, siempre esperando a que termine. No suena nada: el reproductor es un doble.
"""

from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace
from typing import Any, List

import numpy as np
import pytest

speaker = pytest.importorskip("src.mouth.speaker", exc_type=ImportError)  # onnxruntime y soundfile


@pytest.fixture
def llamadas(monkeypatch) -> List[Any]:
    """Anota lo que se lanza en lugar de reproducir nada."""
    hechas: List[Any] = []
    monkeypatch.setattr(speaker.subprocess, "run", lambda orden, **opciones: hechas.append((orden, opciones)))
    monkeypatch.setattr(speaker, "winsound", SimpleNamespace(
        SND_FILENAME=1, PlaySound=lambda ruta, modo: hechas.append(("winsound", ruta, modo))))
    return hechas


@pytest.mark.parametrize("sistema, programa", [("darwin", "afplay"), ("linux", "aplay")])
def test_fuera_de_windows_suena_con_el_reproductor_del_sistema(monkeypatch, llamadas, sistema, programa):
    monkeypatch.setattr(speaker, "_sys", SimpleNamespace(platform=sistema))

    speaker._play_wav("/tmp/frase con espacios.wav", 2.0)

    (orden, opciones), = llamadas
    assert orden == [programa, "/tmp/frase con espacios.wav"]
    assert opciones["check"] is True
    assert "shell" not in opciones
    assert opciones["timeout"] > 2.0


def test_en_windows_suena_con_winsound(monkeypatch, llamadas):
    monkeypatch.setattr(speaker, "_sys", SimpleNamespace(platform="win32"))
    speaker._play_wav("C:/frase.wav", 2.0)
    assert llamadas == [("winsound", "C:/frase.wav", 1)]


def _boca() -> Any:
    """Boca con el modelo sustituido: sintetiza un segundo de silencio."""
    boca = speaker.Mouth.__new__(speaker.Mouth)
    boca.tts_engine = "onnx"
    boca.pyttsx3_engine = None
    boca.current_voice_id = "ef_dora"
    boca.style_vector = np.zeros((4, 1, 256), dtype=np.float32)
    boca._text_to_tokens = lambda texto, voz: np.array([[0, 1, 0]], dtype=np.int64)
    boca.session = SimpleNamespace(run=lambda salidas, entradas: [np.zeros((1, speaker.SAMPLE_RATE), dtype=np.float32)])
    return boca


def test_el_audio_temporal_se_borra_tambien_si_no_se_pudo_reproducir(monkeypatch, tmp_path):
    monkeypatch.setattr(speaker.tempfile, "tempdir", str(tmp_path))
    reproducidos: List[str] = []

    def falla(ruta: str, segundos: float) -> None:
        reproducidos.append(ruta)
        raise subprocess.CalledProcessError(1, ["afplay"])

    monkeypatch.setattr(speaker, "_play_wav", falla)

    assert _boca().speak("hola") is None
    assert len(reproducidos) == 1
    assert list(tmp_path.iterdir()) == []


def test_una_respuesta_larga_se_dice_entera_por_trozos(monkeypatch, llamadas):
    """Antes se cortaba al llegar a los 510 fonemas del modelo."""
    monkeypatch.setattr(speaker, "_sys", SimpleNamespace(platform="win32"))
    dichos: List[str] = []
    boca = _boca()
    boca._text_to_tokens = lambda texto, voz: dichos.append(texto) or np.array([[0, 1, 0]], dtype=np.int64)
    frase = "Puedo abrir programas y paginas. "

    assert boca.speak(frase * 40) is not None

    assert len(dichos) > 1 and len(llamadas) == len(dichos)
    assert " ".join(dichos) == (frase * 40).strip()
    assert all(len(trozo) <= speaker._MAX_SPOKEN_CHARS and trozo.endswith(".") for trozo in dichos)


@pytest.mark.parametrize("texto, trozos", [
    ("hola", ["hola"]), ("  ", []), ("uno dos tres cuatro", ["uno dos", "tres", "cuatro"]), ("abcdefghijkl", ["abcdefgh", "ijkl"]),
    ("Si. Claro que si", ["Si.", "Claro", "que si"]),
])
def test_los_trozos_se_cortan_por_frases_y_si_no_por_palabras(texto, trozos):
    assert speaker.split_for_speech(texto, limit=8) == trozos


def test_trocear_un_texto_enorme_es_rapido():
    inicio = time.monotonic()
    trozos = speaker.split_for_speech("palabra " * 12_500)
    assert time.monotonic() - inicio < 1.0
    assert sum(len(trozo.split()) for trozo in trozos) == 12_500
