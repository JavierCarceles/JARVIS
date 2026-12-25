# -*- coding: ascii -*-
"""
Aplicacion Qt de prueba lanzada como proceso propio en una sesion grafica real.

La usan las pruebas GUI reales que necesitan una aplicacion inocua con registro de
eventos. Vale en Windows y en macOS (alli, con el permiso de Accesibilidad para la
aplicacion que ejecuta Python). Solo se ejecuta con ``JARVIS_TEST_GUI_REAL=1``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.desktop.platform_contract import Rect

RAIZ = Path(__file__).resolve().parents[2]
ESPERA_VENTANA = 30.0


def exigir_gui_real() -> None:
    """Salta la prueba si no se ha pedido GUI real; falla si falta PySide6."""
    if os.environ.get("JARVIS_TEST_GUI_REAL") != "1":
        raise unittest.SkipTest("Establecer JARVIS_TEST_GUI_REAL=1 para ejecutar este test GUI real")
    try:
        import PySide6  # noqa: F401
    except ImportError as exc:
        raise AssertionError("PySide6 es necesario para la app de prueba: %s" % exc) from exc


def esperar(predicado: Callable[[], Any], limite: float, paso: float = 0.2) -> Any:
    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        valor = predicado()
        if valor:
            return valor
        time.sleep(paso)
    return None


class AppPropiaReal:
    """Lanza ``tests/fixtures/<carpeta>/run.py`` maximizada en el monitor de pruebas.

    Argumentos:
        carpeta: carpeta de la aplicacion dentro de ``tests/fixtures``.
        titulo: titulo exacto de su ventana.
        variable_eventos: variable de entorno con el fichero de eventos.

    ``monitor`` y ``tamano`` (ancho y alto; ``None`` = maximizada) dicen donde y
    como queda la ventana cada vez que se lanza o se llama a ``preparar``.
    """

    def __init__(self, carpeta: str, titulo: str, variable_eventos: str) -> None:
        from src.desktop.platform_contract import get_desktop_platform

        self.adapter = get_desktop_platform()
        self.run = RAIZ / "tests" / "fixtures" / carpeta / "run.py"
        self.titulo = titulo
        self._tmp = tempfile.TemporaryDirectory()
        self.ruta_eventos = os.path.join(self._tmp.name, "eventos.jsonl")
        self.entorno: Dict[str, str] = {variable_eventos: self.ruta_eventos}
        self.proc: Optional[subprocess.Popen] = None
        self.window_id = 0
        self.pid = 0
        self.tamano: Optional[Tuple[float, float]] = None
        self.pantallas = self.adapter.enumerate_displays().value or []
        secundarias = [p for p in self.pantallas if not p.is_primary]
        self.monitor = max(secundarias or self.pantallas, key=lambda p: p.bounds.right)

    def _ventanas(self) -> List[Any]:
        """Ventanas de la app: por titulo o, si macOS no lo da, por proceso."""
        pid = self.proc.pid if self.proc is not None else None
        ventanas = self.adapter.list_windows(visible_only=True).value or []
        return [w for w in ventanas if w.title == self.titulo or w.pid == pid]

    def lanzar(self) -> Tuple[int, int]:
        if self._ventanas():
            raise AssertionError("Ya hay una ventana '%s' abierta; cerrarla y repetir" % self.titulo)
        self.proc = subprocess.Popen(
            [sys.executable, str(self.run)], env={**os.environ, **self.entorno}, cwd=str(RAIZ))
        ventana = esperar(lambda: next(iter(self._ventanas()), None), ESPERA_VENTANA)
        if ventana is None:
            raise AssertionError("La app de prueba no mostro su ventana en %.0f s" % ESPERA_VENTANA)
        self.window_id, self.pid = int(ventana.window_id), int(ventana.pid)
        self.preparar()
        return self.window_id, self.pid

    def _colocar(self) -> Any:
        if self.tamano is None:
            return self.adapter.maximize_window(self.window_id)
        area = self.monitor.work_area
        return self.adapter.set_window_bounds(
            self.window_id, Rect(area.left, area.top, area.left + self.tamano[0], area.top + self.tamano[1]))

    def preparar(self) -> None:
        """Lleva la ventana a ``monitor``, con ``tamano`` o maximizada, y al primer plano."""
        for paso in (
            lambda: self.adapter.move_window_to_display(self.window_id, self.monitor.display_id),
            self._colocar,
            lambda: self.adapter.activate_window(self.window_id),
        ):
            resultado = paso()
            if not resultado.ok:
                raise AssertionError("no se pudo preparar la ventana de prueba: %s" % resultado.error)
        # Qt crea la accesibilidad bajo demanda: la primera lectura la despierta.
        esperar(lambda: self.adapter.get_accessibility_tree(self.window_id, pid=self.pid).ok, 5.0)

    def cerrar(self) -> None:
        for ventana in self._ventanas():
            self.adapter.close_window(int(ventana.window_id))
        if self.proc is None:
            return
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        self.proc = None

    def reiniciar(self) -> Tuple[int, int]:
        self.cerrar()
        return self.lanzar()

    def liberar(self) -> None:
        self.cerrar()
        self._tmp.cleanup()

    def eventos(self, tipo: Optional[str] = None) -> List[Dict[str, Any]]:
        if not os.path.exists(self.ruta_eventos):
            return []
        with open(self.ruta_eventos, encoding="utf-8") as fichero:
            todos = [json.loads(linea) for linea in fichero if linea.strip()]
        return [e for e in todos if tipo is None or e["tipo"] == tipo]
