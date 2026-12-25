# -*- coding: ascii -*-
"""
Que puede hacer JARVIS de verdad en este equipo, capacidad a capacidad (22.9.7).

Usa el adaptador de produccion de este sistema contra el escritorio real y compara lo
que declara con lo que consigue. Solo mira: no mueve el raton, no escribe, no abre ni
cierra nada, y la captura no se guarda. Vale en Windows y en macOS; alli, un permiso
sin conceder sale como fallo con lo que hay que hacer.

    JARVIS_TEST_DESPLIEGUE_REAL=1
    python -m pytest tests/deployment/test_application_platform_adapters_entorno_real.py -v -s
"""

from __future__ import annotations

import sys
import unittest
from typing import Any, List

from src.desktop.platform_contract import Capability, CapabilityStatus, Rect, get_desktop_platform
from src.hands.apps.platform_launch import get_launch_adapter
from tests.helpers.despliegue_real import exigir_despliegue_real

LADO = 64.0


class TestEscritorioReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        exigir_despliegue_real()
        cls.escritorio = get_desktop_platform()

    def _valor(self, resultado: Any, que: str) -> Any:
        """El valor de una operacion; si falla, su motivo y sus instrucciones."""
        self.assertTrue(resultado.ok, "%s: %s" % (que, resultado.error.to_dict() if resultado.error else "sin motivo"))
        return resultado.value

    def _ventanas(self) -> List[Any]:
        ventanas = self._valor(self.escritorio.list_windows(visible_only=True), "listar ventanas")
        self.assertTrue(ventanas, "no hay ninguna ventana visible; abre alguna y repite")
        return ventanas

    def test_nada_de_lo_declarado_falta_ni_esta_sin_permiso(self) -> None:
        informes = {**self.escritorio.capabilities(), **get_launch_adapter().capabilities()}
        faltan = []
        for capacidad, informe in sorted(informes.items(), key=lambda par: par[0].value):
            print("%-20s %-14s %s %s" % (capacidad.value, informe.status.value, informe.detail, informe.instructions))
            # NO_VERIFICADO no es un fallo: el lanzador de macOS lo declara asi hasta que se pruebe en un Mac.
            # El microfono no hace falta para manejar programas: se mira aparte, en la prueba de voz.
            if (informe.status in (CapabilityStatus.SIN_PERMISO, CapabilityStatus.NO_SOPORTADO)
                    and capacidad is not Capability.AUDIO_INPUT):
                faltan.append("%s: %s. %s" % (capacidad.value, informe.status.value, informe.instructions))
        self.assertEqual(faltan, [])

    def test_permisos(self) -> None:
        permisos = self.escritorio.check_permissions()
        for permiso in permisos:
            print("%-20s %-14s %s" % (permiso.kind.value, permiso.status.value, permiso.detail))
        if sys.platform == "darwin":
            self.assertTrue(permisos, "macOS siempre tiene permisos que mirar")

    def test_monitores(self) -> None:
        monitores = self._valor(self.escritorio.enumerate_displays(), "enumerar monitores")
        for m in monitores:
            print("%s: %s escala %.2f principal=%s" % (m.display_id, m.bounds.to_int_tuple(), m.scale_factor, m.is_primary))
            self.assertTrue(m.bounds.is_valid() and m.scale_factor > 0)
            self.assertTrue(m.bounds.contains_rect(m.work_area))
        self.assertEqual(sum(1 for m in monitores if m.is_primary), 1)

    def test_ventanas_y_sus_procesos(self) -> None:
        ventanas = self._ventanas()
        print("%d ventanas visibles" % len(ventanas))
        for ventana in ventanas:
            self.assertTrue(ventana.window_id and self.escritorio.process_exists(ventana.pid), ventana.app_identity)
        una = self._valor(self.escritorio.get_window(ventanas[0].window_id), "leer una ventana")
        self.assertEqual(una.pid, ventanas[0].pid)

    def test_ventana_en_primer_plano_y_sus_controles(self) -> None:
        delante = self._valor(self.escritorio.get_foreground_window(), "ventana en primer plano")
        self.assertIsNotNone(delante, "no hay ninguna ventana delante; pulsa sobre una y repite")
        print("delante: %s" % delante.app_identity)
        self._valor(self.escritorio.get_accessibility_tree(delante.window_id, pid=delante.pid), "leer los controles")

    def test_captura(self) -> None:
        principal = next(m for m in self.escritorio.enumerate_displays().value or [] if m.is_primary)
        izquierda, arriba = principal.bounds.left, principal.bounds.top
        captura = self._valor(
            self.escritorio.capture_region(Rect(izquierda, arriba, izquierda + LADO, arriba + LADO)), "capturar")
        print("%s: %dx%d pixeles" % (captura.backend, captura.pixel_width, captura.pixel_height))
        self.assertAlmostEqual(captura.pixel_width, LADO * captura.pixels_per_unit_x, delta=2)
        self.assertAlmostEqual(captura.pixel_height, LADO * captura.pixels_per_unit_y, delta=2)

    def test_el_puntero_esta_en_algun_monitor(self) -> None:
        puntero = self._valor(self.escritorio.get_pointer_position(), "leer el puntero")
        monitores = self.escritorio.enumerate_displays().value or []
        self.assertTrue(any(m.bounds.contains_point(puntero.x, puntero.y) for m in monitores), puntero.to_dict())


if __name__ == "__main__":
    unittest.main()
