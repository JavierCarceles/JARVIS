"""Limite de tiempo para una llamada que puede no volver nunca (el servidor de modelos colgado)."""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict


def call_with_deadline(function: Callable[[], Any], seconds: float, name: str = "jarvis-llamada") -> Any:
    """Resultado de ``function()`` si llega antes de ``seconds``; ``TimeoutError`` si no.

    La excepcion que lance ``function`` se relanza tal cual. La llamada que se
    pasa de tiempo no se puede cortar: su hilo queda en segundo plano y su
    resultado se descarta.
    """
    outcome: Dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = function()
        except BaseException as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=run, name=name, daemon=True)
    worker.start()
    worker.join(max(0.1, float(seconds)))
    if worker.is_alive():
        raise TimeoutError(f"La llamada no ha terminado en {seconds:.0f} s")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


__all__ = ["call_with_deadline"]
