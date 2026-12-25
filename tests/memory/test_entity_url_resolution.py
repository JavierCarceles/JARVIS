# -*- coding: ascii -*-
"""
URL de una entidad: solo la guardada y solo si es http(s) valida (5.3).

``valid_http_url`` y ``resolve_entity_to_url`` de ``src.memory.storage``, y
``EntityResolver.resolve_url`` con una memoria real en ``tmp_path``. No se
fabrica ninguna URL a partir del nombre, una URL no valida no se devuelve y una
URL desconocida no se atribuye a otra entidad del mismo tipo.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.memory.entity_resolver import EntityResolver
from src.memory.storage import Entity, MemoryManager, resolve_entity_to_url, valid_http_url, verify_entity_integrity

URL_NISSAXTER = "https://www.twitch.tv/nissaxter"


def _entidad(entity_id: str, nombre: str, tipo: str = "streamer", **propiedades: Any) -> Entity:
    return Entity(
        id=entity_id, type=tipo, name=nombre, properties=dict(propiedades),
        created_at="2024-01-01T00:00:00", updated_at="2024-01-01T00:00:00",
    )


@pytest.fixture
def memoria(tmp_path):
    gestor = MemoryManager(tmp_path / "memoria")
    assert gestor.save_entity(_entidad("nissaxter", "Nissaxter", url=URL_NISSAXTER))
    assert gestor.save_entity(_entidad("pokimane", "Pokimane", url="https://www.twitch.tv/pokimane"))
    return gestor


@pytest.fixture
def resolutor(memoria):
    aplicaciones = MagicMock()
    aplicaciones.get_application.return_value = None
    return EntityResolver(memory_manager=memoria, app_manager=aplicaciones)


# ---------------------------------------------------------------------------
# Validacion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "http://example.com",
    "https://www.twitch.tv/nissaxter",
    "HTTPS://Example.com/ruta?x=1#ancla",
    "http://localhost:8000/panel",
])
def test_una_url_http_o_https_con_dominio_es_valida(url):
    assert valid_http_url(url) == url


def test_los_espacios_de_los_extremos_se_quitan():
    assert valid_http_url("  https://example.com/x \n") == "https://example.com/x"


@pytest.mark.parametrize("valor", [
    None, 123, "", "   ", "notaurl", "www.example.com", "javascript:alert(1)", "file:///C:/x.exe",
    "ftp://servidor/x", "http://", "https://", "https://exa mple.com", "https://example.com/a b",
    "https://[::1", "http://usuario@",
])
def test_lo_que_no_es_una_url_http_valida_no_se_devuelve(valor):
    assert valid_http_url(valor) is None


def test_un_texto_muy_largo_se_valida_sin_tardar():
    import time

    inicio = time.perf_counter()
    assert valid_http_url("https://example.com/" + "a" * 100_000) is not None
    assert valid_http_url("x" * 100_000) is None
    assert time.perf_counter() - inicio < 1.0


# ---------------------------------------------------------------------------
# URL de una entidad
# ---------------------------------------------------------------------------


def test_la_url_guardada_y_valida_se_devuelve():
    assert resolve_entity_to_url(_entidad("a", "A", url=URL_NISSAXTER)) == URL_NISSAXTER


@pytest.mark.parametrize("propiedades", [
    {},
    {"platform": "twitch"},
    {"platform": "youtube", "url": None},
    {"url": "notaurl"},
    {"url": "javascript:alert(1)"},
    {"url": 42},
])
def test_sin_url_valida_no_se_fabrica_ninguna(propiedades):
    # Antes un streamer sin URL daba https://www.twitch.tv/<nombre>.
    assert resolve_entity_to_url(_entidad("shroud", "Shroud", **propiedades)) is None


@pytest.mark.parametrize("entidad", [None, object(), SimpleNamespace(properties=None)])
def test_una_entidad_sin_propiedades_no_rompe(entidad):
    assert resolve_entity_to_url(entidad) is None


def test_la_url_se_conserva_tras_reiniciar(memoria):
    guardada = MemoryManager(memoria.storage.base_path).get_entity("nissaxter")

    assert guardada is not None
    assert resolve_entity_to_url(guardada) == URL_NISSAXTER


@pytest.mark.parametrize("url", [None, 42, "notaurl"])
def test_la_verificacion_de_integridad_avisa_de_una_url_no_valida(url):
    informe = verify_entity_integrity(_entidad("rara", "Rara", url=url, platform="twitch"))

    assert informe["is_valid"] is True
    assert any("URL" in aviso for aviso in informe["warnings"])
    assert informe["score"] == 85


def test_la_verificacion_de_integridad_acepta_una_url_valida():
    informe = verify_entity_integrity(_entidad("buena", "Buena", url=URL_NISSAXTER, platform="twitch"))

    assert informe["warnings"] == []
    assert informe["score"] == 100


# ---------------------------------------------------------------------------
# De una URL a una entidad
# ---------------------------------------------------------------------------


def test_la_url_guardada_resuelve_a_su_entidad(resolutor):
    resultado = resolutor.resolve_url(URL_NISSAXTER)

    assert resultado.entity.id == "nissaxter"
    assert resultado.is_resolved


def test_el_canal_de_la_url_resuelve_por_nombre_aunque_la_url_no_sea_identica(resolutor):
    resultado = resolutor.resolve_url("twitch.tv/nissaxter")

    assert resultado.entity.id == "nissaxter"
    assert resultado.is_resolved


@pytest.mark.parametrize("url", [
    "https://www.twitch.tv/desconocido",  # otro canal de la misma plataforma
    "https://www.twitch.tv/nissa",        # solo se parece al nombre
    "https://sitio-desconocido.example/ruta",
    "texto que no es una url",
])
def test_una_url_desconocida_no_se_atribuye_a_otra_entidad(memoria, resolutor, url):
    catalogo = (memoria.storage.base_path / "entities.json").read_bytes()

    resultado = resolutor.resolve_url(url)

    assert not resultado.is_resolved
    assert resultado.resolution_method == "url_parsing"
    assert resultado.entity.id not in ("nissaxter", "pokimane")
    assert (memoria.storage.base_path / "entities.json").read_bytes() == catalogo


def test_sin_texto_no_hay_entidad(resolutor):
    assert not resolutor.resolve_url("").is_resolved
