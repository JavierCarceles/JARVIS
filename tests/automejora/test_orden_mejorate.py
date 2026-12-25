# -*- coding: ascii -*-
"""
La orden de automejora solo es "jarvis mejorate <explicacion>" (19.1).

Funcion pura: se comprueba que solo la frase que empieza exactamente por esas
dos palabras es la orden, que ninguna frase parecida lo es, que no depende de
la longitud de la frase y que nada mas puede arrancar el ciclo (ni un alias ni
una accion registrada).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from src.automejora.orden import has_explanation, parse_improvement_order, without_private_data

RAIZ = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("frase, explicacion", [
    ("jarvis mejorate anade un modo oscuro", "anade un modo oscuro"),
    ("Jarvis, mej\u00f3rate: a\u00f1ade un modo oscuro.", "a\u00f1ade un modo oscuro"),
    ("  JARVIS   MEJORATE   arregla el cierre de ventanas  ", "arregla el cierre de ventanas"),
    ("jarvis mejorate", ""),
    ("Jarvis, mej\u00f3rate.", ""),
])
def test_la_orden_devuelve_su_explicacion(frase, explicacion):
    assert parse_improvement_order(frase) == explicacion


@pytest.mark.parametrize("frase", [
    None, "", "   ", "jarvis",
    "mejorate anade un modo oscuro",          # sin la palabra de activacion
    "oye jarvis mejorate anade algo",         # no empieza por la orden
    "jarvis mejora el brillo de la pantalla",
    "jarvis mejora te un poco",
    "jarvis mejorarte seria buena idea",
    "jarvis no te mejores",
    "jarvis abre chrome y mejorate",
    "jarvismejorate anade algo",
])
def test_una_frase_parecida_no_es_la_orden(frase):
    assert parse_improvement_order(frase) is None


@pytest.mark.parametrize("explicacion, basta", [
    ("anade un modo oscuro", True),
    ("arregla eso", False),
    ("", False),
    (None, False),
])
def test_la_explicacion_tiene_que_decir_algo(explicacion, basta):
    assert has_explanation(explicacion) is basta


@pytest.mark.parametrize("explicacion, secreto", [
    ("usa la clave hunter2 al entrar", "hunter2"),
    ("la contrase\u00f1a es abc123.", "abc123"),
    ("guarda secreto: x9", "x9"),
    ("entra con password=hunter2", "hunter2"),
])
def test_un_secreto_dictado_no_se_guarda_ni_se_envia(explicacion, secreto):
    limpia = without_private_data(explicacion)

    assert secreto not in limpia
    assert limpia.split()[0] == explicacion.split()[0]


@pytest.mark.parametrize("explicacion", [
    "la clave es que funcione sin internet", "anade una clave de configuracion", "guarda 3 copias",
])
def test_una_explicacion_normal_no_cambia(explicacion):
    assert without_private_data(explicacion) == explicacion


def test_una_orden_muy_larga_no_tarda():
    frase = "jarvis mejorate " + "palabra " * 12500  # 100.000 caracteres

    inicio = time.perf_counter()
    explicacion = parse_improvement_order(frase)
    without_private_data("clave=" * 17000)  # 100.000 caracteres sin un espacio

    assert time.perf_counter() - inicio < 1.0
    assert explicacion is not None
    assert len(explicacion.split()) == 12500


def test_ningun_alias_apunta_a_mejorate():
    aliases = json.loads((RAIZ / "config" / "command_aliases.json").read_text(encoding="utf-8"))

    assert "mejorate" not in set(aliases.values())


def test_la_orden_no_es_una_accion_registrada():
    from src.hands.actions.action_registry import get_action_registry

    assert get_action_registry().get_action("mejorate") is None
