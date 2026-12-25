"""
Copia aislada del proyecto, deteccion de cambios y su incorporacion con respaldo (19.12, 19.13, 20.10).

El asistente trabaja en una copia dentro de la carpeta temporal del sistema.
Lo que cambia se sabe comparando huellas (sha256), nunca por lo que diga
nadie. Al proyecto real solo pasan ficheros autorizados, cada uno con su copia
de respaldo y releido despues de escribirlo; todo se puede deshacer.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Sequence, Tuple

from src.core.atomic_write import write_bytes_atomic, write_text_atomic
from src.core.log import get_logger

logger = get_logger(__name__)

# Lo unico del proyecto que entra en la copia (ni datos, ni modelos, ni logs, ni .git).
COPY_TOPS = ("src", "tests", "docs", "config", "scripts", "mejora", "main.py")
# Conocimiento publico que la suite necesita para arrancar: esta en la copia, pero ni se vigila ni vuelve al proyecto.
KNOWLEDGE_DIR = "data/knowledge"
# Caches y restos que dejan los programas y el sistema: ni se copian ni cuentan como cambios.
IGNORED_NAMES = (
    "__pycache__", ".jarvis", ".supercomplete", ".pytest_cache", ".vscode", ".DS_Store", "Thumbs.db", "desktop.ini",
)
# El estado de trabajo solo lo escribe JARVIS.
PROTECTED_PREFIXES = ("mejora/",)
# Cambios que el usuario tiene que aceptar de palabra, ademas de los borrados: lo que
# se instala o se ejecuta fuera de JARVIS y los controles de la propia automejora.
AUTHORIZATION_PREFIXES = ("docs/requirements/", "src/automejora/", "config/automejora.json", "tests/conftest.py")
AUTHORIZATION_SUFFIXES = (".bat", ".ps1", ".sh", ".cmd", ".command")
# Lo unico que puede cambiar sin tests.
_WITHOUT_TESTS = ("docs", "config")
WORKSPACE_PREFIX = "jarvis_mejora_"

_LINK_MARK = "enlace:"
_INDEX_NAME, _UNDONE_NAME = "indice.json", "indice_deshecho.json"
_FILES_DIR = "ficheros"
CREATED, MODIFIED, DELETED = "creado", "modificado", "borrado"


@dataclass(frozen=True)
class Changes:
    """Rutas (relativas, con ``/``) creadas, modificadas y borradas; ``links`` son las que son enlaces."""

    created: Tuple[str, ...] = ()
    modified: Tuple[str, ...] = ()
    deleted: Tuple[str, ...] = ()
    links: Tuple[str, ...] = ()

    @property
    def written(self) -> Tuple[str, ...]:
        return self.created + self.modified

    @property
    def all(self) -> Tuple[str, ...]:
        return self.created + self.modified + self.deleted


def free_workspace_path(operation_id: str) -> Path:
    """Carpeta sin usar para una copia de la operacion, en la temporal del sistema.

    Cada copia va en una distinta: la ventana anterior puede tardar en soltar
    la suya, y con una carpeta ya abierta VS Code no abriria otra ventana.
    """
    number = 1
    while (path := Path(tempfile.gettempdir()) / f"{WORKSPACE_PREFIX}{operation_id}-{number}").exists():
        number += 1
    return path


def _is_ignored(name: str) -> bool:
    # ``.tmp_`` es el prefijo de los temporales de ``atomic_write``.
    return name in IGNORED_NAMES or name.endswith(".pyc") or name.startswith(".tmp_")


def _ignored(directory: str, names: List[str]) -> List[str]:
    del directory  # la decision solo depende del nombre
    return [name for name in names if _is_ignored(name)]


def create_workspace(project_root: Path, destination: Path) -> Path:
    """Copia a ``destination`` (que no puede existir) lo que el asistente puede ver del proyecto."""
    if destination.exists():
        raise FileExistsError(f"La copia de trabajo ya existe: {destination.name}")
    destination.mkdir(parents=True)
    for top in COPY_TOPS:
        source = project_root / top
        if source.is_dir():
            # Los enlaces se copian como enlaces: no se trae a la copia nada de fuera del proyecto.
            shutil.copytree(source, destination / top, ignore=_ignored, symlinks=True)
        elif source.is_file():
            shutil.copy2(source, destination / top)
    if (project_root / KNOWLEDGE_DIR).is_dir():
        shutil.copytree(project_root / KNOWLEDGE_DIR, destination / KNOWLEDGE_DIR, ignore=_ignored, symlinks=True)
    return destination


def remove_workspace(destination: Path) -> None:
    """Borra una copia de trabajo; se niega con cualquier carpeta que no sea una de las suyas."""
    temp_root = Path(tempfile.gettempdir()).resolve()
    if destination.resolve().parent != temp_root or not destination.name.startswith(WORKSPACE_PREFIX):
        raise PermissionError(f"No es una copia de trabajo de la automejora: {destination}")
    shutil.rmtree(destination, ignore_errors=True)
    if destination.exists():
        logger.warning("No se pudo borrar del todo la copia de trabajo %s", destination.name)


def remove_workspaces(operation_id: str) -> None:
    """Borra todas las copias de una operacion."""
    for copy in Path(tempfile.gettempdir()).glob(f"{WORKSPACE_PREFIX}{operation_id}-*"):
        remove_workspace(copy)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(path: Path) -> str:
    if path.is_symlink():
        return _LINK_MARK + os.readlink(path)
    return _sha256(path)


def manifest(root: Path) -> Dict[str, str]:
    """Huella de cada fichero de la copia o del proyecto: ruta relativa con ``/`` -> sha256."""
    found: Dict[str, str] = {}
    for top in COPY_TOPS:
        start = root / top
        if start.is_file() or start.is_symlink():
            found[top] = _fingerprint(start)
            continue
        for directory, names, files in os.walk(start):
            names[:] = sorted(name for name in names if not _is_ignored(name))
            for name in sorted(name for name in files if not _is_ignored(name)):
                path = Path(directory) / name
                found[path.relative_to(root).as_posix()] = _fingerprint(path)
    return found


def same_code(copy: Path, project_root: Path) -> bool:
    """True si la copia y el proyecto tienen lo mismo, sin contar el estado de trabajo (``mejora/``)."""
    one, other = (
        {path: mark for path, mark in manifest(root).items() if not path.startswith(PROTECTED_PREFIXES)}
        for root in (copy, project_root)
    )
    return one == other


def diff(before: Dict[str, str], after: Dict[str, str]) -> Changes:
    """Lo que ha cambiado entre dos huellas del mismo arbol."""
    created = tuple(sorted(path for path in after if path not in before))
    modified = tuple(sorted(path for path in after if path in before and after[path] != before[path]))
    deleted = tuple(sorted(path for path in before if path not in after))
    links = tuple(path for path in created + modified if after[path].startswith(_LINK_MARK))
    return Changes(created, modified, deleted, links)


def safe_relative(path: str) -> bool:
    """True si ``path`` es una ruta relativa del proyecto: sin ``..``, sin unidad y sin barra inicial."""
    text = str(path or "").replace("\\", "/")
    parts = PurePosixPath(text).parts
    if not text or text.startswith("/") or ":" in text or ".." in parts:
        return False
    return bool(parts) and parts[0] in COPY_TOPS


def normal_path(path: str) -> str:
    """La ruta con ``/`` y sin ``./`` delante ni barra final."""
    return PurePosixPath(str(path or "").replace("\\", "/")).as_posix()


def is_authorized(path: str, authorized: Sequence[str]) -> bool:
    """True si ``path`` es una de las rutas autorizadas o cuelga de una de ellas."""
    return any(path == base or path.startswith(base + "/") for base in map(normal_path, authorized))


def needs_tests(path: str) -> bool:
    """True si tocar ``path`` (fichero o carpeta) exige tests: todo menos documentacion y configuracion."""
    normal = normal_path(path)
    return normal.lower().endswith(".py") or normal.split("/")[0] not in _WITHOUT_TESTS


def violations(changes: Changes, authorized: Sequence[str]) -> List[str]:
    """Motivos por los que estos cambios no pueden pasar al proyecto (vacia si pueden)."""
    problems: List[str] = []
    for path in changes.all:
        if not safe_relative(path):
            problems.append(f"{path}: fuera de lo que se puede tocar")
        elif any(path.startswith(prefix) for prefix in PROTECTED_PREFIXES):
            problems.append(f"{path}: el estado de trabajo solo lo escribe JARVIS")
        elif not is_authorized(path, authorized):
            problems.append(f"{path}: no esta entre las rutas autorizadas del prompt")
    problems.extend(f"{path}: es un enlace simbolico" for path in changes.links)
    return problems


def needs_authorization(changes: Changes) -> List[str]:
    """Cambios que el usuario tiene que aceptar antes: borrados, dependencias, instaladores y controles."""
    sensitive = [
        path for path in changes.written
        if path.lower().startswith(AUTHORIZATION_PREFIXES) or path.lower().endswith(AUTHORIZATION_SUFFIXES)
    ]
    return list(changes.deleted) + sensitive


def syntax_errors(root: Path, paths: Sequence[str]) -> List[str]:
    """Ficheros ``.py`` de ``paths`` que no compilan. No ejecuta nada."""
    errors: List[str] = []
    for path in paths:
        if not path.endswith(".py"):
            continue
        try:
            # Bytes y no texto: Python admite una marca BOM al principio, y la pone PowerShell.
            compile((root / path).read_bytes(), path, "exec")
        except (SyntaxError, ValueError, OSError) as exc:
            errors.append(f"{path}: {exc}")
    return errors


def _inside(project_root: Path, relative: str) -> Path:
    """Ruta real de ``relative`` dentro del proyecto; ``PermissionError`` si se sale."""
    if not safe_relative(relative):
        raise PermissionError(f"Ruta no admitida: {relative}")
    root = project_root.resolve()
    target = (root / relative).resolve()
    if root not in target.parents:
        raise PermissionError(f"La ruta sale del proyecto: {relative}")
    return target


def _read_index(backup: Path) -> List[Dict[str, Any]]:
    index = backup / _INDEX_NAME
    if not index.is_file():
        return []
    entries = json.loads(index.read_text(encoding="utf-8"))
    return entries if isinstance(entries, list) else []


def _note(backup: Path, entries: List[Dict[str, Any]], target: Path, path: str, action: str, new_hash: str) -> None:
    """Antes de tocar un fichero, y una sola vez: copia de lo que hay y, despues, lo que se le va a hacer."""
    if any(entry["ruta"] == path for entry in entries):
        return
    if target.is_file():
        saved = backup / _FILES_DIR / path
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, saved)
    entries.append({"ruta": path, "accion": action, "sha_nuevo": new_hash})
    write_text_atomic(backup / _INDEX_NAME, json.dumps(entries, ensure_ascii=True, indent=1))


def incorporate(
    workspace: Path,
    project_root: Path,
    changes: Changes,
    backup: Path,
    delete: bool = False,
) -> List[str]:
    """Pasa al proyecto los cambios de la copia, con respaldo; devuelve las rutas incorporadas.

    Cada fichero se copia a ``backup`` y se anota en su indice antes de
    tocarlo, se escribe de forma atomica y se relee: si la huella no coincide
    se deshace todo y se lanza (nombrando lo que no se haya podido deshacer).
    Los borrados solo se aplican con ``delete``. Repetirla sobre el mismo
    ``backup`` deja el mismo resultado.
    """
    backup.mkdir(parents=True, exist_ok=True)
    entries = _read_index(backup)
    done: List[str] = []
    try:
        # Primero los borrados: si solo cambian las mayusculas, el fichero que se borra y el que se escribe son el mismo.
        for path in changes.deleted if delete else ():
            target = _inside(project_root, path)
            _note(backup, entries, target, path, DELETED, "")
            target.unlink(missing_ok=True)
            done.append(path)
        for path in changes.written:
            target = _inside(project_root, path)
            source = workspace / path
            new_hash = _sha256(source)
            _note(backup, entries, target, path, MODIFIED if target.is_file() else CREATED, new_hash)
            write_bytes_atomic(target, source.read_bytes())
            shutil.copymode(source, target)
            if _sha256(target) != new_hash:
                raise RuntimeError(f"{path} no quedo como en la copia de trabajo")
            done.append(path)
    except Exception as exc:
        pending = revert(project_root, backup)
        if pending:
            raise RuntimeError(f"{exc}. No se han podido devolver a como estaban: {', '.join(pending)}") from exc
        raise
    return done


def _undo(project_root: Path, backup: Path, entry: Dict[str, Any]) -> bool:
    """Devuelve un fichero a como estaba; False si no se ha podido o si alguien lo ha cambiado despues."""
    path, created = str(entry.get("ruta")), entry.get("accion") == CREATED
    saved = backup / _FILES_DIR / path
    try:
        target = _inside(project_root, path)
        now = _sha256(target) if target.is_file() else ""
        before = "" if created else _sha256(saved)
        if now == before:
            return True
        if now != entry.get("sha_nuevo"):
            return False
        if created:
            target.unlink()
        else:
            write_bytes_atomic(target, saved.read_bytes())
            shutil.copymode(saved, target)
    except OSError as exc:
        logger.warning("No se pudo deshacer el cambio de %s: %s", path, exc)
        return False
    return True


def revert(project_root: Path, backup: Path) -> List[str]:
    """Deshace lo anotado en ``backup``; devuelve las rutas que no se han podido devolver a como estaban.

    Un fichero solo se toca si sigue siendo el que se escribio: lo que alguien
    haya cambiado despues se deja. El que falla no impide deshacer los demas.
    Con todo deshecho el indice se retira: repetirlo ya no toca nada.
    """
    entries = _read_index(backup)
    pending = [str(entry.get("ruta")) for entry in reversed(entries) if not _undo(project_root, backup, entry)]
    if entries and not pending:
        os.replace(backup / _INDEX_NAME, backup / _UNDONE_NAME)
    return pending


def replace_verified(path: Path, text: str, backup: Path) -> None:
    """Sustituye el contenido de ``path`` guardando antes una copia y comprobando lo escrito.

    Para los ficheros de estado de ``mejora/``. Si al releer no esta lo que
    se escribio, se restaura la copia y se lanza.
    """
    backup.mkdir(parents=True, exist_ok=True)
    saved = backup / path.name
    if path.is_file() and not saved.exists():
        shutil.copy2(path, saved)
    write_text_atomic(path, text)
    if path.read_text(encoding="utf-8") != text:
        if saved.is_file():
            write_bytes_atomic(path, saved.read_bytes())
        raise RuntimeError(f"{path.name} no quedo como se escribio; se ha restaurado la copia")


__all__ = [
    "COPY_TOPS", "KNOWLEDGE_DIR", "IGNORED_NAMES", "PROTECTED_PREFIXES", "AUTHORIZATION_PREFIXES",
    "AUTHORIZATION_SUFFIXES", "WORKSPACE_PREFIX", "CREATED", "MODIFIED", "DELETED", "Changes", "free_workspace_path",
    "create_workspace", "remove_workspace", "remove_workspaces", "manifest", "same_code", "diff", "safe_relative",
    "normal_path", "is_authorized", "needs_tests", "violations", "needs_authorization", "syntax_errors", "incorporate",
    "revert", "replace_verified",
]
