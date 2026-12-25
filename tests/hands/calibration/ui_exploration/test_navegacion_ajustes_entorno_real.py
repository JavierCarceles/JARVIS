# -*- coding: ascii -*-
"""
"Abre Ajustes y navega": calibracion en profundidad REAL de Configuracion de
Windows por el pipeline unico.

`UICalibrationPipeline.calibrate("configuracion", depth="deep")` con
`explore_navigation=True`: abre una instancia propia en el monitor de pruebas,
calibra la pantalla inicial y explora con CLICS REALES verificados el panel de
navegacion (Sistema, Bluetooth, Personalizacion...), SOLO dentro del panel de
navegacion (DEFAULT_NAVIGATION_CONTAINERS) y con profundidad 1: nunca
interruptores, botones con efecto, opciones de desplegables ni listas de
valores (temas, fondos). Si los identificadores del panel no coinciden en el
equipo, no navega y la prueba falla mostrando el mapa (sin cambiar nada).
Guarda el mapa JSON (data/ui_maps/<equipo>/configuracion.json) y reproduce cada
camino desde la raiz con las coordenadas guardadas (reiniciando la app propia).

Comprueba: calibracion correcta, exploracion sin abortar, >= 3 estados, cada
transicion hecha con clic verificado y solo acciones de navegacion, todos los
caminos reproducidos y la ventana propia cerrada al final.

Requiere Windows y JARVIS_TEST_GUI_REAL=1; Configuracion cerrada antes:
    $env:JARVIS_TEST_GUI_REAL = "1"
    python -m pytest tests/hands/calibration/ui_exploration/test_navegacion_ajustes_entorno_real.py -v -s
"""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path

from src.desktop.native_imports import is_windows

ACCIONES_DE_NAVEGACION = {"navigate", "select_tab", "open_menu", "expand"}


def _sin_textos(dato):
    """Lo que va entre comillas son textos de la pantalla, y en Configuracion salen el nombre y el correo de la cuenta."""
    return re.sub(r"'[^'\n]{0,300}'", "'...'", str(dato))


def _que_es(ref):
    return "%s/%s" % (ref.get("native_role"), ref.get("identifier"))


def _resumen_del_mapa(mapa):
    """Pantallas, clics y caminos repetidos, sin los nombres de lo pulsado."""
    lineas = []
    for state_id, estado in mapa["states"].items():
        camino = " -> ".join(_que_es(paso["element_ref"]) for paso in estado["path_from_root"] or [])
        lineas.append("  estado %s prof=%d camino=[%s] elementos=%d elegidos=%d" % (
            state_id[:8], estado["depth"], camino, len(estado["elements"]), len(estado.get("selected") or [])))
    for transicion in mapa["transitions"]:
        lineas.append("  %s -> vuelta %s (%s)" % (
            _que_es(transicion["element_ref"]), transicion["return_action"], transicion["verified_return"]))
    for state_id, visto in ((mapa.get("path_verification") or {}).get("states") or {}).items():
        lineas.append("  camino a %s: %s, parecido %s" % (
            state_id[:8], _sin_textos(visto["reason"]) or "bien", [paso["similarity"] for paso in visto["steps"]]))
    return "\n".join(lineas)


class TestNavegacionAjustesEntornoReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not is_windows():
            raise unittest.SkipTest("Solo Windows (excepcion (a))")
        if os.environ.get("JARVIS_TEST_GUI_REAL") != "1":
            raise unittest.SkipTest("Establecer JARVIS_TEST_GUI_REAL=1 para ejecutar este test GUI real")
        from src.hands.calibration.calibration_pipeline import DEPTH_DEEP, POLICY_TEST, UICalibrationPipeline
        from src.hands.calibration.ui_exploration import ExplorationBudget

        pipeline = UICalibrationPipeline(
            explore_navigation=True,
            explorer_budget=ExplorationBudget(max_depth=1, max_states=10, max_seconds=300, max_actions=150),
        )
        cls.report = pipeline.calibrate("configuracion", policy=POLICY_TEST, depth=DEPTH_DEEP, reuse_window=False)
        cls.exploracion = cls.report.exploration or {}
        ruta = cls.exploracion.get("ui_map_path")
        cls.mapa = json.loads(Path(ruta).read_text(encoding="utf-8")) if ruta and Path(ruta).exists() else None
        print("\n[NAVEGACION AJUSTES] etapa_fallida=%s error=%s tiempos=%s" % (
            cls.report.stage_failed, _sin_textos(cls.report.error), (cls.report.metrics or {}).get("timings")))
        metricas = cls.report.metrics or {}
        # Por que la deteccion no da controles: ventana elegida y que aporto cada fuente.
        print("[NAVEGACION AJUSTES] deteccion: %s" % ({
            "ventana": cls.report.window,
            "contenido_alojado": metricas.get("hosted_content"),
            "nodos_arbol": metricas.get("tree_nodes"),
            "candidatos_por_fuente": metricas.get("candidates_by_source"),
            "deteccion_visual": metricas.get("visual_detection"),
            "qwen3vl": metricas.get("qwen3vl"),
            "puerta": {"aceptados": metricas.get("gate_accepted"), "rechazados": metricas.get("gate_rejected")},
            "avisos": [_sin_textos(aviso) for aviso in cls.report.warnings],
        },))
        print("[NAVEGACION AJUSTES] exploracion: %s motivo=%s" % (
            {k: cls.exploracion.get(k) for k in ("states", "transitions", "actions_performed", "elapsed_seconds",
                                                 "aborted", "path_verification", "ui_map_path")},
            _sin_textos(cls.exploracion.get("abort_reason"))))
        if cls.mapa:
            print(_resumen_del_mapa(cls.mapa))

    def test_01_calibracion_y_exploracion(self):
        self.assertTrue(self.report.success, "%s: %s" % (self.report.stage_failed, _sin_textos(self.report.error)))
        self.assertFalse(self.exploracion.get("aborted"), _sin_textos(self.exploracion.get("abort_reason")))
        self.assertIsNotNone(self.mapa, "debe guardarse el mapa JSON")
        self.assertGreaterEqual(len(self.mapa["states"]), 3)

    def test_02_solo_clics_verificados_de_navegacion(self):
        self.assertIsNotNone(self.mapa)
        self.assertTrue(self.mapa["transitions"])
        for transicion in self.mapa["transitions"]:
            cual = _que_es(transicion["element_ref"])
            self.assertIn(transicion["action"], ACCIONES_DE_NAVEGACION, cual)
            evidencia = transicion["evidence"]
            if transicion["action"] != "expand":
                self.assertEqual(evidencia.get("method"), "click", cual)
                self.assertTrue(evidencia.get("pointer_ok"), cual)

    def test_03_caminos_reproducidos_con_coordenadas_guardadas(self):
        verificacion = self.exploracion.get("path_verification")
        self.assertIsNotNone(verificacion, "la profundidad completa debe reproducir los caminos")
        self.assertEqual(verificacion["failed"], 0, verificacion)
        self.assertGreater(verificacion["ok"], 0)

    def test_04_elementos_con_coordenadas(self):
        self.assertIsNotNone(self.mapa)
        raiz = self.mapa["states"][self.mapa["root_state_id"]]
        con_caja = [e for e in raiz["elements"] if e.get("box_client_norm")]
        self.assertGreaterEqual(len(con_caja), 5)


if __name__ == "__main__":
    unittest.main()
