"""
Proveedor del paquete de prompts: la API de OpenAI (19.7, 19.8, 20.5).

FRONTERA CON EL EXTERIOR, ESCRITA SIN VALIDAR contra el servicio real: la
forma exacta de la peticion y de la respuesta hay que comprobarla en la
prueba guiada. Todo lo que no es la llamada de red se prueba con un transporte
doble.

La clave solo se lee de la variable de entorno ``OPENAI_API_KEY`` y solo viaja
en la cabecera: nunca se escribe en un fichero ni en el log. No hay reintentos
automaticos: cada fallo se devuelve con su codigo y decide el ciclo.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from http.client import HTTPException
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.automejora.paquete import PACKAGE_SCHEMA
from src.automejora.solicitud import estimate_tokens
from src.core.log import get_logger
from src.core.operation_errors import redact_text

logger = get_logger(__name__)

ENDPOINT = "https://api.openai.com/v1/responses"
KEY_VARIABLE = "OPENAI_API_KEY"
TIMEOUT_SECONDS = 600.0
MAX_OUTPUT_TOKENS = 32000

REASONING_CONFIRMED, REASONING_UNCONFIRMED, REASONING_UNSUPPORTED = "confirmado", "no_confirmado", "no_soportado"
_REASONING_REJECTED = "razonamiento_no_soportado"

# (url, cabeceras, cuerpo, tiempo limite) -> (estado HTTP, cuerpo de la respuesta)
Transport = Callable[[str, Dict[str, str], bytes, float], Tuple[int, bytes]]


@dataclass(frozen=True)
class ProviderReply:
    """Respuesta del proveedor: el texto del paquete, o el codigo del fallo."""

    ok: bool
    text: str = ""
    code: str = ""
    detail: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning: str = REASONING_UNCONFIRMED


def _urllib_transport(url: str, headers: Dict[str, str], body: bytes, timeout: float) -> Tuple[int, bytes]:
    """Transporte real: un POST con ``urllib`` (sin dependencias nuevas)."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # la URL es la constante https de arriba
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _body(model: str, request_text: str, effort: str) -> bytes:
    payload: Dict[str, Any] = {
        "model": model,
        "input": request_text,
        "store": False,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "text": {"format": {"type": "json_schema", "name": "paquete", "strict": True, "schema": PACKAGE_SCHEMA}},
    }
    if effort:
        payload["reasoning"] = {"effort": effort}
    return json.dumps(payload, ensure_ascii=True).encode("utf-8")


def _failure(code: str, detail: str = "") -> ProviderReply:
    return ProviderReply(False, code=code, detail=redact_text(detail)[:500])


def _error_message(data: Any) -> str:
    error = data.get("error") if isinstance(data, dict) else None
    return str(error.get("message") or "") if isinstance(error, dict) else ""


def _http_failure(status: int, raw: bytes, data: Any) -> ProviderReply:
    """Fallo que corresponde a un estado HTTP distinto de 200."""
    message = _error_message(data)
    if status in (401, 403):
        return _failure("credenciales_rechazadas", message)
    if status == 429:
        return _failure("sin_credito" if b"insufficient_quota" in raw else "limite_de_peticiones", message)
    if status >= 500:
        return _failure("proveedor_no_disponible", message)
    if status == 400 and "reasoning" in message.lower():
        return _failure(_REASONING_REJECTED, message)
    return _failure("peticion_rechazada", message or f"estado HTTP {status}")


def _output_text(data: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """Texto del mensaje de salida y, si no se puede usar, el codigo del motivo."""
    pieces: List[str] = []
    for item in data.get("output") or []:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind == "reasoning":
            continue
        if kind != "message":
            # El proveedor no tiene ninguna herramienta declarada: no puede pedir que se ejecute nada.
            return None, "herramienta_no_autorizada"
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "refusal":
                return None, "rechazada"
            if isinstance(part, dict) and part.get("type") == "output_text":
                pieces.append(str(part.get("text") or ""))
    return ("".join(pieces), "") if pieces else (None, "respuesta_incompleta")


def _interpret(status: int, raw: bytes) -> ProviderReply:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = None
    if status != 200:
        return _http_failure(status, raw, data)
    if not isinstance(data, dict):
        return _failure("respuesta_ilegible")
    completed = data.get("status") == "completed"
    text, problem = _output_text(data) if completed else (None, "respuesta_incompleta")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
    # Solo cuenta lo que el proveedor mide: la longitud de la respuesta no demuestra razonamiento.
    confirmed = int(details.get("reasoning_tokens") or 0) > 0
    # Una respuesta cortada o rechazada tambien se cobra: sus tokens cuentan para el limite de la operacion.
    return ProviderReply(
        text is not None, text=text or "", code=problem,
        detail="" if completed else redact_text(str(data.get("status")))[:500],
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        reasoning=REASONING_CONFIRMED if confirmed else REASONING_UNCONFIRMED,
    )


def _call(transport: Transport, key: str, body: bytes) -> ProviderReply:
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    try:
        status, raw = transport(ENDPOINT, headers, body, TIMEOUT_SECONDS)
    except (OSError, ValueError, HTTPException) as exc:
        # Solo el tipo: el texto puede traer la cabecera con la clave ("Invalid header value b'Bearer ...'").
        return _failure("sin_conexion", type(exc).__name__)
    reply = _interpret(int(status), raw)
    if key in reply.detail:
        # El proveedor puede repetir la clave en su mensaje de error: no sale de aqui.
        reply = replace(reply, detail=reply.detail.replace(key, "<clave>"))
    return reply


def request_package(
    request_text: str,
    settings: Dict[str, Any],
    spent_tokens: int,
    transport: Optional[Transport] = None,
    api_key: Optional[str] = None,
) -> ProviderReply:
    """Pide el paquete de prompts. Sin modelo, sin clave o sin presupuesto no se envia nada."""
    provider = settings.get("proveedor") if isinstance(settings.get("proveedor"), dict) else {}
    model = str(provider.get("modelo") or "").strip()
    if not model:
        return _failure("sin_modelo", "Falta el modelo en config/automejora.json")
    # Leida de un fichero suele traer un salto de linea al final, que no vale en una cabecera.
    key = (api_key if api_key is not None else os.environ.get(KEY_VARIABLE, "")).strip()
    if not key:
        return _failure("sin_credenciales", f"Falta la variable de entorno {KEY_VARIABLE}")
    limit = int(provider.get("max_tokens_operacion") or 0)
    if limit and int(spent_tokens) + estimate_tokens(request_text) > limit:
        return _failure("presupuesto_agotado", f"La operacion ya ha gastado {spent_tokens} de {limit} tokens")

    send = transport or _urllib_transport
    effort = str(provider.get("razonamiento") or "").strip()
    reply = _call(send, key, _body(model, request_text, effort))
    if reply.code != _REASONING_REJECTED or not effort:
        return reply
    # El modelo no admite razonamiento: un solo reenvio sin el, y se dice.
    logger.warning("El modelo %s no admite el modo de razonamiento; se reenvia sin el", model)
    retried = _call(send, key, _body(model, request_text, ""))
    return ProviderReply(
        retried.ok, retried.text, retried.code, retried.detail, retried.input_tokens, retried.output_tokens,
        REASONING_UNSUPPORTED,
    )


__all__ = [
    "ENDPOINT", "KEY_VARIABLE", "REASONING_CONFIRMED", "REASONING_UNCONFIRMED", "REASONING_UNSUPPORTED",
    "Transport", "ProviderReply", "request_package",
]
