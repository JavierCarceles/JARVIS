"""
Teclado de JARVIS: acciones registradas sobre el contrato de escritorio.

Cada accion envia sus teclas con el adaptador de escritorio del sistema
(``press_keys`` y ``type_text``), igual en Windows y en macOS: los atajos de
edicion usan ``primary_modifier`` (Ctrl en Windows, Cmd en macOS). pyautogui
solo es el respaldo cuando el sistema no tiene adaptador o este no admite la
operacion; un fallo real del adaptador (permiso de Accesibilidad sin conceder,
sesion bloqueada, tecla desconocida) no se tapa: es un ``RuntimeError`` que dice
por que.

Con ``window_id`` no se envia nada, y se devuelve ``False``, cuando esa ventana
no tiene el foco: las teclas irian a otra aplicacion. Sin el, se niega si la
que esta delante es la del propio JARVIS (``own_window``): escribir ahi le
hablaria a el, y cerrarla o copiar en ella lo apagaria. Las acciones no declaran
precondiciones (nadie produce "campo enfocado" ni "texto seleccionado"); el
permiso de entrada lo comprueba la puerta de preflight del registro.
"""

from __future__ import annotations

import re
import signal
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, List, Optional, Sequence

import sys as _sys

from src.desktop.native_imports import is_macos, is_windows, lazy_module as _lazy_module
from src.desktop.own_window import runs_jarvis

if _sys.platform == "win32":
    import pyautogui
else:
    pyautogui = _lazy_module("pyautogui")  # import perezoso fuera de Windows

from src.core.config import get_keyboard_config
from src.core.log import get_logger
from src.hands.actions.action_registry import ActionType, register_action
# Mismo adaptador y misma regla de respaldo que el raton.
from src.hands.input.mouse import _can_fallback, _desktop_platform

logger = get_logger(__name__)

# Configuracion global de PyAutoGUI segun config.json.
keyboard_config = get_keyboard_config()
try:
    pyautogui.FAILSAFE = keyboard_config.fail_safe_enabled
    pyautogui.PAUSE = keyboard_config.pause_between_actions
except ImportError as _pyautogui_exc:  # NativeDependencyUnavailable fuera de Windows
    logger.warning("pyautogui no disponible; el teclado no podra enviar entradas: %s", _pyautogui_exc)

# Nombres habituales de pyautogui que el contrato de escritorio llama de otra forma.
_KEY_ALIASES = {
    "esc": "escape", "del": "delete", "return": "enter", "pgup": "pageup", "pgdn": "pagedown",
    "control": "ctrl", "command": "cmd", "super": "win", "windows": "win",
}
PRIMARY = "primary_modifier"
# Lo que tarda en llegar a la consola un Ctrl+C mandado por JARVIS.
_INTERRUPT_SETTLE_SECONDS = 0.3
# Teclas que atiende el sistema y no la ventana que este delante.
_SYSTEM_KEYS = frozenset({"volumemute", "volumedown", "volumeup", "printscreen", "capslock", "numlock"})


# ============================================================================
# REGISTRO
# ============================================================================


def keyboard_capability(
    name: str,
    description: str,
    effects: Optional[List[str]] = None,
    cost: float = 1.0,
    required_resources: Optional[List[str]] = None,
    application: Optional[str] = None,
    success_checker: Optional[Callable] = None,
    planner_enabled: bool = True,
    keyboard_action: str = "basic",
    destructive: bool = False,
):
    """Registra una accion de teclado en el registro de acciones.

    ``destructive``: puede perder trabajo sin guardar; el flujo de voz pide
    confirmacion antes de ejecutarla.
    """

    def decorator(func: Callable):
        register_action(
            name=name,
            description=description,
            action_type=ActionType.INTERACTION,
            category="keyboard",
            tags=["keyboard", keyboard_action] + (["destructive"] if destructive else []),
            effects=effects or [],
            cost=cost,
            capability=f"keyboard.{keyboard_action}",
            application=application,
            required_resources=required_resources or [],
            success_checker=success_checker,
            planner_enabled=planner_enabled,
        )(func)
        logger.info(f"Capacidad registrada: {name}")
        return func

    return decorator


# ============================================================================
# ENVIO DE TECLAS
# ============================================================================


def _logical_keys(keys: Sequence[Any]) -> List[str]:
    """Teclas en minusculas con el nombre que entiende el contrato de escritorio."""
    cleaned = [str(key).strip().lower() for key in keys if str(key or "").strip()]
    return [_KEY_ALIASES.get(key, key) for key in cleaned]


def _for_this_system(keys: List[str]) -> List[str]:
    """En macOS, "control c" o "control s" son Cmd+C y Cmd+S: con Control no copian ni guardan."""
    letter = len(keys[-1]) == 1 and keys[-1].isalpha() if keys else False
    if is_macos() and letter and set(keys[:-1]) in ({"ctrl"}, {"ctrl", "shift"}):
        return [PRIMARY if key == "ctrl" else key for key in keys]
    return keys


def _has_focus(adapter: Any, window_id: Optional[int]) -> bool:
    """True si no se pide ventana o la pedida es la que tiene el foco."""
    if window_id is None:
        return True
    try:
        return bool(adapter is not None and adapter.is_foreground(int(window_id)))
    except Exception as exc:
        logger.warning("No se pudo comprobar el foco de la ventana %s: %s", window_id, exc)
        return False


def _for_the_system(keys: Sequence[str]) -> bool:
    """Cambiar de ventana, el menu Inicio, el volumen o los bloqueos: da igual que ventana haya delante."""
    switch = {"alt"} if is_windows() else {PRIMARY, "cmd"}
    switching = keys[-1] == "tab" and not switch.isdisjoint(keys)
    return switching or keys[-1] in _SYSTEM_KEYS or ("win" in keys and is_windows())


def _refuse_own_window(adapter: Any) -> None:
    """Lo que se teclea va a la ventana que este delante: si es la de JARVIS, se niega y lo dice."""
    try:
        front = adapter.get_foreground_window() if adapter is not None else None
        own = front is not None and front.ok and front.value is not None and runs_jarvis(front.value)
    except Exception as exc:
        logger.debug("No se pudo mirar que ventana esta delante: %s", exc)
        return
    if own:
        raise RuntimeError("Delante est\u00e1 mi propia ventana. Pon delante la tuya y d\u00edmelo otra vez")


@contextmanager
def _deaf_to_own_interrupt(keys: Sequence[str]) -> Iterator[None]:
    """Un Ctrl+C mandado por JARVIS puede llegar a la terminal del editor en el que corre: no es una orden de apagarse."""
    copying = keys[-1] == "c" and bool({"ctrl", PRIMARY} & set(keys))
    if not copying or threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
        time.sleep(_INTERRUPT_SETTLE_SECONDS)
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler if previous is None else previous)


def _fallback_keys(keys: Sequence[str]) -> List[str]:
    """Las mismas teclas con el nombre que entiende pyautogui."""
    primary = "command" if is_macos() else "ctrl"
    return [primary if key == PRIMARY else key for key in keys]


def _press(keys: Sequence[Any], window_id: Optional[int] = None) -> bool:
    """Pulsa una tecla o una combinacion. ``RuntimeError`` con el motivo si el sistema no la acepta."""
    logical = _logical_keys(keys)
    if not logical:
        logger.info("Ninguna tecla que pulsar")
        return False
    combo = "+".join(logical)
    adapter = _desktop_platform()
    if not _has_focus(adapter, window_id):
        logger.warning("Teclas %s no enviadas: la ventana %s no tiene el foco", combo, window_id)
        return False
    if window_id is None and not _for_the_system(logical):
        _refuse_own_window(adapter)
    with _deaf_to_own_interrupt(logical):
        if adapter is not None:
            result = adapter.press_keys(logical)
            if result.ok:
                return True
            if not _can_fallback(result):
                raise RuntimeError(f"No se pudo pulsar {combo}: {result.error.for_user()}")
        # Respaldo: sistema sin adaptador o entrada no soportada por el.
        pyautogui.hotkey(*_fallback_keys(logical))
        return True


def _type(text: str, interval: float, window_id: Optional[int] = None) -> bool:
    """Escribe ``text``. ``RuntimeError`` con el motivo si el sistema no lo acepta."""
    adapter = _desktop_platform()
    if not _has_focus(adapter, window_id):
        logger.warning("Texto no enviado: la ventana %s no tiene el foco", window_id)
        return False
    if window_id is None:
        _refuse_own_window(adapter)
    if adapter is not None:
        result = adapter.type_text(text)
        if result.ok:
            return True
        if not _can_fallback(result):
            raise RuntimeError(f"No se pudo escribir el texto: {result.error.for_user()}")
    pyautogui.write(text, interval=interval)
    return True


def _typing_interval(interval: Optional[float]) -> float:
    """Pausa entre teclas del respaldo: la pedida o la de config.json; nunca negativa."""
    value: Any = getattr(keyboard_config, "typing_interval", 0.05) if interval is None else interval
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        logger.warning("Intervalo de escritura invalido. Se utilizara 0.05.")
        return 0.05


# ============================================================================
# ACCIONES
# ============================================================================


@keyboard_capability(
    name="type_text",
    description="Escribir texto en el campo activo",
    effects=["text_typed", "field_updated", "content_changed"],
    cost=2.0,
    required_resources=["focused_field"],
)
def type_text(
    text: str,
    interval: Optional[float] = None,
    field_id: Optional[str] = None,
    window_id: Optional[int] = None,
) -> bool:
    """Escribe ``text`` donde este el foco.

    ``field_id`` no se usa: no hay forma de saber que campo tiene el foco.
    ``interval`` solo afecta al respaldo pyautogui.
    """
    del field_id  # firma publica: se acepta y no se usa
    if not text:
        logger.info("Texto vacio proporcionado")
        return False
    text = str(text)
    # Solo la longitud: lo dictado puede ser privado y no va al log.
    logger.info("Escribiendo texto (%d caracteres)", len(text))
    return _type(text, _typing_interval(interval), window_id)


@keyboard_capability(
    name="press_key",
    description="Presionar una tecla individual",
    effects=["key_pressed", "input_executed"],
    cost=0.5,
)
def press_key(key: str, hold_time: float = 0.1, window_id: Optional[int] = None) -> bool:
    """Pulsa una tecla; ``hold_time`` es la espera posterior."""
    if not key:
        logger.info("Tecla vacia proporcionada")
        return False
    pressed = _press([key], window_id)
    if pressed and hold_time > 0:
        time.sleep(hold_time)
    return pressed


@keyboard_capability(
    name="execute_hotkey",
    description="Ejecutar combinaci\u00f3n de teclas",
    effects=["hotkey_executed", "shortcut_triggered"],
    cost=1.0,
    required_resources=["active_application"],
)
def execute_hotkey(
    *keys: str,
    combo: Any = None,
    hold_time: float = 0.1,
    window_id: Optional[int] = None,
) -> bool:
    """Pulsa una combinacion de teclas.

    Desde codigo las teclas van como argumentos (``execute_hotkey("ctrl", "c")``).
    Por el registro de acciones, que no pasa argumentos sueltos, van en
    ``combo`` (el primer parametro de un comando): una lista (``["ctrl", "c"]``)
    o un texto (``"ctrl+c"``; en ``"ctrl++"`` la ultima es la tecla +).
    """
    extra = re.split(r"\+(?=.)", combo) if isinstance(combo, str) else list(combo or [])
    wanted = _for_this_system(_logical_keys(list(keys) + extra))
    if wanted in (["alt", "f4"], [PRIMARY, "q"], ["cmd", "q"]):
        # Por aqui se cerraba sin la pregunta que hace ``close_window``.
        raise RuntimeError("Eso cierra lo que tengas delante. Dime 'cierra la ventana' y te pregunto antes")
    pressed = _press(wanted, window_id)
    if pressed and hold_time > 0:
        time.sleep(hold_time)
    return pressed


@keyboard_capability(
    name="copy_text",
    description="Copiar texto seleccionado (Ctrl+C; Cmd+C en macOS)",
    effects=["text_copied", "clipboard_updated"],
    cost=1.0,
    required_resources=["selected_text"],
)
def copy_text() -> bool:
    """Copia la seleccion al portapapeles."""
    return _press([PRIMARY, "c"])


@keyboard_capability(
    name="paste_text",
    description="Pegar texto desde el portapapeles (Ctrl+V; Cmd+V en macOS)",
    effects=["text_pasted", "field_updated"],
    cost=1.0,
    required_resources=["focused_field", "clipboard_content"],
)
def paste_text() -> bool:
    """Pega el portapapeles donde este el foco."""
    return _press([PRIMARY, "v"])


@keyboard_capability(
    name="cut_text",
    description="Cortar texto seleccionado (Ctrl+X; Cmd+X en macOS)",
    effects=["text_cut", "clipboard_updated", "field_cleared"],
    cost=1.0,
    required_resources=["selected_text"],
)
def cut_text() -> bool:
    """Corta la seleccion al portapapeles."""
    return _press([PRIMARY, "x"])


@keyboard_capability(
    name="select_all",
    description="Seleccionar todo el texto (Ctrl+A; Cmd+A en macOS)",
    effects=["text_selected", "selection_complete"],
    cost=0.8,
    required_resources=["focused_field"],
)
def select_all_text() -> bool:
    """Selecciona todo el texto del campo activo."""
    return _press([PRIMARY, "a"])


@keyboard_capability(
    name="navigate_tab",
    description="Navegar con Tabulador",
    effects=["field_changed", "focus_moved"],
    cost=0.5,
)
def navigate_tab(forward: bool = True) -> bool:
    """Pasa al campo siguiente (Tab) o al anterior (Mayus+Tab)."""
    return _press(["tab"] if forward else ["shift", "tab"])


@keyboard_capability(
    name="navigate_enter",
    description="Confirmar con Enter",
    effects=["form_submitted", "action_confirmed"],
    cost=0.5,
    required_resources=["focused_field"],
)
def navigate_enter() -> bool:
    """Confirma con la tecla Enter."""
    return _press(["enter"])


@keyboard_capability(
    name="switch_window",
    description="Cambiar de ventana (Alt+Tab; Cmd+Tab en macOS)",
    effects=["window_switched", "focus_changed"],
    cost=1.5,
)
def switch_window() -> bool:
    """Cambia a la aplicacion siguiente."""
    return _press([PRIMARY, "tab"] if is_macos() else ["alt", "tab"])


@keyboard_capability(
    name="close_window",
    description="Cerrar la ventana activa",
    effects=["window_closed", "application_terminated"],
    cost=1.0,
    required_resources=["active_window"],
    # Cierra la ventana que tenga el foco, sea la que sea.
    destructive=True,
)
def close_window() -> bool:
    """Cierra de forma ordenada la ventana que tiene el foco.

    Se lo pide a la ventana por el adaptador de escritorio (la aplicacion
    puede preguntar si guarda). Alt+F4 solo queda como respaldo en Windows
    cuando no hay adaptador o este no sabe leer o cerrar la ventana activa; en
    macOS ese atajo no cierra nada, asi que alli se dice que no se pudo.
    """
    adapter = _desktop_platform()
    if adapter is not None:
        front = adapter.get_foreground_window()
        if front.ok:
            _check_closable(front.value)
        result = adapter.close_window(int(front.value.window_id)) if front.ok else front
        if result.ok:
            return True
        if not _can_fallback(result):
            raise RuntimeError(f"No se pudo cerrar la ventana activa: {result.error.for_user()}")
    if is_macos():
        raise RuntimeError("No se pudo cerrar la ventana activa: el sistema no ofrece c\u00f3mo hacerlo")
    return _press(["alt", "f4"])


def _check_closable(window: Any) -> None:
    """``RuntimeError`` si cerrar ``window`` apagaria JARVIS o el ordenador, o si no hay ninguna."""
    # Import diferido: el lanzador de aplicaciones importa muchos modulos.
    from src.hands.apps.platform_launch import _is_shell_window

    if window is None or _is_shell_window(window):
        # Al escritorio de Windows, cerrar le pide apagar el equipo.
        raise RuntimeError("No hay ninguna ventana delante que cerrar")
    if runs_jarvis(window, closing=True):
        raise RuntimeError("Esa ventana es la m\u00eda: si la cierro, me apago")


@keyboard_capability(
    name="open_start_menu",
    description="Abrir men\u00fa de inicio (Tecla Windows)",
    effects=["start_menu_opened", "menu_visible"],
    cost=0.5,
)
def open_start_menu() -> bool:
    """Abre el menu Inicio de Windows; en otro sistema no existe."""
    if not is_windows():
        raise RuntimeError("El men\u00fa Inicio solo existe en Windows")
    opened = _press(["win"])
    if opened:
        time.sleep(0.2)  # el menu tarda en abrirse
    return opened


__all__ = [
    "keyboard_capability",
    "type_text",
    "press_key",
    "execute_hotkey",
    "copy_text",
    "paste_text",
    "cut_text",
    "select_all_text",
    "navigate_tab",
    "navigate_enter",
    "switch_window",
    "close_window",
    "open_start_menu",
]
