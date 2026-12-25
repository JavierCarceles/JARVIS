"""Reconoce la ventana desde la que corre JARVIS: escribir en ella le habla a el y cerrarla lo apaga."""

from __future__ import annotations

from typing import Any, Dict, Set

from src.core.log import get_logger
from src.desktop.native_imports import is_windows

logger = get_logger(__name__)

_GA_ROOTOWNER = 3
# Editores con terminal dentro: su ventana contiene a JARVIS, pero tambien los documentos del usuario.
_EDITORS = ("code", "cursor", "windsurf", "electron", "pycharm", "idea", "zed")
# El escritorio lanza lo que se abre con doble clic: es antepasado de JARVIS y sus carpetas no son su ventana.
_SHELLS = ("explorer", "finder")


def _console_window_ids() -> Set[int]:
    """La consola de este proceso y la ventana que la contiene (Windows Terminal). Vacio fuera de Windows."""
    if not is_windows():
        return set()
    try:
        import ctypes

        kernel32, user32 = getattr(ctypes, "WinDLL")("kernel32"), getattr(ctypes, "WinDLL")("user32")
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        console = kernel32.GetConsoleWindow()
        handles = (console, user32.GetAncestor(console, _GA_ROOTOWNER)) if console else ()
        return {int(handle) for handle in handles if handle}
    except (AttributeError, OSError) as exc:
        logger.debug("No se pudo leer la consola propia: %s", exc)
        return set()


def _ancestors() -> Dict[int, str]:
    """PID y nombre, en minusculas, de los procesos que han lanzado a este."""
    try:
        import psutil

        parents = psutil.Process().parents()
    except Exception as exc:
        logger.debug("No se pudieron leer los procesos que lanzaron JARVIS: %s", exc)
        return {}
    names: Dict[int, str] = {}
    for parent in parents:
        try:
            names[int(parent.pid)] = str(parent.name()).lower()
        except Exception as exc:
            logger.debug("Proceso %s sin nombre: %s", parent.pid, exc)
    return names


def runs_jarvis(window: Any, closing: bool = False) -> bool:
    """True si ``window`` es la ventana desde la que corre JARVIS.

    La de un editor con terminal integrada solo cuenta para cerrarla
    (``closing``): al escribir, lo que hay delante puede ser un documento.
    """
    if int(getattr(window, "window_id", 0) or 0) in _console_window_ids():
        return True
    pid = int(getattr(window, "pid", 0) or 0)
    # Sin PID no se sabe de quien es: en macOS, el 0 (kernel_task) es antepasado de todos.
    name = _ancestors().get(pid) if pid else None
    if name is None or name.startswith(_SHELLS):
        return False
    return closing or not name.startswith(_EDITORS)


__all__ = ["runs_jarvis"]
