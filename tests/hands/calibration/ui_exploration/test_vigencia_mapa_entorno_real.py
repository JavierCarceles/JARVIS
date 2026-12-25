# -*- coding: ascii -*-
"""
Vigencia REAL del mapa navegable sobre la app de chat propia (3.8.6.16.4).

Toma el mapa con la ventana maximizada en el monitor de pruebas y despues cambia
la ventana de tamano y de monitor. Comprueba que solo caducan las coordenadas,
que se vuelven a tomar sin explorar de nuevo y que, ya refrescado, cada camino se
reproduce con las coordenadas guardadas. Vale en Windows y en macOS.

    $env:JARVIS_TEST_GUI_REAL = "1"
    python -m pytest tests/hands/calibration/ui_exploration/test_vigencia_mapa_entorno_real.py -v -s
"""

from __future__ import annotations

import unittest

from tests.helpers.app_propia_real import AppPropiaReal, exigir_gui_real


class TestVigenciaMapaEntornoReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        exigir_gui_real()
        from src.hands.calibration.ui_exploration import (
            LEVEL_NAVIGATION,
            DeepUIExplorer,
            ExplorationBudget,
            ExplorationSafetyPolicy,
        )
        from src.hands.calibration.ui_navigation_map import build_navigation_map

        cls.app = AppPropiaReal("gui_chat_app", "JARVIS Chat Fixture", "JARVIS_CHAT_FIXTURE_EVENTOS")
        cls.addClassCleanup(cls.app.liberar)
        cls.app.lanzar()
        cls.explorador = DeepUIExplorer(
            adapter=cls.app.adapter, policy=ExplorationSafetyPolicy.for_level(LEVEL_NAVIGATION),
            budget=ExplorationBudget(max_depth=2, max_states=15, max_seconds=240),
            app_id="fixture_chat", interaction="click", reset_root=cls.app.reiniciar,
        )
        resultado = cls.explorador.explore(cls.app.window_id, cls.app.pid)
        if resultado.aborted:
            raise AssertionError("no se pudo calibrar la app de chat: %s" % resultado.abort_reason)
        cls.datos = build_navigation_map(
            resultado, "fixture_chat", "prueba_real", window=cls._ventana(), display=cls.app.monitor)

    @classmethod
    def _ventana(cls):
        return cls.app.adapter.get_window(cls.app.window_id).value

    def _vigencia(self):
        from src.hands.calibration.ui_map_validity import assess_map_validity

        vigencia = assess_map_validity(self.datos, self._ventana(), self.app.monitor)
        print("\n[VIGENCIA] %s" % vigencia.to_dict())
        return vigencia

    def _programa_encima(self) -> str:
        """Programa con una ventana siempre encima de la de prueba: es de quien usa el equipo y debajo no se pulsa."""
        caja = self._ventana().client_bounds
        for punto in range(100):
            encima = self.app.adapter.window_at_point(
                caja.left + caja.width * (punto % 10 + 0.5) / 10, caja.top + caja.height * (punto // 10 + 0.5) / 10).value
            if encima is not None and int(encima.window_id) != self.app.window_id:
                return str(encima.app_identity)
        return ""

    def _refrescar_y_reproducir(self):
        from src.hands.calibration.ui_map_validity import refresh_map
        from src.hands.calibration.ui_navigation_map import UINavigator, verify_all_paths

        navegador = UINavigator(self.explorador, self.datos, self.app.window_id, self.app.pid)
        despues = refresh_map(navegador, display=self.app.monitor, max_seconds=240)
        self.assertTrue(despues.valid, despues.to_dict())
        informe = verify_all_paths(navegador)
        print("[VIGENCIA] caminos con coordenadas guardadas: ok=%d fallidos=%d" % (informe["ok"], informe["failed"]))
        self.assertEqual(informe["failed"], 0, informe)

    def test_01_recien_tomado_el_mapa_vale(self):
        self.assertTrue(self._vigencia().valid)

    def test_02_otro_tamano_de_ventana_caduca_solo_las_coordenadas(self):
        from src.hands.calibration.ui_map_validity import PART_COORDINATES

        self.app.tamano = (900.0, 650.0)
        self.app.preparar()

        self.assertEqual(self._vigencia().obsolete, [PART_COORDINATES])
        self._refrescar_y_reproducir()

    def test_03_en_otro_monitor_la_estructura_sigue_valiendo(self):
        from src.hands.calibration.ui_map_validity import PART_STRUCTURE

        otros = [p for p in self.app.pantallas if p.display_id != self.app.monitor.display_id]
        if not otros:
            self.skipTest("Este equipo solo tiene un monitor")
        self.app.monitor, self.app.tamano = otros[0], None
        self.app.preparar()

        self.assertNotIn(PART_STRUCTURE, self._vigencia().obsolete)
        encima = self._programa_encima()
        if encima:
            self.skipTest("En el otro monitor hay una ventana de %s siempre encima" % encima)
        self._refrescar_y_reproducir()


if __name__ == "__main__":
    unittest.main()
