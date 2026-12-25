# -*- coding: ascii -*-
"""
Lo que llega a un equipo nuevo es el proyecto, no los datos de otro (22.2.6, 22.8.3).

Pregunta a git, sin cambiar nada, si se quedaria fuera cada fichero que JARVIS
escribe en un equipo: un almacen nuevo sin su linea en ``.gitignore`` acabaria
publicado. Que lo que si viaja no lleve datos de nadie lo mira
``tests/scripts/test_datos_portables.py``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]


def _se_queda_en_el_equipo(ruta: str) -> bool:
    """True si git ignora ``ruta``, aunque una version antigua del repositorio la siguiera."""
    orden = ["git", "check-ignore", "--quiet", "--no-index", ruta]
    return subprocess.run(orden, cwd=str(RAIZ), timeout=30).returncode == 0


@pytest.fixture(autouse=True)
def _con_git() -> None:
    if shutil.which("git") is None or not (RAIZ / ".git").exists():
        pytest.skip("hace falta git y una copia del repositorio")


@pytest.mark.parametrize("ruta", [
    "data/system_inventory.sqlite3", "data/system_inventory.sqlite3-wal", "data/system_inventory_manifest.json",
    "data/machine_id", "data/ui_maps/equipo/chrome.json", "data/macros_coords.json", "data/launch_evidence.json",
    "data/ear/learned_corrections.json", "data/voice_preference.json", "data/jarvis_learned_aliases.json",
    "data/prediction_memory.json", "data/learning_costs.json", "data/application_usage.json", "data/user_preferences.json",
    "data/application_usage.json.corrupto-1766650000", "data/conversational_memory.json",
    "data/memory/entities.json", "data/memory/conversational_memory.json", "data/memory/world_state.json",
    "data/memory/user_preferences.json",
    "data/memory/entities.json.corrupto-20261225", "data/automejora/estado.json", "logs/jarvis.log", ".venv/pyvenv.cfg",
])
def test_lo_que_escribe_jarvis_en_un_equipo_no_se_sube(ruta):
    assert _se_queda_en_el_equipo(ruta)


@pytest.mark.parametrize("ruta", [
    "config/config.json", "config/command_aliases.json", "config/automejora.json",
    "data/knowledge/entities.json", "data/knowledge/catalogo_inicial.json", "models/onnx/model_fp16.onnx",
    "docs/requirements/requirements.txt",
])
def test_lo_que_hace_falta_para_arrancar_si_viaja(ruta):
    assert (RAIZ / ruta).is_file()
    assert not _se_queda_en_el_equipo(ruta)
