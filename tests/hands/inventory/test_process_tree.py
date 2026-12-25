# -*- coding: ascii -*-
"""
Lo que contesta la consola de Windows (src/hands/inventory/process_tree.py y la
consulta de procesos de applications_core).

``tasklist`` escribe en la pagina de codigos de la consola (cp850 en un Windows en
espanol: "Nombre de sesion", con tilde). Leido con otra codificacion, la tilde daba
un error y un programa abierto constaba como cerrado. ``tasklist`` se sustituye por
un proceso real que escribe esos mismos bytes: valen igual en Windows y en macOS.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any, List

import pytest

from src.hands.apps import applications_core
from src.hands.inventory import process_tree

_CABECERA = "Nombre de imagen   PID Nombre de sesi\u00f3n N\u00fam. de ses"
_LINEA = "charmap.exe       4321 Console         1"


@pytest.fixture
def tasklist(monkeypatch) -> Any:
    """Contesta a ``tasklist`` en cp850 y lee como Python en modo UTF-8, que es el caso que fallaba."""
    ejecutar = subprocess.run

    def poner(texto: str) -> List[List[str]]:
        pedidos: List[List[str]] = []
        guion = f"import sys; sys.stdout.buffer.write({texto.encode('cp850')!r})"

        def falso(argv: List[str], **opciones: Any) -> Any:
            pedidos.append(list(argv))
            return ejecutar([sys.executable, "-c", guion], **{**opciones, "encoding": "utf-8"})

        monkeypatch.setattr(subprocess, "run", falso)
        return pedidos

    return poner


def test_los_pids_se_leen_aunque_la_cabecera_lleve_tildes(tasklist):
    pedidos = tasklist(f"{_CABECERA}\r\n{_LINEA}\r\n")

    assert process_tree.obtener_pids_por_nombre("charmap.exe") == {4321}
    assert process_tree._pid_esta_vivo(4321) is True
    assert process_tree._pid_esta_vivo(9876) is False
    assert {pedido[0] for pedido in pedidos} == {"tasklist"}


def test_un_programa_abierto_consta_como_abierto(tasklist, monkeypatch):
    monkeypatch.setattr(applications_core.platform, "system", lambda: "Windows")
    tasklist(f"{_CABECERA}\r\n{_LINEA}\r\n")

    assert applications_core._is_process_running("charmap.exe") is True


def test_sin_procesos_no_consta_ninguno(tasklist, monkeypatch):
    monkeypatch.setattr(applications_core.platform, "system", lambda: "Windows")
    tasklist("INFORMACI\u00d3N: no hay tareas ejecut\u00e1ndose que coincidan con los criterios especificados.\r\n")

    assert process_tree.obtener_pids_por_nombre("charmap.exe") == set()
    assert applications_core._is_process_running("charmap.exe") is False
