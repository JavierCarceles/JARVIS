"""
Comprobacion de arranque: si se puede arrancar, que falta y que se pierde (22.1, 22.5).

Al importarse solo usa la biblioteca estandar: ``main.py`` lo carga antes que
nada para poder explicar, sin una traza, que falta un paquete, que el Python
es antiguo o que el sistema no esta soportado. Lo demas se importa dentro de
cada funcion.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.core.log import get_logger

logger = get_logger(__name__)

MIN_PYTHON = (3, 14)
SUPPORTED_PLATFORMS = ("win32", "darwin")

# Los mismos nombres que descarga el instalador, con lo que se pierde sin cada uno.
OLLAMA_MODELS = (
    ("llama3", "no entiendo frases nuevas: solo las que ya tienen un alias"),
    ("qwen3-vl:8b-instruct", "no puedo reconocer lo que hay en la pantalla con el modelo de vision"),
    ("qwen3-vl:8b", "falta el modelo de vision de respaldo"),
)
_LFS_MARK = b"version https://git-lfs"
_MIN_MODEL_BYTES = 1_000_000

AVAILABLE, NO_PERMISSION, UNSUPPORTED, UNVERIFIED = "DISPONIBLE", "SIN_PERMISO", "NO_SOPORTADO", "NO_VERIFICADO"

Finding = Dict[str, str]


# ============================================================================
# ANTES DE IMPORTAR NADA MAS
# ============================================================================


def early_exit_reason(
    version_info: Optional[Sequence[int]] = None, platform: Optional[str] = None
) -> Optional[str]:
    """Texto con el que salir si no se puede ni empezar; None si se puede seguir."""
    version = tuple(version_info if version_info is not None else sys.version_info)[:2]
    if version < MIN_PYTHON:
        return "JARVIS necesita Python %d.%d o superior y este es %d.%d (%s)." % (MIN_PYTHON + version + (sys.executable,))
    current = platform or sys.platform
    if current not in SUPPORTED_PLATFORMS:
        return "JARVIS funciona en Windows y en macOS; este sistema (%s) no esta soportado." % current
    return None


def dependency_error_message(
    exc: BaseException, platform: Optional[str] = None, executable: Optional[str] = None
) -> str:
    """Explica que falta un paquete y como instalarlo, en vez de ensenar una traza."""
    installer = (
        "docs\\requirements\\jarvis_requirements.bat" if (platform or sys.platform) == "win32"
        else "docs/requirements/jarvis_requirements.command"
    )
    # En macOS el instalador deja los paquetes en .venv, no en el Python con el que se ha arrancado.
    start = "el mismo Python" if (platform or sys.platform) == "win32" else ".venv/bin/python main.py"
    missing = getattr(exc, "name", None) or str(exc) or type(exc).__name__
    return (
        "Falta algo para arrancar JARVIS: %s\n"
        "Instalalo con %s y arranca con %s (ahora: %s)."
        % (missing, installer, start, executable or sys.executable)
    )


# ============================================================================
# QUE FALTA Y QUE SE PIERDE
# ============================================================================


def _finding(component: str, status: str, detail: str = "", instructions: str = "", effect: str = "") -> Finding:
    return {"component": component, "status": status, "detail": detail, "instructions": instructions, "effect": effect}


def voice_model_problem(path: Path) -> Optional[str]:
    """Por que no sirve el modelo de voz; None si parece un modelo de verdad."""
    if not path.is_file():
        return "no existe %s" % path.name
    with open(path, "rb") as stream:
        start = stream.read(len(_LFS_MARK))
    if start == _LFS_MARK or path.stat().st_size < _MIN_MODEL_BYTES:
        return "%s es un puntero de Git LFS y no el modelo: ejecuta git lfs install y git lfs pull" % path.name
    return None


def _system_findings() -> List[Finding]:
    from src.hands.inventory.system_inventory import detectar_sistema

    system = detectar_sistema()
    detail = "%s %s (%s)" % (system.sistema_operativo, system.version, system.arquitectura)
    if sys.platform == "darwin":
        from src.desktop.platform_macos import MACOS_REAL_VERIFICATION

        if not MACOS_REAL_VERIFICATION:
            return [_finding("sistema", UNVERIFIED, detail + ": la parte de macOS no se ha probado en un equipo real",
                             "Pasa la prueba global guiada.", "algo puede no funcionar como se espera")]
    return [_finding("sistema", AVAILABLE, detail)]


def _ollama_findings(host: Optional[str]) -> List[Finding]:
    from src.core import ollama_server

    if not ollama_server.server_responds(host):
        lost = [_finding("modelo:" + name, UNVERIFIED, "Ollama no responde", "", effect) for name, effect in OLLAMA_MODELS]
        return [_finding("ollama", UNSUPPORTED, "el servidor no responde",
                         "Instala Ollama (https://ollama.com) y abrelo.", "no hay cerebro ni vision")] + lost
    installed = ollama_server.list_models(host)
    findings = [_finding("ollama", AVAILABLE)]
    for name, effect in OLLAMA_MODELS:
        if installed is None:
            findings.append(_finding("modelo:" + name, UNVERIFIED, "no se pudo leer la lista de modelos", "", effect))
        elif ollama_server.missing_models([name], installed):
            findings.append(_finding("modelo:" + name, UNSUPPORTED, "no esta descargado", "ollama pull " + name, effect))
        else:
            findings.append(_finding("modelo:" + name, AVAILABLE))
    return findings


def _ear_findings(ear: Any) -> List[Finding]:
    if ear is None:
        return []
    status = ear.check_audio_input(refresh=True)
    findings = [_finding(
        "microfono", str(status.get("status")) if status.get("available") else str(status.get("status") or UNVERIFIED),
        str(status.get("detail") or ""), str(status.get("instructions") or ""),
        "" if status.get("available") else "no te oigo: arranca con python main.py --texto para escribir las ordenes",
    )]
    if ear.transcription_node.model is None:
        findings.append(_finding(
            "whisper", UNSUPPORTED, "no se pudo cargar el modelo de voz a texto",
            "Comprueba la conexion la primera vez (se descarga solo) y que faster-whisper esta instalado.",
            "no puedo entender lo que dices: usa python main.py --texto"))
    else:
        findings.append(_finding("whisper", AVAILABLE))
    return findings


def _voice_findings(mouth: Any, mouth_error: str) -> List[Finding]:
    if mouth is None:
        return [_finding("voz", UNSUPPORTED, mouth_error or "no hay motor de voz", "Instala onnxruntime y soundfile.",
                         "respondo por escrito en la consola")]
    if getattr(mouth, "tts_engine", None) == "pyttsx3":
        problem = voice_model_problem(Path(mouth.ONNX_MODEL_PATH)) or "el modelo no se pudo cargar"
        return [_finding("voz", AVAILABLE, "voz de respaldo del sistema: " + problem)]
    return [_finding("voz", AVAILABLE, "Kokoro")]


def _desktop_findings(desktop: Any) -> List[Finding]:
    from src.desktop.platform_contract import Capability, get_desktop_platform

    adapter = desktop if desktop is not None else get_desktop_platform()
    # Las lleva el lanzador de aplicaciones: el escritorio las declara siempre como no soportadas.
    elsewhere = (Capability.DISCOVER, Capability.RESOLVE, Capability.PREFLIGHT, Capability.LAUNCH)
    findings = [
        _finding("capacidad:" + capability.value, report.status.value, report.detail, report.instructions)
        for capability, report in adapter.capabilities().items() if capability not in elsewhere
    ]
    findings.extend(
        _finding("permiso:" + permission.kind.value, permission.status.value, permission.detail, permission.instructions)
        for permission in adapter.check_permissions()
    )
    return findings


def collect_startup_findings(
    ear: Any = None,
    mouth: Any = None,
    mouth_error: str = "",
    desktop: Any = None,
    ollama_host: Optional[str] = None,
) -> List[Finding]:
    """Que hay y que falta en este equipo. Nunca lanza: una fuente que falla queda como NO_VERIFICADO."""
    sources: Tuple[Tuple[str, Callable[[], List[Finding]]], ...] = (
        ("sistema", _system_findings),
        ("ollama", lambda: _ollama_findings(ollama_host)),
        ("microfono", lambda: _ear_findings(ear)),
        ("voz", lambda: _voice_findings(mouth, mouth_error)),
        ("escritorio", lambda: _desktop_findings(desktop)),
    )
    findings: List[Finding] = []
    for name, source in sources:
        try:
            findings.extend(source())
        except Exception as exc:
            findings.append(_finding(name, UNVERIFIED, "no se pudo comprobar: %s" % exc))
    return findings


def log_startup_findings(findings: Sequence[Finding], log: Any = None) -> int:
    """Escribe el informe en el log y devuelve cuantas cosas no estan disponibles."""
    target = log or logger
    missing = 0
    for finding in findings:
        if finding["status"] == AVAILABLE:
            target.info("%s: disponible %s", finding["component"], finding["detail"])
            continue
        missing += 1
        parts = [finding["detail"], finding["instructions"]]
        if finding["effect"]:
            parts.append("Sin esto, " + finding["effect"] + ".")
        target.warning("FALTA %s (%s): %s", finding["component"], finding["status"], " ".join(p for p in parts if p))
    return missing


__all__ = [
    "MIN_PYTHON", "SUPPORTED_PLATFORMS", "OLLAMA_MODELS", "early_exit_reason", "dependency_error_message",
    "voice_model_problem", "collect_startup_findings", "log_startup_findings",
]
