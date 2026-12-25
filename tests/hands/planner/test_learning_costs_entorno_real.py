# -*- coding: ascii -*-
"""
Costes aprendidos de acciones reales e inocuas (18.8.2, 18.8.5).

``verify_target_monitor`` se ejecuta de verdad por el registro de acciones: las
muestras son las duraciones medidas, no inventadas. Se guardan en una carpeta
temporal, se recuperan con otra instancia y el fichero de este equipo no cambia.
No abre, mueve ni pulsa nada. Vale en Windows y en macOS.

    JARVIS_TEST_GUI_REAL=1
    python -m pytest tests/hands/planner/test_learning_costs_entorno_real.py -v -s
"""

from __future__ import annotations

import os
import statistics
import tempfile
import unittest
from pathlib import Path
from typing import Any, List

from src.hands.actions.action_registry import get_action_registry
from src.hands.apps import applications_core  # registra verify_target_monitor
from src.hands.planner.learning_system import MAX_COST_CHANGE, MIN_COST_SAMPLES, LearningSystem

ACCION = "verify_target_monitor"
DE_ESTE_EQUIPO = Path(__file__).resolve().parents[3] / "data" / "learning_costs.json"


def _contenido() -> bytes:
    return DE_ESTE_EQUIPO.read_bytes() if DE_ESTE_EQUIPO.exists() else b""


class TestCostesDeAccionesReales(unittest.TestCase):
    def setUp(self) -> None:
        if os.environ.get("JARVIS_TEST_GUI_REAL") != "1":
            self.skipTest("Establecer JARVIS_TEST_GUI_REAL=1 para ejecutar esta prueba real")
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.ruta = Path(carpeta.name) / "costes.json"
        self.registro = get_action_registry()
        self.addCleanup(self.registro.set_outcome_observer, None)

    def test_las_muestras_son_reales_y_sobreviven_a_un_reinicio(self) -> None:
        self.assertTrue(callable(applications_core.verify_target_monitor))
        antes = _contenido()
        sistema = LearningSystem(storage_path=self.ruta)
        segundos: List[float] = []

        def anota(info: Any, _parametros: Any, exito: bool, tardo: float) -> None:
            sistema.record_action_execution(info.name, exito, tardo, info.cost)
            if exito:
                segundos.append(tardo)

        self.registro.set_outcome_observer(anota)
        veces = 2 * MIN_COST_SAMPLES
        for _ in range(veces):
            self.assertTrue(self.registro.execute_action(ACCION, {"monitor_num": 1})["verified"])
        # Un monitor que no existe es un fallo real: no ensena nada.
        self.assertFalse(self.registro.execute_action(ACCION, {"monitor_num": 99})["verified"])

        muestra = sistema.cost_samples[ACCION]
        self.assertEqual(muestra["count"], veces)
        self.assertAlmostEqual(muestra["mean"], statistics.fmean(segundos), places=6)
        declarado = self.registro.get_action(ACCION).cost
        ajuste = sistema.get_cost_adjustments().get(ACCION, 0.0)
        print("duracion media %.4f s, coste declarado %.1f, ajuste %.3f" % (muestra["mean"], declarado, ajuste))
        self.assertLessEqual(abs(ajuste), declarado * MAX_COST_CHANGE)

        self.assertTrue(sistema.flush())
        reiniciado = LearningSystem(storage_path=self.ruta)
        self.assertEqual(reiniciado.get_cost_adjustments(), sistema.get_cost_adjustments())
        self.assertEqual(reiniciado.cost_samples[ACCION]["count"], veces)
        self.assertEqual(_contenido(), antes, "la prueba ha tocado los costes de este equipo")


if __name__ == "__main__":
    unittest.main()
