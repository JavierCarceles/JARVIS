# -*- coding: ascii -*-
"""
Escritorio de macOS simulado en la frontera nativa (solo para tests).

Sustituye a ``MacNativeBoundary`` por una maquina de estados en puntos Quartz:
un monitor Retina con barra de menus y Dock, y una aplicacion con una ventana y
su arbol AX. ``MacOSDesktopAdapter`` y todo lo que hay por encima son los de
produccion, asi que los tests valen igual en Windows y en macOS.

Reproduce lo que en un Mac real rompe una comprobacion solo geometrica: la
ventana del Dock ocupa el monitor entero en una capa superior, pero el raton
solo es suyo en la franja de abajo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.desktop.platform_macos import (
    AX_ERROR_ATTRIBUTE_UNSUPPORTED,
    AX_ERROR_SUCCESS,
    MacNativeBoundary,
)

ANCHO, ALTO = 1000.0, 700.0
BARRA_MENUS = 30.0
DOCK = 70.0
ESCALA = 2.0

PID_SISTEMA, PID_DOCK, PID_OTRA_APP, PID_APP = 100, 200, 300, 4242
VENTANA_BARRA, VENTANA_DOCK, VENTANA_APP = 1, 2, 1001

PANTALLA: Dict[str, Any] = {
    "index": 0,
    "display_id": 1,
    "frame": (0.0, 0.0, ANCHO, ALTO),
    # Cocoa: origen abajo a la izquierda.
    "visible_frame": (0.0, DOCK, ANCHO, ALTO - DOCK - BARRA_MENUS),
    "backing_scale": ESCALA,
    "name": "Pantalla simulada",
    "quartz_bounds": (0.0, 0.0, ANCHO, ALTO),
    "rotation": 0,
    "is_main": True,
    "is_builtin": True,
    "vendor": 1,
    "model": 2,
    "serial": 3,
    "mode_pixel_width": int(ANCHO * ESCALA),
    "mode_pixel_height": int(ALTO * ESCALA),
    "refresh_rate": 60.0,
    "size_mm": (300.0, 210.0),
}


@dataclass(eq=False)
class Elemento:
    """Elemento AX. ``box`` es (x, y, ancho, alto) relativo a la ventana.

    Como en AX, el texto de un ``AXStaticText`` va en ``valor``, no en ``title``.
    """

    role: str
    title: str = ""
    box: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    actions: Tuple[str, ...] = ()
    children: List["Elemento"] = field(default_factory=list)
    identifier: str = ""
    subrole: str = ""
    valor: str = ""
    pid: int = PID_APP
    al_pulsar: Optional[Callable[[], None]] = None
    parent: Optional["Elemento"] = None

    def __post_init__(self) -> None:
        for hijo in self.children:
            hijo.parent = self


def _contiene(caja: Tuple[float, float, float, float], x: float, y: float) -> bool:
    return caja[0] <= x < caja[0] + caja[2] and caja[1] <= y < caja[1] + caja[3]


class SimulatedMacDesktop(MacNativeBoundary):
    """Un monitor, la barra de menus, el Dock y una aplicacion con una ventana."""

    def __init__(
        self,
        ventana: Elemento,
        bounds: Tuple[float, float, float, float],
        nombre: str = "TextEdit",
        bundle_id: str = "com.apple.TextEdit",
        redimensionable: bool = True,
        accesibilidad: bool = True,
        grabacion: bool = False,
    ) -> None:
        super().__init__()
        self.ventana = ventana
        self.bounds = bounds
        self.nombre = nombre
        self.bundle_id = bundle_id
        self.redimensionable = redimensionable
        self.accesibilidad = accesibilidad
        self.grabacion = grabacion
        self.boton_cerrar = Elemento("AXButton", subrole="AXCloseButton", actions=("AXPress",))
        self.superposiciones: List[Dict[str, Any]] = []
        self.frente = PID_OTRA_APP
        self.puntero = (5.0, 5.0)
        self.clics: List[Tuple[float, float]] = []
        # Entrada de raton en orden: ("pulsar"|"soltar"|"arrastrar", x, y, boton).
        self.raton: List[Tuple[str, float, float, str]] = []
        self.eventos: List[str] = []
        self.cerrada = False

    # -------------------------------------------------- sistema y permisos

    def dependencies(self) -> Dict[str, Optional[str]]:
        return dict.fromkeys(("AppKit", "Quartz", "ApplicationServices", "AVFoundation", "mss"))

    def ax_is_trusted(self) -> bool:
        return self.accesibilidad

    def screen_capture_access(self) -> Optional[bool]:
        return self.grabacion

    def microphone_authorization(self) -> Optional[int]:
        return None

    def session_info(self) -> Optional[Dict[str, Any]]:
        return {"on_console": True, "screen_locked": False}

    def process_euid(self, pid: int) -> Optional[int]:
        return 501

    def own_euid(self) -> int:
        return 501

    # -------------------------------------------------- monitores y ventanas

    def screens(self) -> List[Dict[str, Any]]:
        return [dict(PANTALLA)]

    @staticmethod
    def _entrada(window_id: int, pid: int, propietario: str, bounds: Any, capa: int) -> Dict[str, Any]:
        return {
            "window_id": window_id, "pid": pid, "owner_name": propietario, "title": "",
            "bounds": tuple(bounds), "layer": capa, "alpha": 1.0, "onscreen": True, "sharing_state": 1,
        }

    def superponer(self, window_id: int, pid: int, bounds: Tuple[float, float, float, float]) -> None:
        """Ventana de otra aplicacion por encima (una notificacion, un panel flotante)."""
        self.superposiciones.append(self._entrada(window_id, pid, "Otra", bounds, 3))

    def window_list(self, mode: str = "on_screen", window_id: Optional[int] = None) -> List[Dict[str, Any]]:
        entradas = [
            self._entrada(VENTANA_BARRA, PID_SISTEMA, "Window Server", (0.0, 0.0, ANCHO, BARRA_MENUS), 24),
            self._entrada(VENTANA_DOCK, PID_DOCK, "Dock", (0.0, 0.0, ANCHO, ALTO), 20),
            *self.superposiciones,
        ]
        if not self.cerrada:
            entradas.append(self._entrada(VENTANA_APP, PID_APP, self.nombre, self.bounds, 0))
        if mode == "single":
            return [e for e in entradas if e["window_id"] == window_id]
        return entradas

    def running_application(self, pid: int) -> Optional[Dict[str, Any]]:
        propia = pid == PID_APP
        return {
            "pid": pid,
            "bundle_id": self.bundle_id if propia else "simulado.%d" % pid,
            "name": self.nombre if propia else "Simulada %d" % pid,
            "executable_name": self.nombre if propia else "",
            "hidden": False,
        }

    def frontmost_application(self) -> Optional[Dict[str, Any]]:
        return self.running_application(self.frente)

    def activate_application(self, pid: int) -> bool:
        self.frente = pid
        return True

    # -------------------------------------------------- accesibilidad

    def _marco(self, elemento: Elemento) -> Tuple[float, float, float, float]:
        if elemento is self.ventana:
            return self.bounds
        x, y, ancho, alto = elemento.box
        return (self.bounds[0] + x, self.bounds[1] + y, ancho, alto)

    def ax_application_windows(self, pid: int) -> List[Dict[str, Any]]:
        if pid != PID_APP or self.cerrada:
            return []
        x, y, ancho, alto = self.bounds
        return [{
            "handle": self.ventana, "position": (x, y), "size": (ancho, alto), "title": self.ventana.title,
            "minimized": False, "main": True, "focused": True, "fullscreen": False,
            "role": "AXWindow", "subrole": "AXStandardWindow",
        }]

    def ax_attributes(self, element: Any) -> Dict[str, Any]:
        x, y, ancho, alto = self._marco(element)
        return {
            "AXRole": element.role, "AXSubrole": element.subrole, "AXTitle": element.title,
            "AXIdentifier": element.identifier, "AXPosition": (x, y), "AXSize": (ancho, alto),
            "AXEnabled": True, "AXValue": element.valor, "_actions": list(element.actions),
            "_selected_settable": element.role == "AXRow",
        }

    def ax_children(self, element: Any) -> List[Any]:
        return list(element.children)

    def ax_parent(self, element: Any) -> Optional[Any]:
        return element.parent

    def ax_equal(self, a: Any, b: Any) -> bool:
        return a is b

    def ax_attribute_element(self, element: Any, attribute: str) -> Optional[Any]:
        if attribute == "AXCloseButton":
            return self.boton_cerrar
        if attribute == "AXWindow" and element.pid == PID_APP:
            return self.ventana
        return None

    def _mas_profundo(self, elemento: Elemento, x: float, y: float) -> Optional[Elemento]:
        if not _contiene(self._marco(elemento), x, y):
            return None
        for hijo in reversed(elemento.children):
            encontrado = self._mas_profundo(hijo, x, y)
            if encontrado is not None:
                return encontrado
        return elemento

    def ax_element_at_position(self, x: float, y: float) -> Optional[Any]:
        if y < BARRA_MENUS:
            return Elemento("AXMenuBar", pid=PID_SISTEMA)
        if y >= ALTO - DOCK:
            return Elemento("AXList", pid=PID_DOCK)
        for encima in self.superposiciones:
            if _contiene(encima["bounds"], x, y):
                return Elemento("AXWindow", pid=encima["pid"])
        return None if self.cerrada else self._mas_profundo(self.ventana, x, y)

    def ax_element_pid(self, element: Any) -> Optional[int]:
        return element.pid

    def ax_is_settable(self, element: Any, attribute: str) -> bool:
        return attribute != "AXSize" or self.redimensionable

    def ax_set_position(self, element: Any, x: float, y: float) -> int:
        self.bounds = (float(x), float(y), self.bounds[2], self.bounds[3])
        return AX_ERROR_SUCCESS

    def ax_set_size(self, element: Any, width: float, height: float) -> int:
        if not self.redimensionable:
            return AX_ERROR_ATTRIBUTE_UNSUPPORTED
        self.bounds = (self.bounds[0], self.bounds[1], float(width), float(height))
        return AX_ERROR_SUCCESS

    def ax_set_bool(self, element: Any, attribute: str, value: bool) -> int:
        return AX_ERROR_SUCCESS

    def ax_set_app_frontmost(self, pid: int) -> int:
        self.frente = pid
        return AX_ERROR_SUCCESS

    def ax_perform_action(self, element: Any, action: str) -> int:
        if element is self.boton_cerrar:
            self.cerrada = True
        elif element.al_pulsar is not None and action == "AXPress":
            element.al_pulsar()
        return AX_ERROR_SUCCESS

    # -------------------------------------------------- entrada y captura

    def pointer_location(self) -> Tuple[float, float]:
        return self.puntero

    def post_mouse_move(self, x: float, y: float) -> None:
        self.puntero = (float(x), float(y))

    def post_mouse_drag(self, x: float, y: float, button: str) -> None:
        self.raton.append(("arrastrar", float(x), float(y), button))
        self.puntero = (float(x), float(y))

    def post_mouse_button(self, x: float, y: float, button: str, down: bool, click_state: int) -> None:
        self.raton.append(("pulsar" if down else "soltar", float(x), float(y), button))
        if not down:
            return
        self.clics.append((x, y))
        elemento = self.ax_element_at_position(x, y)
        if elemento is not None and elemento.al_pulsar is not None:
            elemento.al_pulsar()

    def post_key(self, keycode: int, down: bool, flags: int) -> None:
        """Las teclas no tienen efecto en este escritorio."""

    def capture_image(self, rect: Any, window_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        if not self.grabacion:
            return None
        _, _, ancho, alto = self.bounds if window_id is not None else rect
        columnas, filas = int(ancho * ESCALA), int(alto * ESCALA)
        return {
            "width": columnas, "height": filas, "bytes_per_row": columnas * 4,
            "data": bytes(columnas * filas * 4), "channels": "BGRA", "backend": "cgwindowlist",
        }

    def capture_with_mss(self, rect: Any) -> Optional[Dict[str, Any]]:
        return None


def textedit(**opciones: Any) -> SimulatedMacDesktop:
    """TextEdit con su barra de formato, en una ventana pequena."""
    ventana = Elemento("AXWindow", "Sin titulo", children=[
        Elemento("AXCheckBox", "Negrita", (100.0, 40.0, 40.0, 24.0), ("AXPress",)),
        Elemento("AXCheckBox", "Cursiva", (200.0, 40.0, 40.0, 24.0), ("AXPress",)),
        Elemento("AXPopUpButton", "Familia tipografica", (300.0, 40.0, 150.0, 24.0), ("AXPress", "AXShowMenu")),
        Elemento("AXStaticText", box=(100.0, 300.0, 120.0, 20.0), valor="Regla"),
    ])
    return SimulatedMacDesktop(ventana, (150.0, 120.0, 600.0, 400.0), **opciones)


def calculadora(**opciones: Any) -> SimulatedMacDesktop:
    """Calculadora: ventana de tamano fijo que asoma por el borde derecho."""
    ventana = Elemento("AXWindow", "Calculadora", children=[
        Elemento("AXButton", nombre, (20.0 + 60.0 * columna, 200.0 + 60.0 * fila, 48.0, 48.0), ("AXPress",))
        for fila, nombres in enumerate(("789", "456", "123"))
        for columna, nombre in enumerate(nombres)
    ])
    return SimulatedMacDesktop(
        ventana, (900.0, 150.0, 230.0, 400.0), nombre="Calculadora", bundle_id="com.apple.calculator",
        redimensionable=False, **opciones,
    )


def ajustes(**opciones: Any) -> SimulatedMacDesktop:
    """Ventana de ajustes: lista lateral, dos pestanas y una opcion de valor.

    ``eventos`` del escritorio guarda lo que la aplicacion ha hecho de verdad.
    """
    rotulo = Elemento("AXStaticText", box=(300.0, 150.0, 200.0, 20.0), valor="General, primera pestana")
    seleccion = {"seccion": "General", "pestana": "primera"}
    eventos: List[str] = []

    def elegir(clave: str, valor: str) -> Callable[[], None]:
        def cambiar() -> None:
            seleccion[clave] = valor
            eventos.append(valor)
            rotulo.valor = "%s, %s pestana" % (seleccion["seccion"], seleccion["pestana"])
        return cambiar

    def fila(nombre: str, y: float) -> Elemento:
        texto = Elemento("AXStaticText", box=(20.0, y, 120.0, 20.0), valor=nombre)
        celda = Elemento("AXCell", box=(10.0, y - 5.0, 180.0, 30.0), children=[texto])
        al_pulsar = elegir("seccion", nombre)
        celda.al_pulsar = texto.al_pulsar = al_pulsar
        return Elemento("AXRow", box=(10.0, y - 5.0, 180.0, 30.0), children=[celda], al_pulsar=al_pulsar)

    def boton(nombre: str, x: float, y: float, al_pulsar: Callable[[], None]) -> Elemento:
        return Elemento("AXRadioButton", nombre, (x, y, 100.0, 24.0), ("AXPress",), al_pulsar=al_pulsar)

    ventana = Elemento("AXWindow", "Ajustes", children=[
        Elemento("AXOutline", "Barra lateral", (0.0, 50.0, 200.0, 400.0), children=[
            fila("General", 100.0), fila("Sonido", 160.0),
        ]),
        Elemento("AXTabGroup", "Pestanas", (290.0, 90.0, 300.0, 40.0), children=[
            boton("Primera", 300.0, 100.0, elegir("pestana", "primera")),
            boton("Segunda", 450.0, 100.0, elegir("pestana", "segunda")),
        ]),
        rotulo,
        Elemento("AXRadioGroup", "Aspecto", (290.0, 290.0, 300.0, 40.0), children=[
            boton("Oscuro", 300.0, 300.0, lambda: eventos.append("aspecto cambiado")),
        ]),
    ])
    escritorio = SimulatedMacDesktop(
        ventana, (150.0, 100.0, 700.0, 460.0), nombre="Ajustes", bundle_id="com.ejemplo.ajustes", **opciones)
    escritorio.eventos = eventos
    return escritorio
