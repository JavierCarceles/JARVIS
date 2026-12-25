# -*- coding: ascii -*-
"""
Goal -> HTNManager -> TaskExecutor -> ActionRegistry -> State en el equipo real (4.8.6).

Usa una accion inocua ya registrada, ``verify_target_monitor``, sobre los
monitores que enumera el sistema: no abre ni mueve nada. El resultado se
contrasta con la enumeracion del adaptador de escritorio (API del SO), no solo
con el objeto devuelto. La regla HTN y su plantilla son de prueba porque ningun
Goal de produccion acaba hoy en esa accion; el gestor, el ejecutor y el registro
son los reales. Vale en Windows y en macOS.

    $env:JARVIS_TEST_GUI_REAL = "1"
    python -m pytest tests/brain/test_goal_htn_executor_entorno_real.py -v -s
"""

from __future__ import annotations

import os
import unittest

from src.desktop.platform_contract import get_desktop_platform
from src.hands.planner.htn_manager import HTNDecompositionRule, HTNManager, TaskDecompositionStrategy
from src.hands.planner.node import Task, TaskStatus, build_goal
from src.hands.planner.task_executor import TaskExecutor


class TestGoalHtnExecutorEntornoReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("JARVIS_TEST_GUI_REAL") != "1":
            raise unittest.SkipTest("Establecer JARVIS_TEST_GUI_REAL=1 para ejecutar esta prueba en el equipo real")
        from src.hands.apps import applications_core

        del applications_core  # importarlo registra verify_target_monitor
        monitores = get_desktop_platform().enumerate_displays()
        if not monitores.ok or not monitores.value:
            raise AssertionError("El sistema no enumera ningun monitor: %s" % monitores.error)
        cls.monitores = list(monitores.value)

    def _ejecutar(self, numero: int):
        gestor = HTNManager()
        gestor._task_executor = TaskExecutor()
        gestor.decomposition_rules = [HTNDecompositionRule(
            "verificar_monitor", "verify_monitor", TaskDecompositionStrategy.SEQUENTIAL, ["verificar"])]
        gestor.available_tasks = {"verificar": Task(
            "verificar", "Verificar monitor", "Comprueba que el monitor existe",
            metadata={"action": "verify_target_monitor", "parameters": {"monitor_num": numero}})}
        objetivo = build_goal("verify_monitor", "monitor %d" % numero, "Verificar el monitor %d" % numero)
        return objetivo, gestor.execute_goal_hierarchy(objetivo, {})

    def test_cada_monitor_real_se_verifica_y_queda_en_el_estado(self):
        for numero in range(1, len(self.monitores) + 1):
            with self.subTest(monitor=numero):
                objetivo, resultado = self._ejecutar(numero)
                print("\n[HTN] monitor %d -> %s %s" % (numero, resultado.status, resultado.error_message))

                self.assertEqual(resultado.status, TaskStatus.COMPLETED, resultado.error_message)
                self.assertEqual(objetivo.metadata["status"], "completed")
                self.assertIs(resultado.new_state.get("monitor_verified"), True)
                verificado = resultado.subtask_results[0]["result"]
                self.assertIs(verificado["verified"], True)
                # Contraste con la API del SO: el monitor devuelto es uno de los
                # enumerados (su ancho en puntos o en pixeles, segun el sistema).
                anchos = {int(m.bounds.width) for m in self.monitores} | {int(m.pixel_width) for m in self.monitores}
                self.assertIn(int(verificado["monitor"]["width"]), anchos)

    def test_un_monitor_que_no_existe_hace_fallar_el_objetivo_sin_tocar_el_estado(self):
        objetivo, resultado = self._ejecutar(len(self.monitores) + 5)

        self.assertEqual(resultado.status, TaskStatus.FAILED)
        self.assertEqual(objetivo.metadata["status"], "failed")
        self.assertNotIn("monitor_verified", resultado.new_state)
        self.assertIn("no encontrado", resultado.error_message)


if __name__ == "__main__":
    unittest.main()
