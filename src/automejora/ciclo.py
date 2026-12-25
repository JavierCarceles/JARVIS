"""
Ciclo de automejora: de la orden de voz a los cambios aplicados y el puntero al dia (19, 20).

Un ciclo es una operacion que avanza paso a paso (solicitud, propuesta, cola,
cierre) y se guarda despues de cada uno: si se corta, la misma orden la
reanuda donde estaba. Corre en el hilo del bucle de voz, asi que mientras
dura JARVIS no hace otra cosa. Las fronteras con el exterior (proveedor,
asistente, ejecucion de tests, preguntar al usuario) llegan en ``Deps``; aqui
solo se decide con hechos: huellas de ficheros y el resultado de los tests.

Un ciclo termina y no empieza otro: cada orden de voz es un ciclo.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from src.automejora import operacion, roadmap, workspace
from src.automejora.operacion import (
    CLOSED,
    COLLECTED,
    EXECUTING,
    ITEM_BLOCKED,
    QUEUED,
    READY,
    SENT,
    STEP_CANCELLED,
    STEP_CLARIFICATION,
    STEP_CLOSED,
    STEP_CLOSING,
    STEP_PROPOSAL,
    STEP_QUEUE,
    STEP_REQUEST,
)
from src.automejora.orden import has_explanation, parse_improvement_order, without_private_data
from src.automejora.paquete import PROMPT_KEYS, PackageError, consumers_of, extract_package, final_prompt, validate_package
from src.automejora.puntero import IN_PROGRESS, NO_UNIT, PENDING, Pointer, PointerError, begin, block, close, phase_of, read_pointer, write_pointer
from src.automejora.solicitud import ContextError, build_request
from src.core.log import get_logger
from src.core.operation_errors import redact_text

logger = get_logger(__name__)

POLL_SECONDS = 5.0
PROMPT_TIMEOUT = 1800.0
TEST_TIMEOUT = 900.0
DEFAULT_REQUEST_BUDGET = 120000

POINTER_FILE = "mejora/prompt_mejoraActual.txt"
ROADMAP_FILE = "mejora/prompt_JARVIS_roadmap.txt"
RULES_FILE = "mejora/prompt_JARVIS_reglas.txt"
RECORDS_FILE = "mejora/prompt_JARVIS_registros.txt"
README_FILE = "docs/readme/README.md"
SETTINGS_FILE = "config/automejora.json"
LOCK_NAME = "cerrojo"

NOT_VERIFIED = "NO VERIFICADA"
_RESULT_DONE, _RESULT_NEW_CHAT = "COMPLETED", "NEED_NEW_CHAT"
_CANCELLED = "cancelado"
# Variables que ni la instancia del asistente ni los tests de la copia deben heredar.
_HIDDEN_VARIABLES = ("OPENAI_API_KEY", "JARVIS_TEST_GUI_REAL")


@dataclass
class Deps:
    """Todo lo que el ciclo necesita del exterior."""

    project_root: Path
    data_dir: Path
    provider: Callable[[str, int], Any]                     # (solicitud, tokens gastados) -> ProviderReply
    assistant: Any                                          # audit(), open(copia), send(linea), alive(), close()
    run_tests: Callable[[Path, Sequence[str]], Tuple[bool, str]]
    ask: Callable[[str], bool]
    process_alive: Callable[[int], bool]
    request_budget: int = DEFAULT_REQUEST_BUDGET
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    cancel: threading.Event = field(default_factory=threading.Event)

    # -- rutas ---------------------------------------------------------------
    @property
    def operation_file(self) -> Path:
        return self.data_dir / "operacion.json"

    @property
    def lock_file(self) -> Path:
        return self.data_dir / LOCK_NAME

    def file(self, relative: str) -> Path:
        return self.project_root / relative

    def folder(self, operation: Dict[str, Any]) -> Path:
        """Carpeta de la operacion: solicitud, respuesta, respaldos e informe."""
        return self.data_dir / str(operation["id"])


# ---------------------------------------------------------------------------
# Lectura y escritura del estado de trabajo
# ---------------------------------------------------------------------------


def _read(deps: Deps, relative: str) -> str:
    return deps.file(relative).read_text(encoding="utf-8")


def _pointer(deps: Deps) -> Pointer:
    return read_pointer(_read(deps, POINTER_FILE))


def _write_state(deps: Deps, operation: Dict[str, Any], relative: str, text: str) -> None:
    """Sustituye un fichero de ``mejora/`` guardando antes su copia en la carpeta de la operacion."""
    workspace.replace_verified(deps.file(relative), text, deps.folder(operation) / "mejora")


def _set_pointer(deps: Deps, operation: Dict[str, Any], pointer: Pointer) -> None:
    _write_state(deps, operation, POINTER_FILE, write_pointer(_read(deps, POINTER_FILE), pointer))


def _stop(operation: Dict[str, Any], cause: str, final: bool = False) -> None:
    """Para la operacion con su motivo; ``final`` la deja sin posibilidad de reanudarla."""
    operation["causa"] = cause
    if final:
        operation["paso"] = STEP_CANCELLED
    logger.warning("Automejora %s detenida: %s", operation.get("id"), cause)


# ---------------------------------------------------------------------------
# Paso 1: solicitud
# ---------------------------------------------------------------------------


def _step_request(operation: Dict[str, Any], deps: Deps) -> None:
    try:
        pointer = _pointer(deps)
    except PointerError as exc:
        _stop(operation, f"El puntero de trabajo no se puede leer: {exc}", final=True)
        return
    roadmap_text = _read(deps, ROADMAP_FILE)
    if pointer.unit != NO_UNIT and pointer.unit not in roadmap.leaves(roadmap_text):
        _stop(operation, f"La unidad activa {pointer.unit} no es una hoja del roadmap", final=True)
        return
    operation["modo"] = operacion.MODE_NEW_UNITS if pointer.unit == NO_UNIT else operacion.MODE_ACTIVE_LEAF
    try:
        request = build_request(
            operation["explicacion"], pointer, roadmap_text, _read(deps, RULES_FILE), _read(deps, README_FILE),
            deps.project_root, deps.request_budget,
        )
    except ContextError as exc:
        _stop(operation, str(exc), final=True)
        return
    folder = deps.folder(operation)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "solicitud.txt").write_text(request.text, encoding="utf-8")
    operation["uso"]["tokens_estimados"] = request.estimated_tokens
    operation["paso"] = STEP_PROPOSAL


# ---------------------------------------------------------------------------
# Paso 2: propuesta del proveedor
# ---------------------------------------------------------------------------


def _step_proposal(operation: Dict[str, Any], deps: Deps) -> None:
    folder = deps.folder(operation)
    usage = operation["uso"]
    reply = deps.provider((folder / "solicitud.txt").read_text(encoding="utf-8"), int(usage["tokens_reales"]))
    usage["llamadas"] += 1
    usage["tokens_reales"] += int(reply.input_tokens) + int(reply.output_tokens)
    usage["razonamiento"] = reply.reasoning
    if not reply.ok:
        # Se puede reanudar: la solicitud ya esta guardada y se vuelve a pedir.
        _stop(operation, f"El proveedor no ha respondido ({reply.code}). {reply.detail}".strip())
        return
    (folder / "respuesta.json").write_text(reply.text, encoding="utf-8")
    package: Dict[str, Any] = {}
    try:
        package = extract_package(reply.text)
        problems = validate_package(package, _pointer(deps), deps.project_root)
    except (PackageError, PointerError) as exc:
        problems = [str(exc)]
    if problems:
        # No se vuelve a preguntar solo: ni gasto repetido ni bucle. El usuario repite la orden.
        _stop(operation, "El paquete de prompts no es valido: " + "; ".join(problems), final=True)
        return
    question = str(package.get("aclaracion") or "").strip()
    if question:
        operation["aclaracion"] = question
        operation["paso"] = STEP_CLARIFICATION
        return
    operation["paquete"] = package
    operation["paso"] = STEP_QUEUE


# ---------------------------------------------------------------------------
# Paso 3: cola de prompts
# ---------------------------------------------------------------------------


def _bind_queue(operation: Dict[str, Any], deps: Deps) -> bool:
    """Monta la cola con la unidad de cada prompt. False si no se puede empezar."""
    reason = deps.assistant.audit()
    if reason:
        # Antes de tocar nada: sin asistente auditado no hay copia, ni roadmap nuevo, ni puntero.
        _stop(operation, reason)
        return False
    prompts = operation["paquete"]["prompts"]
    pointer = _pointer(deps)
    if operation["modo"] == operacion.MODE_NEW_UNITS:
        roadmap_text = _read(deps, ROADMAP_FILE)
        added, units = roadmap.improvement_block(
            roadmap_text, operation["explicacion"][:80], [(p["objetivo"], p["dificultad"]) for p in prompts])
        # El roadmap solo crece por el final.
        _write_state(deps, operation, ROADMAP_FILE, roadmap_text.rstrip("\n") + "\n\n" + added)
        _set_pointer(deps, operation, Pointer(phase_of(units[0]), units[0], PENDING, pointer.last_completed))
    else:
        units = [pointer.unit] * len(prompts)
    operation["prompts"] = operacion.queue_items(operation["paquete"], units)
    # Guardado ya: abrir el asistente tarda, y tras un corte la fase se anadiria otra vez al roadmap.
    operacion.save(deps.operation_file, operation)
    return True


def _ready_workspace(operation: Dict[str, Any], deps: Deps) -> bool:
    """Deja la copia de trabajo creada y el asistente abierto sobre ella. False (con motivo) si no se puede.

    La copia del prompt anterior vale si sigue igual que el proyecto: si alguien
    ha editado algo mientras tanto, se empieza de una que ya lo trae.
    """
    if (deps.assistant.alive() and operation.get("workspace")
            and workspace.same_code(Path(operation["workspace"]), deps.project_root)):
        return True
    deps.assistant.close()
    workspace.remove_workspaces(operation["id"])
    copy = workspace.free_workspace_path(operation["id"])
    workspace.create_workspace(deps.project_root, copy)
    operation["workspace"] = str(copy)
    # Se audita cada vez que se abre: la extension ha podido cambiar desde la ultima.
    reason = deps.assistant.audit() or deps.assistant.open(copy)
    if reason:
        _stop(operation, reason)
    return not reason


def _base_file(deps: Deps, operation: Dict[str, Any], item: Dict[str, Any]) -> Path:
    """Huella de la copia justo antes de enviar el prompt."""
    return deps.folder(operation) / f"base_{item['envio']}.json"


def _backup(deps: Deps, operation: Dict[str, Any], item: Dict[str, Any]) -> Path:
    return deps.folder(operation) / "respaldo" / item["envio"]


def _dispatch(operation: Dict[str, Any], deps: Deps, item: Dict[str, Any]) -> Optional[str]:
    """Envia un prompt al asistente. Devuelve la causa si no se pudo (None si quedo enviado)."""
    pointer = _pointer(deps)
    if item["unidad"] != pointer.unit:
        # El puntero se lee del fichero en cada envio: si alguien lo ha movido, la cola no sigue.
        item["detalle"] = f"el puntero apunta a {pointer.unit} y la cola a {item['unidad']}"
        return "puntero_distinto"
    if pointer.status != IN_PROGRESS:
        _set_pointer(deps, operation, begin(pointer))
    copy = Path(operation["workspace"])
    item["envio"] = operacion.send_id(operation, item)
    _base_file(deps, operation, item).write_text(json.dumps(workspace.manifest(copy)), encoding="utf-8")
    used_by = sorted({user for path in item["rutas"] if path.startswith("src/")
                      for user in consumers_of(path, deps.project_root)})
    prompt = {key: item[key] for key in PROMPT_KEYS}
    failure = "\n".join(str(item.get(key) or "") for key in ("causa", "detalle", "tests_resultado")).strip()
    (copy / ".jarvis").mkdir(exist_ok=True)
    (copy / ".jarvis" / f"prompt_{item['envio']}.md").write_text(
        final_prompt(item["envio"], prompt, used_by, retry_cause=failure), encoding="utf-8")
    item.update(estado=SENT, detalle="", tests_resultado="")
    operacion.transition(operation, EXECUTING)
    # Guardado ANTES de teclear: tras un corte se sabe que este envio pudo salir.
    operacion.save(deps.operation_file, operation)
    reason = deps.assistant.send(f"Lee el fichero .jarvis/prompt_{item['envio']}.md y haz exactamente lo que dice.")
    if reason:
        item["detalle"] = reason
        return "asistente_bloqueado"
    return None


def _result(copy: Path, item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Resultado que el asistente ha dejado para este envio (None si aun no hay uno legible)."""
    try:
        # Bytes: json reconoce UTF-8 con marca y UTF-16, que es como escribe PowerShell.
        data = json.loads((copy / ".jarvis" / f"resultado_{item['envio']}.json").read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("envio") == item["envio"] else None


def _wait(operation: Dict[str, Any], deps: Deps, item: Dict[str, Any]) -> Optional[str]:
    """Espera a que el asistente termine: su fichero de resultado y la copia quieta. Devuelve la causa si falla."""
    copy = Path(operation["workspace"])
    started = deps.clock()
    previous: Optional[Dict[str, str]] = None
    while True:
        result = _result(copy, item)
        if result is not None:
            if result.get("estado") != _RESULT_DONE:
                item["detalle"] = redact_text(str(result.get("resumen") or ""))[:300]
                return "need_new_chat" if result.get("estado") == _RESULT_NEW_CHAT else "asistente_error"
            current = workspace.manifest(copy)
            if current == previous:
                return None
            previous = current
        elif not deps.assistant.alive():
            return "ventana_cerrada"
        if deps.cancel.is_set():
            return _CANCELLED
        if deps.clock() - started > PROMPT_TIMEOUT:
            return "timeout"
        deps.sleep(POLL_SECONDS)


def _review(deps: Deps, item: Dict[str, Any], copy: Path, changes: workspace.Changes) -> Optional[str]:
    """Lo que tiene que cumplir el trabajo del asistente: rutas, sintaxis, tests y permisos. La causa si no vale."""
    problems = workspace.violations(changes, item["rutas"])
    if problems:
        item["detalle"] = "; ".join(problems)[:500]
        return "violacion"
    errors = workspace.syntax_errors(copy, changes.written)
    if errors:
        item["detalle"] = "; ".join(errors)[:500]
        return "sintaxis"
    if item["tests"]:
        passed, output = deps.run_tests(copy, item["tests"])
        item["tests_resultado"] = output[-1000:]
        if not passed:
            return "tests_fallidos"
    elif any(workspace.needs_tests(path) for path in changes.all):
        return "sin_tests"
    sensitive = workspace.needs_authorization(changes)
    if sensitive and not deps.ask(
            "El cambio borra ficheros o toca instaladores, dependencias o los controles de la automejora: %s. Lo permito?"
            % ", ".join(sensitive)):
        return "autorizacion_denegada"
    return None


def _differ(one: Dict[str, str], other: Dict[str, str], paths: Sequence[str]) -> bool:
    return any(one.get(path) != other.get(path) for path in paths)


def _settle(operation: Dict[str, Any], deps: Deps, item: Dict[str, Any]) -> Optional[str]:
    """Comprueba lo que ha hecho el asistente y lo incorpora al proyecto. Devuelve la causa si no vale."""
    item["estado"] = COLLECTED
    operacion.save(deps.operation_file, operation)
    copy = Path(operation["workspace"])
    base = json.loads(_base_file(deps, operation, item).read_text(encoding="utf-8"))
    made = workspace.manifest(copy)
    changes = workspace.diff(base, made)
    cause = _review(deps, item, copy, changes)
    if cause:
        return cause
    # Los tests y la pregunta tardan: solo entra lo que se ha probado, y solo encima de lo que se copio.
    if _differ(workspace.manifest(copy), made, changes.all):
        return "copia_cambiada"
    if _differ(workspace.manifest(deps.project_root), base, changes.all):
        return "proyecto_cambiado"
    workspace.incorporate(copy, deps.project_root, changes, _backup(deps, operation, item), delete=bool(changes.deleted))
    item.update(cambios=list(changes.all), estado=CLOSED, causa=None)
    # Guardado ya: si se corta despues, lo incorporado no se deshace.
    operacion.save(deps.operation_file, operation)
    return None


def _to_ready(operation: Dict[str, Any], failed: bool) -> None:
    if operation["estado"] == EXECUTING:
        operacion.transition(operation, operacion.ERROR if failed else operacion.COMPLETED)
    if operation["estado"] != READY:
        operacion.transition(operation, READY)


def _requeue(item: Dict[str, Any], spent: bool = True) -> None:
    """El prompt vuelve a la cola. ``spent``: cuenta como intento, y el siguiente envio lleva otro numero."""
    item["intentos"] = int(item.get("intentos", 0)) + int(spent)
    item["estado"] = QUEUED


def _after_item(operation: Dict[str, Any], deps: Deps, item: Dict[str, Any], cause: Optional[str]) -> None:
    """Deja la operacion lista para el siguiente prompt, repite este en una copia limpia o para la cola."""
    _to_ready(operation, failed=cause is not None)
    decision = operacion.decide(item, cause)
    if decision == operacion.CONTINUE:
        return
    item["causa"] = cause
    if decision == operacion.RETRY or cause == _CANCELLED:
        # Una cancelacion no gasta intento. Sin ventana, el siguiente envio estrena copia: nada sobre un estado dudoso.
        _requeue(item, spent=cause != _CANCELLED)
        deps.assistant.close()
        return
    item["estado"] = ITEM_BLOCKED
    pointer = _pointer(deps)
    if pointer.unit == item["unidad"] and pointer.status == IN_PROGRESS:
        _set_pointer(deps, operation, block(pointer))
    _stop(operation, f"El prompt {item['id']} no se ha podido aplicar ({cause}). {item.get('detalle', '')}".strip())


def _finished_unit(operation: Dict[str, Any]) -> Optional[str]:
    """Primera unidad con todos sus prompts aplicados que aun no se ha cerrado."""
    skip = {entry["unidad"] for entry in operation["unidades"]}
    skip.update(item["unidad"] for item in operation["prompts"] if item["estado"] != CLOSED)
    return next((item["unidad"] for item in operation["prompts"] if item["unidad"] not in skip), None)


def _close_unit(operation: Dict[str, Any], deps: Deps, unit: str) -> None:
    """Cierra una unidad ya aplicada: registro y puntero a la siguiente hoja.

    Se puede repetir tras un corte: ni el registro se duplica ni el puntero se
    mueve dos veces.
    """
    items = [item for item in operation["prompts"] if item["unidad"] == unit]
    pointer = _pointer(deps)
    # Solo se da por implementado lo que JARVIS ha comprobado: tests ejecutados y sin evidencia real pendiente.
    verified = any(item["tests"] for item in items) and not any(str(item["evidencia_real"]).strip() for item in items)
    if not verified:
        operation["unidades"].append({"unidad": unit, "estado": NOT_VERIFIED})
        if pointer.unit == unit and pointer.status == IN_PROGRESS:
            _set_pointer(deps, operation, block(pointer))
        _stop(operation, f"La unidad {unit} necesita una comprobacion real que JARVIS no puede hacer; queda sin cerrar")
        return
    files = sorted({path for item in items for path in item["cambios"]})
    tests = "UNITARIOS: " + "; ".join(sorted({test for item in items for test in item["tests"]})) + " -> PASSED"
    # La fecha es la de la operacion y no la de hoy: asi el registro es el mismo si se repite otro dia.
    created = str(operation["creada"])
    entry = roadmap.record(unit, items[0]["objetivo"], files, tests, "", roadmap.IMPLEMENTED, "",
                           f"{created[:4]}-{created[4:6]}-{created[6:8]}")
    records = _read(deps, RECORDS_FILE)
    if entry not in records:
        _write_state(deps, operation, RECORDS_FILE, records.rstrip("\n") + "\n\n" + entry)
    if pointer.unit == unit:
        remaining = [item["unidad"] for item in operation["prompts"] if item["estado"] != CLOSED]
        following = remaining[0] if remaining else roadmap.next_leaf(_read(deps, ROADMAP_FILE), unit)
        _set_pointer(deps, operation, close(pointer, following))
    operation["unidades"].append({"unidad": unit, "estado": roadmap.IMPLEMENTED})


def _finish_item(operation: Dict[str, Any], deps: Deps, item: Dict[str, Any], cause: Optional[str]) -> None:
    """Espera, comprueba e incorpora un prompt ya enviado, y decide que sigue."""
    cause = cause or _wait(operation, deps, item) or _settle(operation, deps, item)
    _after_item(operation, deps, item, cause)


def _step_queue(operation: Dict[str, Any], deps: Deps) -> None:
    if not operation["prompts"] and not _bind_queue(operation, deps):
        return
    unit = _finished_unit(operation)
    if unit is not None:
        _close_unit(operation, deps, unit)
        return
    item = operacion.next_dispatchable(operation)
    if item is None:
        if all(entry["estado"] == CLOSED for entry in operation["prompts"]):
            operation["paso"] = STEP_CLOSING
        else:
            _stop(operation, "La cola esta detenida: quedan prompts sin cerrar que no se pueden enviar")
        return
    if _ready_workspace(operation, deps):
        _finish_item(operation, deps, item, _dispatch(operation, deps, item))


def _reconcile(operation: Dict[str, Any], deps: Deps) -> None:
    """Al reanudar: resuelve el prompt que quedo enviado o recogido, sin reenviarlo a ciegas."""
    prompts = operation.get("prompts") or []
    for item in prompts:
        if item["estado"] == ITEM_BLOCKED:
            # El usuario ha dicho que siga: se envia otra vez, desde una copia limpia.
            _requeue(item)
    item = next((entry for entry in prompts if entry["estado"] in (SENT, COLLECTED)), None)
    if item is None:
        if operation["estado"] != READY:
            _to_ready(operation, failed=True)
        return
    if item["estado"] == COLLECTED:
        # Se corto mientras se incorporaba: se deshace lo que hubiera y se vuelve a comprobar entero.
        left = workspace.revert(deps.project_root, _backup(deps, operation, item))
        if left:
            item["detalle"] = "No se han podido devolver a como estaban: " + ", ".join(left)
            _after_item(operation, deps, item, "vuelta_atras_incompleta")
            return
    if _result(Path(operation["workspace"]), item) is None:
        # Ni resultado ni, tras un corte, ventana que lo vaya a dejar: se envia otra vez.
        _to_ready(operation, failed=True)
        _requeue(item)
        return
    _finish_item(operation, deps, item, None)


# ---------------------------------------------------------------------------
# Paso 4: cierre
# ---------------------------------------------------------------------------


def _report(operation: Dict[str, Any], deps: Deps) -> str:
    lines = [f"OPERACION {operation['id']}", f"EXPLICACION: {operation['explicacion']}", ""]
    for item in operation["prompts"]:
        lines.append(f"{item['id']} [{item['estado']}] unidad {item['unidad']}: {item['objetivo']}")
        lines.extend(f"    {path}" for path in item["cambios"])
    lines += ["", "UNIDADES:"] + [f"  {unit['unidad']}: {unit['estado']}" for unit in operation["unidades"]]
    usage = operation["uso"]
    lines += ["", f"TOKENS: {usage['tokens_reales']} reales en {usage['llamadas']} llamadas; "
                  f"razonamiento {usage['razonamiento']}", "", "FASES (lo anotado; nada se da por verificado):"]
    audit = roadmap.audit_phases(_read(deps, ROADMAP_FILE), _read(deps, RECORDS_FILE))
    lines.extend(f"  FASE {row['fase']}: {row['hojas']} hojas, registro: {row['registro'] or 'ninguno'}" for row in audit)
    return "\n".join(lines) + "\n"


def _step_close(operation: Dict[str, Any], deps: Deps) -> None:
    (deps.folder(operation) / "informe.txt").write_text(_report(operation, deps), encoding="utf-8")
    deps.assistant.close()
    workspace.remove_workspaces(operation["id"])
    operation.pop("paquete", None)
    operation["paso"] = STEP_CLOSED


_STEPS: Dict[str, Callable[[Dict[str, Any], Deps], None]] = {
    STEP_REQUEST: _step_request,
    STEP_PROPOSAL: _step_proposal,
    STEP_QUEUE: _step_queue,
    STEP_CLOSING: _step_close,
}


def _spoken(operation: Dict[str, Any], deps: Deps) -> str:
    """Lo que se dice al acabar o al pararse."""
    where = f"data/automejora/{operation['id']}"
    step = operation["paso"]
    if step == STEP_CLOSED:
        done = [unit["unidad"] for unit in operation["unidades"] if unit["estado"] == roadmap.IMPLEMENTED]
        return f"Mejora terminada: {len(operation['prompts'])} pasos aplicados y {len(done)} unidades cerradas. " \
               f"El informe esta en {where}."
    if step == STEP_CLARIFICATION:
        return f"Antes necesito que aclares esto: {operation.get('aclaracion', '')} Repite la orden con mas detalle."
    if step == STEP_CANCELLED:
        return f"No he cambiado nada. {operation.get('causa') or ''}".strip()
    if deps.cancel.is_set() and not operation.get("causa"):
        return "Mejora interrumpida. Lo hecho hasta ahora esta guardado y se puede continuar con la misma orden."
    return f"La mejora se ha parado. {operation.get('causa') or ''} Lo ya aplicado tiene copia en {where}; " \
           "repite la orden para continuar."


def run(operation: Dict[str, Any], deps: Deps) -> str:
    """Avanza la operacion hasta que termina, se para con un motivo o se cancela; devuelve lo que hay que decir."""
    try:
        _reconcile(operation, deps)
        while (operation["paso"] not in operacion.TERMINAL_STEPS and not operation.get("causa")
               and not deps.cancel.is_set()):
            _STEPS[operation["paso"]](operation, deps)
            operacion.save(deps.operation_file, operation)
    except Exception as exc:
        logger.exception("Automejora %s: error inesperado", operation.get("id"))
        _stop(operation, f"Error inesperado: {redact_text(str(exc))[:300]}")
    finally:
        # Ninguna ventana se queda trabajando sola: la siguiente orden no sabria cual es.
        deps.assistant.close()
    operacion.save(deps.operation_file, operation)
    return _spoken(operation, deps)


# ---------------------------------------------------------------------------
# Entrada: la orden de voz
# ---------------------------------------------------------------------------


def load_settings(project_root: Path) -> Dict[str, Any]:
    """Configuracion de ``config/automejora.json``; vacia si falta o no se puede leer (todo sin configurar)."""
    try:
        data = json.loads((project_root / SETTINGS_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        logger.warning("No se pudo leer %s: %s", SETTINGS_FILE, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _process_alive(pid: int, lock: Path) -> bool:
    """True si sigue vivo el proceso que cogio ``lock``. Sin psutil se da por vivo: mejor negar el cerrojo que pisarlo."""
    try:
        import psutil
    except ImportError:
        return True
    try:
        # Un proceso mas nuevo que el cerrojo es otro programa que ha heredado el numero.
        return psutil.Process(int(pid)).create_time() <= lock.stat().st_mtime
    except (psutil.Error, OSError):
        return False


def _run_pytest(copy: Path, tests: Sequence[str]) -> Tuple[bool, str]:
    """FRONTERA: ejecuta en la copia los tests indicados. Devuelve si pasaron y el final de la salida."""
    environment = {name: value for name, value in os.environ.items() if name not in _HIDDEN_VARIABLES}
    # A un fichero y no a una tuberia: al agotarse el tiempo, un proceso hijo de los tests la dejaria abierta para siempre.
    with tempfile.TemporaryFile() as output:
        try:
            finished = subprocess.run(
                [sys.executable, "-m", "pytest", *tests, "-q"], cwd=str(copy), env=environment,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, timeout=TEST_TIMEOUT, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"Los tests no han terminado: {type(exc).__name__}"
        output.seek(0)
        text = output.read().decode("utf-8", "replace")
    # Con todos los tests saltados pytest tambien acaba bien: tiene que haber pasado alguno.
    return finished.returncode == 0 and " passed" in text, redact_text(text[-2000:])


def default_deps(ask: Callable[[str], bool]) -> Deps:
    """Dependencias reales: la API del proveedor, la instancia aislada de VS Code y pytest en la copia."""
    from src.automejora.asistente import VSCodeAssistant
    from src.automejora.proveedor import request_package
    from src.core.config import get_project_root

    root = Path(get_project_root())
    settings = load_settings(root)
    data_dir = root / "data" / "automejora"
    provider_settings = settings.get("proveedor") if isinstance(settings.get("proveedor"), dict) else {}

    def provider(request_text: str, spent: int) -> Any:
        return request_package(request_text, settings, spent)

    return Deps(
        project_root=root, data_dir=data_dir, provider=provider, assistant=VSCodeAssistant(data_dir, settings),
        run_tests=_run_pytest, ask=ask, process_alive=lambda pid: _process_alive(pid, data_dir / LOCK_NAME),
        request_budget=int(provider_settings.get("max_tokens_solicitud") or DEFAULT_REQUEST_BUDGET),
    )


def _locked(deps: Deps, work: Callable[[], str]) -> str:
    """Hace ``work`` con el cerrojo de la automejora cogido; si lo tiene otro proceso, lo dice."""
    pid = os.getpid()
    try:
        operacion.acquire(deps.lock_file, pid, deps.process_alive)
    except operacion.Busy:
        return "Ya hay una mejora en marcha; espera a que termine."
    try:
        return work()
    finally:
        operacion.release(deps.lock_file, pid)


def _start(operation: Dict[str, Any], deps: Deps) -> str:
    """Empieza la operacion o la continua donde estaba."""
    operation.update(pid=os.getpid(), causa=None)
    return run(operation, deps)


def _cancel(operation: Dict[str, Any], deps: Deps) -> str:
    """Cancela la operacion para siempre. Lo que estuviera a medio incorporar se deshace; lo aplicado se queda."""
    left = [path for item in operation["prompts"] if item["estado"] == COLLECTED
            for path in workspace.revert(deps.project_root, _backup(deps, operation, item))]
    workspace.remove_workspaces(operation["id"])
    operation["paso"] = STEP_CANCELLED
    operacion.save(deps.operation_file, operation)
    said = f"Mejora cancelada. Lo que ya estaba aplicado se queda; sus copias estan en data/automejora/{operation['id']}."
    return said + (f" No he podido devolver a como estaban: {', '.join(left)}." if left else "")


def _half_done(operation: Dict[str, Any], ask: Callable[[str], bool], deps: Deps) -> str:
    """Una mejora a medias se continua, se cancela o se deja como esta.

    Cancelar pide su propio "si": un ruido o una respuesta que no se entiende
    no puede tirar el trabajo hecho.
    """
    if ask(f"Hay una mejora a medias: {operation['explicacion']}. La continuo?"):
        return _locked(deps, lambda: _start(operation, deps))
    if ask("Entonces, la cancelo? Lo que falta por hacer se perdera."):
        return _locked(deps, lambda: _cancel(operation, deps))
    return "La dejo como esta. Repite la orden para continuarla."


def handle_voice_order(text: Optional[str], ask: Callable[[str], bool], deps: Optional[Deps] = None) -> Optional[str]:
    """Atiende la orden "jarvis mejorate <explicacion>". None si ``text`` no es esa orden.

    Devuelve lo que hay que decir, que nunca es un comando. Una operacion a
    medias se ofrece para continuarla antes de empezar otra; empezar una nueva
    exige una explicacion y que el usuario lo confirme sabiendo que unidad se
    trabaja, que se envia documentacion del proyecto al proveedor y que se
    cambian ficheros.
    """
    explanation = parse_improvement_order(text)
    if explanation is None:
        return None
    explanation = without_private_data(explanation)
    deps = deps or default_deps(ask)
    try:
        saved = operacion.load(deps.operation_file)
    except operacion.OperationCorrupt as exc:
        return str(exc)
    if saved is not None and operacion.is_active(saved):
        return _half_done(saved, ask, deps)
    if not has_explanation(explanation):
        return "Dime que quieres que mejore: di jarvis mejorate y, a continuacion, la mejora."
    try:
        pointer = _pointer(deps)
    except (OSError, ValueError) as exc:  # PointerError y un fichero que no es UTF-8 tambien son ValueError
        return f"No puedo empezar: el puntero de trabajo no se puede leer ({exc})."
    unit = "La anadire al roadmap como una fase nueva." if pointer.unit == NO_UNIT else (
        f"Trabajare la unidad activa del roadmap, la {pointer.unit}, y la cerrare si sus tests pasan.")
    if not ask(f"Voy a mejorarme con esto: {explanation}. {unit} Enviare documentacion del proyecto a OpenAI y "
               "cambiare ficheros del proyecto, guardando copia. Empiezo?"):
        return "De acuerdo, no hago nada."
    operation = operacion.new_operation(explanation, pointer, os.getpid(), time.strftime("%Y%m%dT%H%M%S"))
    return _locked(deps, lambda: _start(operation, deps))


__all__ = ["Deps", "POLL_SECONDS", "PROMPT_TIMEOUT", "TEST_TIMEOUT", "load_settings", "default_deps", "run",
           "handle_voice_order"]
