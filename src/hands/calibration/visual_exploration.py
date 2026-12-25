# -*- coding: ascii -*-
"""
Exploracion visual de aplicaciones sin arbol de accesibilidad util (3.8.6.16.3).

Juegos, lienzos y programas con controles dibujados no dicen que botones tienen.
``VisualTreeAdapter`` envuelve al adaptador de escritorio y, donde se le pide el
arbol de accesibilidad, da uno hecho con los controles VISTOS en la captura
(Qwen3-VL, OmniParser y PaddleOCR fusionados). Asi ``DeepUIExplorer`` y
``UINavigator`` valen tal cual: la misma politica de seguridad sobre la etiqueta
leida, el mismo clic verificado y la misma vuelta comprobada.

El estado de la interfaz se reconoce por la imagen, no por lo que diga el modelo,
que puede nombrar lo mismo de dos formas: dos capturas son el mismo estado si no
cambia ninguna zona, sin contar las animaciones ni el resalte del boton que esta
bajo el puntero. Una accion solo tiene efecto si se ve un cambio en la captura;
``last_change`` dice donde y que controles aparecen y desaparecen.

shortcut: los estados visuales solo se reconocen dentro de la misma sesion;
guardar una huella de imagen en el mapa cuando el Planner los tenga que reutilizar.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from src.core.log import get_logger
from src.desktop.accessibility_model import AccessibilityNode, AccessibilityTree
from src.desktop.platform_contract import CaptureResult, PlatformResult, Rect

logger = get_logger(__name__)

# Lado (pixeles) de las zonas en que se divide la captura para compararla.
TILE_PIXELS = 24
# Diferencia media (0..1) a partir de la cual una zona ha cambiado, y cuantas
# zonas hacen un cambio: el cursor de texto que parpadea no llega.
TILE_THRESHOLD = 0.08
MIN_CHANGED_TILES = 2
# Lado mayor (pixeles) al que se comparan las capturas: en 4K sobra mirar uno de
# cada dos pixeles.
COMPARE_SIDE = 1600
# Espera a que termine una transicion antes de dar una vista por nueva.
SETTLE_READS = 5
SETTLE_SECONDS = 0.2

# Tipos que se pueden pulsar. Una casilla o un interruptor cambian un valor, y de
# un "element" (region detectada sin saber que es) no se sabe que haria.
CLICKABLE_TYPES = frozenset({"button", "link", "menu"})
# Nombres que ponen los detectores cuando no han leido ninguna etiqueta.
GENERIC_NAMES = frozenset({"element", "icon", "icono", "button", "boton", "image", "imagen", "unknown"})

Box = Tuple[int, int, int, int]


@dataclass
class VisualControl:
    """Control visto en una captura: etiqueta leida y caja en pixeles de la captura."""

    name: str
    bbox: Box
    control_type: str = "button"


@dataclass
class _View:
    """Vista ya conocida de la interfaz."""

    index: int
    frame: np.ndarray
    controls: List[VisualControl]
    # Zonas que cambian solas (animaciones) y boton resaltado al capturarla.
    animated: np.ndarray
    hover: Optional[Box] = None


# ============================================================================
# COMPARACION DE CAPTURAS
# ============================================================================


def changed_tiles(before: np.ndarray, after: np.ndarray) -> np.ndarray:
    """Matriz booleana con las zonas de ``TILE_PIXELS`` que difieren.

    Con tamanos distintos no son comparables: todo cuenta como cambio.
    """
    if before.shape != after.shape:
        return np.ones((1, 1), dtype=bool)
    step = min(4, max(1, max(before.shape[:2]) // COMPARE_SIDE))
    difference = np.abs(before[::step, ::step].astype(np.int16) - after[::step, ::step].astype(np.int16))
    if difference.ndim == 3:
        difference = difference[:, :, :3].mean(axis=2)
    rows = np.arange(0, difference.shape[0], TILE_PIXELS // step)
    columns = np.arange(0, difference.shape[1], TILE_PIXELS // step)
    totals = np.add.reduceat(np.add.reduceat(difference, rows, axis=0), columns, axis=1)
    heights = np.diff(np.append(rows, difference.shape[0]))
    widths = np.diff(np.append(columns, difference.shape[1]))
    return totals / np.outer(heights, widths) / 255.0 > TILE_THRESHOLD


def _without_box(tiles: np.ndarray, box: Optional[Box]) -> np.ndarray:
    """Quita de ``tiles`` las zonas que toca ``box`` y las que la rodean."""
    if box is None:
        return tiles
    left, top, right, bottom = (int(value) // TILE_PIXELS for value in box)
    result = tiles.copy()
    result[max(0, top - 1):bottom + 2, max(0, left - 1):right + 2] = False
    return result


def changed_box(tiles: np.ndarray) -> Optional[Box]:
    """Caja en pixeles que encierra las zonas cambiadas."""
    rows, columns = np.nonzero(tiles)
    if rows.size == 0:
        return None
    return (
        int(columns.min()) * TILE_PIXELS, int(rows.min()) * TILE_PIXELS,
        (int(columns.max()) + 1) * TILE_PIXELS, (int(rows.max()) + 1) * TILE_PIXELS,
    )


# ============================================================================
# ADAPTADOR
# ============================================================================


class VisualTreeAdapter:
    """Adaptador de escritorio cuyo arbol son los controles vistos en la captura.

    Argumentos:
        adapter: adaptador real; todo lo demas (ventanas, puntero, teclado) es suyo.
        detect: funcion que da los ``VisualControl`` de una ``CaptureResult``. Es
            lenta (modelos de vision): solo se llama con cada vista nueva.
        sleeper: espera entre capturas (inyectable en los tests).
    """

    def __init__(
        self,
        adapter: Any,
        detect: Callable[[CaptureResult], Sequence[VisualControl]],
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._adapter = adapter
        self._detect = detect
        self._sleep = sleeper
        self._views: List[_View] = []
        self._current: Dict[int, _View] = {}  # por ventana
        # Ultimo cambio de vista: caja en el escritorio y controles que cambian.
        self.last_change: Optional[Dict[str, Any]] = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    def get_accessibility_tree(
        self, window_id: int, pid: Optional[int] = None, **_limits: Any
    ) -> PlatformResult[AccessibilityTree]:
        captured = self._adapter.capture_window(int(window_id))
        if not captured.ok or captured.value is None or captured.value.image is None:
            return PlatformResult(False, None, captured.error, dict(captured.details))
        capture = captured.value
        view = self._recognise(capture)
        if view is None:
            capture, animated = self._settle(int(window_id), capture)
            view = self._recognise(capture) or self._learn(capture, animated)
        before = self._current.get(int(window_id))
        if view is not before:
            self._note_change(before, view, capture)
            self._current[int(window_id)] = view
        return PlatformResult.success(self._tree(view, capture, int(window_id), pid))

    # ------------------------------------------------------------------ vistas

    def _recognise(self, capture: CaptureResult) -> Optional[_View]:
        return next((view for view in self._views if not self._differs(view, capture)), None)

    def _differs(self, view: _View, capture: CaptureResult) -> bool:
        tiles = changed_tiles(view.frame, capture.image)
        if tiles.shape != view.animated.shape:
            return True
        tiles = _without_box(tiles & ~view.animated, view.hover)
        tiles = _without_box(tiles, self._hovered(view.controls, capture))
        return int(tiles.sum()) >= MIN_CHANGED_TILES

    def _settle(self, window_id: int, capture: CaptureResult) -> Tuple[CaptureResult, np.ndarray]:
        """Espera a que la captura deje de cambiar; lo que no para es animacion."""
        moving = np.zeros_like(changed_tiles(capture.image, capture.image))
        for _ in range(SETTLE_READS):
            self._sleep(SETTLE_SECONDS)
            result = self._adapter.capture_window(window_id)
            if not result.ok or result.value is None or result.value.image is None:
                break
            tiles = changed_tiles(capture.image, result.value.image)
            capture = result.value
            if not tiles.any():
                return capture, np.zeros_like(tiles)
            moving = tiles
        return capture, moving

    def _learn(self, capture: CaptureResult, animated: np.ndarray) -> _View:
        controls = [
            control for control in self._detect(capture)
            if str(control.name or "").strip().casefold() not in GENERIC_NAMES | {""}
        ]
        view = _View(len(self._views), capture.image, controls, animated, self._hovered(controls, capture))
        self._views.append(view)
        logger.info("[EXPLORACION-VISUAL] vista %d: %d controles", view.index, len(controls))
        return view

    def _hovered(self, controls: Sequence[VisualControl], capture: CaptureResult) -> Optional[Box]:
        """Caja del control que esta bajo el puntero (puede verse resaltado)."""
        pointer = self._adapter.get_pointer_position()
        if not pointer.ok or pointer.value is None:
            return None
        x = (pointer.value.x - capture.region.left) * capture.pixels_per_unit_x
        y = (pointer.value.y - capture.region.top) * capture.pixels_per_unit_y
        return next(
            (c.bbox for c in controls if c.bbox[0] <= x < c.bbox[2] and c.bbox[1] <= y < c.bbox[3]), None)

    # --------------------------------------------------------- arbol y cambios

    @staticmethod
    def _to_desktop(box: Box, capture: CaptureResult) -> Rect:
        return Rect(
            capture.region.left + box[0] / capture.pixels_per_unit_x,
            capture.region.top + box[1] / capture.pixels_per_unit_y,
            capture.region.left + box[2] / capture.pixels_per_unit_x,
            capture.region.top + box[3] / capture.pixels_per_unit_y,
        )

    def _tree(self, view: _View, capture: CaptureResult, window_id: int, pid: Optional[int]) -> AccessibilityTree:
        common: Dict[str, Any] = {
            "enabled": True, "visible": True, "window_id": window_id, "pid": pid, "source": "visual",
            "framework": "visual", "coordinate_space": str(capture.coordinate_space),
        }
        root_id = "visual:%d" % view.index
        # El identificador de la raiz distingue dos vistas con las mismas etiquetas.
        nodes = [AccessibilityNode(
            node_id=root_id, control_type="window", native_role="Window", identifier="vista-%d" % view.index,
            bbox=capture.region, **common,
        )]
        nodes.extend(
            AccessibilityNode(
                node_id="%s.%d" % (root_id, position), control_type=control.control_type, native_role="Custom",
                name=control.name, bbox=self._to_desktop(control.bbox, capture),
                actions=["invoke"] if control.control_type in CLICKABLE_TYPES else [],
                parent_id=root_id, depth=1, **common,
            )
            for position, control in enumerate(view.controls)
        )
        return AccessibilityTree(
            window_id=window_id, pid=pid, source="visual", nodes=nodes, root_id=root_id,
            coordinate_space=str(capture.coordinate_space),
        )

    def _note_change(self, before: Optional[_View], after: _View, capture: CaptureResult) -> None:
        """Anota que ha cambiado; sin vista anterior, la ventana entera es nueva."""
        old = {control.name for control in before.controls} if before is not None else set()
        new = {control.name for control in after.controls}
        box = capture.region
        if before is not None and before.frame.shape == after.frame.shape:
            pixels = changed_box(changed_tiles(before.frame, after.frame))
            box = self._to_desktop(pixels, capture) if pixels is not None else capture.region
        self.last_change = {
            "box": list(box.to_tuple()),
            "appeared": sorted(new - old),
            "disappeared": sorted(old - new),
        }


__all__ = [
    "VisualControl",
    "VisualTreeAdapter",
    "changed_box",
    "changed_tiles",
]
