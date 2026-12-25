# -*- coding: ascii -*-
"""
JARVIS arranca, contesta y se apaga de verdad, dos veces seguidas (22.5.1, 22.5.4, 22.10.3).

Lanza ``python main.py --texto --sin-inventario``: sin microfono y sin escanear el
disco. La orden solo pregunta por el perfil de uso; no abre ni cambia nada. Tarda lo
que tarde en cargar la voz y en responder Ollama.

    JARVIS_TEST_DESPLIEGUE_REAL=1
    python -m pytest tests/deployment/test_main_clean_start_entorno_real.py -v -s
"""

from __future__ import annotations

import unittest

from tests.helpers.despliegue_real import JarvisPorTeclado, exigir_despliegue_real


class TestArranqueReal(unittest.TestCase):
    def setUp(self) -> None:
        exigir_despliegue_real()

    def test_arranca_contesta_se_apaga_y_vuelve_a_arrancar(self) -> None:
        for vuelta in (1, 2):
            with self.subTest(vuelta=vuelta):
                jarvis = JarvisPorTeclado()
                self.addCleanup(jarvis.liberar)
                respuesta = jarvis.ordenar("jarvis que aplicaciones uso mas")
                print("vuelta %d: %s" % (vuelta, respuesta))
                self.assertIn("primer plano", respuesta)
                self.assertEqual(jarvis.apagar(), 0)
                dicho = "\n".join(jarvis.salida)
                self.assertNotIn("Traceback", dicho)
                self.assertNotIn("FALLO CRITICO", dicho)


if __name__ == "__main__":
    unittest.main()
