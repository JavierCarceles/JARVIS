# -*- coding: ascii -*-
"""Nada de un equipo concreto viaja por git (``scripts/datos_portables.py``)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

GUION = Path(__file__).resolve().parents[2] / "scripts" / "datos_portables.py"


def _cargar() -> Any:
    spec = importlib.util.spec_from_file_location("datos_portables", GUION)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


portables = _cargar()


def test_los_datos_del_repositorio_no_son_de_ningun_equipo():
    assert portables.hallazgos() == []


@pytest.mark.parametrize("valor", [
    "C:\\Users\\ana\\App\\x.exe", "d:/users/ana/x", "/Users/ana/Desktop", "/home/ana", "/Volumes/Disco/x", "\\\\servidor\\x",
    "candidato:C:\\Users\\ana\\x.exe", "visto en /Users/ana/x", "D:\\Juegos\\x.exe",
])
def test_una_ruta_de_usuario_se_encuentra_y_no_se_repite(tmp_path, valor):
    (tmp_path / "datos.json").write_text(json.dumps([{"properties": {"ruta": valor}}]), encoding="utf-8")
    encontrados = portables.hallazgos(tmp_path, ["datos.json"])
    assert encontrados == ["datos.json: [0].properties.ruta: ruta de un equipo"]


def test_tambien_se_mira_en_las_claves(tmp_path):
    (tmp_path / "datos.json").write_text(json.dumps({"rutas": {"C:\\Users\\ana\\x.exe": 1}}), encoding="utf-8")
    assert portables.hallazgos(tmp_path, ["datos.json"]) == ["datos.json: rutas: ruta de un equipo en una clave"]


def test_los_textos_que_habia_en_pantalla_al_calibrar_no_viajan(tmp_path):
    """La pestana de un correo lleva la direccion."""
    datos = [{"id": "app_chrome", "properties": {"ui_state_map": {"inicio": ["Recibidos - ana"]}}}]
    (tmp_path / "datos.json").write_text(json.dumps(datos), encoding="utf-8")
    encontrados = portables.hallazgos(tmp_path, ["datos.json"])
    assert encontrados == ["datos.json: [0].properties.ui_state_map: dato de un equipo"]


def test_los_identificadores_de_un_equipo_se_encuentran(tmp_path):
    (tmp_path / "datos.json").write_text(json.dumps({"machine_id": "secreto-1", "app": {"PID": 1234}}), encoding="utf-8")
    encontrados = portables.hallazgos(tmp_path, ["datos.json"])
    assert encontrados == ["datos.json: machine_id: dato de un equipo", "datos.json: app.PID: dato de un equipo"]
    assert not any("secreto" in linea or "1234" in linea for linea in encontrados)


@pytest.mark.parametrize("datos", [
    {"executable": "notepad.exe", "url": "https://www.youtube.com", "ruta": "C:\\Windows\\System32\\notepad.exe"},
    {"machine_id": None, "pid": 0, "usuarios": "/usersettings", "hora": "a las 9:30", "c": "C:/Windows/x"},
])
def test_lo_que_vale_en_cualquier_equipo_no_molesta(tmp_path, datos):
    (tmp_path / "datos.json").write_text(json.dumps(datos), encoding="utf-8")
    assert portables.hallazgos(tmp_path, ["datos.json", "no_existe.json"]) == []


def test_un_fichero_roto_se_dice(tmp_path):
    (tmp_path / "datos.json").write_text("{", encoding="utf-8")
    assert portables.hallazgos(tmp_path, ["datos.json"]) == ["datos.json: no se puede leer (JSONDecodeError)"]
