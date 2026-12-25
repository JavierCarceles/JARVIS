# -*- coding: ascii -*-
"""
Contrato del almacen de memoria: carpeta, vaciado, registros y copias (5.1, 5.4).

``JSONStorage`` y ``MemoryManager`` reales sobre ``tmp_path``: una ruta de
fichero indica su carpeta aunque el fichero no exista (no se crea una carpeta
con nombre de fichero), vaciar la memoria no toca el catalogo de entidades, un
registro de ejecucion se guarda una sola vez, los atributos de una entidad no
se mezclan con los de otra de nombre parecido y lo que devuelve la memoria no
comparte datos con su cache.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from src.memory import storage
from src.memory.storage import (
    DEFAULT_USER_ID,
    Entity,
    ExecutionRecord,
    JSONStorage,
    MemoryManager,
    MemoryType,
)


def _entidad(entity_id: str, nombre: str, **propiedades: Any) -> Entity:
    return Entity(
        id=entity_id, type="application", name=nombre, properties=dict(propiedades), aliases=["alias"],
        created_at="2024-01-01T00:00:00", updated_at="2024-01-01T00:00:00",
    )


def _registro(record_id: str) -> ExecutionRecord:
    return ExecutionRecord(
        id=record_id, plan_id="plan", action_name="open_application", parameters={"name": "Chrome"},
        start_time="2024-01-01T00:00:00", end_time="2024-01-01T00:00:01", success=True, execution_time=1.0,
    )


@pytest.fixture
def memoria(tmp_path):
    gestor = MemoryManager(tmp_path / "memoria")
    assert gestor.save_entity(_entidad("app_chrome", "Google Chrome", url="https://www.google.com"))
    return gestor


@pytest.mark.parametrize("frase, queda", [
    ("escribe mi clave es 1234", "escribe ..."),
    ("Jarvis, abre el bloc y Escr\u00edbele hola", "Jarvis, abre el bloc y Escr\u00edbele ..."),
    ("abre el bloc de notas y escribe hola\na todos", "abre el bloc de notas y escribe ..."),
    ("d\u00edctame y teclea esto", "d\u00edctame ..."),
    ("abre chrome", "abre chrome"),
    ("escribe", "escribe"),
])
def test_lo_que_se_dicta_no_se_guarda(memoria, frase, queda):
    assert memoria.add_conversational_memory(frase, "hecho") is True

    assert [registro["message"] for registro in memoria.storage.load(MemoryType.CONVERSATIONAL)] == [queda]


def test_quitar_lo_dictado_de_un_texto_enorme_es_rapido():
    inicio = time.monotonic()
    storage.without_dictation("escrib" * 20_000 + " " * 100_000 + "dicta" * 20_000)
    assert time.monotonic() - inicio < 5.0


def test_las_frases_del_usuario_no_se_acumulan_sin_limite(tmp_path, monkeypatch):
    """El fichero se reescribe entero en cada frase."""
    monkeypatch.setattr(storage, "MAX_CONVERSATIONAL_RECORDS", 3)
    almacen = JSONStorage(tmp_path)

    guardar = almacen._process_data_for_save([{"n": 4}, {"n": 5}], [{"n": 1}, {"n": 2}, {"n": 3}], MemoryType.CONVERSATIONAL)

    assert [registro["n"] for registro in guardar] == [3, 4, 5]


# ---------------------------------------------------------------------------
# Carpeta del almacen
# ---------------------------------------------------------------------------


def test_una_ruta_de_fichero_que_no_existe_indica_su_carpeta(tmp_path):
    # Antes se creaba la carpeta data/prediction_memory.json/ y el fichero de ese
    # nombre ya no podia guardarse.
    ruta = tmp_path / "data" / "prediction_memory.json"

    almacen = JSONStorage(ruta)

    assert almacen.base_path == tmp_path / "data"
    assert (tmp_path / "data").is_dir()
    assert not ruta.exists()


def test_una_ruta_de_fichero_que_existe_indica_su_carpeta(tmp_path):
    ruta = tmp_path / "jarvis_memory.json"
    ruta.write_text("[]", encoding="utf-8")

    assert JSONStorage(ruta).base_path == tmp_path
    assert ruta.read_text(encoding="utf-8") == "[]"


def test_una_carpeta_ya_creada_con_nombre_de_fichero_se_sigue_usando(tmp_path):
    carpeta = tmp_path / "jarvis_memory.json"
    carpeta.mkdir()
    (carpeta / "conversational_memory.json").write_text("[]", encoding="utf-8")

    assert JSONStorage(carpeta).base_path == carpeta


def test_una_carpeta_se_crea_y_se_usa_tal_cual(tmp_path):
    almacen = JSONStorage(str(tmp_path / "memoria" / "interna"))

    assert almacen.base_path == tmp_path / "memoria" / "interna"
    assert almacen.base_path.is_dir()


# ---------------------------------------------------------------------------
# Vaciar la memoria
# ---------------------------------------------------------------------------


def _llenar(memoria: MemoryManager) -> None:
    assert memoria.add_conversational_memory("abre chrome", "hecho", intent="open_application")
    assert memoria.update_user_preference(DEFAULT_USER_ID, "general", "idioma", "es")
    assert memoria.save_execution_record(_registro("r1"))


def test_vaciar_todo_borra_lo_aprendido_y_conserva_el_catalogo(memoria):
    _llenar(memoria)
    catalogo = (memoria.storage.base_path / "entities.json").read_bytes()

    assert memoria.clear_memory() is True

    assert memoria.get_conversational_memory() == []
    assert memoria.get_user_preferences(DEFAULT_USER_ID) == []
    assert json.loads((memoria.storage.base_path / "executions.json").read_text(encoding="utf-8")) == []
    assert (memoria.storage.base_path / "entities.json").read_bytes() == catalogo
    guardada = memoria.get_entity("app_chrome")
    assert guardada is not None
    assert guardada.name == "Google Chrome"


def test_vaciar_un_tipo_no_toca_los_demas(memoria):
    _llenar(memoria)

    assert memoria.clear_memory(MemoryType.CONVERSATIONAL) is True

    assert memoria.get_conversational_memory() == []
    assert len(memoria.get_user_preferences(DEFAULT_USER_ID)) == 1
    assert memoria.get_entity("app_chrome") is not None


def test_el_catalogo_de_entidades_no_se_vacia(memoria):
    catalogo = (memoria.storage.base_path / "entities.json").read_bytes()

    assert memoria.clear_memory(MemoryType.ENTITIES) is False

    assert (memoria.storage.base_path / "entities.json").read_bytes() == catalogo
    assert memoria.get_entity("app_chrome") is not None


# ---------------------------------------------------------------------------
# Registros y atributos
# ---------------------------------------------------------------------------


def test_cada_registro_de_ejecucion_se_guarda_una_sola_vez(memoria):
    for record_id in ("r1", "r2", "r3"):
        assert memoria.save_execution_record(_registro(record_id)) is True

    guardados = json.loads((memoria.storage.base_path / "executions.json").read_text(encoding="utf-8"))

    assert [registro["id"] for registro in guardados] == ["r1", "r2", "r3"]


def test_los_atributos_de_una_entidad_no_se_mezclan_con_los_de_otra_de_nombre_parecido(memoria):
    # "app" es el principio de "app_chrome": antes se filtraba por el prefijo de la clave.
    assert memoria.update_entity_attribute("app_chrome", "color", "rojo")
    assert memoria.update_entity_attribute("app", "color", "azul")

    assert [a.attribute_value for a in memoria.get_entity_attributes("app")] == ["azul"]
    assert [a.attribute_value for a in memoria.get_entity_attributes("app_chrome")] == ["rojo"]


# ---------------------------------------------------------------------------
# Lecturas
# ---------------------------------------------------------------------------


def test_cambiar_una_entidad_leida_no_cambia_la_memoria(memoria):
    leida = memoria.get_entity("app_chrome")
    assert leida is not None
    leida.properties["url"] = "https://otra.example"
    leida.aliases.append("otro alias")

    de_nuevo = memoria.get_entity("app_chrome")

    assert de_nuevo is not None
    assert de_nuevo.properties["url"] == "https://www.google.com"
    assert de_nuevo.aliases == ["alias"]


def test_un_registro_con_campos_nulos_no_rompe_las_busquedas(memoria):
    ruta = memoria.storage.base_path / "entities.json"
    registros = json.loads(ruta.read_text(encoding="utf-8"))
    registros.append({"id": "rara", "type": "application", "name": None, "properties": None,
                      "aliases": None, "tags": None})
    ruta.write_text(json.dumps(registros), encoding="utf-8")
    reiniciada = MemoryManager(memoria.storage.base_path)

    assert [e.id for e in reiniciada.find_entities("chrome")] == ["app_chrome"]
    assert [e.id for e in reiniciada.find_entities_by_property("url", "https://www.google.com")] == ["app_chrome"]
    assert sorted(e.id for e in reiniciada.get_entities_by_type("application")) == ["app_chrome", "rara"]


def test_un_estado_del_mundo_ilegible_da_el_estado_por_defecto(memoria):
    (memoria.storage.base_path / "world_state.json").write_text('{"timestamp": "no es un estado"}', encoding="utf-8")
    reiniciada = MemoryManager(memoria.storage.base_path)

    estado = reiniciada.get_world_state()

    assert (estado.applications, estado.last_actions) == ({}, [])
