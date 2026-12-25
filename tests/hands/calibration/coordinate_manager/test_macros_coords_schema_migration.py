# -*- coding: ascii -*-
"""
Formato de ``macros_coords.json``: validacion, carga de lo valido y lectura sin reescritura (13.1).

``validate_macros_coords`` dice que no cumple el formato y donde;
``CoordinateManager`` avisa de cada problema y carga solo lo valido. Los datos
son el fixture con el formato oficial y copias modificadas en ``tmp_path``: no
se lee ni se escribe ``data/``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import pytest

from src.hands.calibration.coordinate_manager import CoordinateManager, validate_macros_coords

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "macros_coords_formato_oficial.json"


def _oficial() -> Dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _cargar(ruta: Path) -> CoordinateManager:
    """Gestor sin ``__init__`` (no consulta monitores ni el almacen) que lee ``ruta``."""
    gestor = CoordinateManager.__new__(CoordinateManager)
    gestor.ui_resources = {}
    gestor.ui_capabilities = {}
    gestor.ui_knowledge = {}
    gestor.calibration_policies = {}
    with patch.object(CoordinateManager, "macros_coords_path", new=property(lambda self: ruta)):
        gestor._load_ui_knowledge()
    return gestor


def _guardar(tmp_path: Path, contenido: Any) -> Path:
    ruta = tmp_path / "macros_coords.json"
    texto = contenido if isinstance(contenido, str) else json.dumps(contenido)
    ruta.write_text(texto, encoding="utf-8")
    return ruta


# ---------------------------------------------------------------------------
# Validacion
# ---------------------------------------------------------------------------


def test_el_formato_oficial_no_tiene_problemas():
    assert validate_macros_coords(_oficial()) == []


def test_validar_no_modifica_los_datos():
    datos = _oficial()
    copia = copy.deepcopy(datos)

    validate_macros_coords(datos)

    assert datos == copia


@pytest.mark.parametrize("raiz", [[], "texto", 7, None])
def test_una_raiz_que_no_es_un_objeto_se_rechaza(raiz):
    assert validate_macros_coords(raiz) == ["la raiz no es un objeto"]


def test_un_elemento_conocido_sin_tipo_es_un_problema():
    datos = _oficial()
    del datos["ui_knowledge"]["chrome"]["address_bar"]["type"]
    datos["ui_knowledge"]["spotify"]["play_button"]["type"] = "  "

    assert validate_macros_coords(datos) == [
        "ui_knowledge.chrome.address_bar: falta type",
        "ui_knowledge.spotify.play_button: falta type",
    ]


@pytest.mark.parametrize("clave, valor, problema", [
    ("s0", [1, 2], "clave de pantalla no valida"),
    ("pantalla", [1, 2], "clave de pantalla no valida"),
    ("s1", ["a", 2], "coordenada no valida"),
    ("s1", [1], "coordenada no valida"),
    ("s1", [1, 2, 3], "coordenada no valida"),
    ("s1", [True, 2], "coordenada no valida"),
    ("s1", "1,2", "coordenada no valida"),
    ("s1", [float("inf"), 2], "coordenada no valida"),
])
def test_una_pantalla_o_una_coordenada_mal_escrita_dice_donde(clave, valor, problema):
    datos = {"calibraciones": {"chrome": {"address_bar": {"s2": [5, 6], clave: valor}}}}

    assert validate_macros_coords(datos) == [f"calibraciones.chrome.address_bar.{clave}: {problema}"]


def test_secciones_y_campos_desconocidos_se_informan():
    datos = _oficial()
    datos["otra_cosa"] = {}
    datos["ui_knowledge"]["chrome"]["address_bar"]["color"] = "rojo"
    datos["calibration_policies"]["modo"] = "x"
    datos["calibration_policies"]["blocked_applications"] = "steam"

    assert validate_macros_coords(datos) == [
        "seccion desconocida: otra_cosa",
        "ui_knowledge.chrome.address_bar: campo desconocido color",
        "calibration_policies: campo desconocido modo",
        "calibration_policies.blocked_applications: tipo no valido",
    ]


def test_las_tres_secciones_de_coordenadas_se_validan_igual():
    mala = {"app": {"boton": {"s0": [1, 2]}}}
    datos = {"calibraciones": mala, "legacy_data": {"macros": mala}, "macros": mala}

    assert validate_macros_coords(datos) == [
        "calibraciones.app.boton.s0: clave de pantalla no valida",
        "legacy_data.macros.app.boton.s0: clave de pantalla no valida",
        "macros.app.boton.s0: clave de pantalla no valida",
    ]


# ---------------------------------------------------------------------------
# Carga
# ---------------------------------------------------------------------------


def test_un_json_cortado_no_carga_nada_y_el_fichero_queda_igual(tmp_path):
    ruta = _guardar(tmp_path, '{"ui_knowledge": {"chrome": ')
    antes = ruta.read_bytes()

    gestor = _cargar(ruta)

    assert gestor.ui_resources == {}
    assert ruta.read_bytes() == antes
    assert sorted(p.name for p in tmp_path.iterdir()) == ["macros_coords.json"]


def test_una_raiz_que_no_es_un_objeto_no_carga_nada(tmp_path):
    gestor = _cargar(_guardar(tmp_path, [1, 2, 3]))

    assert gestor.ui_resources == {}
    assert gestor.ui_knowledge == {}


def test_leer_el_formato_oficial_no_reescribe_el_fichero(tmp_path):
    ruta = _guardar(tmp_path, FIXTURE.read_text(encoding="utf-8"))
    antes = ruta.read_bytes()

    gestor = _cargar(ruta)

    assert gestor.get_ui_resource("chrome.address_bar") is not None
    assert ruta.read_bytes() == antes
    assert sorted(p.name for p in tmp_path.iterdir()) == ["macros_coords.json"]


def test_un_elemento_sin_tipo_no_se_registra_y_el_resto_si(tmp_path):
    datos = _oficial()
    del datos["ui_knowledge"]["chrome"]["search_button"]["type"]
    del datos["calibraciones"]["chrome"]["search_button"]

    gestor = _cargar(_guardar(tmp_path, datos))

    assert gestor.get_ui_resource("chrome.search_button") is None
    assert gestor.get_ui_resource("chrome.address_bar").is_calibrated is True


def test_una_pantalla_mal_escrita_no_impide_cargar_las_demas(tmp_path):
    datos = _oficial()
    datos["calibraciones"]["chrome"]["address_bar"] = {"s0": [1, 2], "s1": ["a", 2], "s2": [7447, 335]}

    recurso = _cargar(_guardar(tmp_path, datos)).get_ui_resource("chrome.address_bar")

    assert recurso.calibrated_coordinates == {2: (7447, 335)}


def test_cuatro_valores_dan_el_punto_y_la_region():
    recurso = _cargar(FIXTURE).get_ui_resource("riot_api.captcha")

    assert recurso.calibrated_coordinates == {1: (1361, 1584), 2: (5207, 1565)}
    assert recurso.calibrated_regions == {1: (1361, 1584, 1461, 1634), 2: (5207, 1565, 5307, 1615)}


def test_una_seccion_desconocida_no_impide_cargar_lo_demas(tmp_path):
    datos = _oficial()
    datos["otra_cosa"] = {"x": 1}
    datos["ui_knowledge"] = "no es un objeto"

    gestor = _cargar(_guardar(tmp_path, datos))

    assert gestor.ui_knowledge == {}
    # Sin conocimiento, las coordenadas siguen cargandose.
    assert gestor.get_ui_resource("chrome.address_bar").calibrated_coordinates[1] == (3582, 339)


def test_la_seccion_macros_del_calibrador_manual_tambien_se_lee(tmp_path):
    datos = {"macros": {"riot_api": {"login": {"s1": [10, 20]}, "capture_regions": {"s1": [1, 2, 30, 40]}}}}

    gestor = _cargar(_guardar(tmp_path, datos))

    assert gestor.get_ui_resource("riot_api.login").calibrated_coordinates == {1: (10, 20)}
    assert gestor.get_ui_resource("riot_api.capture_regions").calibrated_regions == {1: (1, 2, 31, 42)}


def test_lo_calibrado_gana_a_la_seccion_macros(tmp_path):
    datos = {
        "calibraciones": {"riot_api": {"login": {"s1": [1, 1]}}},
        "macros": {"riot_api": {"login": {"s1": [9, 9]}}},
    }

    assert _cargar(_guardar(tmp_path, datos)).get_ui_resource("riot_api.login").calibrated_coordinates == {1: (1, 1)}
