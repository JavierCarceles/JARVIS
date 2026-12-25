# -*- coding: ascii -*-
"""
Perfil de uso con ventanas reales (18.9.11, 18.9.12).

Abre la aplicacion de prueba del proyecto y mira, con el escritorio de verdad,
cuanto tiempo pasa delante: se anota mientras esta en primer plano, deja de
contar al cerrarla, se recupera al reiniciar y en el fichero no hay titulos.
Vale en Windows y en macOS (alli, con el permiso de Accesibilidad).

    JARVIS_TEST_GUI_REAL=1
    python -m pytest tests/memory/test_application_usage_tracking_entorno_real.py -v -s

No toques el raton ni el teclado durante los 15 segundos que dura.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from typing import Optional

from src.memory.application_usage import ApplicationUsageProfile, ForegroundObserver
from tests.helpers.app_propia_real import AppPropiaReal, exigir_gui_real

TITULO = "JARVIS Chat Fixture"
APLICACION = "app_de_prueba"
SEGUNDOS = 6.0


def _identificar(programa: str) -> Optional[str]:
    """La aplicacion de prueba la ejecuta Python; lo demas no esta en el catalogo."""
    return APLICACION if programa.lower().startswith("python") else None


class TestUsoRealEnPrimerPlano(unittest.TestCase):
    def setUp(self) -> None:
        exigir_gui_real()
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.ruta = Path(carpeta.name) / "uso.json"
        self.perfil = ApplicationUsageProfile(self.ruta)
        self.perfil.set_tracking(True)
        self.app = AppPropiaReal("gui_chat_app", TITULO, "JARVIS_CHAT_FIXTURE_EVENTOS")
        self.addCleanup(self.app.liberar)
        self.observador = ForegroundObserver(self.perfil, self.app.adapter, _identificar)

    def _mirar(self, segundos: float) -> float:
        """Sondea durante ``segundos`` y devuelve los que se han anotado en total."""
        fin = time.monotonic() + segundos
        self.observador.tick()
        while time.monotonic() < fin:
            time.sleep(1.0)
            self.observador.tick()
        entrada = self.perfil._apps.get(APLICACION)
        return float(entrada["foreground_seconds"]) if entrada else 0.0

    def test_cuenta_lo_que_esta_delante_y_para_al_cambiar_de_ventana(self) -> None:
        self.app.lanzar()
        anotado = self._mirar(SEGUNDOS)
        print("%.1f s anotados de %.1f s mirados" % (anotado, SEGUNDOS))
        self.assertAlmostEqual(anotado, SEGUNDOS, delta=2.0)

        self.app.cerrar()
        time.sleep(1.0)
        cerrada = self._mirar(0.0)
        self.assertAlmostEqual(self._mirar(3.0), cerrada, places=6)

        self.perfil.flush()
        self.assertNotIn(TITULO, self.ruta.read_text(encoding="utf-8"))
        reiniciado = ApplicationUsageProfile(self.ruta)
        self.assertTrue(reiniciado.tracking_enabled)
        self.assertAlmostEqual(reiniciado._apps[APLICACION]["foreground_seconds"], cerrada, places=6)


if __name__ == "__main__":
    unittest.main()
