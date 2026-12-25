"""
Fachada de ejecucion compatible para JARVIS.

Esta capa conserva la API historica de src.tools.executor, pero delega la
resolucion y ejecucion de acciones en ActionRegistry para evitar duplicar la
logica de ejecucion entre src.tools y src.hands.

Arquitectura de transicion:

    Brain / legacy [CMD:...]

            |
            v

    UnifiedExecutor
            |
            v
    ActionRegistry
            |
            +--> validacion de parametros
            +--> comprobacion opcional de precondiciones
            +--> ejecucion de la accion
            +--> verificacion opcional del resultado

La planificacion de rutas no pertenece a este modulo. En la arquitectura
objetivo sera responsabilidad del Planner.
"""

from __future__ import annotations

import ast
import re
import textwrap
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.hands.actions.action_registry import ActionInfo, get_action_registry, normalize_action_result
from src.core.log import get_logger

logger = get_logger(__name__)

MAX_COMMAND_HISTORY = 200


class UnifiedExecutor:
    """
    Fachada unificada para ejecutar acciones registradas.

    Mantiene compatibilidad con el formato historico [CMD:...], pero utiliza
    ActionRegistry como fuente unica de verdad para localizar y ejecutar
    acciones.
    """

    _COMMAND_PATTERN = re.compile(
        r"\[CMD:\s*([a-zA-Z0-9_]+)(?:\((.*?)\))?\]",
        re.DOTALL,
    )
    # Texto simple admitido como argumento sin comillas (un nombre de aplicacion).
    _BARE_ARGUMENT = re.compile(r"^[A-Za-z0-9 ._+\-\u00c0-\u024f]{1,80}$")

    def __init__(self) -> None:
        """Inicializa la fachada de ejecucion."""
        self.registry = get_action_registry()
        self.command_history: List[Dict[str, Any]] = []
        # Hechos que dejan las acciones ya ejecutadas (sus efectos declarados).
        # No es una observacion del sistema: solo lo que JARVIS ha hecho.
        self.state: Dict[str, Any] = {}
        # Como acabo el ultimo comando procesado (None si no se ejecuto ninguno).
        self.last_outcome: Optional[Dict[str, Any]] = None
        self.logger = logger
        logger.info(r"[EXECUTOR] Fachada de ejecucion unificada inicializada.")

    # ======================================================================
    # PROCESAMIENTO LEGACY DEL LLM
    # ======================================================================

    def process_and_execute(
        self,
        llm_response: str,
        state: Any = None,
    ) -> str:
        """
        Procesa una respuesta del LLM y ejecuta el primer comando detectado.

        El parametro ``state`` es opcional y permite que la ejecucion futura o
        actual compruebe precondiciones de la accion antes de ejecutarla.

        El formato legacy sigue siendo compatible:
            [CMD:nombre]
            [CMD:nombre(arg1, arg2)]

        Devuelve lo que hay que decir. Como acabo el comando queda en
        ``last_outcome`` (``command``, ``success``, ``result``): None si no
        llego a ejecutarse nada (sin comando, o se pidio confirmacion).
        """
        self.last_outcome = None
        response = str(llm_response or "")
        try:
            command_match = self._extract_command(response)
        except ValueError as exc:
            # Lo escribe el modelo: se dice sin repetir el comando, que puede ser muy largo.
            logger.info("Comando mal escrito: %s", str(exc)[:200])
            return "Error en la ejecuci\u00f3n: el comando no est\u00e1 bien escrito."
        if command_match is None:
            return response.strip()

        command_name = command_match["name"]
        args = command_match["args"]
        clean_text = command_match["clean_text"]
        parameters: Dict[str, Any] = {}

        try:
            resolved = self.resolve_command(command_name)
            if resolved is None:
                result = f"Error: Comando '{command_name}' no encontrado en el sistema."
                self._record_history(
                    command_name=command_name,
                    args=args,
                    result=result,
                    success=False,
                )
                return result

            command_name, fixed_parameters = resolved
            action_info = self.registry.get_action(command_name)
            parameters = {**self._args_to_dict(args, action_info.parameters), **fixed_parameters}
            confirmation = self._confirmation_question(command_name, parameters, action_info)
            if confirmation:
                # No se ejecuta hasta que el usuario diga que si.
                return confirmation
            result = self.execute_action(
                command_name,
                parameters=parameters,
                state=state,
            )
            return self._spoken_outcome(command_name, args, parameters, result, clean_text)

        except TypeError as exc:
            logger.info("Procesando solicitud: " + str(exc))
            result = "Error en la ejecuci\u00f3n: argumentos incorrectos."
            self._record_history(
                command_name=command_name,
                args=args,
                result=result,
                success=False,
            )
            # Un comando que falla dice el error, no el texto que lo acompanaba.
            return result

        except ValueError as exc:
            logger.info("Procesando solicitud: " + str(exc))
            result = f"Error en los argumentos del comando: {exc}"
            self._record_history(
                command_name=command_name,
                args=args,
                result=result,
                success=False,
            )
            # Un comando que falla dice el error, no el texto que lo acompanaba.
            return result

        except Exception as exc:
            logger.info("Procesando solicitud: " + str(exc))
            # Un error que pide aclaracion (aplicacion ambigua) pregunta al
            # usuario; la respuesta repite la accion con el candidato elegido
            # y con el resto de parametros que ya traia.
            question = self._ask_after_action(command_name, parameters, error=getattr(exc, "operation_error", None))
            result = question or f"Error en la ejecuci\u00f3n: {exc}"
            self._record_history(
                command_name=command_name,
                args=args,
                result=result,
                success=False,
            )
            return question or result

    def _spoken_outcome(
        self,
        command_name: str,
        args: Tuple[Any, ...],
        parameters: Dict[str, Any],
        result: Any,
        clean_text: str,
    ) -> str:
        """Lo que se dice tras una accion que no lanzo, y su anotacion en el historial.

        Manda la pregunta que deje la accion (varios candidatos, permiso para
        escribir). Si no pregunta, vale el veredicto comun: un resultado que es
        un fallo se dice como error y no cuenta como comando ejecutado. Un
        exito sin texto no dice "True" ni el diccionario: se dice el texto que
        acompanaba al comando, o nada.
        """
        question = self._ask_after_action(command_name, parameters, result=result)
        outcome = normalize_action_result(result)
        self._record_history(
            command_name=command_name, args=args, result=result,
            success=bool(outcome["success"]) and not question,
        )
        if question:
            return question
        if not outcome["success"]:
            return f"Error en la ejecuci\u00f3n: {outcome['error']}"
        return outcome["message"] or clean_text

    # ======================================================================
    # OBJETIVOS: PLAN, EJECUCION Y LO QUE SE DICE (15.7)
    # ======================================================================

    def execute_goal(self, goal: Any) -> Optional[str]:
        """Planifica y ejecuta un objetivo y devuelve lo que hay que decir.

        Objetivo -> ``Planner`` -> ``Executor`` -> comprobacion contra el
        sistema. Devuelve None solo si no se llego a planificar ni a ejecutar
        nada: quien llama puede usar entonces el comando directo. Tras
        cualquier intento nunca es None, para que la orden no se ejecute dos
        veces. Como acabo queda en ``last_outcome``.
        """
        self.last_outcome = None
        # Import perezoso: el ejecutor de planes carga el planificador entero.
        from src.hands.actions.executor import get_executor as get_plan_executor

        result = get_plan_executor().execute_goal(goal, confirm=self._plan_confirmation)
        if not isinstance(result, dict):
            return None
        if result.get("blocked"):
            return self._blocked_goal_text(goal, result)
        if result.get("plan") is None:
            # Objetivo no valido o sin plan: no se ha ejecutado nada.
            logger.info("Objetivo %s sin plan: %s", getattr(goal, "id", None), result.get("warnings") or result.get("error"))
            return None
        self._record_goal_effects(result)
        text = self._goal_text(goal, result)
        self._record_history(
            command_name=str(getattr(goal, "type", "") or "goal"),
            args=(getattr(goal, "target", None),),
            result=result.get("error") or text,
            success=bool(result.get("success")),
        )
        return text

    def _plan_confirmation(self, steps: List[Dict[str, Any]]) -> Optional[str]:
        """Pregunta de confirmacion del primer paso del plan que la exige (None si ninguno).

        shortcut: al aceptar se repite solo ese paso, por el comando directo;
        vale mientras los planes con un paso destructivo sean de un solo paso.
        """
        for step in steps:
            name = self._step_action(step)
            action_info = self.registry.get_action(name)
            if action_info is None:
                continue
            question = self._confirmation_question(name, dict(step.get("parameters") or {}), action_info)
            if question:
                return question
        return None

    @staticmethod
    def _step_action(step: Any) -> str:
        """Nombre de la accion registrada de un paso de plan, como la resuelve el ejecutor de planes."""
        if not isinstance(step, dict):
            return ""
        # Import perezoso: el planificador carga el catalogo de aplicaciones.
        from src.hands.planner.planner import Planner

        return str(Planner._resolve_node_action_name(step) or "")

    def _blocked_goal_text(self, goal: Any, result: Dict[str, Any]) -> str:
        """Lo que se dice de un objetivo que no ha empezado: la pregunta o lo que falta."""
        if result.get("question"):
            return str(result["question"])
        description = str(getattr(goal, "description", "") or "el objetivo")
        missing = ", ".join(str(item) for item in result.get("missing") or [])
        preparation = result.get("preparation") or []
        if preparation:
            # Import perezoso: el paquete src.brain carga el LLM al importarse.
            from src.brain.clarification import confirmation_for_action, get_clarification_channel

            first = preparation[0]
            application = str((first.get("parameters") or {}).get("app_name") or "la aplicaci\u00f3n")
            request = confirmation_for_action(
                str(first.get("action")),
                resume={"action": str(first.get("action")), "parameters": dict(first.get("parameters") or {})},
                reason="calibrar antes de continuar",
                question="Para %s antes tengo que calibrar %s. \u00bfLa calibro?" % (description.lower(), application),
            )
            if request is not None:
                get_clarification_channel().ask(request)
                return request.question
        return "No puedo %s todav\u00eda: falta %s." % (description.lower(), missing or "una condici\u00f3n previa")

    def _record_goal_effects(self, result: Dict[str, Any]) -> None:
        """Anota en ``self.state`` los efectos de los pasos del plan que salieron bien."""
        done = set((result.get("execution_result") or {}).get("successful_nodes") or [])
        for step in result.get("plan") or []:
            if isinstance(step, dict) and str(step.get("id")) in done:
                action_info = self.registry.get_action(self._step_action(step))
                if action_info is not None:
                    self._record_effects(action_info, {})

    def _goal_text(self, goal: Any, result: Dict[str, Any]) -> str:
        """Lo que se dice de un objetivo que se ha planificado: nunca exito sin que lo sea."""
        description = str(getattr(goal, "description", "") or "el objetivo")
        steps = result.get("step_results") or []
        if result.get("success"):
            if not result.get("plan"):
                return "Ya estaba hecho: %s." % description.lower()
            last = steps[-1].get("result") if steps else None
            return normalize_action_result(last)["message"] or "Hecho: %s." % description.lower()
        question = self._failed_step_question(result)
        if question:
            return question
        if result.get("execution_status") == "success":
            return "He hecho los pasos, pero el sistema no muestra que se haya cumplido: %s." % description.lower()
        # El motivo del paso que fallo, sin el envoltorio del plan: el que da su propio
        # resultado (una accion que devuelve su error sin lanzar) o el de su excepcion.
        last = steps[-1] if steps else {}
        own = normalize_action_result(last.get("result"))["error"] if last.get("result") is not None else None
        failed_nodes = (result.get("execution_result") or {}).get("failed_nodes") or []
        error = str(own or (failed_nodes[-1].get("error") if failed_nodes else None) or result.get("error")
                    or "error desconocido")
        if result.get("partial_success"):
            return "He hecho %d de %d pasos y despu\u00e9s ha fallado: %s" % (
                len((result.get("execution_result") or {}).get("successful_nodes") or []),
                len(result.get("plan") or []), error,
            )
        return "Error en la ejecuci\u00f3n: %s" % error

    def _failed_step_question(self, result: Dict[str, Any]) -> Optional[str]:
        """Pregunta que deja el error estructurado del paso que fallo (varios candidatos)."""
        error = result.get("operation_error")
        if error is None:
            return None
        failed = len(result.get("step_results") or []) - 1
        plan = result.get("plan") or []
        step = plan[failed] if 0 <= failed < len(plan) and isinstance(plan[failed], dict) else {}
        question = self._ask_after_action(self._step_action(step), dict(step.get("parameters") or {}), error=error)
        if question and len(plan) > failed + 1:
            # shortcut: al elegir se repite solo este paso; los que venian detras hay que volver a pedirlos.
            question += " Despu\u00e9s tendr\u00e1s que pedirme el resto."
        return question

    @staticmethod
    def _confirmation_question(command_name: str, parameters: Dict[str, Any], action_info: Any) -> Optional[str]:
        """Pregunta de confirmacion si la accion la exige y aun no se ha aceptado (11.7).

        La exigen las acciones marcadas como destructivas. La primera vez deja
        la pregunta en el canal de aclaracion y no se ejecuta nada; cuando el
        usuario acepta, el canal repite el comando y esa unica ejecucion pasa.
        """
        if not getattr(action_info, "tags", None):
            return None
        # Import perezoso: el paquete src.brain carga el LLM al importarse.
        from src.brain.clarification import confirmation_for_action, get_clarification_channel

        key = "%s|%s" % (command_name, sorted((str(name), repr(value)) for name, value in parameters.items()))
        # Recortados: el texto entero de un fichero no se podria ni escuchar.
        target = ", ".join(textwrap.shorten(str(value), 60, placeholder="...")
                           for value in parameters.values() if isinstance(value, (str, int)))
        description = str(getattr(action_info, "description", "") or command_name).rstrip(".")
        request = confirmation_for_action(
            command_name,
            resume={"action": command_name, "parameters": dict(parameters), "confirmation_key": key},
            action_info=action_info,
            question="%s%s. Se puede perder lo que no est\u00e9 guardado. \u00bfLo hago?"
            % (description, ": " + target if target else ""),
        )
        if request is None:
            return None
        channel = get_clarification_channel()
        if channel.consume_confirmation(key):
            return None
        channel.ask(request)
        return request.question

    def _ask_after_action(
        self, command_name: str, parameters: Dict[str, Any], result: Any = None, error: Any = None
    ) -> Optional[str]:
        """Pregunta que deja pendiente el resultado o el error estructurado de una accion.

        Con un error, el candidato elegido ira al primer parametro de la accion
        (el nombre de la aplicacion en ``open_application``).
        """
        if error is None and not isinstance(result, dict):
            return None
        # Import perezoso: el paquete src.brain carga el LLM al importarse.
        from src.brain.clarification import ask_after_action

        declared = list(getattr(self.registry.get_action(command_name), "parameters", None) or {})
        return ask_after_action(
            command_name, parameters, result=result, error=error,
            choice_parameter=declared[0] if declared else None,
        )

    def _extract_command(
        self,
        response: str,
    ) -> Optional[Dict[str, Any]]:
        """Extrae un comando legacy del formato [CMD:nombre(args)]."""
        if not response:
            return None

        match = self._COMMAND_PATTERN.search(response)
        if match is None:
            return None

        command_name = match.group(1).strip()
        args_str = match.group(2) or ""
        clean_text = (response[: match.start()] + response[match.end() :]).strip()

        return {
            "name": command_name,
            "args": self._parse_args(args_str),
            "clean_text": clean_text,
        }

    @staticmethod
    def _normalize_action_name(action_name: str) -> str:
        """Normaliza pequenas variaciones de nombre sin cambiar su semantica."""
        normalized = str(action_name or "").strip().lower()
        aliases = {
            "calibrate_applications": "calibrar_aplicaciones",
        }
        return aliases.get(normalized, normalized)

    def resolve_command(self, name: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Accion registrada a la que corresponde un comando y los parametros que ya lleva puestos.

        Los aliases de ``config/command_aliases.json`` usan ``abrir_<aplicacion>``
        y ``cerrar_<aplicacion>``. Si nadie registra ese nombre, son
        ``open_application`` y ``close_application`` sobre esa entrada del
        catalogo: la misma via que cuando se pide por su nombre. None si el
        comando no corresponde a nada.
        """
        for candidate in (name, self._normalize_action_name(name)):
            if self.registry.get_action(candidate) is not None:
                return candidate, {}
        verb, _, target = self._normalize_action_name(name).partition("_")
        action = {"abrir": "open_application", "cerrar": "close_application"}.get(verb)
        if not target or action is None or self.registry.get_action(action) is None:
            return None
        # Import perezoso: el catalogo de aplicaciones carga la calibracion.
        from src.hands.apps.applications_core import get_application_manager

        app = get_application_manager().get_application(target.replace("_", " "))
        return (action, {"app_name": app.name}) if app is not None else None

    # ======================================================================
    # EJECUCION CENTRALIZADA
    # ======================================================================

    def execute_action(
        self,
        action_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        state: Any = None,
        verify_success: bool = True,
    ) -> Any:
        """
        Ejecuta una accion registrada.

        Las precondiciones declaradas se comprueban contra ``state`` o, si no
        se da, contra los hechos que han dejado las acciones anteriores
        (``self.state``). Solo tras una ejecucion verificada se anotan en esos
        hechos los efectos declarados. La planificacion no se realiza aqui.
        """
        resolved_action_name = self._normalize_action_name(action_name)
        action_info = self.registry.get_action(resolved_action_name)
        if action_info is None:
            # Tambien aceptar exactamente el nombre recibido por si el
            # registro distingue alias de nombre canonico.
            resolved_action_name = action_name
            action_info = self.registry.get_action(resolved_action_name)

        if action_info is None:
            raise ValueError(f"Accion no encontrada: {action_name}")

        safe_parameters = dict(parameters or {})

        if not self.registry.validate_action(
            resolved_action_name,
            safe_parameters,
        ):
            raise ValueError(
                f"Parametros invalidos para la accion: {resolved_action_name}"
            )

        unmet = self._unmet_preconditions(action_info, self.state if state is None else state)
        if unmet:
            raise ValueError(
                f"Precondiciones no satisfechas para la accion: {resolved_action_name} "
                f"({', '.join(unmet)})"
            )

        result = self.registry.execute_action(
            resolved_action_name,
            safe_parameters,
        )

        if verify_success and action_info.success_checker is not None:
            success = action_info.verify_success(
                result,
                **safe_parameters,
            )
            if not success:
                raise RuntimeError(
                    f"La accion '{resolved_action_name}' se ejecuto, pero su resultado "
                    "no supero la comprobacion de exito."
                )

        # Los efectos declarados solo valen si el resultado es un exito (14.7.2).
        if state is None and normalize_action_result(result)["success"]:
            self._record_effects(action_info, result)
        return result

    @staticmethod
    def _unmet_preconditions(action_info: Any, state: Any) -> List[str]:
        """Nombres de las precondiciones declaradas que ``state`` no cumple."""
        reporter = getattr(action_info, "unmet_preconditions", None)
        unmet = reporter(state) if callable(reporter) else []
        if not isinstance(unmet, list):
            return []
        return [str(item.get("condition", "")) for item in unmet if isinstance(item, dict)]

    def _record_effects(self, action_info: Any, result: Any) -> None:
        """Anota en ``self.state`` los efectos declarados de una accion que ha salido bien."""
        applier = getattr(action_info, "apply_effects", None)
        if not callable(applier):
            return
        updated = applier(self.state, result if isinstance(result, dict) else {})
        if isinstance(updated, dict):
            self.state = updated

    def can_execute(
        self,
        action_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        state: Any = None,
    ) -> bool:
        """Comprueba si una accion puede ejecutarse en el estado indicado."""
        resolved_action_name = self._normalize_action_name(action_name)
        if self.registry.get_action(resolved_action_name) is None:
            resolved_action_name = action_name

        return self.registry.can_execute(
            resolved_action_name,
            parameters=parameters,
            state=state,
            check_preconditions=state is not None,
        )

    def execute_plan_step(
        self,
        action_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        state: Any = None,
    ) -> Any:
        """
        Punto de entrada explicito para un futuro Planner.

        No crea planes ni decide la siguiente accion; simplemente ejecuta un
        paso ya decidido por la capa de planificacion.
        """
        return self.execute_action(
            action_name,
            parameters=parameters,
            state=state,
            verify_success=True,
        )

    # ======================================================================
    # PARSEO DE ARGUMENTOS LEGACY
    # ======================================================================

    def _parse_args(
        self,
        args_str: str,
    ) -> Tuple[Any, ...]:
        """
        Parsea argumentos legacy mediante ast.literal_eval.

        Ejemplos:
            "" -> ()
            "2" -> (2,)
            "'hola'" -> ('hola',)
            "'hola', 10" -> ('hola', 10)
            "(10, 20)" -> (10, 20)
        """
        text = str(args_str or "").strip()
        if not text:
            return ()

        try:
            expression = (
                text if text.startswith("(") and text.endswith(")") else f"({text})"
            )
            parsed = ast.literal_eval(expression)
            if isinstance(parsed, tuple):
                return parsed
            return (parsed,)
        except (ValueError, SyntaxError, TypeError) as exc:
            bare = self._parse_bare_args(text)
            if bare is not None:
                return bare
            logger.info("Procesando solicitud: " + str(exc))
            raise ValueError(f"Argumentos no validos: {text}") from exc

    @classmethod
    def _parse_bare_args(cls, text: str) -> Optional[Tuple[Any, ...]]:
        """Argumentos sin comillas: ``open_application(Bloc de notas)``.

        Cada argumento separado por comas es un literal o un texto simple
        (letras, cifras, espacios y ``._+-``). Cualquier otra cosa no se admite.
        """
        values: List[Any] = []
        for piece in text.split(","):
            item = piece.strip()
            try:
                values.append(ast.literal_eval(item))
            except (ValueError, SyntaxError, TypeError):
                if not cls._BARE_ARGUMENT.match(item):
                    return None
                values.append(item)
        return tuple(values)

    @staticmethod
    def _args_to_dict(
        args: Tuple[Any, ...],
        parameters: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Convierte argumentos posicionales legacy a parametros nombrados.

        El orden utilizado es el orden del esquema almacenado en ActionInfo.
        """
        if not args:
            return {}

        if not parameters:
            raise ValueError("La accion no acepta parametros")

        # Un unico diccionario con nombres de parametros declarados son
        # parametros con nombre: [CMD: accion({'app_name': 'X', 'level': 'amplia'})].
        named = args[0] if len(args) == 1 else None
        if isinstance(named, dict) and named and all(key in parameters for key in named):
            return dict(named)

        parameter_names = list(parameters.keys())
        if len(args) > len(parameter_names):
            raise ValueError(
                "Se han recibido mas argumentos de los parametros definidos"
            )

        return {parameter_names[index]: value for index, value in enumerate(args)}

    # ======================================================================
    # SUGERENCIAS LEGACY
    # ======================================================================

    def get_command_suggestions(
        self,
        user_input: str,
        context: str = "",
    ) -> List[Dict[str, Any]]:
        """
        Obtiene sugerencias simples a partir de acciones registradas.

        Esta funcion conserva compatibilidad con el sistema antiguo. No decide
        rutas de planificacion ni sustituye al Planner.
        """
        del context

        try:
            query = str(user_input or "").strip().lower()
            actions = self.registry.get_all_actions()

            if not query:
                return [
                    self._format_action_suggestion(action_info, 0.0)
                    for action_info in list(actions.values())[:5]
                ]

            suggestions: List[Dict[str, Any]] = []
            for action_name, action_info in actions.items():
                searchable = " ".join(
                    [
                        action_name,
                        action_info.description,
                        action_info.category,
                        " ".join(action_info.tags),
                    ]
                ).lower()

                if query not in searchable:
                    continue

                name_lower = action_name.lower()
                if query in name_lower:
                    score = len(query) / max(1, len(name_lower))
                    score = min(1.0, score + 0.25)
                else:
                    score = 0.25

                item = self._format_action_suggestion(
                    action_info,
                    score,
                )
                suggestions.append(item)

            suggestions.sort(
                key=lambda item: (
                    -float(item["score"]),
                    str(item["command"]),
                )
            )
            return suggestions[:5]

        except Exception as exc:
            logger.debug("UnifiedExecutor.get_command_suggestions: %s", exc)
            return []

    @staticmethod
    def _format_action_suggestion(
        action_info: ActionInfo,
        score: float,
    ) -> Dict[str, Any]:
        """Convierte ActionInfo al formato historico de sugerencias."""
        if score >= 0.8:
            confidence = "ALTA"
        elif score >= 0.6:
            confidence = "MEDIA"
        else:
            confidence = "BAJA"

        return {
            "command": action_info.name,
            "description": action_info.description,
            "score": round(float(score), 2),
            "type": action_info.action_type.value,
            "category": action_info.category,
            "tags": list(action_info.tags),
            "confidence": confidence,
        }

    # ======================================================================
    # HISTORIAL
    # ======================================================================

    def _record_history(
        self,
        command_name: str,
        args: Tuple[Any, ...],
        result: Any,
        success: bool,
    ) -> None:
        """Registra una ejecucion para compatibilidad y diagnostico."""
        self.last_outcome = {"command": command_name, "success": bool(success), "result": result}
        self.command_history.append(
            {
                "command": command_name,
                "args": list(args),
                "result": result,
                "success": success,
                "timestamp": self._get_timestamp(),
            }
        )
        del self.command_history[:-MAX_COMMAND_HISTORY]

    def get_command_history(self) -> List[Dict[str, Any]]:
        """Obtiene una copia del historial de comandos."""
        return [dict(item) for item in self.command_history]

    def clear_command_history(self) -> None:
        """Limpia el historial de comandos."""
        self.command_history.clear()
        logger.info(r"[EXECUTOR] Historial de comandos limpiado")

    # ======================================================================
    # INFORMACION DE ACCIONES
    # ======================================================================

    def list_available_commands(
        self,
        planner_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Lista las acciones disponibles con sus metadatos."""
        try:
            if planner_only:
                return self.registry.get_actions_for_planner()
            return self.registry.get_actions_for_llama()
        except Exception as exc:
            logger.debug("UnifiedExecutor.list_available_commands: %s", exc)
            return []

    def get_command_info(
        self,
        command_name: str,
    ) -> Dict[str, Any]:
        """Obtiene informacion detallada de una accion registrada."""
        try:
            resolved = self.resolve_command(command_name)
            action_info = self.registry.get_action(resolved[0]) if resolved else None
            return action_info.to_dict() if action_info is not None else {}
        except Exception as exc:
            logger.debug("UnifiedExecutor.get_command_info: %s", exc)
            return {}

    def get_action_cost(self, action_name: str) -> float:
        """Obtiene el coste declarado de una accion para el planificador."""
        resolved_name = self._normalize_action_name(action_name)
        if self.registry.get_action(resolved_name) is None:
            resolved_name = action_name
        return self.registry.get_action_cost(resolved_name)

    def get_plannable_commands(self) -> List[Dict[str, Any]]:
        """Obtiene las acciones habilitadas para planificacion."""
        return self.registry.get_actions_for_planner()

    # ======================================================================
    # UTILIDADES
    # ======================================================================

    @staticmethod
    def _get_timestamp() -> str:
        """Obtiene la fecha/hora actual en formato ISO."""
        return datetime.now().isoformat()


# ============================================================================
# INSTANCIA GLOBAL
# ============================================================================

_executor_instance: Optional[UnifiedExecutor] = None


def get_executor() -> UnifiedExecutor:
    """Obtiene la instancia global del ejecutor unificado."""
    global _executor_instance

    if _executor_instance is None:
        _executor_instance = UnifiedExecutor()

    return _executor_instance


# ============================================================================
# COMPATIBILIDAD
# ============================================================================


def process_and_execute(
    llm_response: str,
) -> str:
    """
    Funcion de compatibilidad para codigo existente.

    Delega en la instancia global de UnifiedExecutor.
    """
    return get_executor().process_and_execute(llm_response)
