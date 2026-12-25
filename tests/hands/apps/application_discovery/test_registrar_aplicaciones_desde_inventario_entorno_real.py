# -*- coding: utf-8 -*-
"""
Registrar como candidatos los ejecutables del inventario de este equipo.

Los ``.exe`` se leen de la SQLite real (``data/system_inventory.sqlite3``), abierta
en solo lectura, y se registran con ``ApplicationDiscovery.registrar_candidatos()``
en una base temporal. Antes se registraban en la real: cada pasada dejaba 200 filas
repetidas en la base con la que JARVIS busca los programas.

No abre aplicaciones, no crea ``entities.json`` ni toca el inventario.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.hands.apps.application_discovery import ApplicationDiscovery, DiscoveredCandidate
from src.hands.inventory.system_inventory import generate_machine_id
from src.hands.inventory.system_inventory_storage import SystemInventoryStorage

ROOT = Path(__file__).resolve().parents[4]
BASE_REAL = ROOT / "data" / "system_inventory.sqlite3"


class TestRegistrarAplicacionesDesdeInventarioEntornoReal(unittest.TestCase):
    """Del inventario real a ``application_candidates``, sin escribir en el."""

    def setUp(self):
        if not BASE_REAL.exists():
            self.skipTest("este equipo todavia no tiene inventario")
        self.machine_id = generate_machine_id()
        self.real = sqlite3.connect(BASE_REAL.as_uri() + "?mode=ro", uri=True)
        self.addCleanup(self.real.close)
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.temporal = SystemInventoryStorage(Path(carpeta.name) / "inventario.sqlite3")
        self.temporal.initialize()
        self.addCleanup(self.temporal.close)

    def _candidatos_reales(self) -> int:
        return self.real.execute(
            "SELECT COUNT(*) FROM application_candidates WHERE machine_id = ?", (self.machine_id,)).fetchone()[0]

    def _ejecutables(self, limite: int = 200) -> list:
        """(ruta, nombre, volumen) de ``.exe`` distintos del ultimo inventario de este equipo."""
        return self.real.execute(
            "SELECT absolute_path, MIN(name), MIN(volume) FROM file_entries "
            "WHERE machine_id = ? AND lower(extension) = '.exe' AND entry_type = 'file' AND excluded = 0 "
            "GROUP BY absolute_path LIMIT ?",
            (self.machine_id, limite)).fetchall()

    def test_los_ejecutables_del_inventario_quedan_registrados_y_el_real_no_cambia(self):
        ejecutables = self._ejecutables()
        if not ejecutables:
            self.skipTest("el inventario de este equipo no tiene ejecutables")
        antes = self._candidatos_reales()
        candidatos = [
            DiscoveredCandidate(
                candidate_id=f"cand-{numero}", name=nombre, absolute_path=ruta, launch_type="ejecutable", confianza=0.8,
                version=None, producto=None, evidencia=["origen=file_entries_sqlite"], fuente="filesystem_scan",
                ultima_comprobacion="2026-12-25T00:00:00+00:00",
            )
            for numero, (ruta, nombre, _volumen) in enumerate(ejecutables)
        ]

        insertados = ApplicationDiscovery(storage=self.temporal, machine_id=self.machine_id).registrar_candidatos(
            candidatos=candidatos, volume=ejecutables[0][2])

        registrados = self.temporal.buscar_candidatos_registrados(machine_id=self.machine_id, limite=1000)
        self.assertEqual(insertados, len(ejecutables))
        self.assertEqual({fila["absolute_path"] for fila in registrados}, {ruta for ruta, _nombre, _volumen in ejecutables})
        self.assertEqual(self._candidatos_reales(), antes)


if __name__ == "__main__":
    unittest.main()
