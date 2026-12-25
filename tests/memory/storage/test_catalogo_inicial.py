# -*- coding: utf-8 -*-
"""
Catalogo inicial (``data/knowledge/catalogo_inicial.json``): lo que JARVIS conoce
en un equipo nuevo. Completa lo guardado por el usuario y nunca lo pisa.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import src.memory.storage as storage_mod
from src.memory.storage import Entity, MemoryManager, valid_http_url

RAIZ = Path(__file__).resolve().parents[3]
SEMILLA = RAIZ / "data" / "knowledge" / "catalogo_inicial.json"


@pytest.fixture
def equipo_nuevo(tmp_path, monkeypatch):
    """Proyecto sin memoria del usuario y con un catalogo inicial de dos entradas."""
    conocimiento = tmp_path / "data" / "knowledge"
    conocimiento.mkdir(parents=True)
    (conocimiento / "catalogo_inicial.json").write_text(json.dumps([
        {"id": "youtube", "type": "application", "name": "YouTube", "aliases": ["yt"],
         "properties": {"url": "https://www.youtube.com"}},
        {"id": "nissaxter", "type": "streamer", "name": "Nissaxter", "aliases": [],
         "properties": {"url": "https://www.twitch.tv/nissaxter"}},
    ]), encoding="utf-8")
    monkeypatch.setattr(storage_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(storage_mod, "SEED_CATALOG_NAME", "catalogo_inicial.json")
    return tmp_path


def test_un_equipo_nuevo_conoce_el_catalogo_inicial_sin_escribir_nada(equipo_nuevo):
    memoria = MemoryManager()
    assert memoria.get_entity("youtube").properties["url"] == "https://www.youtube.com"
    assert [e.name for e in memoria.get_entities_by_type("streamer")] == ["Nissaxter"]
    assert [e.id for e in memoria.find_entities("yt")] == ["youtube"]
    assert [e.id for e in memoria.find_entities_by_property("url", "https://www.youtube.com")] == ["youtube"]
    assert not (equipo_nuevo / "data" / "memory" / "entities.json").exists()


def test_lo_que_guarda_el_usuario_manda_y_lo_demas_sigue(equipo_nuevo):
    memoria = MemoryManager()
    cambiada = memoria.get_entity("youtube")
    cambiada.aliases = ["los videos"]
    assert memoria.save_entity(cambiada) is True

    for quien in (memoria, MemoryManager()):  # la misma cache y un arranque nuevo
        assert quien.get_entity("youtube").aliases == ["los videos"]
        assert len(quien.get_entities_by_type("application")) == 1
        assert quien.get_entity("nissaxter") is not None
    guardado = json.loads((equipo_nuevo / "data" / "memory" / "entities.json").read_text(encoding="utf-8"))
    assert [e["id"] for e in guardado] == ["youtube"]  # el catalogo inicial no se copia al del usuario


def test_un_almacen_con_ruta_propia_no_lleva_catalogo_inicial(equipo_nuevo, tmp_path):
    assert MemoryManager(tmp_path / "otro").find_entities() == []


@pytest.mark.parametrize("contenido", ["{", "{}", None])
def test_sin_catalogo_inicial_legible_se_sigue(equipo_nuevo, contenido):
    ruta = equipo_nuevo / "data" / "knowledge" / "catalogo_inicial.json"
    ruta.unlink()
    if contenido is not None:
        ruta.write_text(contenido, encoding="utf-8")
    assert MemoryManager().find_entities() == []


def test_el_catalogo_inicial_del_proyecto_es_correcto():
    entidades = json.loads(SEMILLA.read_text(encoding="utf-8"))
    ids = [e["id"] for e in entidades]
    assert len(ids) == len(set(ids))
    for datos in entidades:
        entidad = Entity.from_dict(datos)
        propiedades = entidad.properties
        assert entidad.name and entidad.type in ("application", "streamer")
        assert propiedades.get("url") or propiedades.get("executable"), entidad.id
        assert not propiedades.get("url") or valid_http_url(propiedades["url"]), entidad.id
        # Vale en cualquier equipo: ni rutas ni coordenadas.
        assert not any(sep in str(propiedades.get("executable", "")) for sep in "\\/"), entidad.id
    assert {"youtube", "gmail", "whatsapp", "nissaxter"} <= set(ids)
