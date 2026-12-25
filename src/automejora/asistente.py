"""
Asistente de programacion en una instancia aislada de VS Code (19.13, 19.14, 19.17).

FRONTERA CON EL EXTERIOR, ESCRITA SIN VALIDAR en un equipo real. La instancia
usa un perfil y una carpeta de extensiones propios (``--user-data-dir`` y
``--extensions-dir``), se abre sobre la copia de trabajo, se lleva al monitor
de pruebas y solo recibe una linea corta por teclado: el prompt va en un
fichero de la copia. Nunca se teclea sin comprobar antes que la ventana que
tiene el foco es la del ciclo, y solo se cierra esa ventana.

La extension tiene que estar auditada: sin la version y la huella que el
dueno fijo en ``config/automejora.json`` no se abre nada.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.automejora.proveedor import KEY_VARIABLE
from src.core.log import get_logger

logger = get_logger(__name__)

# Atajo que el perfil aislado asocia al comando de "chat nuevo" de la extension.
NEW_CHAT_CHORD = ("ctrl", "alt", "shift", "j")
OPEN_TIMEOUT_SECONDS = 60.0
_POLL_SECONDS = 0.5
_AFTER_CHORD_SECONDS = 1.5

Spawner = Callable[[Sequence[str], Dict[str, str]], Any]


def _installed(extensions_dir: Path) -> List[Path]:
    """Extensiones que VS Code cargaria de esa carpeta (no mira las que empiezan por un punto)."""
    if not extensions_dir.is_dir():
        return []
    return sorted(path for path in extensions_dir.iterdir() if path.is_dir() and not path.name.startswith("."))


def extension_fingerprint(extensions_dir: Path, extension_id: str) -> Optional[Tuple[str, str]]:
    """``(version, sha256)`` de la extension instalada en ``extensions_dir``; None si no esta.

    La huella cubre la ruta y el contenido de todos sus ficheros: cambia si
    cambia un solo byte.
    """
    wanted = extension_id.lower() + "-"
    folder = next((path for path in _installed(extensions_dir) if path.name.lower().startswith(wanted)), None)
    if folder is None:
        return None
    try:
        version = str(json.loads((folder / "package.json").read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError):
        return None
    digest = hashlib.sha256()
    for path in sorted(item for item in folder.rglob("*") if item.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return version, digest.hexdigest()


def audit_extension(extensions_dir: Path, settings: Dict[str, Any]) -> Optional[str]:
    """None si la extension instalada es la que el dueno audito; si no, el motivo.

    Falla cerrado: sin configuracion completa, sin la extension, con otra
    version u otra huella o con mas de una instalada (VS Code las cargaria
    todas), no se abre nada. El motivo dice la version y la huella encontradas
    para que el dueno, tras revisarla, las fije.
    """
    assistant = settings.get("asistente") if isinstance(settings.get("asistente"), dict) else {}
    extension_id = str(assistant.get("extension") or "").strip()
    expected = (str(assistant.get("version") or "").strip(), str(assistant.get("sha256") or "").strip())
    if not extension_id or not all(expected) or not str(assistant.get("comando_chat_nuevo") or "").strip():
        found = extension_fingerprint(extensions_dir, extension_id) if extension_id else None
        hint = f" Instalada: version {found[0]}, huella {found[1]}." if found else ""
        return "El asistente no esta auditado: faltan datos en config/automejora.json." + hint
    installed = _installed(extensions_dir)
    if len(installed) > 1:
        return "En la carpeta aislada solo puede estar la extension auditada y hay: " + ", ".join(p.name for p in installed)
    found = extension_fingerprint(extensions_dir, extension_id)
    if found is None:
        return f"La extension {extension_id} no esta instalada en la carpeta aislada"
    if found != expected:
        return f"La extension instalada no es la auditada: version {found[0]}, huella {found[1]}"
    return None


def _read_json(path: Path, kind: type) -> Any:
    """Lo que hay en ``path`` si es JSON de ese tipo; si no, uno vacio."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return kind()
    return data if isinstance(data, kind) else kind()


def write_profile(profile_dir: Path, command: str) -> None:
    """Deja en el perfil aislado sus ajustes y el atajo de chat nuevo, sin quitar los que el dueno haya puesto alli."""
    user = profile_dir / "User"
    user.mkdir(parents=True, exist_ok=True)
    settings = _read_json(user / "settings.json", dict)
    settings.update({
        "extensions.autoUpdate": False,
        "extensions.autoCheckUpdates": False,
        "telemetry.telemetryLevel": "off",
        "security.workspace.trust.enabled": False,
        "update.mode": "none",
    })
    (user / "settings.json").write_text(json.dumps(settings, indent=1), encoding="utf-8")
    chord = {"key": "+".join(NEW_CHAT_CHORD), "command": command}
    others = [entry for entry in _read_json(user / "keybindings.json", list) if entry != chord]
    # El ultimo atajo de la lista es el que gana.
    (user / "keybindings.json").write_text(json.dumps(others + [chord], indent=1), encoding="utf-8")


def _spawn(argv: Sequence[str], environment: Dict[str, str]) -> Any:
    return subprocess.Popen(list(argv), env=environment)


class VSCodeAssistant:
    """Instancia aislada de VS Code con el asistente: abrir, enviar una linea, saber si sigue y cerrar."""

    def __init__(
        self,
        data_dir: Path,
        settings: Dict[str, Any],
        desktop: Any = None,
        spawner: Optional[Spawner] = None,
        which: Callable[[str], Optional[str]] = shutil.which,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.profile_dir = data_dir / "vscode_perfil"
        self.extensions_dir = data_dir / "vscode_extensiones"
        self.settings = settings
        self._desktop = desktop
        self._spawner = spawner or _spawn
        self._which = which
        self._sleep = sleep
        self._clock = clock
        self.window_id: Optional[int] = None
        self.pid: Optional[int] = None
        self.display_id: Optional[str] = None

    def _get_desktop(self) -> Any:
        if self._desktop is None:
            # Import perezoso: el contrato carga las APIs nativas del sistema.
            from src.desktop.platform_contract import get_desktop_platform

            self._desktop = get_desktop_platform()
        return self._desktop

    def audit(self) -> Optional[str]:
        """None si se puede abrir el asistente; si no, el motivo."""
        return audit_extension(self.extensions_dir, self.settings)

    def _window_ids(self, desktop: Any) -> List[int]:
        result = desktop.list_windows(visible_only=True)
        return [int(window.window_id) for window in (result.value or [])] if result.ok else []

    def _wait_window(self, desktop: Any, before: Sequence[int], title: str) -> Any:
        """Ventana NUEVA cuyo titulo contiene ``title``; None si no aparece a tiempo."""
        # Import perezoso: el lanzador de aplicaciones carga el catalogo.
        from src.hands.apps.platform_launch import ApplicationLaunchAdapter

        deadline = self._clock() + OPEN_TIMEOUT_SECONDS
        while True:
            window = ApplicationLaunchAdapter._new_window_by_title(desktop, before, title)
            if window is not None or self._clock() >= deadline:
                return window
            self._sleep(_POLL_SECONDS)

    def _place(self, desktop: Any, window_id: int) -> Optional[str]:
        """Lleva la ventana al monitor de pruebas y la maximiza; devuelve el motivo si no queda alli."""
        from src.desktop.monitor_topology import TestMonitorPolicy, get_current_topology

        selection = TestMonitorPolicy().select(get_current_topology(desktop))
        if selection.display is None:
            return "No se pudo elegir el monitor de pruebas: " + selection.reason
        target = selection.display.display_id
        moved = desktop.move_window_to_display(window_id, target)
        if not moved.ok:
            return f"No se pudo mover la ventana del asistente al monitor de pruebas: {moved.error}"
        desktop.maximize_window(window_id)
        current = desktop.get_window(window_id)
        if not current.ok or getattr(current.value, "display_id", None) != target:
            return "La ventana del asistente no quedo en el monitor de pruebas"
        self.display_id = target
        return None

    def open(self, workspace: Path) -> Optional[str]:
        """Abre la instancia aislada sobre ``workspace``. None si quedo abierta, colocada y verificada."""
        code = self._which("code")
        if not code:
            return "No encuentro el comando code de VS Code en el PATH"
        desktop = self._get_desktop()
        if desktop is None:
            return "No hay control del escritorio en este sistema"
        assistant = self.settings.get("asistente") or {}
        write_profile(self.profile_dir, str(assistant.get("comando_chat_nuevo") or ""))
        before = self._window_ids(desktop)
        # La instancia aislada no hereda la clave del proveedor.
        environment = {name: value for name, value in os.environ.items() if name != KEY_VARIABLE}
        self._spawner(
            [code, "--user-data-dir", str(self.profile_dir), "--extensions-dir", str(self.extensions_dir),
             "--new-window", str(workspace)],
            environment,
        )
        window = self._wait_window(desktop, before, workspace.name)
        if window is None:
            return "La ventana del asistente no aparecio"
        self.window_id, self.pid = int(window.window_id), getattr(window, "pid", None)
        problem = self._place(desktop, self.window_id)
        if problem:
            self.close()
        return problem

    def _not_ours(self, desktop: Any) -> Optional[str]:
        """Motivo por el que no se puede teclear ahora (None si la ventana del ciclo tiene el foco)."""
        if self.window_id is None:
            return "La instancia del asistente no esta abierta"
        desktop.activate_window(self.window_id)
        if not desktop.is_foreground(self.window_id):
            return "La ventana del asistente no tiene el foco"
        current = desktop.get_window(self.window_id)
        if not current.ok or current.value is None:
            return "La ventana del asistente ya no existe"
        if getattr(current.value, "pid", None) != self.pid:
            return "La ventana del asistente ha cambiado de proceso"
        if getattr(current.value, "display_id", None) != self.display_id:
            return "La ventana del asistente ya no esta en el monitor de pruebas"
        return None

    def send(self, line: str) -> Optional[str]:
        """Abre un chat nuevo y teclea ``line`` (una linea ASCII). None si se envio; si no, el motivo."""
        if not line or not line.isascii() or "\n" in line or "\r" in line:
            return "La linea para el asistente no es valida"
        desktop = self._get_desktop()
        problem = self._not_ours(desktop) if desktop is not None else "No hay control del escritorio"
        if problem:
            return problem
        # Import perezoso: el teclado registra sus acciones al importarse.
        from src.hands.input import keyboard

        # Cada paso vuelve a exigir el foco de esta ventana (lo comprueba el teclado).
        steps: Tuple[Tuple[str, Callable[[], bool]], ...] = (
            ("abrir un chat nuevo", lambda: keyboard.execute_hotkey(combo=list(NEW_CHAT_CHORD), hold_time=0,
                                                                    window_id=self.window_id)),
            ("esperar al chat", self._pause),
            ("teclear la linea", lambda: keyboard.type_text(line, window_id=self.window_id)),
            ("enviarla", lambda: keyboard.press_key("enter", hold_time=0, window_id=self.window_id)),
        )
        for name, step in steps:
            try:
                reason = "" if step() else "no tiene el foco"
            except RuntimeError as exc:
                reason = str(exc)
            if reason:
                return f"No se pudo {name} en la ventana del asistente: {reason}"
        return None

    def _pause(self) -> bool:
        self._sleep(_AFTER_CHORD_SECONDS)
        return True

    def alive(self) -> bool:
        """True si la ventana del asistente sigue existiendo."""
        if self.window_id is None:
            return False
        desktop = self._get_desktop()
        if desktop is None:
            return False
        current = desktop.get_window(self.window_id)
        return bool(current.ok and current.value is not None)

    def close(self) -> None:
        """Cierra la ventana del ciclo y ninguna otra."""
        desktop = self._desktop
        if self.window_id is not None and desktop is not None:
            try:
                desktop.close_window(self.window_id)
            except Exception as exc:
                logger.warning("No se pudo cerrar la ventana del asistente: %s", exc)
        self.window_id = self.pid = self.display_id = None


__all__ = [
    "NEW_CHAT_CHORD", "extension_fingerprint", "audit_extension", "write_profile", "VSCodeAssistant",
]
