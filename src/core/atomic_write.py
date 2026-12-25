"""Ficheros de datos seguros: nunca queda uno a medias ni se pisa uno que no se pudo leer."""

from __future__ import annotations

import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Union

from src.core.log import get_logger

logger = get_logger(__name__)


def write_text_atomic(target: Path, content: str) -> int:
    """Escribe ``content`` (UTF-8) en ``target`` y devuelve los bytes escritos."""
    return write_bytes_atomic(target, content.encode("utf-8"))


def write_bytes_atomic(target: Path, data: bytes) -> int:
    """Escribe ``data`` en ``target`` y devuelve los bytes escritos.

    Se escribe en un temporal de la misma carpeta y se reemplaza al final: si
    algo falla a mitad, ``target`` conserva lo que tenia y el temporal se borra.
    Los permisos que tuviera ``target`` se conservan.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".tmp_", suffix=target.suffix, dir=str(target.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if target.exists():
            # mkstemp lo crea solo para su dueno y sin ejecucion: un .command dejaria de poder abrirse.
            os.chmod(temporary, stat.S_IMODE(target.stat().st_mode) | stat.S_IWUSR)
        replace_file(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError as exc:
            logger.debug("No se pudo borrar el temporal %s: %s", temporary, exc)
        raise
    return len(data)


def replace_file(source: Union[str, Path], target: Path) -> None:
    """``os.replace`` con paciencia: en Windows un antivirus o la nube tienen abierto el fichero un instante."""
    for pause in (0.05, 0.1, 0.2, 0.4):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            time.sleep(pause)
    os.replace(source, target)


def set_aside_unreadable(path: Path, reason: Any) -> bool:
    """Que hacer con un fichero propio que no se ha podido leer. Devuelve si se puede guardar en su sitio.

    Si esta estropeado se aparta con otro nombre: el siguiente guardado lo
    pisaria. Si el fallo es del sistema (``OSError``: lo tiene bloqueado un
    antivirus o la nube) puede estar perfectamente: se deja donde esta y no hay
    que guardar encima, porque se perderia lo que tiene.
    """
    if isinstance(reason, OSError):
        logger.warning("%s no se puede leer ahora (%s): no se guardara encima", path.name, reason)
        return False
    aside = path.with_name(f"{path.name}.corrupto-{int(time.time())}")
    try:
        os.replace(path, aside)
    except OSError as exc:
        logger.warning("No se pudo apartar %s, que no se puede leer (%s): %s", path.name, reason, exc)
        return False
    logger.warning("%s no se puede leer (%s): se aparta como %s", path.name, reason, aside.name)
    return True


__all__ = ["write_text_atomic", "write_bytes_atomic", "replace_file", "set_aside_unreadable"]
