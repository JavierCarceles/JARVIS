# -*- coding: ascii -*-
"""
Leer y escribir ficheros de texto solo dentro de las carpetas permitidas (14.5).

Con la carpeta permitida en ``tmp_path``: lo que queda dentro se lee y se
escribe en UTF-8; un ``..``, una ruta ajena o un enlace simbolico que sale
de la carpeta se rechazan; no se pisa un fichero salvo con la accion que lo
dice; y un fallo a mitad de escribir no deja un fichero a medias. No se toca
``data/``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from src.core import atomic_write
from src.tools import files


@pytest.fixture
def carpeta(tmp_path, monkeypatch) -> Path:
    """Carpeta permitida del test (y otra, hermana, que no lo es)."""
    permitida = tmp_path / "datos"
    permitida.mkdir()
    (tmp_path / "ajena").mkdir()
    monkeypatch.setattr(files, "allowed_roots", lambda: [permitida])
    return permitida


def _nombres(carpeta: Path) -> list:
    return sorted(str(ruta.relative_to(carpeta)) for ruta in carpeta.rglob("*") if ruta.is_file())


# ---------------------------------------------------------------------------
# Leer y escribir
# ---------------------------------------------------------------------------


def test_lo_escrito_se_lee_igual_con_acentos_y_saltos_de_linea(carpeta):
    texto = "L\u00ednea uno\ncon e\u00f1e y \u20ac\n"

    escrito = files.write_text_file("notas/hoy.txt", texto)
    leido = files.read_text_file("notas/hoy.txt")

    assert (escrito["success"], escrito["bytes"]) == (True, len(texto.encode("utf-8")))
    assert leido["content"] == texto
    assert leido["message"] == texto.strip()  # es lo que se dice: sin el, leer no decia nada
    assert (carpeta / "notas" / "hoy.txt").read_bytes() == texto.encode("utf-8")
    assert _nombres(carpeta) == [os.path.join("notas", "hoy.txt")]  # sin temporales


def test_una_ruta_absoluta_dentro_de_la_carpeta_tambien_vale(carpeta):
    destino = carpeta / "a.txt"

    files.write_text_file(str(destino), "hola")

    assert files.read_text_file(str(destino))["content"] == "hola"


def test_de_un_fichero_vacio_se_dice_que_lo_esta(carpeta):
    files.write_text_file("vacio.txt", "")

    assert files.read_text_file("vacio.txt")["message"] == "El fichero vacio.txt est\u00e1 vac\u00edo"


def test_escribir_no_pisa_un_fichero_que_ya_existe(carpeta):
    files.write_text_file("a.txt", "original")

    with pytest.raises(FileExistsError, match="ya existe"):
        files.write_text_file("a.txt", "otro")
    assert files.read_text_file("a.txt")["content"] == "original"


def test_sobrescribir_es_otra_accion_y_pide_confirmacion(carpeta):
    files.write_text_file("a.txt", "original")

    files.overwrite_text_file("a.txt", "nuevo")

    assert files.read_text_file("a.txt")["content"] == "nuevo"
    assert "destructive" in getattr(files.overwrite_text_file, "_jarvis_action_info").tags
    assert "destructive" not in getattr(files.write_text_file, "_jarvis_action_info").tags


def test_leer_lo_que_no_existe_o_es_una_carpeta_falla(carpeta):
    (carpeta / "sub").mkdir()

    with pytest.raises(FileNotFoundError):
        files.read_text_file("no_esta.txt")
    with pytest.raises(FileNotFoundError):
        files.read_text_file("sub")
    with pytest.raises(IsADirectoryError):
        files.write_text_file("sub", "x")


def test_un_fichero_enorme_no_se_lee(carpeta, monkeypatch):
    files.write_text_file("grande.txt", "0123456789")
    monkeypatch.setattr(files, "MAX_READ_BYTES", 5)

    with pytest.raises(ValueError, match="demasiado grande"):
        files.read_text_file("grande.txt")


@pytest.mark.parametrize("contenido", [None, 7, b"bytes", ["a"]])
def test_solo_se_escribe_texto(carpeta, contenido):
    with pytest.raises(ValueError, match="texto"):
        files.write_text_file("a.txt", contenido)
    assert _nombres(carpeta) == []


# ---------------------------------------------------------------------------
# Fuera de la carpeta permitida
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ruta", ["../ajena/x.txt", "notas/../../ajena/x.txt", "", "   "])
def test_una_ruta_que_sale_de_la_carpeta_o_esta_vacia_se_rechaza(carpeta, ruta):
    with pytest.raises((PermissionError, ValueError)):
        files.write_text_file(ruta, "x")
    with pytest.raises((PermissionError, ValueError)):
        files.read_text_file(ruta)
    assert _nombres(carpeta.parent) == []


def test_una_ruta_absoluta_ajena_se_rechaza(carpeta):
    ajeno = carpeta.parent / "ajena" / "secreto.txt"
    ajeno.write_text("no se lee", encoding="utf-8")

    with pytest.raises(PermissionError, match="fuera de las carpetas permitidas"):
        files.read_text_file(str(ajeno))
    with pytest.raises(PermissionError):
        files.overwrite_text_file(str(ajeno), "pisado")
    assert ajeno.read_text(encoding="utf-8") == "no se lee"


def test_un_enlace_simbolico_que_sale_de_la_carpeta_se_rechaza(carpeta):
    ajeno = carpeta.parent / "ajena" / "secreto.txt"
    ajeno.write_text("no se lee", encoding="utf-8")
    enlace = carpeta / "atajo.txt"
    try:
        enlace.symlink_to(ajeno)
    except (OSError, NotImplementedError):
        pytest.skip("este sistema no deja crear enlaces simbolicos sin privilegios")

    with pytest.raises(PermissionError):
        files.read_text_file("atajo.txt")
    with pytest.raises(PermissionError):
        files.overwrite_text_file("atajo.txt", "pisado")
    assert ajeno.read_text(encoding="utf-8") == "no se lee"


# ---------------------------------------------------------------------------
# Escritura atomica
# ---------------------------------------------------------------------------


def test_un_fallo_a_mitad_no_deja_el_fichero_a_medias_ni_temporales(carpeta, monkeypatch):
    files.write_text_file("a.txt", "original")

    def falla(origen: Any, destino: Any) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(atomic_write.os, "replace", falla)

    with pytest.raises(OSError, match="disco lleno"):
        files.overwrite_text_file("a.txt", "nuevo y mas largo")

    assert (carpeta / "a.txt").read_text(encoding="utf-8") == "original"
    assert _nombres(carpeta) == ["a.txt"]


def test_las_acciones_de_ficheros_estan_registradas_y_no_las_ve_el_planificador():
    for accion in (files.read_text_file, files.write_text_file, files.overwrite_text_file):
        info = getattr(accion, "_jarvis_action_info")
        assert (info.category, info.planner_enabled) == ("archivos", False)
