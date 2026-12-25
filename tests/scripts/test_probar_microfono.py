# -*- coding: ascii -*-
"""La orden de voz de la prueba global (``scripts/probar_microfono.py``), sin microfono ni modelos."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

import src.ear


def _cargar() -> Any:
    ruta = Path(__file__).resolve().parents[2] / "scripts" / "probar_microfono.py"
    spec = importlib.util.spec_from_file_location("probar_microfono", ruta)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


pm = _cargar()
FRASE = "abre la calculadora en la pantalla 2"


class _Orejas:
    """Como ``Ear``: ``listen`` no vuelve hasta que oye algo y se queda con cualquier ``Exception``."""

    def __init__(self, oye: List[str], microfono: bool = True) -> None:
        self.oye, self.microfono = oye, microfono
        self.detection_node = SimpleNamespace(execute=lambda *_cosas: self.oye.pop(0) if self.oye else "")
        self.last_transcription: Any = None
        self.last_audio_status = {"detail": "sin permiso", "instructions": "concedelo"}

    def listen(self) -> Any:
        self.last_transcription = None
        while self.microfono:
            try:
                oido = self.detection_node.execute("cola", 0.01)
            except Exception:
                continue
            if oido:
                self.last_transcription = SimpleNamespace(text=oido, confidence=0.9)
                return oido
        return None


@pytest.fixture
def probar(monkeypatch, capsys) -> Any:
    def _probar(oye: List[str], entiende: Any = None, segura: bool = True, microfono: bool = True) -> Any:
        monkeypatch.setattr(src.ear, "Ear", lambda: _Orejas(oye, microfono))
        monkeypatch.setattr(pm, "_entender", lambda oido, _registro: (entiende or oido, segura))
        return pm.main([FRASE]), capsys.readouterr().out

    return _probar


@pytest.mark.parametrize("dicho", [
    "Abre la calculadora en la pantalla 2.", "Jarvis, abre la calculadora en la pantalla dos"])
def test_lo_que_se_ha_dicho_vale_se_escriba_como_se_escriba(probar, dicho):
    codigo, salida = probar([dicho])
    assert codigo == 0
    assert ">>> DI AHORA EN VOZ ALTA: " + FRASE in salida
    assert "RESUMEN: " in salida and dicho in salida


@pytest.mark.parametrize("entiende, segura", [
    ("abre la calculadora en la pantalla 3", True), ("\u00bfCalculadora?", False)])
def test_si_entiende_otra_cosa_se_dice_lo_que_ha_entendido(probar, entiende, segura):
    codigo, salida = probar(["Abre la calculadora en la pantalla 2"], entiende, segura)
    assert codigo == 1
    assert ">>> He entendido: " + entiende in salida


def test_si_no_hay_nadie_no_se_queda_esperando(probar):
    codigo, salida = probar([])
    assert codigo == 2
    assert salida.count(FRASE) == pm.ESCUCHAS
    assert "RESUMEN: no ha hablado nadie" in salida


def test_un_ruido_o_la_tele_no_cuentan_como_la_orden(probar):
    codigo, salida = probar(["", "Gracias por ver el video", "Abre la calculadora en la pantalla 2"])
    assert codigo == 0 and "Gracias" not in salida


def test_lo_que_no_es_la_frase_no_se_escribe_nunca(probar):
    """La salida acaba en un repositorio publico, y puede ser una conversacion de quien este cerca."""
    codigo, salida = probar(["Le he dicho a Ana que venga", "", "Mi clave es 1234"])
    assert codigo == 1
    assert "RESUMEN: he oido hablar, pero no la frase pedida" in salida
    assert not [privado for privado in ("Ana", "clave", "1234") if privado in salida]


def test_sin_microfono_se_dice_el_motivo(probar):
    codigo, salida = probar([], microfono=False)
    assert codigo == 1 and "sin permiso concedelo" in salida
