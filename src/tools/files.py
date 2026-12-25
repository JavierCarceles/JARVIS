"""
Lectura y escritura de ficheros de texto dentro de las carpetas permitidas (14.5).

Solo se toca lo que queda dentro de ``allowed_roots()`` (por defecto, la
carpeta ``data/`` del proyecto) despues de resolver la ruta real: un ``..``
o un enlace simbolico que salgan de ahi se rechazan. Se lee y se escribe en
UTF-8. La escritura es atomica (fichero temporal en la misma carpeta y
reemplazo): un fallo a mitad no deja un fichero a medias. ``write_text_file``
nunca pisa un fichero que ya existe; para eso esta ``overwrite_text_file``,
que el flujo de voz confirma antes de ejecutar.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from src.core.atomic_write import write_text_atomic
from src.core.config import get_project_root
from src.hands.actions.action_registry import ActionType, register_action

# Tamano maximo que se lee: un fichero mayor no es un texto para manejar aqui.
MAX_READ_BYTES = 1_000_000
_PATH_PARAMETER = {
    "type": "str",
    "required": True,
    "description": "Ruta del fichero, absoluta o relativa a la carpeta de datos",
}


def allowed_roots() -> List[Path]:
    """Carpetas dentro de las que se puede leer y escribir."""
    return [get_project_root() / "data"]


def _inside_allowed(path: Any) -> Path:
    """Ruta real de ``path`` si queda dentro de una carpeta permitida; ``PermissionError`` si no."""
    text = str(path or "").strip()
    if not text:
        raise ValueError("La ruta del fichero no puede estar vacia")
    roots = [root.resolve() for root in allowed_roots()]
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    # resolve() sigue los enlaces simbolicos y quita los "..": se juzga el destino real.
    resolved = candidate.resolve()
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise PermissionError(f"La ruta queda fuera de las carpetas permitidas: {text}")
    return resolved


def _write(path: Any, content: Any, overwrite: bool) -> Dict[str, Any]:
    if not isinstance(content, str):
        raise ValueError("El contenido tiene que ser texto")
    target = _inside_allowed(path)
    if target.is_dir():
        raise IsADirectoryError(f"La ruta es una carpeta: {target.name}")
    if target.exists() and not overwrite:
        raise FileExistsError(f"El fichero ya existe y no se sobrescribe: {target.name}")
    written = write_text_atomic(target, content)
    return {"success": True, "path": str(target), "bytes": written, "message": f"Fichero {target.name} guardado"}


@register_action(
    name="read_text_file",
    description="Lee un fichero de texto de la carpeta de datos",
    action_type=ActionType.SYSTEM,
    category="archivos",
    tags=["archivos", "lectura"],
    parameters={"path": _PATH_PARAMETER},
    effects=["file_read"],
    cost=1.0,
    capability="read_file",
    planner_enabled=False,
)
def read_text_file(path: str) -> Dict[str, Any]:
    """Contenido de un fichero de texto UTF-8 que este dentro de las carpetas permitidas."""
    target = _inside_allowed(path)
    if not target.is_file():
        raise FileNotFoundError(f"No existe el fichero: {target.name}")
    size = target.stat().st_size
    if size > MAX_READ_BYTES:
        raise ValueError(f"El fichero es demasiado grande para leerlo ({size} bytes)")
    content = target.read_text(encoding="utf-8")
    return {"success": True, "path": str(target), "content": content, "bytes": size,
            "message": content.strip() or f"El fichero {target.name} est\u00e1 vac\u00edo"}


@register_action(
    name="write_text_file",
    description="Crea un fichero de texto en la carpeta de datos (no pisa uno que ya exista)",
    action_type=ActionType.SYSTEM,
    category="archivos",
    tags=["archivos", "escritura"],
    parameters={
        "path": _PATH_PARAMETER,
        "content": {"type": "str", "required": True, "description": "Texto que se guarda"},
    },
    effects=["file_written"],
    cost=1.0,
    capability="write_file",
    planner_enabled=False,
)
def write_text_file(path: str, content: str) -> Dict[str, Any]:
    """Crea el fichero con ``content``; falla si ya existe."""
    return _write(path, content, overwrite=False)


@register_action(
    name="overwrite_text_file",
    description="Sustituir el contenido de un fichero de texto de la carpeta de datos",
    action_type=ActionType.SYSTEM,
    category="archivos",
    # "destructive": se pierde lo que habia, asi que el flujo de voz pregunta antes.
    tags=["archivos", "escritura", "destructive"],
    parameters={
        "path": _PATH_PARAMETER,
        "content": {"type": "str", "required": True, "description": "Texto que sustituye al anterior"},
    },
    effects=["file_written"],
    cost=1.0,
    capability="write_file",
    planner_enabled=False,
)
def overwrite_text_file(path: str, content: str) -> Dict[str, Any]:
    """Guarda ``content`` en el fichero, exista o no."""
    return _write(path, content, overwrite=True)


__all__ = ["MAX_READ_BYTES", "allowed_roots", "read_text_file", "write_text_file", "overwrite_text_file"]
