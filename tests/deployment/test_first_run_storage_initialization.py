# -*- coding: ascii -*-
"""
Los almacenes en un equipo que nunca ha tenido JARVIS (22.4).

Clases reales sobre una carpeta vacia: arrancan sin datos, no crean ningun fichero
hasta que hay algo que guardar, lo guardado se recupera al reiniciar y la base del
inventario nace privada y vacia. No se toca ``data/`` del proyecto.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Set

import pytest

import src.core.config as config
import src.memory.conversation as conversation
from src.ear.learned_corrections import LearnedCorrections
from src.hands.calibration.calibration_profile_storage import CalibrationProfileStore
from src.hands.inventory.system_inventory_storage import SCHEMA_VERSION, SystemInventoryStorage
from src.hands.planner.learning_system import LearningSystem
from src.memory.application_usage import ApplicationUsageProfile
from src.memory.conversation import ConversationMemory
from src.memory.prediction import EnhancedPredictionMemory
from src.memory.storage import Entity, MemoryManager

HOY = "2026-12-25T10:00:00"


@pytest.fixture
def equipo(tmp_path, monkeypatch) -> Path:
    """Carpeta de un proyecto recien copiado: sin ``data/`` ni ``config/``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(conversation, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(ConversationMemory, "_static_alias_cache", None)
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config" / "config.json")
    return tmp_path


def _ficheros(raiz: Path) -> Set[str]:
    return {ruta.relative_to(raiz).as_posix() for ruta in raiz.rglob("*") if ruta.is_file()}


def test_todo_arranca_vacio_y_sin_crear_ficheros(equipo):
    datos = equipo / "data"
    por_defecto = config.load_config()
    conversacion = ConversationMemory()

    assert por_defecto.memory.max_history_length == config.Config().memory.max_history_length
    assert conversacion.command_aliases == {} and conversacion.learned_aliases == {}
    assert conversacion.get_conversation_history() == []
    assert MemoryManager(datos / "memory").get_entities_by_type("application") == []
    assert LearnedCorrections(datos / "ear" / "learned_corrections.json").lookup("espotifai") is None
    assert EnhancedPredictionMemory(str(datos / "prediction_memory.json")).get_goal_prediction_history() == []
    assert ApplicationUsageProfile(datos / "application_usage.json").weights() == {}
    assert LearningSystem(storage_path=datos / "learning_costs.json").get_learned_costs() == {}
    assert _ficheros(equipo) == set()


def test_lo_primero_que_se_guarda_se_recupera_al_reiniciar(equipo):
    memoria = MemoryManager(equipo / "data" / "memory")
    paint = Entity(id="paint", type="application", name="Paint", properties={}, created_at=HOY, updated_at=HOY)
    assert memoria.save_entity(paint) is True
    assert ConversationMemory().save_alias("pon musica", "abrir_spotify") is True

    assert [e.name for e in MemoryManager(equipo / "data" / "memory").get_entities_by_type("application")] == ["Paint"]
    assert ConversationMemory().get_alias("jarvis pon m\u00fasica") == "abrir_spotify"
    assert _ficheros(equipo) == {"data/memory/entities.json", "data/jarvis_learned_aliases.json"}


def test_el_inventario_nace_vacio_privado_y_no_se_repite(equipo):
    ruta = equipo / "data" / "system_inventory.sqlite3"
    for _ in range(2):
        with SystemInventoryStorage(ruta) as almacen:
            assert almacen.initialize(machine_id_actual="equipo-nuevo") == SCHEMA_VERSION
            conexion = almacen.connect()
            assert conexion.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == 0
            assert conexion.execute("SELECT COUNT(*) FROM file_entries").fetchone()[0] == 0
            assert conexion.execute("SELECT COUNT(*) FROM application_candidates").fetchone()[0] == 0
    if os.name == "posix":
        assert stat.S_IMODE(ruta.stat().st_mode) == 0o600


def test_sin_calibraciones_se_dice_que_no_hay_ninguna(equipo):
    almacen = CalibrationProfileStore(db_path=equipo / "data" / "system_inventory.sqlite3", machine_id="equipo-nuevo")
    try:
        assert almacen.initialize() is True
        assert almacen.calibrated_app_ids() == [] and almacen.blocked_reason is None
    finally:
        almacen.close()
