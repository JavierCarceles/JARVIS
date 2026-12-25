"""Preflight comun antes de despachar una accion registrada (11.7).

No comprueba nada nuevo: junta en un solo punto lo que ya se sabia comprobar y
solo se aplicaba al abrir o calibrar una aplicacion.

- Las acciones de teclado y raton necesitan el permiso de entrada del sistema
  operativo (Accesibilidad en macOS). Sin el, la accion no hacia nada y se
  daba por buena.
- Las acciones que nombran una aplicacion (``app_name``) no actuan sobre
  herramientas administrativas, igual que no se abren ni se calibran.

La puerta se instala con ``ActionRegistry.set_preflight_gate`` (lo hace
``main.py``); sin instalar, el registro despacha como siempre.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.core.log import get_logger
from src.core.operation_errors import ErrorCode, OperationError, OperationStage
from src.desktop.platform_contract import Capability, CapabilityStatus, get_desktop_platform

logger = get_logger(__name__)

# Estados en los que se sabe que la entrada no va a funcionar. ``NO_VERIFICADO``
# no bloquea: no se sabe, y la propia accion dira si falla.
_INPUT_BLOCKED = {
    CapabilityStatus.SIN_PERMISO: ErrorCode.PERMISSION_DENIED,
    CapabilityStatus.NO_SOPORTADO: ErrorCode.NOT_SUPPORTED,
}


def _input_permission_error(action_info: Any, name: str) -> Optional[OperationError]:
    """Error si la accion es de teclado o raton y el SO no deja controlarlos."""
    action_type = getattr(action_info, "action_type", None)
    if str(getattr(action_type, "value", action_type)) != "interaction":
        return None
    try:
        report = get_desktop_platform().capabilities().get(Capability.INPUT_CONTROL)
    except Exception as exc:
        logger.warning("[PREFLIGHT] No se pudo consultar el permiso de entrada: %s", exc)
        return None
    code = _INPUT_BLOCKED.get(report.status) if report is not None else None
    if report is None or code is None:
        return None
    return OperationError(
        OperationStage.PERMISSION, code,
        "La accion %s necesita controlar el teclado o el raton y este equipo no lo permite ahora" % name,
        instructions=report.instructions,
        evidence={"action": name, "capability": report.to_dict()},
    )


def _blocked_application_error(name: str, parameters: Dict[str, Any]) -> Optional[OperationError]:
    """Error si la accion nombra una herramienta administrativa."""
    app_name = parameters.get("app_name") if isinstance(parameters, dict) else None
    if not isinstance(app_name, str) or not app_name.strip():
        return None
    # Import diferido: el preflight de aplicaciones carga el descubrimiento.
    from src.hands.apps.application_preflight import get_application_preflight

    if not get_application_preflight().is_administrative_name(app_name):
        return None
    return OperationError(
        OperationStage.PREFLIGHT, ErrorCode.PREFLIGHT_BLOCKED,
        "La accion %s no se ejecuta sobre %s: es una herramienta administrativa" % (name, app_name),
        evidence={"action": name, "blocked_by": "blocked_name"},
    )


def preflight_action(action_info: Any, parameters: Dict[str, Any]) -> Optional[OperationError]:
    """Motivo por el que una accion no debe ejecutarse ahora, o None si puede."""
    name = str(getattr(action_info, "name", "") or "")
    return _input_permission_error(action_info, name) or _blocked_application_error(name, parameters)


__all__ = ["preflight_action"]
