# -*- coding: ascii -*-
"""Como compara ``scripts/probar_voz.py`` lo que JARVIS dice con lo que JARVIS oye. No carga ningun modelo."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest


def _cargar() -> Any:
    ruta = Path(__file__).resolve().parents[2] / "scripts" / "probar_voz.py"
    spec = importlib.util.spec_from_file_location("probar_voz", ruta)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


pv = _cargar()


@pytest.mark.parametrize("dicho, oido, se_entiende", [
    ("abre la calculadora", "Abre la calculadora.", True),
    ("el ni\u00f1o juega ma\u00f1ana en el jard\u00edn", "El ni\u00f1o juega ma\u00f1ana en el jardin", True),
    ("tengo 23 correos nuevos", "Tengo correos nuevos", True),
    ("abre la calculadora", "", False),
    ("cierra el bloc de notas", "gracias por ver el video", False),
])
def test_se_entiende_si_lo_oido_se_parece_a_lo_dicho(dicho, oido, se_entiende):
    assert (pv.parecido(dicho, oido) >= pv.PARECIDO) is se_entiende
