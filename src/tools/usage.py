"""
Lo que JARVIS aprende de lo que ejecuta, y como lo controla el usuario (18.1, 18.9.3).

``record_action_outcome`` es el observador del registro de acciones: cada accion
ejecutada, venga de la voz, de un plan o de una tarea, pasa por el una sola vez.
Las acciones registradas aqui activan, paran, ensenan y borran el perfil de uso.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.core.log import get_logger
from src.hands.actions.action_registry import ActionType, register_action
from src.memory.application_usage import ForegroundObserver, get_usage_profile

logger = get_logger(__name__)


# Acciones que abren una aplicacion y, si no lo dicen sus parametros, cual.
_OPENS = {"open_application": None, "abrir_chrome": "Chrome", "abrir_chrome_pantalla": "Chrome"}


def _catalog_application(name: Any) -> Any:
    """Entrada del catalogo con ese nombre o alias; None si no la conoce."""
    # Import perezoso: el catalogo de aplicaciones carga la calibracion.
    from src.hands.apps.applications_core import get_application_manager

    return get_application_manager().get_application(str(name)) if name else None


def _application_id(app: Any) -> str:
    return str((app.metadata or {}).get("entity_id") or app.name)


def record_action_outcome(action_info: Any, parameters: Dict[str, Any], success: bool, seconds: float) -> None:
    """Anota como ha ido una accion: su duracion para los costes y, si abre algo, su uso.

    De los parametros solo se mira el nombre de la aplicacion; nada mas se guarda.
    """
    from src.hands.planner.learning_system import get_learning_system

    # Por el nombre del catalogo: con un alias, los costes irian a una clave que el planificador no mira.
    app = _catalog_application(
        parameters.get("app_name") or action_info.application or _OPENS.get(action_info.name))
    get_learning_system().record_action_execution(
        action_name=action_info.name, success=success, execution_time=seconds,
        estimated_cost=action_info.cost, application=app.name if app is not None else None)
    if success and app is not None and action_info.name in _OPENS:
        get_usage_profile().record_launch(_application_id(app))


def save_learned() -> None:
    """Guarda lo aprendido si ha cambiado. Se llama al acabar cada orden y al salir."""
    from src.hands.planner.learning_system import get_learning_system

    get_learning_system().flush()
    get_usage_profile().flush()


def _identify_process(process_name: str) -> Optional[str]:
    """Identificador del catalogo al que pertenece un proceso, por su ejecutable o su nombre."""
    from src.hands.apps.applications_core import get_application_manager, is_web_page

    wanted = process_name.lower().removesuffix(".exe")
    # Por el nombre o un alias: en macOS el proceso de Chrome es "Google Chrome", y los
    # paquetes de Windows (Bloc de notas) no declaran ejecutable.
    known = _catalog_application(wanted)
    if known is not None and not is_web_page(known):
        return _application_id(known)
    for app in list(get_application_manager().applications.values()):
        if is_web_page(app):
            continue  # el navegador no dice que pagina se esta viendo
        executable = str(app.executable or "").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
        if wanted and wanted in (executable, app.name.lower()):
            return _application_id(app)
    return None


_observer: Optional[ForegroundObserver] = None


def start_usage_observer() -> bool:
    """Empieza a medir el tiempo en primer plano si el usuario lo ha activado. Devuelve si esta en marcha."""
    global _observer
    if not get_usage_profile().tracking_enabled:
        return False
    if _observer is None:
        from src.desktop.platform_contract import get_desktop_platform

        _observer = ForegroundObserver(get_usage_profile(), get_desktop_platform(), _identify_process)
        _observer.start()
    return True


def _stop_usage_observer() -> None:
    global _observer
    if _observer is not None:
        _observer.stop()
        _observer = None


@register_action(
    name="activar_perfil_de_uso",
    description="Activar el perfil de uso: medir cuanto tiempo se usa cada aplicacion",
    action_type=ActionType.SYSTEM, category="privacidad", tags=["privacidad"], planner_enabled=False,
)
def activar_perfil_de_uso() -> str:
    get_usage_profile().set_tracking(True)
    start_usage_observer()
    return (
        "Perfil de uso activado. Anotar\u00e9 cu\u00e1nto tiempo tienes delante cada aplicaci\u00f3n que conozco, solo en "
        "este equipo y sin guardar t\u00edtulos ni documentos. Puedes pararlo, consultarlo o borrarlo cuando quieras."
    )


@register_action(
    name="desactivar_perfil_de_uso",
    description="Dejar de medir cuanto tiempo se usa cada aplicacion",
    action_type=ActionType.SYSTEM, category="privacidad", tags=["privacidad"], planner_enabled=False,
)
def desactivar_perfil_de_uso() -> str:
    _stop_usage_observer()
    get_usage_profile().set_tracking(False)
    return "Perfil de uso parado: ya no anoto nada. Lo que hab\u00eda sigue guardado; puedes pedirme que lo borre."


@register_action(
    name="consultar_perfil_de_uso",
    description="Decir que aplicaciones se usan mas segun el perfil de uso",
    action_type=ActionType.SYSTEM, category="privacidad", tags=["privacidad"], planner_enabled=False,
)
def consultar_perfil_de_uso() -> str:
    from src.hands.apps.applications_core import get_application_manager

    profile = get_usage_profile()
    state = "El tiempo en primer plano se est\u00e1 midiendo" if profile.tracking_enabled else (
        "El tiempo en primer plano no se mide")
    names = {_application_id(app): app.name for app in get_application_manager().applications.values()}
    most_used = [names.get(app_id, app_id) for app_id, _score in profile.ranked(5)]
    if not most_used:
        return f"{state}. Todav\u00eda no tengo muestras para decir qu\u00e9 usas m\u00e1s."
    return f"{state}. Lo que m\u00e1s usas: {', '.join(most_used)}."


@register_action(
    name="borrar_perfil_de_uso",
    description="Borrar el perfil de uso de las aplicaciones",
    action_type=ActionType.SYSTEM, category="privacidad", tags=["privacidad", "destructive"], planner_enabled=False,
)
def borrar_perfil_de_uso() -> str:
    from src.hands.planner.learning_system import get_learning_system

    # Lo que tarda cada aplicacion en abrirse tambien dice cuales se abren y cuantas veces.
    learning = get_learning_system()
    learning.clear_learning_data()
    learning.flush()
    return f"Perfil de uso borrado: hab\u00eda datos de {get_usage_profile().clear()} aplicaciones."
