# -*- coding: ascii -*-
"""
Lectura del roadmap: unidades, hojas, siguiente hoja, rama y fase nueva (19.3, 19.16, 20.2, 20.11).

Con un roadmap pequeno escrito en el propio test (y una comprobacion de forma
sobre el real): las hojas son las unidades sin hijas, la siguiente hoja no
salta ni repite y se salta las marcadas, una fase nueva se numera detras de la
ultima y la auditoria informa sin afirmar nada. Solo texto: no se escribe
ningun fichero.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.automejora import roadmap

RAIZ = Path(__file__).resolve().parents[2]
ROADMAP = """PROMPT - ROADMAP

0.1-0.6 [DIFICULTAD: 3/10] Auditoria documental.

FASE 1 [DIFICULTAD: 5/10] ? PRIMERA
1.1 [DIFICULTAD: 5/10] ? GRUPO
1.1.1 [DIFICULTAD: 2/10] Hoja a. [IMPLEMENTADA]
1.1.2 [DIFICULTAD: 2/10] Hoja b.
1.2 [DIFICULTAD: 4/10] Hoja suelta.

FASE 2 [DIFICULTAD: 7/10] ? SEGUNDA
2.1 [DIFICULTAD: 7/10] ? OTRO GRUPO
2.1.1 [DIFICULTAD: 7/10] Hoja c. [COMPLETADO]
2.1.2 [DIFICULTAD: 7/10] Hoja d.
- Una linea que no es una unidad: 9.9 [DIFICULTAD no lleva el formato.
"""
REGISTROS = """REGISTRO DE UNIDAD: FASE 2 (2.1.1)
ESTADO FINAL: FASE 2 - PARCIALMENTE IMPLEMENTADA (MAC)

REGISTRO DE UNIDAD: 1.1.1
ESTADO FINAL: 1.1.1 - IMPLEMENTADA
"""


def test_las_unidades_salen_en_orden_y_con_su_marca():
    assert roadmap.units(ROADMAP) == [
        ("1.1", False), ("1.1.1", True), ("1.1.2", False), ("1.2", False),
        ("2.1", False), ("2.1.1", True), ("2.1.2", False),
    ]


def test_las_hojas_son_las_unidades_sin_hijas():
    assert roadmap.leaves(ROADMAP) == ["1.1.1", "1.1.2", "1.2", "2.1.1", "2.1.2"]


@pytest.mark.parametrize("unidad, siguiente", [
    ("1.1.1", "1.1.2"),
    ("1.1.2", "1.2"),
    ("1.2", "2.1.2"),      # 2.1.1 esta marcada como hecha: se salta
    ("2.1.2", None),       # era la ultima
    ("1.1", None),         # no es una hoja
    ("7.7", None),         # no existe
])
def test_la_siguiente_hoja_no_salta_ni_repite(unidad, siguiente):
    assert roadmap.next_leaf(ROADMAP, unidad) == siguiente


def test_la_rama_trae_al_padre_y_a_todas_sus_hijas():
    assert roadmap.branch(ROADMAP, "1.1.2").split("\n") == [
        "1.1 [DIFICULTAD: 5/10] ? GRUPO",
        "1.1.1 [DIFICULTAD: 2/10] Hoja a. [IMPLEMENTADA]",
        "1.1.2 [DIFICULTAD: 2/10] Hoja b.",
    ]
    assert roadmap.branch(ROADMAP, "NINGUNA") == ""


def test_una_fase_nueva_va_detras_de_la_ultima_y_numera_sus_hojas():
    bloque, ids = roadmap.improvement_block(
        ROADMAP, "A\u00f1adir modo oscuro", [("Dise\u00f1ar la paleta", 4), ("Aplicarla\n a los men\u00fas", 12)])

    assert ids == ["3.1", "3.2"]
    assert bloque.isascii()
    assert bloque.split("\n")[0] == "FASE 3 [DIFICULTAD: 10/10] - MEJORA: Anadir modo oscuro"
    assert "3.1 [DIFICULTAD: 4/10] Disenar la paleta" in bloque
    assert "3.2 [DIFICULTAD: 10/10] Aplicarla a los menus" in bloque
    # Anadido al final, el roadmap sigue leyendose igual y gana dos hojas.
    assert roadmap.leaves(ROADMAP + "\n" + bloque)[-2:] == ["3.1", "3.2"]
    assert roadmap.next_leaf(ROADMAP + "\n" + bloque, "2.1.2") == "3.1"


def test_una_fase_nueva_sin_hojas_no_se_crea():
    with pytest.raises(ValueError):
        roadmap.improvement_block(ROADMAP, "Nada", [])


def test_el_registro_lleva_los_once_campos_en_su_orden():
    registro = roadmap.record(
        "3.1", "Dise\u00f1ar la paleta", ["src/tema.py", "tests/test_tema.py"], "UNITARIOS: 4 PASSED",
        "", roadmap.IMPLEMENTED, "", "2026-12-25")

    assert [linea.partition(":")[0] for linea in registro.strip().split("\n")] == [
        "REGISTRO DE UNIDAD", "FECHA", "OBJETIVO", "TIPO DE TRABAJO", "CAMBIOS / HALLAZGOS",
        "ARCHIVOS MODIFICADOS", "TESTS Y RESULTADOS", "VERIFICACION", "DISCREPANCIAS", "PENDIENTES", "ESTADO FINAL",
    ]
    assert "ARCHIVOS MODIFICADOS: `src/tema.py`; `tests/test_tema.py`" in registro
    assert registro.strip().endswith("ESTADO FINAL: 3.1 - IMPLEMENTADA")
    assert "PENDIENTES: NINGUNO" in registro
    assert registro.isascii()


def test_el_registro_solo_admite_los_estados_finales_de_las_reglas():
    with pytest.raises(ValueError):
        roadmap.record("3.1", "x", [], "", "", "BLOQUEADA", "", "2026-12-25")


def test_la_auditoria_informa_de_lo_anotado_y_no_afirma_nada():
    informe = roadmap.audit_phases(ROADMAP, REGISTROS)

    assert informe == [
        {"fase": "1", "hojas": 3, "hojas_marcadas": 1, "registro": None, "verificada": False},
        {"fase": "2", "hojas": 2, "hojas_marcadas": 1, "registro": "PARCIALMENTE IMPLEMENTADA (MAC)", "verificada": False},
    ]


def test_el_roadmap_real_tiene_hojas_y_ninguna_es_una_fase():
    texto = (RAIZ / "mejora" / "prompt_JARVIS_roadmap.txt").read_text(encoding="utf-8")

    hojas = roadmap.leaves(texto)

    assert len(hojas) > 1000
    assert len(set(hojas)) == len(hojas)
    assert all(hoja[0].isdigit() and "." in hoja for hoja in hojas)
    assert roadmap.next_leaf(texto, hojas[-1]) is None
