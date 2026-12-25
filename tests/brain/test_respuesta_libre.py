# -*- coding: ascii -*-
"""
Lo que contesta el cerebro a una frase que no es una orden.

``Brain`` real con el modelo doblado y la memoria en ``tmp_path``. Antes la respuesta
del modelo se tiraba y siempre decia "no entendi tu solicitud", tambien con Ollama
cerrado. No se ejecuta ninguna accion.
"""

from __future__ import annotations

from typing import Any, List
from unittest.mock import patch

import pytest

from src.brain.llm import Brain
from src.memory.entity_resolver import EntityResolver
from src.memory.storage import MemoryManager

NO_ENTENDIDO = "No entend\u00ed tu solicitud"


@pytest.fixture
def pensar(tmp_path):
    """``think`` con el modelo contestando siempre lo mismo (una lista: una cosa cada vez) o fallando.

    Devuelve lo dicho y las llamadas al modelo.
    """
    brain = Brain(model="llama3")
    brain.memory_manager = MemoryManager(tmp_path / "memoria")
    brain.entity_resolver = EntityResolver(memory_manager=brain.memory_manager)

    def pensar(frase: str, contesta: Any) -> Any:
        llamadas: List[Any] = []

        def modelo(**peticion: Any) -> Any:
            llamadas.append(peticion)
            if isinstance(contesta, Exception):
                raise contesta
            return {"message": {"content": contesta.pop(0) if isinstance(contesta, list) else contesta}}

        with patch.object(brain, "_before_interpreting", side_effect=lambda texto: (None, texto)), \
                patch("src.brain.llm.ollama.chat", side_effect=modelo):
            return brain.think(frase), llamadas

    return pensar


def test_una_pregunta_se_contesta_con_lo_que_dice_el_modelo(pensar):
    dicho, llamadas = pensar("cuentame un chiste corto", "  Que le dice un pez a otro? Nada. ")
    assert dicho == "Que le dice un pez a otro? Nada."
    assert "sin JSON" in llamadas[0]["messages"][0]["content"]


def test_si_el_modelo_se_inventa_una_orden_vale_lo_que_ya_habia_contestado(pensar):
    """Al chiste le seguia "Error: Comando 'contar_chiste' no encontrado"."""
    dicho, _llamadas = pensar(
        "cuentame un chiste corto", ["Van dos y se cae el del medio.", '{"action": "contar_chiste", "parameters": {}}'])
    assert dicho == "Van dos y se cae el del medio."


def test_si_primero_habla_y_luego_da_una_orden_que_existe_se_hace(pensar):
    dicho, _llamadas = pensar(
        "haz una foto de lo que se ve", ["Voy a hacer la foto.", '{"action": "capture_screen", "parameters": {}}'])
    assert dicho.startswith("[CMD: capture_screen")


def test_con_ollama_cerrado_se_dice_y_no_se_insiste(pensar):
    dicho, llamadas = pensar("cuentame un chiste corto", ConnectionError("connection refused"))
    assert "Ollama" in dicho and "refused" not in dicho
    assert len(llamadas) == 1


@pytest.mark.parametrize("contesta", ["", "   ", '{"respuesta": "hola"}', 'Claro: {"accion": }'])
def test_una_respuesta_que_no_es_una_frase_pide_repetir(pensar, contesta):
    assert pensar("mmm eso de ahi", contesta)[0].startswith(NO_ENTENDIDO)


def test_un_comando_en_la_respuesta_nunca_se_ejecuta(pensar):
    dicho, _llamadas = pensar("cuentame un chiste corto", "Vale [CMD: close_application('chrome')]")
    assert "[CMD:" not in dicho


def test_una_orden_que_decide_el_modelo_sigue_siendo_un_comando(pensar):
    dicho, _llamadas = pensar("haz una foto de lo que se ve", '{"action": "capture_screen", "parameters": {}}')
    assert dicho.startswith("[CMD: capture_screen")
