"""Canal unico de aclaracion y confirmacion con el usuario (4.5.7).

El canal NO ejecuta acciones ni habla ni escucha: guarda la solicitud pendiente
(una sola a la vez), interpreta la respuesta del usuario y devuelve al llamador
el dato con el que reanudar el Goal o la Task. Ear, Mouth y Brain siguen siendo
quienes preguntan, escuchan y ejecutan.

- Vocabulario de confirmacion: el mismo de ``main.py`` (si, claro, ok, vale,
  dale, hazlo), comparado por palabras completas y sin acentos.
- Aclaracion: los candidatos salen de ``ApplicationResolutionResult``
  (``app`` + ``alternatives``, ``is_ambiguous``, ``ambiguity_reason``).
- Confirmacion: no existe una politica de acciones destructivas en el
  proyecto; solo se consumen campos existentes: ``PreflightResult.
  requires_elevation`` y ``ActionInfo.tags`` (``CONFIRMATION_TAGS``).
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.core.log import get_logger

logger = get_logger(__name__)

# Vocabulario de main.py (prediccion aceptada), sin acentos.
CONFIRMATION_WORDS = ("si", "claro", "ok", "vale", "dale", "hazlo")
REJECTION_WORDS = ("no", "nop", "negativo")
# Rechaza todos los candidatos, aunque dentro lleve un ordinal: "ninguno de los dos".
NONE_WORDS = ("ninguno", "ninguna")
CANCEL_WORDS = ("cancela", "cancelar", "cancelalo", "olvidalo", "olvida", "anula", "anulalo", "dejalo")
ORDINALS = {
    "primera": 0, "primero": 0, "uno": 0, "1": 0,
    "segunda": 1, "segundo": 1, "dos": 1, "2": 1,
    "tercera": 2, "tercero": 2, "tres": 2, "3": 2,
    "cuarta": 3, "cuarto": 3, "cuatro": 3, "4": 3,
    "quinta": 4, "quinto": 4, "cinco": 4, "5": 4,
}
# Lo que se dice al usuario cuando una solicitud termina sin reanudar nada.
OUTCOME_MESSAGES = {
    "rejected": "De acuerdo, no hago nada.",
    "corrected": "De acuerdo, no hago nada.",
    "cancelled": "Cancelado.",
    "exhausted": "No te he entendido; no hago nada.",
    "expired": "La pregunta ha caducado; repite la orden, por favor.",
}
# Etiquetas de ActionInfo que exigen confirmacion. Las llevan las acciones que
# pueden perder trabajo sin guardar: ``close_application`` y ``close_window``.
CONFIRMATION_TAGS = frozenset({"requires_confirmation", "destructive"})

# Desde que se ha terminado de decir la pregunta hasta que llega la respuesta ya
# transcrita: en un equipo sin grafica, solo transcribirla puede tardar 20 segundos.
DEFAULT_TTL_SECONDS = 60.0
DEFAULT_MAX_ATTEMPTS = 2
# Una respuesta sin vocabulario conocido y con mas palabras se trata como una
# peticion nueva (fuera de contexto) y no como respuesta.
NEW_REQUEST_MIN_WORDS = 4
# Verbos con los que empieza una orden (sin acentos): con uno de ellos y algo detras, tambien una
# frase corta ("abre chrome") es una peticion nueva y no una respuesta que no se ha entendido.
ORDER_VERBS = frozenset({
    "abre", "abrir", "inicia", "iniciar", "lanza", "lanzar", "cierra", "cerrar", "busca", "buscar", "pon", "poner",
    "reproduce", "reproducir", "escribe", "escribir", "pulsa", "pulsar", "copia", "copiar", "pega", "pegar",
    "mueve", "mover", "maximiza", "maximizar", "minimiza", "minimizar", "navega", "navegar", "calibra", "calibrar",
    "captura", "capturar", "activa", "activar", "desactiva", "desactivar", "sube", "subir", "baja", "bajar",
})
# Lo que se dice delante de la orden al rechazar la pregunta: "no, mejor abre Chrome".
_BEFORE_AN_ORDER = frozenset(REJECTION_WORDS) | {"mejor", "pues", "jarvis"}
# Lo unico que puede ir entre un "no" y el candidato que se propone: "no, mejor la segunda". Con
# cualquier otra cosa en medio se esta rechazando: "no quiero Spotify".
_BEFORE_A_NAME = frozenset({"el", "la", "los", "las", "mejor", "pues"})
# Hablan de los candidatos sin nombrar uno: "abre el otro" no es una orden nueva.
_REFERENCES = frozenset({"otro", "otra", "este", "esta", "ese", "esa", "aquel", "aquella"})
_LAST_WORDS = ("ultimo", "ultima")


def normalize_answer(text: Optional[str]) -> str:
    """Minusculas, sin acentos ni puntuacion y con espacios simples."""
    value = unicodedata.normalize("NFKD", str(text or "").lower())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def is_affirmative(text: Optional[str]) -> bool:
    """La respuesta acepta (si, vale, hazlo...) por palabras completas: "sigue" no es "si"."""
    tokens = set(normalize_answer(text).split())
    return bool(tokens & set(CONFIRMATION_WORDS)) and not tokens & set(REJECTION_WORDS)


def _name_of(candidate: Any) -> str:
    if isinstance(candidate, dict):
        return str(candidate.get("name") or "").strip()
    for attr in ("name", "display_name", "app_name"):
        value = getattr(candidate, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return str(candidate).strip()


def _question_for(names: Sequence[str]) -> str:
    listed = " o ".join(names) if len(names) <= 2 else ", ".join(names[:-1]) + " o " + names[-1]
    return "Te refieres a %s?" % listed


@dataclass
class ClarificationRequest:
    """Solicitud pendiente (4.5.7.2 aclaracion / 4.5.7.3 confirmacion)."""

    kind: str  # "clarification" | "confirmation"
    reason: str
    question: str
    candidates: List[str] = field(default_factory=list)
    # Dato con el que el llamador reanuda (Goal, Task, accion y parametros).
    resume: Dict[str, Any] = field(default_factory=dict)
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)
    ttl_seconds: float = DEFAULT_TTL_SECONDS
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    attempts: int = 0

    def __post_init__(self) -> None:
        if self.kind not in ("clarification", "confirmation"):
            raise ValueError(f"Tipo de solicitud no valido: {self.kind}")
        if self.kind == "clarification" and not self.candidates:
            raise ValueError("Una aclaracion necesita al menos un candidato")

    @property
    def expires_at(self) -> float:
        return self.created_at + max(0.0, float(self.ttl_seconds))

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (time.time() if now is None else now) >= self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "kind": self.kind,
            "reason": self.reason,
            "question": self.question,
            "candidates": list(self.candidates),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "resume_keys": sorted(self.resume.keys()),
        }


@dataclass
class AnswerInterpretation:
    """``kind``: accept | reject | cancel | choice | correction | silence | ambiguous | new_request.

    ``correction``: lo dicho tras el rechazo de una confirmacion ("no, Spotify") o
    la orden que se da al rechazar la pregunta ("no, abre Chrome").
    """

    kind: str
    choice: Optional[str] = None
    normalized: str = ""
    correction: str = ""


@dataclass
class ClarificationOutcome:
    """
    Resultado de ``ClarificationChannel.respond``.

    ``status``: resolved (aclaracion elegida o confirmacion aceptada), corrected
    (confirmacion rechazada con otra propuesta: "no, Spotify"), rejected,
    cancelled, reask, exhausted, expired, replaced_by_new_request, no_pending.
    ``resume`` solo viene con ``resolved`` y ``corrected``; el canal ya no guarda
    la solicitud, por lo que no se puede resolver dos veces (4.5.7.6).
    """

    status: str
    request: Optional[ClarificationRequest] = None
    choice: Optional[str] = None
    question: Optional[str] = None
    resume: Optional[Dict[str, Any]] = None
    correction: Optional[str] = None

    @property
    def should_resume(self) -> bool:
        return self.status == "resolved"


def clarification_from_resolution(
    resolution: Any,
    resume: Dict[str, Any],
    question: Optional[str] = None,
    max_candidates: int = 3,
) -> Optional[ClarificationRequest]:
    """
    Crea una aclaracion desde un ``ApplicationResolutionResult`` ambiguo.
    Devuelve None si la resolucion no es ambigua o no hay candidatos.
    """
    if resolution is None or not getattr(resolution, "is_ambiguous", False):
        return None
    names: List[str] = []
    for candidate in [getattr(resolution, "app", None)] + list(getattr(resolution, "alternatives", None) or []):
        if candidate is None:
            continue
        name = _name_of(candidate)
        if name and name not in names:
            names.append(name)
    names = names[: max(1, int(max_candidates))]
    if not names:
        return None
    return ClarificationRequest(
        kind="clarification",
        reason=str(getattr(resolution, "ambiguity_reason", None) or "resolucion ambigua"),
        question=question or _question_for(names),
        candidates=names,
        resume=dict(resume or {}),
    )


def clarification_from_action_error(
    action_name: str,
    parameters: Optional[Dict[str, Any]],
    choice_parameter: Optional[str],
    error: Any,
    max_candidates: int = len(set(ORDINALS.values())),
) -> Optional[ClarificationRequest]:
    """
    Aclaracion desde el error estructurado de una accion (``OperationError`` con
    ``needs_clarification`` y ``candidates``): al responder se repite la accion
    con el candidato elegido en ``choice_parameter``. None si no hay entre que elegir.
    """
    if error is None or not getattr(error, "needs_clarification", False) or not choice_parameter:
        return None
    names = list(dict.fromkeys(str(c).strip() for c in (getattr(error, "candidates", None) or []) if str(c).strip()))
    names = names[: max(1, int(max_candidates))]
    if len(names) < 2:
        return None
    return ClarificationRequest(
        kind="clarification",
        reason=str(getattr(error, "code", None) or "varios candidatos"),
        question=_question_for(names),
        candidates=names,
        resume={"action": action_name, "parameters": dict(parameters or {}), "choice_parameter": choice_parameter},
    )


def clarification_from_action_result(
    action_name: str, parameters: Optional[Dict[str, Any]], result: Any
) -> Optional[ClarificationRequest]:
    """
    Solicitud que deja pendiente una accion que pregunta en su resultado
    (``activar_elemento_aplicacion``): con ``candidates`` se repite con
    ``choice`` = numero del elegido; con ``needs_text_permission`` se repite con
    ``allow_text=True`` si el usuario acepta; con ``needs_calibration`` se
    ofrece calibrar a fondo la aplicacion. None si el resultado no pregunta.
    """
    if isinstance(result, dict) and result.get("needs_calibration"):
        application = str((parameters or {}).get("app_name") or "").strip()
        if application:
            return ClarificationRequest(
                kind="confirmation", reason="calibrar a fondo la aplicacion",
                question="Para eso antes tengo que calibrar a fondo %s. \u00bfLa calibro ahora?" % application,
                resume={"action": "calibrar_aplicacion_profunda", "parameters": {"app_name": application}},
            )
    if not isinstance(result, dict) or not result.get("question"):
        return None
    question = str(result["question"])
    names = [name for name in (_name_of(c) for c in result.get("candidates") or []) if name]
    if len(names) >= 2:
        # Los repetidos llevan su numero ("Lucia 1", "Lucia 2"): es lo que
        # distingue la respuesta, igual que en la pregunta.
        labels = ["%s %d" % (name, index) if names.count(name) > 1 else name for index, name in enumerate(names, 1)]
        return ClarificationRequest(
            kind="clarification", reason=str(result.get("reason") or "varios candidatos"),
            question=question, candidates=labels,
            resume={"action": action_name, "parameters": dict(parameters or {}),
                    "choice_parameter": "choice", "choice_index": True},
        )
    if result.get("needs_text_permission"):
        return ClarificationRequest(
            kind="confirmation", reason="escribir en el buscador de la aplicacion", question=question,
            resume={"action": action_name, "parameters": dict(parameters or {}, allow_text=True)},
        )
    return None


def ask_after_action(
    action_name: str,
    parameters: Optional[Dict[str, Any]],
    result: Any = None,
    error: Any = None,
    choice_parameter: Optional[str] = None,
) -> Optional[str]:
    """Deja pendiente en el canal lo que pregunte el resultado o el error de una
    accion y devuelve la pregunta; None si no pregunta nada."""
    if error is not None:
        request = clarification_from_action_error(action_name, parameters, choice_parameter, error)
    else:
        request = clarification_from_action_result(action_name, parameters, result)
    if request is None:
        return None
    get_clarification_channel().ask(request)
    return request.question


def confirmation_reason(action_info: Any = None, preflight: Any = None) -> Optional[str]:
    """Motivo de confirmacion segun campos existentes, o None si no hace falta."""
    if preflight is not None and bool(getattr(preflight, "requires_elevation", False)):
        return "requiere elevacion de privilegios"
    tags = {str(tag).strip().lower() for tag in (getattr(action_info, "tags", None) or [])}
    marked = sorted(tags & CONFIRMATION_TAGS)
    if marked:
        return "accion marcada: %s" % ", ".join(marked)
    return None


def confirmation_for_action(
    action_label: str,
    resume: Dict[str, Any],
    action_info: Any = None,
    preflight: Any = None,
    reason: Optional[str] = None,
    question: Optional[str] = None,
) -> Optional[ClarificationRequest]:
    """
    Crea una confirmacion si la accion la exige (4.5.7.3) o si el llamador da
    un ``reason`` explicito (p. ej. confianza media de transcripcion, 4.5.6.10).
    """
    motive = reason or confirmation_reason(action_info, preflight)
    if not motive:
        return None
    return ClarificationRequest(
        kind="confirmation",
        reason=motive,
        question=question or "Quieres que %s?" % str(action_label).strip(),
        resume=dict(resume or {}),
    )


def _new_order(text: Optional[str]) -> str:
    """La orden que se da en vez de contestar, sin el rechazo de delante; "" si no hay ninguna."""
    words = str(text or "").split()
    while words and normalize_answer(words[0]) in _BEFORE_AN_ORDER:
        words.pop(0)
    # Un verbo solo ("cierra") no es una orden entera: puede ser un si.
    return " ".join(words) if len(words) > 1 and normalize_answer(words[0]) in ORDER_VERBS else ""


def _refers_to(candidates: Sequence[str], order: str) -> bool:
    """La orden habla de los candidatos de la pregunta sin elegir uno: "abre el otro", "abre el 2022"."""
    said = set(normalize_answer(order).split()[1:])
    names = {word for name in candidates for word in normalize_answer(name).split() if len(word) > 3 or word.isdigit()}
    return bool(said & (_REFERENCES | names))


def _candidate_mentions(candidates: Sequence[str], normalized: str) -> List[Tuple[str, str]]:
    """Candidatos que nombra la respuesta, cada uno con el texto que lo nombra.

    "visual studio code" contiene "visual studio": gana el nombre mas largo. Los
    ordinales ("la segunda", "2") solo cuentan si no se dijo ningun nombre, para
    que "TeamSpeak 3" no elija ademas el tercer candidato.
    """
    padded = " %s " % normalized
    named = [(name, normalize_answer(name)) for name in candidates]
    named = [(name, norm) for name, norm in named if norm and " %s " % norm in padded]
    named = [
        (name, norm) for name, norm in named
        if not any(other != norm and " %s " % norm in " %s " % other for _, other in named)
    ]
    if named:
        return named
    by_ordinal: Dict[str, str] = {}
    for token in normalized.split():
        index = len(candidates) - 1 if token in _LAST_WORDS else ORDINALS.get(token)
        if index is not None and index < len(candidates):
            by_ordinal.setdefault(candidates[index], token)
    return list(by_ordinal.items())


def _chosen(normalized: str, mention: str) -> bool:
    """El unico candidato nombrado se elige, salvo que se rechace: "Spotify no", "no quiero Spotify".

    "No, Spotify" y "no, mejor la segunda" lo proponen; un "no" que forma parte
    del propio nombre no es un rechazo.
    """
    before, _, after = (" %s " % normalized).partition(" %s " % mention)
    words = before.split()
    rejections = [index for index, word in enumerate(words) if word in REJECTION_WORDS]
    between = words[rejections[-1] + 1:] if rejections else []
    return set(between) <= _BEFORE_A_NAME and not set(after.split()) & set(REJECTION_WORDS)


def interpret_answer(request: ClarificationRequest, text: Optional[str]) -> AnswerInterpretation:
    """Interpreta la respuesta del usuario (4.5.7.5) sin conjeturas."""
    normalized = normalize_answer(text)
    if not normalized:
        return AnswerInterpretation("silence", normalized=normalized)
    tokens = normalized.split()
    token_set = set(tokens)
    if token_set & set(CANCEL_WORDS):
        return AnswerInterpretation("cancel", normalized=normalized)
    confirm = bool(token_set & set(CONFIRMATION_WORDS))
    reject = bool(token_set & set(REJECTION_WORDS))
    order = "" if confirm else _new_order(text)
    if order and _refers_to(request.candidates, order):
        order = ""

    if request.kind == "clarification":
        if token_set & set(NONE_WORDS):
            return AnswerInterpretation("reject", normalized=normalized)
        mentions = _candidate_mentions(request.candidates, normalized)
        if len(mentions) == 1 and _chosen(normalized, mentions[0][1]):
            return AnswerInterpretation("choice", choice=mentions[0][0], normalized=normalized)
        if len(mentions) > 1:
            return AnswerInterpretation("ambiguous", normalized=normalized)
        if confirm and not reject and len(request.candidates) == 1:
            return AnswerInterpretation("choice", choice=request.candidates[0], normalized=normalized)
        if reject and not confirm and not mentions and not order:
            return AnswerInterpretation("reject", normalized=normalized)
    else:
        if confirm and not reject:
            return AnswerInterpretation("accept", normalized=normalized)
        if reject and not confirm and not order:
            # "no, Spotify": lo que sigue al rechazo es la propuesta del usuario.
            rest = " ".join(t for t in tokens if t not in REJECTION_WORDS)
            return AnswerInterpretation("correction" if rest else "reject", normalized=normalized, correction=rest)
        if confirm and reject:
            return AnswerInterpretation("ambiguous", normalized=normalized)

    if order:
        # ``correction`` solo si delante de la orden habia algo que quitar ("no", "mejor").
        return AnswerInterpretation(
            "new_request", normalized=normalized, correction=order if order != str(text).strip() else "")
    if len(tokens) >= NEW_REQUEST_MIN_WORDS and not confirm and not reject:
        return AnswerInterpretation("new_request", normalized=normalized)
    return AnswerInterpretation("ambiguous", normalized=normalized)


class ClarificationChannel:
    """
    Una unica solicitud pendiente a la vez (4.5.7.4). Mientras espera no se
    ejecuta nada: el canal solo devuelve ``resume`` cuando la respuesta es
    valida. Una solicitud nueva reemplaza a la pendiente; una respuesta que es
    una orden nueva cancela la pendiente y se devuelve al llamador.
    """

    def __init__(
        self,
        conversation_memory: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._memory = conversation_memory
        self._clock = clock
        self._pending: Optional[ClarificationRequest] = None
        self._lock = threading.RLock()
        # Confirmaciones aceptadas y aun sin usar: clave -> instante en que caducan.
        self._approved: Dict[str, float] = {}

    def consume_confirmation(self, key: str) -> bool:
        """True, una sola vez, si el usuario acaba de aceptar la confirmacion ``key``.

        La clave la pone quien pregunta en ``resume["confirmation_key"]``. Al
        aceptar queda anotada el tiempo que dura una pregunta; se gasta al
        consultarla, asi que repetir la accion vuelve a preguntar.
        """
        with self._lock:
            expires = self._approved.pop(str(key), None)
            return expires is not None and self._clock() < expires

    def _persist(self, request: Optional[ClarificationRequest]) -> None:
        """Refleja la solicitud pendiente en la memoria de conversacion existente."""
        update = getattr(self._memory, "update_world_state", None)
        if not callable(update):
            return
        try:
            update({"pending_clarification": request.to_dict() if request else None})
        except Exception as exc:
            logger.warning("No se pudo guardar la aclaracion pendiente en memoria: %s", exc)

    def ask(self, request: ClarificationRequest) -> Optional[ClarificationRequest]:
        """Registra la solicitud; devuelve la que reemplaza, si habia una."""
        with self._lock:
            previous = self._pending
            request.created_at = self._clock()
            self._pending = request
            if previous is not None:
                logger.info(
                    "Aclaracion %s reemplazada por %s", previous.request_id, request.request_id
                )
            logger.info(
                "Solicitud de %s %s: %s (motivo: %s)",
                request.kind, request.request_id, request.question, request.reason,
            )
            self._persist(request)
            return previous

    def restart_clock(self) -> None:
        """El plazo de la pregunta pendiente empieza ahora: decir una larga gastaba el tiempo de contestarla."""
        with self._lock:
            if self._pending is not None:
                self._pending.created_at = self._clock()

    def get_pending(self) -> Optional[ClarificationRequest]:
        with self._lock:
            if self._pending is not None and self._pending.is_expired(self._clock()):
                logger.info("Aclaracion %s caducada", self._pending.request_id)
                self._pending = None
                self._persist(None)
            return self._pending

    @property
    def has_pending(self) -> bool:
        return self.get_pending() is not None

    def take_new_order(self, text: Optional[str]) -> Optional[str]:
        """Si en vez de contestar se da otra orden, descarta la pregunta y devuelve la orden; si no, None."""
        with self._lock:
            request = self.get_pending()
            answer = interpret_answer(request, text) if request is not None else None
            if answer is None or answer.kind != "new_request":
                return None
            self.cancel_pending("reemplazada por una peticion nueva")
            return answer.correction or str(text).strip()

    def cancel_pending(self, reason: str = "cancelada") -> Optional[ClarificationRequest]:
        with self._lock:
            previous = self._pending
            self._pending = None
            if previous is not None:
                logger.info("Aclaracion %s descartada: %s", previous.request_id, reason)
                self._persist(None)
            return previous

    def respond(self, text: Optional[str]) -> ClarificationOutcome:
        with self._lock:
            request = self._pending
            if request is None:
                return ClarificationOutcome("no_pending")
            if request.is_expired(self._clock()):
                self.cancel_pending("caducada")
                return ClarificationOutcome("expired", request=request)
            answer = interpret_answer(request, text)
            logger.info(
                "Respuesta a %s %s: %s (%s)",
                request.kind, request.request_id, answer.kind, answer.choice,
            )
            if answer.kind in ("choice", "accept"):
                self._pending = None
                self._persist(None)
                key = request.resume.get("confirmation_key")
                if request.kind == "confirmation" and key:
                    self._approved[str(key)] = self._clock() + max(0.0, float(request.ttl_seconds))
                return ClarificationOutcome(
                    "resolved", request=request, choice=answer.choice, resume=dict(request.resume)
                )
            if answer.kind == "reject":
                self.cancel_pending("rechazada")
                return ClarificationOutcome("rejected", request=request)
            if answer.kind == "correction":
                self.cancel_pending("corregida por el usuario")
                return ClarificationOutcome(
                    "corrected", request=request, correction=answer.correction, resume=dict(request.resume)
                )
            if answer.kind == "cancel":
                self.cancel_pending("cancelada por el usuario")
                return ClarificationOutcome("cancelled", request=request)
            if answer.kind == "new_request":
                self.cancel_pending("reemplazada por una peticion nueva")
                return ClarificationOutcome(
                    "replaced_by_new_request", request=request, correction=answer.correction or None)
            request.attempts += 1
            if request.attempts >= request.max_attempts:
                self.cancel_pending("sin respuesta valida tras %s intentos" % request.attempts)
                return ClarificationOutcome("exhausted", request=request)
            self._persist(request)
            return ClarificationOutcome("reask", request=request, question=request.question)


_channel: Optional[ClarificationChannel] = None
_channel_lock = threading.Lock()


def get_clarification_channel() -> ClarificationChannel:
    global _channel
    with _channel_lock:
        if _channel is None:
            _channel = ClarificationChannel()
        return _channel


__all__ = [
    "CONFIRMATION_WORDS",
    "CONFIRMATION_TAGS",
    "OUTCOME_MESSAGES",
    "AnswerInterpretation",
    "ClarificationChannel",
    "ClarificationOutcome",
    "ClarificationRequest",
    "ask_after_action",
    "clarification_from_action_error",
    "clarification_from_action_result",
    "clarification_from_resolution",
    "is_affirmative",
    "confirmation_for_action",
    "confirmation_reason",
    "get_clarification_channel",
    "interpret_answer",
    "normalize_answer",
]
