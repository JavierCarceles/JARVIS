# -*- coding: ascii -*-
"""
Exploracion "amplia" REAL: botones con clics verificados (3.8.6.16.1).

1. Aplicacion propia (``tests/fixtures/gui_panels_app``): pulsa los botones que
   abren paneles, paginas y ventanas, comprueba cada vuelta y nunca toca los que
   tienen efecto. La verdad independiente es el registro de eventos de la propia
   aplicacion. Vale en Windows y en macOS.
2. Calculadora por el pipeline unico (solo Windows): una aplicacion inocua de otra
   familia de interfaz, con un presupuesto corto.

    $env:JARVIS_TEST_GUI_REAL = "1"
    python -m pytest tests/hands/calibration/ui_exploration/test_exploracion_amplia_entorno_real.py -v -s
"""

from __future__ import annotations

import unittest

from src.desktop.native_imports import is_windows
from tests.helpers.app_propia_real import AppPropiaReal, exigir_gui_real

INOCUOS = {"Detalles", "Perfil", "Ayuda", "Vista avanzada"}


class TestExploracionAmpliaAppPropia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        exigir_gui_real()
        from src.hands.calibration.ui_exploration import (
            LEVEL_BROAD,
            DeepUIExplorer,
            ExplorationBudget,
            ExplorationSafetyPolicy,
        )

        cls.app = AppPropiaReal("gui_panels_app", "JARVIS Paneles Fixture", "JARVIS_PANELES_EVENTOS")
        cls.addClassCleanup(cls.app.liberar)
        cls.app.lanzar()
        explorador = DeepUIExplorer(
            adapter=cls.app.adapter,
            policy=ExplorationSafetyPolicy.for_level(LEVEL_BROAD),
            budget=ExplorationBudget(max_depth=1, max_states=15, max_seconds=180),
            app_id="fixture_paneles", interaction="click", reset_root=cls.app.reiniciar,
        )
        cls.resultado = explorador.explore(cls.app.window_id, cls.app.pid)
        print("\n[EXPLORACION AMPLIA] abortada=%s %s" % (cls.resultado.aborted, cls.resultado.abort_reason))
        for transicion in cls.resultado.state_map.transitions:
            print("  %s -> vuelta %s" % (transicion.element_ref["name"], transicion.return_action))
        for saltado in cls.resultado.skipped_forbidden:
            print("  saltado %s: %s" % (saltado["element_ref"]["name"], saltado["reason"]))

    def test_pulsa_los_inocuos_y_vuelve_de_todos(self):
        self.assertFalse(self.resultado.aborted, self.resultado.abort_reason)
        transiciones = self.resultado.state_map.transitions
        self.assertEqual({t.element_ref["name"] for t in transiciones}, INOCUOS)
        self.assertTrue(all(t.verified_return for t in transiciones))

    def test_la_aplicacion_confirma_los_clics(self):
        self.assertLessEqual(INOCUOS, {e["control"] for e in self.app.eventos("boton")})

    def test_nunca_toca_lo_que_tiene_efecto(self):
        self.assertEqual(self.app.eventos("efecto"), [])


class TestExploracionAmpliaCalculadora(unittest.TestCase):
    def test_calculadora_con_presupuesto_corto(self):
        exigir_gui_real()
        if not is_windows():
            self.skipTest("La Calculadora de macOS se comprueba con mejora/pendientes_macos.txt")
        from src.hands.calibration.calibration_pipeline import DEPTH_DEEP, POLICY_TEST, UICalibrationPipeline
        from src.hands.calibration.ui_exploration import LEVEL_BROAD, ExplorationBudget

        pipeline = UICalibrationPipeline(
            explorer_budget=ExplorationBudget(max_depth=1, max_states=8, max_seconds=180, max_actions=60),
        )
        informe = pipeline.calibrate(
            "calculadora", policy=POLICY_TEST, depth=DEPTH_DEEP, reuse_window=False, exploration_level=LEVEL_BROAD)

        self.assertTrue(informe.success, "%s: %s" % (informe.stage_failed, informe.error))
        exploracion = informe.exploration
        print("\n[EXPLORACION AMPLIA] calculadora: estados=%s transiciones=%s abortada=%s %s" % (
            exploracion["states"], exploracion["transitions"], exploracion["aborted"], exploracion["abort_reason"]))
        self.assertFalse(exploracion["aborted"], exploracion["abort_reason"])
        self.assertGreater(exploracion["transitions"], 0)


if __name__ == "__main__":
    unittest.main()
