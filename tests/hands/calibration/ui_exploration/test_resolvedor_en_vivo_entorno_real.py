# -*- coding: ascii -*-
"""
Resolvedor en vivo REAL sobre la app de chat propia (3.8.6.16.2).

Calibra la app con sus contactos de siempre y la reinicia con otra lista: uno
nuevo arriba (desplaza a los demas), uno repetido y uno borrado. Comprueba que
encuentra lo que hay AHORA, que pregunta ante el repetido y que no inventa el
borrado. Vale en Windows y en macOS.

    $env:JARVIS_TEST_GUI_REAL = "1"
    python -m pytest tests/hands/calibration/ui_exploration/test_resolvedor_en_vivo_entorno_real.py -v -s
"""

from __future__ import annotations

import unittest

from tests.helpers.app_propia_real import AppPropiaReal, exigir_gui_real


class TestResolvedorEnVivoEntornoReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        exigir_gui_real()
        from src.hands.calibration.ui_element_resolver import LiveElementResolver
        from src.hands.calibration.ui_exploration import (
            LEVEL_NAVIGATION,
            DeepUIExplorer,
            ExplorationBudget,
            ExplorationSafetyPolicy,
        )
        from src.hands.calibration.ui_navigation_map import UINavigator, build_navigation_map

        cls.app = AppPropiaReal("gui_chat_app", "JARVIS Chat Fixture", "JARVIS_CHAT_FIXTURE_EVENTOS")
        cls.addClassCleanup(cls.app.liberar)
        cls.app.lanzar()
        explorador = DeepUIExplorer(
            adapter=cls.app.adapter, policy=ExplorationSafetyPolicy.for_level(LEVEL_NAVIGATION),
            budget=ExplorationBudget(max_depth=1, max_states=15, max_seconds=240),
            app_id="fixture_chat", interaction="click", reset_root=cls.app.reiniciar,
        )
        resultado = explorador.explore(cls.app.window_id, cls.app.pid)
        if resultado.aborted:
            raise AssertionError("no se pudo calibrar la app de chat: %s" % resultado.abort_reason)
        datos = build_navigation_map(resultado, "fixture_chat", "prueba_real")

        # Despues de calibrar llega Ana, Lucia se repite y Pedro desaparece.
        cls.app.entorno["JARVIS_CHAT_FIXTURE_CONTACTOS"] = "Ana,Manolito,Lucia,Lucia"
        window_id, pid = cls.app.reiniciar()
        cls.resolvedor = LiveElementResolver(UINavigator(explorador, datos, window_id, pid))

    def _resolver(self, texto, **opciones):
        resultado = self.resolvedor.resolve(texto, **opciones)
        print("\n[RESOLVEDOR] %s -> %s %s %s" % (texto, resultado.status, resultado.bbox, resultado.question))
        return resultado

    def test_contacto_nuevo_y_contacto_desplazado(self):
        ana, manolito = self._resolver("ana"), self._resolver("MANOLITO")

        self.assertTrue(ana.found, ana.to_dict())
        self.assertTrue(manolito.found, manolito.to_dict())
        self.assertLess(ana.bbox[1], manolito.bbox[1], "Ana esta ahora encima de Manolito")

    def test_contacto_repetido_pregunta(self):
        duda = self._resolver("lucia")

        self.assertEqual(len(duda.candidates), 2, duda.to_dict())
        self.assertTrue(duda.question)
        self.assertTrue(self._resolver("lucia", choice=2).found)

    def test_contacto_borrado_no_se_inventa(self):
        self.assertEqual(self._resolver("pedro").status, "not_found")

    def test_elemento_de_otra_seccion_se_alcanza(self):
        avisos = self._resolver("avisos")

        self.assertTrue(avisos.found, avisos.to_dict())
        self.assertTrue(avisos.steps, "tenia que navegar hasta Ajustes")


if __name__ == "__main__":
    unittest.main()
