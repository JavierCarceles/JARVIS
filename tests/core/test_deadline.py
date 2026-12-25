# -*- coding: utf-8 -*-
"""Limite de tiempo de las llamadas que pueden no volver (el servidor de modelos colgado)."""

import threading

import pytest

from src.core.deadline import call_with_deadline


def test_devuelve_lo_que_devuelve_la_llamada():
    assert call_with_deadline(lambda: "respuesta", 5.0) == "respuesta"


def test_una_llamada_que_no_vuelve_lanza_timeout():
    suelta = threading.Event()
    try:
        with pytest.raises(TimeoutError):
            call_with_deadline(suelta.wait, 0.1)
    finally:
        suelta.set()  # el hilo de la llamada termina aqui


def test_el_error_de_la_llamada_se_relanza_tal_cual():
    class ModeloNoEncontrado(Exception):
        pass

    def falla() -> None:
        raise ModeloNoEncontrado("llama3")

    with pytest.raises(ModeloNoEncontrado, match="llama3"):
        call_with_deadline(falla, 5.0)
