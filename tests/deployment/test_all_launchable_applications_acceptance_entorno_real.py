# -*- coding: ascii -*-
"""
Abrir y cerrar de verdad los programas que tu elijas (22.11.9).

Solo toca los que se nombran en ``JARVIS_APLICACIONES_ACEPTACION``, separados por
punto y coma y dichos como se los dirias a JARVIS. Cada uno se abre por el servicio de
produccion, se comprueba su proceso y su ventana y se cierra solo lo que se ha abierto
aqui. Si ya lo tenias abierto no se toca y se dice.

    JARVIS_TEST_GUI_REAL=1
    JARVIS_APLICACIONES_ACEPTACION=paint;spotify
    python -m pytest tests/deployment/test_all_launchable_applications_acceptance_entorno_real.py -v -s
"""

from __future__ import annotations

import os
import time
from typing import Any, Set

import pytest

from src.core.operation_errors import IdempotencyRegistry
from src.desktop.platform_contract import get_desktop_platform
from src.hands.apps.platform_launch import ApplicationLaunchService

ESPERA_APERTURA, ESPERA_CIERRE = 30.0, 15.0
NOMBRES = [nombre.strip() for nombre in os.environ.get("JARVIS_APLICACIONES_ACEPTACION", "").split(";") if nombre.strip()]


@pytest.fixture
def escritorio() -> Any:
    if os.environ.get("JARVIS_TEST_GUI_REAL") != "1" or not NOMBRES:
        pytest.skip("Establecer JARVIS_TEST_GUI_REAL=1 y JARVIS_APLICACIONES_ACEPTACION con los programas que probar")
    return get_desktop_platform()


def _visibles(escritorio: Any) -> Set[int]:
    return {int(ventana.window_id) for ventana in escritorio.list_windows(visible_only=True).value or []}


@pytest.mark.parametrize("nombre", NOMBRES or ["ninguno"])
def test_se_abre_se_reconoce_y_se_cierra_solo_lo_propio(escritorio, nombre):
    servicio = ApplicationLaunchService(desktop=escritorio, registry=IdempotencyRegistry())
    if servicio.windows_of(nombre):
        pytest.skip("%s ya estaba abierto: no se toca. Cierralo y repite si lo quieres probar" % nombre)
    antes = _visibles(escritorio)

    abierto = servicio.open(nombre, timeout=ESPERA_APERTURA)
    destino = abierto.target.target_type if abierto.target else "ninguno"
    print("%s | destino %s | lanzado %s | proceso %s | ventana %s" % (
        nombre, destino, abierto.launched, abierto.process_verified, abierto.window_verified))
    assert abierto.success, abierto.to_dict()
    if abierto.window is None:
        pytest.skip("%s se ha abierto sin ventana propia que comprobar (una pagina o un programa sin ventana)" % nombre)

    propia = int(abierto.window.window_id)
    cierre = servicio.close(nombre)
    assert cierre.success, cierre.to_dict()
    limite = time.monotonic() + ESPERA_CIERRE
    while propia in _visibles(escritorio) and time.monotonic() < limite:
        time.sleep(0.25)
    despues = _visibles(escritorio)
    assert propia not in despues, "%s sigue abierto" % nombre
    assert antes <= despues, "se han cerrado ventanas que no abrio JARVIS"
