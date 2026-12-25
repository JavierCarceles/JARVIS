"""
Puntero persistente de trabajo: los cuatro campos de ``mejora/prompt_mejoraActual.txt`` (19.5).

Se lee del primer bloque del fichero (hasta la primera linea en blanco) y se
escribe cambiando solo esas cuatro lineas. Nada se adivina: un campo que
falta, que se repite o que no encaja es un error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

FIELDS = ("CURRENT_PHASE", "CURRENT_WORK_UNIT", "CURRENT_WORK_STATUS", "LAST_COMPLETED_UNIT")
PENDING, IN_PROGRESS, BLOCKED = "PENDIENTE", "EN PROCESO", "BLOQUEADA"
STATES = (PENDING, IN_PROGRESS, BLOCKED)
# Sin hoja activa (se acabaron las del roadmap).
NO_UNIT = "NINGUNA"


class PointerError(ValueError):
    """El puntero no se puede leer o la transicion pedida no esta permitida."""


@dataclass(frozen=True)
class Pointer:
    """Estado de trabajo: fase, hoja activa, su estado y la ultima hoja cerrada."""

    phase: str
    unit: str
    status: str
    last_completed: str


def is_unit_id(value: str) -> bool:
    """True si ``value`` es un identificador de unidad: numeros separados por puntos."""
    parts = str(value or "").split(".")
    return all(part.isdigit() for part in parts)


def _valid_unit(value: str) -> bool:
    return value == NO_UNIT or is_unit_id(value)


def _block_lines(text: str) -> List[int]:
    """Indices de las lineas del primer bloque del fichero (hasta la primera en blanco)."""
    indexes: List[int] = []
    for index, line in enumerate(text.split("\n")):
        if line.strip():
            indexes.append(index)
        elif indexes:
            break
    return indexes


def _field_of(line: str) -> Optional[str]:
    name = line.partition(":")[0].strip()
    return name if name in FIELDS and ":" in line else None


def read_pointer(text: str) -> Pointer:
    """Los cuatro campos del puntero; ``PointerError`` si no estan exactamente una vez y bien formados."""
    lines = str(text or "").split("\n")
    values: Dict[str, str] = {}
    for index in _block_lines(str(text or "")):
        name = _field_of(lines[index])
        if name is None:
            continue
        if name in values:
            raise PointerError(f"El campo {name} esta repetido en el puntero")
        values[name] = lines[index].partition(":")[2].strip()
    missing = [name for name in FIELDS if name not in values]
    if missing:
        raise PointerError("Faltan campos en el puntero: " + ", ".join(missing))
    pointer = Pointer(*(values[name] for name in FIELDS))
    _check(pointer)
    return pointer


def _check(pointer: Pointer) -> None:
    if pointer.status not in STATES:
        raise PointerError(f"Estado de trabajo desconocido: {pointer.status}")
    if not pointer.phase or not _valid_unit(pointer.unit) or not _valid_unit(pointer.last_completed):
        raise PointerError("El puntero tiene una fase o una unidad que no son validas")


def write_pointer(text: str, pointer: Pointer) -> str:
    """El mismo texto con solo las cuatro lineas del puntero cambiadas."""
    read_pointer(text)  # el fichero de partida tiene que ser un puntero valido
    _check(pointer)
    new_values: Dict[str, str] = dict(zip(FIELDS, (pointer.phase, pointer.unit, pointer.status, pointer.last_completed)))
    lines = text.split("\n")
    for index in _block_lines(text):
        name = _field_of(lines[index])
        if name is not None:
            ending = "\r" if lines[index].endswith("\r") else ""
            lines[index] = f"{name}: {new_values[name]}{ending}"
    return "\n".join(lines)


def phase_of(unit: str) -> str:
    """Fase de una unidad: sus dos primeros componentes si tiene tres o mas (``3.8.6`` -> ``3.8``)."""
    if unit == NO_UNIT:
        return NO_UNIT
    parts = unit.split(".")
    return ".".join(parts[:2]) if len(parts) >= 3 else parts[0]


def begin(pointer: Pointer) -> Pointer:
    """La hoja activa pasa a EN PROCESO (o sigue en el: reanudar es la misma hoja)."""
    if pointer.unit == NO_UNIT:
        raise PointerError("No hay ninguna hoja activa que empezar")
    return Pointer(pointer.phase, pointer.unit, IN_PROGRESS, pointer.last_completed)


def close(pointer: Pointer, next_unit: Optional[str]) -> Pointer:
    """Cierra la hoja EN PROCESO y deja la siguiente PENDIENTE (``NINGUNA`` si no hay mas)."""
    if pointer.status != IN_PROGRESS or pointer.unit == NO_UNIT:
        raise PointerError(f"Solo se cierra una hoja EN PROCESO (esta {pointer.status})")
    following = next_unit or NO_UNIT
    if not _valid_unit(following) or following == pointer.unit:
        raise PointerError(f"La siguiente hoja no es valida: {following}")
    return Pointer(phase_of(following), following, PENDING, pointer.unit)


def block(pointer: Pointer) -> Pointer:
    """La hoja EN PROCESO queda BLOQUEADA, sin avanzar."""
    if pointer.status != IN_PROGRESS or pointer.unit == NO_UNIT:
        raise PointerError(f"Solo se bloquea una hoja EN PROCESO (esta {pointer.status})")
    return Pointer(pointer.phase, pointer.unit, BLOCKED, pointer.last_completed)


__all__ = [
    "FIELDS", "PENDING", "IN_PROGRESS", "BLOCKED", "STATES", "NO_UNIT", "PointerError", "Pointer",
    "is_unit_id", "read_pointer", "write_pointer", "phase_of", "begin", "close", "block",
]
