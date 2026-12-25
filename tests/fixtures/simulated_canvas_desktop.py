# -*- coding: ascii -*-
"""
La aplicacion de botones, pero dibujada en un lienzo sin accesibilidad (tests).

El arbol solo tiene la ventana. Lo que hay se ve en ``capture_window``: cada
control es un rectangulo de su color y el que esta bajo el puntero sale resaltado,
como en una aplicacion real. ``ver`` hace de los detectores de vision.
"""

from __future__ import annotations

import zlib
from typing import Any, Dict, List

import numpy as np

from src.desktop.platform_contract import CaptureResult, PlatformResult, Rect
from src.hands.calibration.visual_exploration import VisualControl
from tests.fixtures.simulated_chat_desktop import CLIENT
from tests.fixtures.simulated_panels_desktop import SimulatedPanelsDesktop

TIPOS = {"Button": "button", "Hyperlink": "link", "CheckBox": "checkbox", "Edit": "input"}


class SimulatedCanvasDesktop(SimulatedPanelsDesktop):
    def __init__(self, animado: bool = False) -> None:
        super().__init__()
        self.animado = animado
        self.capturas = 0
        self.detecciones = 0

    def _activate(self, control: Dict[str, Any]) -> None:
        if control["id"] != "btn_adorno":
            super()._activate(control)

    def _controls(self) -> List[Dict[str, Any]]:
        controles = super()._controls()
        if self.pagina == "inicio":
            controles.append({"id": "btn_adorno", "role": "Button", "name": "Adorno", "actions": ["invoke"],
                              "box": (700, 600, 820, 640), "parent": "root"})
        return controles

    def get_accessibility_tree(self, window_id: int, pid: Any = None) -> PlatformResult:
        resultado = super().get_accessibility_tree(window_id, pid)
        if resultado.ok:
            del resultado.value.nodes[1:]
        return resultado

    def element_at_point(self, x: float, y: float) -> PlatformResult:
        return PlatformResult.success(None)

    def capture_window(self, window_id: int) -> PlatformResult:
        ayuda = self._es_ayuda(window_id)
        caja = self._ventana_ayuda().bounds if ayuda else self._window().bounds
        imagen = np.full((int(caja.height), int(caja.width), 3), 235, dtype=np.uint8)
        self.capturas += 1
        if not ayuda:
            for control in self._controls():
                self._dibujar(imagen, control)
            if self.animado:
                imagen[650:700, 900:1000] = 255 * (self.capturas % 2)
        return PlatformResult.success(CaptureResult(
            region=caja, pixel_width=imagen.shape[1], pixel_height=imagen.shape[0], backend="simulado",
            image=imagen, channels="RGB", window_id=window_id,
        ))

    def _dibujar(self, imagen: np.ndarray, control: Dict[str, Any]) -> None:
        izquierda, arriba, derecha, abajo = control["box"]
        color = zlib.crc32(control["name"].encode("ascii")) % 120
        bajo_el_puntero = Rect(izquierda, arriba, derecha, abajo).contains_point(
            self.pointer[0] - CLIENT[0], self.pointer[1] - CLIENT[1])
        imagen[arriba:abajo, izquierda:derecha] = color + (60 if bajo_el_puntero else 0)

    def ver(self, captura: CaptureResult) -> List[VisualControl]:
        self.detecciones += 1
        if self._es_ayuda(captura.window_id or 0):
            return []
        return [
            VisualControl(c["name"], c["box"], "checkbox" if "toggle" in c["actions"] else TIPOS[c["role"]])
            for c in self._controls() if c["role"] in TIPOS and c["box"][2] <= captura.pixel_width
        ]
