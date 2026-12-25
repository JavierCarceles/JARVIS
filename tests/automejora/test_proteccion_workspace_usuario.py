# -*- coding: ascii -*-
"""
Lo que el ciclo de automejora no puede tocar (19.13, 19.19).

Funciones puras sobre listas de cambios: un cambio fuera de las rutas
autorizadas del prompt, en ``mejora/``, fuera del proyecto o que es un enlace
simbolico no pasa; los borrados, las dependencias y los instaladores exigen
que el usuario lo acepte; y una ruta que se sale del proyecto se rechaza al
incorporar. Solo ``tmp_path``.
"""

from __future__ import annotations

import pytest

from src.automejora import workspace
from src.automejora.workspace import Changes

AUTORIZADAS = ["src/demo.py", "tests/"]


@pytest.mark.parametrize("cambios", [
    Changes(modified=("src/demo.py",)),
    Changes(created=("tests/test_nuevo.py", "tests/datos/caso.json")),
    Changes(),
])
def test_los_cambios_dentro_de_lo_autorizado_pasan(cambios):
    assert workspace.violations(cambios, AUTORIZADAS) == []


@pytest.mark.parametrize("cambios, motivo", [
    (Changes(modified=("src/otro.py",)), "no esta entre las rutas autorizadas"),
    (Changes(created=("src/demo.py.bak",)), "no esta entre las rutas autorizadas"),   # no es prefijo de carpeta
    (Changes(modified=("mejora/prompt_mejoraActual.txt",)), "solo lo escribe JARVIS"),
    (Changes(deleted=("mejora/prompt_JARVIS_roadmap.txt",)), "solo lo escribe JARVIS"),
    (Changes(created=("data/personal.json",)), "fuera de lo que se puede tocar"),
    (Changes(created=("../fuera.py",)), "fuera de lo que se puede tocar"),
    (Changes(created=("tests/atajo.py",), links=("tests/atajo.py",)), "es un enlace simbolico"),
])
def test_lo_que_no_se_puede_tocar_es_una_violacion(cambios, motivo):
    problemas = workspace.violations(cambios, AUTORIZADAS)

    assert len(problemas) == 1
    assert motivo in problemas[0]


def test_mejora_no_se_puede_tocar_ni_aunque_el_prompt_la_autorice():
    cambios = Changes(modified=("mejora/prompt_mejoraActual.txt",))

    assert workspace.violations(cambios, ["mejora/"]) != []


@pytest.mark.parametrize("cambios, esperado", [
    (Changes(deleted=("src/viejo.py",)), ["src/viejo.py"]),
    (Changes(modified=("docs/requirements/requirements.txt",)), ["docs/requirements/requirements.txt"]),
    (Changes(created=("scripts/instalar.ps1", "scripts/arrancar.sh")), ["scripts/instalar.ps1", "scripts/arrancar.sh"]),
    (Changes(created=("scripts/Instalar.PS1", "abrir.command")), ["scripts/Instalar.PS1", "abrir.command"]),
    # Los controles de la propia automejora: versiones auditadas, sus comprobaciones y el arranque de los tests.
    (Changes(modified=("config/automejora.json", "src/automejora/workspace.py", "tests/conftest.py")),
     ["config/automejora.json", "src/automejora/workspace.py", "tests/conftest.py"]),
    (Changes(modified=("src/demo.py",), created=("tests/test_x.py",)), []),
])
def test_borrados_dependencias_e_instaladores_piden_permiso(cambios, esperado):
    assert workspace.needs_authorization(cambios) == esperado


@pytest.mark.parametrize("ruta, exige", [
    ("src/demo.py", True), ("src", True), ("src\\demo.py", True), ("main.py", True), ("tests/", True),
    ("scripts/x.ps1", True), ("docs/requirements/install_jarvis.py", True),
    ("docs/readme/README.md", False), ("docs", False), ("./docs/", False), ("config/config.json", False),
])
def test_solo_la_documentacion_y_la_configuracion_cambian_sin_tests(ruta, exige):
    assert workspace.needs_tests(ruta) is exige


@pytest.mark.parametrize("ruta, vale", [
    ("src/demo.py", True), ("main.py", True), ("tests/a/b.py", True), ("src\\demo.py", True),
    ("../x.py", False), ("src/../../x.py", False), ("/etc/passwd", False), ("C:/Windows/x", False),
    ("data/x.json", False), ("", False), ("logs/jarvis.log", False),
])
def test_solo_valen_rutas_relativas_del_proyecto(ruta, vale):
    assert workspace.safe_relative(ruta) is vale


def test_una_ruta_que_sale_del_proyecto_se_rechaza_al_incorporar(tmp_path):
    proyecto, copia = tmp_path / "proyecto", tmp_path / "copia"
    (proyecto / "src").mkdir(parents=True)
    (copia / "src").mkdir(parents=True)
    (tmp_path / "fuera.txt").write_text("intacto", encoding="utf-8")

    with pytest.raises(PermissionError):
        workspace.incorporate(copia, proyecto, Changes(created=("../fuera.txt",)), tmp_path / "respaldo")

    assert (tmp_path / "fuera.txt").read_text(encoding="utf-8") == "intacto"


def test_un_enlace_en_el_proyecto_que_apunta_fuera_no_se_sigue_al_incorporar(tmp_path):
    proyecto, copia = tmp_path / "proyecto", tmp_path / "copia"
    (proyecto / "src").mkdir(parents=True)
    (copia / "src").mkdir(parents=True)
    fuera = tmp_path / "fuera.py"
    fuera.write_text("INTACTO = 1\n", encoding="utf-8")
    try:
        (proyecto / "src" / "atajo.py").symlink_to(fuera)
    except (OSError, NotImplementedError):
        pytest.skip("este sistema no deja crear enlaces simbolicos sin privilegios")
    (copia / "src" / "atajo.py").write_text("PISADO = 2\n", encoding="utf-8")

    with pytest.raises(PermissionError):
        workspace.incorporate(copia, proyecto, Changes(modified=("src/atajo.py",)), tmp_path / "respaldo")

    assert fuera.read_text(encoding="utf-8") == "INTACTO = 1\n"


def test_deshacer_no_toca_lo_que_no_esta_en_el_indice(tmp_path):
    proyecto = tmp_path / "proyecto"
    (proyecto / "src").mkdir(parents=True)
    (proyecto / "src" / "demo.py").write_text("X = 1\n", encoding="utf-8")

    assert workspace.revert(proyecto, tmp_path / "respaldo_vacio") == []
    assert (proyecto / "src" / "demo.py").read_text(encoding="utf-8") == "X = 1\n"
