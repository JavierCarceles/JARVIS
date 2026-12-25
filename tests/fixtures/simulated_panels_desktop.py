# -*- coding: ascii -*-
"""
Escritorio simulado con una aplicacion de botones (solo para tests unitarios).

Cada boton inocuo abre algo que se cierra de una forma distinta:

- "Detalles" y el enlace "Novedades": un panel que se cierra con Escape.
- "Ayuda": otra ventana de la misma aplicacion.
- "Perfil": una pagina con boton "Atras".
- "Vista avanzada": una pagina sin vuelta (solo reiniciando la aplicacion).

El resto de controles tiene efecto o cambia un valor, y la exploracion no debe
tocarlos nunca. ``events`` es la verdad independiente: cualquier pulsacion sobre
ellos queda como ``{"tipo": "efecto", ...}``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.desktop.accessibility_model import AccessibilityNode, AccessibilityTree
from src.desktop.platform_contract import PlatformResult, Rect, WindowInfo
from tests.fixtures.simulated_chat_desktop import SimulatedChatDesktop

INOCUOS = ("Detalles", "Novedades", "Ayuda", "Perfil", "Vista avanzada")

CAJA_AYUDA = (300.0, 300.0, 700.0, 500.0)


def _control(cid: str, rol: str, nombre: str, acciones: Any, caja: Any) -> Dict[str, Any]:
    return {"id": cid, "role": rol, "name": nombre, "actions": list(acciones), "box": caja, "parent": "root"}


class SimulatedPanelsDesktop(SimulatedChatDesktop):
    def _reset_state(self) -> None:
        super()._reset_state()
        self.pagina = "inicio"
        self.panel: Optional[str] = None
        self.ayuda_abierta = False

    # ------------------------------------------------------------ interfaz

    def _controls(self) -> List[Dict[str, Any]]:
        if self.pagina == "perfil":
            return [
                _control("btn_atras", "Button", "Atras", ["invoke"], (20, 20, 140, 60)),
                _control("txt_perfil", "Text", "Pagina de perfil", [], (200, 20, 600, 60)),
            ]
        if self.pagina == "avanzada":
            return [_control("txt_avanzada", "Text", "Todo a la vista", [], (200, 20, 600, 60))]
        controles = [
            _control("btn_detalles", "Button", "Detalles", ["invoke"], (20, 20, 140, 60)),
            _control("btn_perfil", "Button", "Perfil", ["invoke"], (20, 80, 140, 120)),
            _control("btn_ayuda", "Button", "Ayuda", ["invoke"], (20, 140, 140, 180)),
            _control("btn_vista", "Button", "Vista avanzada", ["invoke"], (20, 200, 140, 240)),
            _control("lnk_novedades", "Hyperlink", "Novedades", ["invoke", "set_value"], (20, 260, 140, 300)),
            _control("btn_unirse", "Button", "Unirse a la llamada", ["invoke"], (20, 320, 220, 360)),
            _control("btn_eliminar", "Button", "Eliminar cuenta", ["invoke"], (20, 380, 220, 420)),
            _control("SendButton", "Button", "", ["invoke"], (20, 440, 60, 480)),
            _control("btn_oscuro", "Button", "Modo oscuro", ["invoke", "toggle"], (20, 500, 220, 540)),
            _control("casilla", "CheckBox", "Avisarme", ["toggle"], (20, 560, 220, 600)),
            _control("volumen", "Slider", "Volumen", ["set_value"], (20, 620, 220, 640)),
            _control("campo", "Edit", "Buscar", ["set_value", "focus"], (20, 650, 220, 690)),
            _control("btn_flotante", "Button", "Flotante", ["invoke"], (1100, 20, 1200, 60)),
        ]
        if self.panel:
            controles.append(_control("txt_panel", "Text", "Panel de %s" % self.panel, [], (400, 20, 900, 60)))
        return controles

    def _activate(self, control: Dict[str, Any]) -> None:
        cid = control["id"]
        if cid == "btn_detalles":
            self.panel = "detalles"
        elif cid == "lnk_novedades":
            self.panel = "novedades"
        elif cid == "btn_ayuda":
            self.ayuda_abierta = True
        elif cid == "btn_perfil":
            self.pagina = "perfil"
        elif cid == "btn_atras":
            self.pagina = "inicio"
        elif cid == "btn_vista":
            self.pagina = "avanzada"
        else:
            self.events.append({"tipo": "efecto", "control": cid})

    def press_keys(self, keys: Any) -> PlatformResult:
        if list(keys) == ["escape"]:
            self.panel = None
        return PlatformResult.success(None)

    # ------------------------------------------------------- segunda ventana

    @property
    def ayuda_id(self) -> int:
        return self.window_id + 500

    def _ventana_ayuda(self) -> WindowInfo:
        caja = Rect(*CAJA_AYUDA)
        return WindowInfo(window_id=self.ayuda_id, pid=self.pid, title="Ayuda", bounds=caja, client_bounds=caja,
                          frame_bounds=caja, is_visible=True, is_foreground=True)

    def _es_ayuda(self, window_id: int) -> bool:
        return self.ayuda_abierta and int(window_id) == self.ayuda_id

    def list_windows(self, pid: Any = None, visible_only: bool = True, app_identity: Any = None) -> PlatformResult:
        ventanas = [self._window()] + ([self._ventana_ayuda()] if self.ayuda_abierta else [])
        return PlatformResult.success(ventanas)

    def get_window(self, window_id: int) -> PlatformResult:
        if self._es_ayuda(window_id):
            return PlatformResult.success(self._ventana_ayuda())
        return super().get_window(window_id)

    def get_foreground_window(self) -> PlatformResult:
        return PlatformResult.success(self._ventana_ayuda() if self.ayuda_abierta else self._window())

    def get_accessibility_tree(self, window_id: int, pid: Any = None) -> PlatformResult:
        if not self._es_ayuda(window_id):
            return super().get_accessibility_tree(window_id, pid)
        caja = Rect(*CAJA_AYUDA)
        nodo = AccessibilityNode(node_id="ayuda", control_type="window", native_role="Window", name="Ayuda",
                                 bbox=caja, enabled=True, visible=True, window_id=self.ayuda_id, pid=self.pid,
                                 source="uia")
        return PlatformResult.success(AccessibilityTree(window_id=self.ayuda_id, pid=self.pid, source="uia",
                                                        nodes=[nodo], root_id="ayuda"))

    def close_window(self, window_id: int) -> PlatformResult:
        if self._es_ayuda(window_id):
            self.ayuda_abierta = False
        return PlatformResult.success(None)
