"""
Operacion de automejora: su estado, su cola de prompts y el cerrojo (19.2, 19.3, 20.14).

Una operacion es un diccionario que se guarda entero en un JSON despues de
cada paso, para poder reanudarla tras un corte. Solo puede haber una en
marcha: lo garantiza un cerrojo con el PID de quien la lleva.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from src.automejora.puntero import NO_UNIT, Pointer
from src.core.atomic_write import write_text_atomic
from src.core.log import get_logger

logger = get_logger(__name__)

SCHEMA = 1

# Estado de la operacion: solo estas transiciones.
READY, EXECUTING, COMPLETED, ERROR = "READY", "EXECUTING", "COMPLETED", "ERROR"
TRANSITIONS = {READY: (EXECUTING,), EXECUTING: (COMPLETED, ERROR), COMPLETED: (READY,), ERROR: (READY,)}

# Estado de cada prompt de la cola.
QUEUED, SENT, COLLECTED, CLOSED, ITEM_BLOCKED = "EN_COLA", "ENVIADO", "RECOGIDO", "CERRADO", "BLOQUEADO"

# Paso por el que va la operacion.
STEP_REQUEST, STEP_PROPOSAL, STEP_QUEUE, STEP_CLOSING = "solicitud", "propuesta", "cola", "cierre"
STEP_CLOSED, STEP_CANCELLED, STEP_CLARIFICATION = "cerrada", "cancelada", "aclaracion"
TERMINAL_STEPS = (STEP_CLOSED, STEP_CANCELLED, STEP_CLARIFICATION)

MODE_ACTIVE_LEAF, MODE_NEW_UNITS = "hoja_activa", "unidades_nuevas"

MAX_ATTEMPTS = 2
# Fallos tras los que tiene sentido repetir el prompt en una copia limpia.
RETRYABLE_CAUSES = ("timeout", "need_new_chat", "ventana_cerrada", "tests_fallidos", "sintaxis", "copia_cambiada")
CONTINUE, RETRY, STOP = "CONTINUAR", "REINTENTAR", "BLOQUEAR"


class InvalidTransition(RuntimeError):
    """Cambio de estado que la maquina no permite."""


class Busy(RuntimeError):
    """Ya hay una operacion en marcha en otro proceso."""


class OperationCorrupt(RuntimeError):
    """El fichero de la operacion no se puede leer; se ha apartado con otro nombre."""


def new_operation(explanation: str, pointer: Pointer, pid: int, stamp: str) -> Dict[str, Any]:
    """Operacion recien creada, en su primer paso y lista para ejecutar."""
    return {
        "schema": SCHEMA,
        "id": f"mej-{stamp}-{uuid.uuid4().hex[:4]}",
        "explicacion": explanation,
        "creada": stamp,
        "actualizada": stamp,
        "pid": int(pid),
        "paso": STEP_REQUEST,
        "estado": READY,
        "modo": MODE_NEW_UNITS if pointer.unit == NO_UNIT else MODE_ACTIVE_LEAF,
        "causa": None,
        "puntero_inicial": asdict(pointer),
        "uso": {"tokens_estimados": 0, "tokens_reales": 0, "llamadas": 0, "razonamiento": "no_confirmado"},
        "workspace": "",
        "prompts": [],
        "unidades": [],
    }


def load(path: Path) -> Optional[Dict[str, Any]]:
    """La operacion guardada, o None si no hay ninguna.

    Un fichero ilegible o de otro esquema no se pisa ni se sigue: se aparta
    con otro nombre y se lanza ``OperationCorrupt``. La siguiente vez ya no esta.
    """
    if not path.is_file():
        return None
    try:
        operation = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        # Un antivirus que lo mira un momento no lo estropea: apartarlo perderia la mejora.
        raise OperationCorrupt(
            f"Ahora mismo no puedo leer la mejora que estaba a medias ({exc}). Repite la orden en un momento.") from exc
    except ValueError as exc:
        operation, problem = None, str(exc)
    else:
        problem = "no es una operacion de este esquema"
    if isinstance(operation, dict) and operation.get("schema") == SCHEMA:
        return operation
    aside = path.with_name(f"{path.name}.corrupto-{time.strftime('%Y%m%dT%H%M%S')}")
    os.replace(path, aside)
    raise OperationCorrupt(
        f"No se puede leer la mejora que estaba a medias ({problem}). La he apartado como {aside.name}; "
        "repite la orden para empezar otra.")


def save(path: Path, operation: Dict[str, Any]) -> None:
    """Guarda la operacion entera sin dejar nunca el fichero a medias."""
    operation["actualizada"] = time.strftime("%Y%m%dT%H%M%S")
    write_text_atomic(path, json.dumps(operation, ensure_ascii=True, indent=1, sort_keys=True))


def is_active(operation: Optional[Dict[str, Any]]) -> bool:
    """True si la operacion existe y no ha llegado a un paso final."""
    return bool(operation) and operation.get("paso") not in TERMINAL_STEPS


def transition(operation: Dict[str, Any], state: str) -> None:
    """Cambia el estado si la maquina lo permite; si no, ``InvalidTransition`` y nada cambia."""
    current = operation.get("estado")
    if state not in TRANSITIONS.get(str(current), ()):
        raise InvalidTransition(f"No se puede pasar de {current} a {state}")
    operation["estado"] = state


def queue_items(package: Dict[str, Any], unit_ids: Sequence[str]) -> List[Dict[str, Any]]:
    """Cola de la operacion: los prompts del paquete, en su orden, con su unidad y sin enviar.

    ``unit_ids`` trae la unidad de cada prompt (la hoja activa repetida, o una
    hoja nueva por prompt).
    """
    prompts = list(package.get("prompts") or [])
    if len(unit_ids) != len(prompts):
        raise ValueError("Hace falta una unidad por cada prompt")
    return [
        dict(prompt, unidad=unit, estado=QUEUED, intentos=0, envio="", base={}, cambios=[], tests_resultado="",
             causa=None)
        for prompt, unit in zip(prompts, unit_ids)
    ]


def next_dispatchable(operation: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """El siguiente prompt que se puede enviar, o None.

    Nunca hay dos a la vez: con la operacion fuera de READY, o con un prompt
    enviado o recogido sin cerrar, no se despacha nada. Un prompt solo sale
    cuando todos aquellos de los que depende estan cerrados.
    """
    items = operation.get("prompts") or []
    if operation.get("estado") != READY or any(item.get("estado") in (SENT, COLLECTED) for item in items):
        return None
    closed = {item.get("id") for item in items if item.get("estado") == CLOSED}
    for item in items:
        if item.get("estado") == QUEUED and set(item.get("depende_de") or []) <= closed:
            return item
    return None


def send_id(operation: Dict[str, Any], item: Dict[str, Any]) -> str:
    """Identificador del envio: cambia con cada intento, para no confundir un resultado antiguo."""
    return "%s-%s-%d" % (operation["id"], item["id"], int(item.get("intentos", 0)) + 1)


def decide(item: Dict[str, Any], cause: Optional[str]) -> str:
    """Que hacer tras un prompt: seguir, repetirlo en una copia limpia o parar la cola."""
    if not cause:
        return CONTINUE
    # ``intentos`` cuenta los reintentos ya hechos: con este fallo van ``intentos + 1`` envios.
    if cause in RETRYABLE_CAUSES and int(item.get("intentos", 0)) + 1 < MAX_ATTEMPTS:
        return RETRY
    return STOP


def acquire(lock: Path, pid: int, alive: Callable[[int], bool]) -> None:
    """Toma el cerrojo para ``pid``; ``Busy`` si lo tiene otro proceso que sigue vivo."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            descriptor = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            owner = _lock_owner(lock)
            if owner == int(pid):
                return
            if owner is not None and alive(owner):
                raise Busy(f"Ya hay una mejora en marcha (proceso {owner})") from None
            # El proceso que lo tenia ya no existe: el cerrojo se queda libre.
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(str(int(pid)))
        return
    raise Busy("No se pudo tomar el cerrojo de la mejora")


def release(lock: Path, pid: int) -> None:
    """Suelta el cerrojo solo si es de ``pid``."""
    if _lock_owner(lock) == int(pid):
        lock.unlink(missing_ok=True)


def _lock_owner(lock: Path) -> Optional[int]:
    try:
        return int(lock.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


__all__ = [
    "SCHEMA", "READY", "EXECUTING", "COMPLETED", "ERROR", "TRANSITIONS", "QUEUED", "SENT", "COLLECTED",
    "CLOSED", "ITEM_BLOCKED", "STEP_REQUEST", "STEP_PROPOSAL", "STEP_QUEUE", "STEP_CLOSING", "STEP_CLOSED",
    "STEP_CANCELLED", "STEP_CLARIFICATION", "TERMINAL_STEPS", "MODE_ACTIVE_LEAF", "MODE_NEW_UNITS",
    "MAX_ATTEMPTS", "RETRYABLE_CAUSES", "CONTINUE", "RETRY", "STOP", "InvalidTransition", "Busy",
    "OperationCorrupt", "new_operation", "load", "save", "is_active", "transition", "queue_items",
    "next_dispatchable", "send_id", "decide", "acquire", "release",
]
