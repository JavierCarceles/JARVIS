# -*- coding: utf-8 -*-
"""
``load_config`` con ficheros que un usuario puede dejar mal: guardado con BOM por
el Bloc de notas, con un ``null``, con un valor de otro tipo o cortado a medias.
"""

import json
import logging

import pytest

from src.core import config as config_mod


@pytest.fixture
def cargar(tmp_path, monkeypatch):
    def _cargar(contenido: bytes):
        ruta = tmp_path / "config.json"
        ruta.write_bytes(contenido)
        monkeypatch.setattr(config_mod, "CONFIG_PATH", ruta)
        return config_mod.load_config()

    return _cargar


def test_un_fichero_con_bom_se_lee_igual(cargar):
    texto = json.dumps({"timeout": {"ollama_call": 77.0}})
    assert cargar(b"\xef\xbb\xbf" + texto.encode("utf-8")).timeout.ollama_call == pytest.approx(77.0)


def test_un_null_deja_el_valor_por_defecto_y_conserva_lo_demas(cargar):
    por_defecto = config_mod.Config()
    cargada = cargar(json.dumps(
        {"timeout": {"ollama_call": None, "screen_capture": 9.0}, "predictive": None}).encode("utf-8"))
    assert cargada.timeout.ollama_call == pytest.approx(por_defecto.timeout.ollama_call)
    assert cargada.timeout.screen_capture == pytest.approx(9.0)
    assert cargada.predictive.enabled is por_defecto.predictive.enabled


@pytest.mark.parametrize("contenido", [b'{"timeout": {"ollama_call": "mucho"}}', b'{"timeout": {'])
def test_un_fichero_inservible_avisa_y_usa_los_valores_por_defecto(cargar, logging_habilitado, caplog, contenido):
    with caplog.at_level(logging.WARNING):
        cargada = cargar(contenido)
    assert cargada.timeout.ollama_call == pytest.approx(config_mod.Config().timeout.ollama_call)
    assert "valores por defecto" in caplog.text
