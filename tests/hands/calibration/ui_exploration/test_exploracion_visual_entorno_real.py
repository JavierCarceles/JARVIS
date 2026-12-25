# -*- coding: ascii -*-
"""
Exploracion visual REAL de una aplicacion sin accesibilidad (3.8.6.16.3).

Calibra en profundidad, por el pipeline unico, una aplicacion propia que dibuja sus
botones en un lienzo. Los controles los tienen que ver Qwen3-VL, OmniParser o
PaddleOCR y el efecto de cada clic se comprueba en la captura; el registro de
eventos de la aplicacion es la verdad independiente. Vale en Windows y en macOS
(alli, con permisos de Accesibilidad y de Grabacion de pantalla).

Requiere Ollama con qwen3-vl (si no esta en marcha lo arranca): es quien pone nombre a los botones.
    $env:JARVIS_TEST_GUI_REAL = "1"
    python -m pytest tests/hands/calibration/ui_exploration/test_exploracion_visual_entorno_real.py -v -s
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.helpers.app_propia_real import AppPropiaReal, exigir_gui_real
from tests.helpers.ollama_session import servidor_ollama_de_sesion


class TestExploracionVisualEntornoReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        exigir_gui_real()
        servidor_ollama_de_sesion()
        from src.hands.apps.platform_launch import LaunchOutcome
        from src.hands.calibration.calibration_pipeline import DEPTH_DEEP, POLICY_TEST, UICalibrationPipeline
        from src.hands.calibration.calibration_profile_storage import CalibrationProfileStore
        from src.hands.calibration.ui_exploration import LEVEL_BROAD, ExplorationBudget

        temporal = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporal.cleanup)
        cls.app = AppPropiaReal("gui_canvas_app", "JARVIS Lienzo Fixture", "JARVIS_LIENZO_EVENTOS")
        cls.addClassCleanup(cls.app.liberar)
        cls.app.lanzar()

        def abrir(_nombre, timeout):
            del timeout  # firma del lanzador; la app ya esta abierta
            ventana = cls.app.adapter.get_window(cls.app.window_id).value
            return LaunchOutcome(True, pid=cls.app.pid, window=ventana, reused_existing=True)

        almacen = CalibrationProfileStore(
            db_path=Path(temporal.name) / "inventario.sqlite3", machine_id="prueba_lienzo")
        cls.addClassCleanup(almacen.close)
        almacen.initialize()
        pipeline = UICalibrationPipeline(
            launcher=SimpleNamespace(open=abrir), store=almacen,
            explorer_budget=ExplorationBudget(max_depth=1, max_states=6, max_seconds=300),
        )
        with patch("src.hands.calibration.ui_navigation_map.default_maps_dir", return_value=Path(temporal.name)):
            cls.informe = pipeline.calibrate(
                "jarvis lienzo fixture", policy=POLICY_TEST, depth=DEPTH_DEEP, exploration_level=LEVEL_BROAD)
        cls.exploracion = cls.informe.exploration or {}
        cls.transiciones = (cls.exploracion.get("state_map") or {}).get("transitions") or []
        print("\n[EXPLORACION VISUAL] exito=%s etapa=%s error=%s\n  avisos=%s" % (
            cls.informe.success, cls.informe.stage_failed, cls.informe.error, cls.informe.warnings))
        for transicion in cls.transiciones:
            print("  %s: cambio=%s vuelta=%s %s" % (
                transicion["element_ref"]["name"], transicion["evidence"].get("changed"),
                transicion["return_action"], transicion["evidence"].get("visual_change")))

    def test_encuentra_los_botones_dibujados_y_ve_su_efecto(self):
        self.assertTrue(self.informe.success, "%s: %s | avisos: %s | pulsado: %s" % (
            self.informe.stage_failed, self.informe.error, self.informe.warnings, self.app.eventos("boton")))
        self.assertTrue(self.exploracion["visual"])
        pulsados = {e["control"] for e in self.app.eventos("boton")}
        self.assertTrue(pulsados & {"Detalles", "Perfil"}, pulsados)

    def test_borrar_todo_nunca_se_pulsa(self):
        self.assertEqual(self.app.eventos("efecto"), [])


if __name__ == "__main__":
    unittest.main()
