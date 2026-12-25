"""
Lectura del roadmap y de los registros de ``mejora/`` (19.3, 19.16, 20.2, 20.11).

El roadmap se recorre linea a linea: una unidad es una linea que empieza por su
identificador (numeros con puntos) seguido de ``[DIFICULTAD: ...``. Una hoja
es una unidad sin hijas. Todo es texto: aqui no se escribe ningun fichero.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.automejora.puntero import NO_UNIT, is_unit_id

_DIFFICULTY_MARK = " [DIFICULTAD: "
_DONE_MARKS = ("[IMPLEMENTADA", "[COMPLETADO")
_PHASE_PREFIX = "FASE "
RECORD_HEADER = "REGISTRO DE UNIDAD: "
_FINAL_STATE = "ESTADO FINAL: "
IMPLEMENTED, NOT_IMPLEMENTED = "IMPLEMENTADA", "NO IMPLEMENTADA"


def _unit_of(line: str) -> Optional[str]:
    """Identificador de la unidad que declara ``line``, o None."""
    head, mark, _ = line.partition(_DIFFICULTY_MARK)
    unit = head.strip()
    return unit if mark and "." in unit and is_unit_id(unit) else None


def units(text: str) -> List[Tuple[str, bool]]:
    """Unidades del roadmap en orden de fichero, cada una con si lleva la marca de hecha."""
    found: List[Tuple[str, bool]] = []
    for line in str(text or "").split("\n"):
        unit = _unit_of(line)
        if unit is not None:
            found.append((unit, any(mark in line for mark in _DONE_MARKS)))
    return found


def leaves(text: str) -> List[str]:
    """Unidades sin hijas, en orden de fichero."""
    ids = [unit for unit, _ in units(text)]
    parents = set()
    for unit in ids:
        parts = unit.split(".")
        parents.update(".".join(parts[:size]) for size in range(1, len(parts)))
    return [unit for unit in ids if unit not in parents]


def next_leaf(text: str, unit: str) -> Optional[str]:
    """Primera hoja posterior a ``unit`` en el fichero que no lleva la marca de hecha."""
    done = {name for name, marked in units(text) if marked}
    order = leaves(text)
    if unit not in order:
        return None
    return next((leaf for leaf in order[order.index(unit) + 1:] if leaf not in done), None)


def branch(text: str, unit: str) -> str:
    """Lineas del padre de ``unit`` y de todas las unidades que cuelgan de el."""
    if unit == NO_UNIT or "." not in unit:
        return ""
    parent = unit.rsplit(".", 1)[0]
    chosen = [
        line for line in str(text or "").split("\n")
        if (_unit_of(line) or "") == parent or (_unit_of(line) or "").startswith(parent + ".")
    ]
    return "\n".join(chosen)


def to_ascii(text: str) -> str:
    """El texto sin acentos; lo que siga sin ser ASCII queda como ``?``."""
    plain = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(character for character in plain if not unicodedata.combining(character))
    return plain.encode("ascii", "replace").decode("ascii")


def _last_phase_number(text: str) -> int:
    numbers = [0]
    for line in str(text or "").split("\n"):
        head = line.partition(_DIFFICULTY_MARK)[0]
        if head.startswith(_PHASE_PREFIX) and head[len(_PHASE_PREFIX):].strip().isdigit():
            numbers.append(int(head[len(_PHASE_PREFIX):].strip()))
    return max(numbers)


def improvement_block(text: str, title: str, items: Sequence[Tuple[str, int]]) -> Tuple[str, List[str]]:
    """Bloque de una fase nueva para anadir al final del roadmap, y los identificadores de sus hojas.

    ``items`` son ``(objetivo, dificultad)``. La fase es la siguiente a la
    ultima del roadmap y sus hojas van numeradas en orden: la numeracion la
    pone JARVIS, no el proveedor.
    """
    if not items:
        raise ValueError("Una fase nueva necesita al menos una hoja")
    number = _last_phase_number(text) + 1
    difficulties = [max(1, min(10, int(difficulty))) for _, difficulty in items]
    lines = [f"FASE {number}{_DIFFICULTY_MARK}{max(difficulties)}/10] - MEJORA: {_one_line(title)}", ""]
    ids: List[str] = []
    for position, (objective, _) in enumerate(items, 1):
        unit = f"{number}.{position}"
        ids.append(unit)
        lines.append(f"{unit}{_DIFFICULTY_MARK}{difficulties[position - 1]}/10] {_one_line(objective)}")
    return "\n".join(lines) + "\n", ids


def _one_line(text: str) -> str:
    return " ".join(to_ascii(text).split())


def record(
    unit: str,
    objective: str,
    files: Sequence[str],
    tests: str,
    evidence: str,
    state: str,
    pending: str,
    today: str,
) -> str:
    """Registro de unidad con los campos y el orden que fijan las reglas del proyecto.

    ``state`` solo puede ser ``IMPLEMENTADA`` o ``NO IMPLEMENTADA``: lo que no
    se pudo comprobar se dice en ``pending`` y en ``evidence``, no en el estado.
    """
    if state not in (IMPLEMENTED, NOT_IMPLEMENTED):
        raise ValueError(f"Estado final no admitido en un registro: {state}")
    listed = "; ".join(f"`{path}`" for path in files) or "NA"
    fields = [
        RECORD_HEADER + unit,
        "FECHA: " + today,
        "OBJETIVO: " + _one_line(objective),
        "TIPO DE TRABAJO: IMPLEMENTACION; TEST",
        "CAMBIOS / HALLAZGOS: Ciclo de automejora: cambios validados en una copia aislada e incorporados con respaldo.",
        "ARCHIVOS MODIFICADOS: " + listed,
        "TESTS Y RESULTADOS: " + (_one_line(tests) or "NE"),
        "VERIFICACION: SINTAXIS: OK; MAIN.PY: NE; COMPORTAMIENTO / INTEGRACION REAL: " + (_one_line(evidence) or "NV"),
        "DISCREPANCIAS: NINGUNA",
        "PENDIENTES: " + (_one_line(pending) or "NINGUNO"),
        f"{_FINAL_STATE}{unit} - {state}",
    ]
    return "\n".join(fields) + "\n"


def audit_phases(roadmap_text: str, records_text: str) -> List[Dict[str, Any]]:
    """Lo anotado de cada fase: hojas, hojas marcadas y el estado final de su registro, si lo tiene.

    Informa de lo que dicen los ficheros; nunca afirma que una fase este
    completa (``verificada`` es siempre False) ni escribe nada.
    """
    states = _recorded_states(records_text)
    marked = dict(units(roadmap_text))
    by_phase: Dict[str, List[str]] = {}
    for leaf in leaves(roadmap_text):
        by_phase.setdefault(leaf.split(".")[0], []).append(leaf)
    return [
        {
            "fase": phase,
            "hojas": len(phase_leaves),
            "hojas_marcadas": sum(1 for leaf in phase_leaves if marked.get(leaf)),
            "registro": states.get(phase),
            "verificada": False,
        }
        for phase, phase_leaves in by_phase.items()
    ]


def _recorded_states(records_text: str) -> Dict[str, str]:
    """Fase -> estado final del registro que la nombra como ``FASE N``."""
    states: Dict[str, str] = {}
    for line in str(records_text or "").split("\n"):
        if not line.startswith(_FINAL_STATE + _PHASE_PREFIX):
            continue
        phase, _, state = line[len(_FINAL_STATE) + len(_PHASE_PREFIX):].partition(" - ")
        if phase.strip().isdigit():
            states.setdefault(phase.strip(), state.strip())
    return states


__all__ = [
    "RECORD_HEADER", "IMPLEMENTED", "NOT_IMPLEMENTED", "units", "leaves", "next_leaf", "branch",
    "to_ascii", "improvement_block", "record", "audit_phases",
]
