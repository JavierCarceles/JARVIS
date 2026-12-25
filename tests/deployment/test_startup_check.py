# -*- coding: utf-8 -*-
"""
Comprobacion de arranque (22.1, 22.5): cuando no se puede empezar, que falta en
este equipo y que se pierde sin ello.

El oido, la boca, el escritorio y el servidor de modelos son dobles con datos
fijos; lo que se prueba es que dice ``src/core/startup_check.py`` con ellos.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from src.core import ollama_server, startup_check
from src.core.startup_check import (
    collect_startup_findings,
    dependency_error_message,
    early_exit_reason,
    log_startup_findings,
    voice_model_problem,
)
from src.desktop.platform_contract import (
    Capability,
    CapabilityReport,
    CapabilityStatus,
    PermissionKind,
    PermissionStatus,
)

RAIZ = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Antes de arrancar
# ---------------------------------------------------------------------------


def test_un_python_antiguo_o_un_sistema_sin_soporte_no_arrancan():
    assert "3.14" in str(early_exit_reason((3, 13, 0), "win32"))
    motivo = str(early_exit_reason((3, 14, 0), "linux"))
    assert "Windows" in motivo and "macOS" in motivo


@pytest.mark.parametrize("sistema", ["win32", "darwin"])
def test_windows_y_macos_con_python_3_14_pueden_seguir(sistema):
    assert early_exit_reason((3, 14, 0), sistema) is None


@pytest.mark.parametrize("sistema, instalador", [
    ("win32", "jarvis_requirements.bat"), ("darwin", "jarvis_requirements.command"),
])
def test_si_falta_un_paquete_se_dice_cual_y_con_que_se_instala(sistema, instalador):
    texto = dependency_error_message(ModuleNotFoundError("No module named 'cv2'", name="cv2"), platform=sistema)
    assert "cv2" in texto
    assert instalador in texto
    # En macOS los paquetes quedan en .venv: con "el mismo Python" se repetia el error.
    assert (".venv/bin/python main.py" in texto) is (sistema == "darwin")


def test_un_fallo_de_importacion_sin_nombre_ensena_su_texto():
    assert "DLL load failed" in dependency_error_message(ImportError("DLL load failed"), platform="win32")


# ---------------------------------------------------------------------------
# Modelo de voz
# ---------------------------------------------------------------------------


def test_el_modelo_de_voz_que_falta_o_es_un_puntero_de_git_lfs_se_reconoce(tmp_path):
    ruta = tmp_path / "modelo.onnx"
    assert "no existe" in str(voice_model_problem(ruta))

    ruta.write_bytes(b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 163234740\n")
    assert "git lfs pull" in str(voice_model_problem(ruta))

    ruta.write_bytes(b"\x08\x07" + b"\0" * 1_500_000)
    assert voice_model_problem(ruta) is None


# ---------------------------------------------------------------------------
# Que falta en este equipo
# ---------------------------------------------------------------------------


class _Escritorio:
    """Adaptador que declara lo que se le diga."""

    def __init__(self, captura: CapabilityStatus = CapabilityStatus.DISPONIBLE, permisos: Any = ()) -> None:
        self.captura = captura
        self.permisos = list(permisos)

    def capabilities(self) -> Dict[Capability, CapabilityReport]:
        return {Capability.SCREEN_CAPTURE: CapabilityReport(
            Capability.SCREEN_CAPTURE, self.captura, "captura", "concede el permiso")}

    def check_permissions(self) -> List[PermissionStatus]:
        return self.permisos


def _oido(disponible: bool = True, estado: str = "DISPONIBLE", modelo: Any = object()) -> Any:
    return SimpleNamespace(
        check_audio_input=lambda refresh=False: {
            "available": disponible, "status": estado, "detail": "detalle", "instructions": "instrucciones"},
        transcription_node=SimpleNamespace(model=modelo),
    )


@pytest.fixture
def con_modelos(monkeypatch):
    """Ollama responde con los modelos que se le digan."""
    def poner(modelos: Any) -> None:
        monkeypatch.setattr(ollama_server, "server_responds", lambda host=None: modelos is not False)
        monkeypatch.setattr(ollama_server, "list_models", lambda host=None: modelos or None)

    return poner


def _por_componente(**datos: Any) -> Dict[str, Dict[str, str]]:
    datos.setdefault("desktop", _Escritorio())
    return {hallazgo["component"]: hallazgo for hallazgo in collect_startup_findings(**datos)}


def test_sin_ollama_se_dice_y_los_modelos_quedan_sin_comprobar(con_modelos):
    con_modelos(False)
    hallazgos = _por_componente()
    assert hallazgos["ollama"]["status"] == startup_check.UNSUPPORTED
    assert hallazgos["ollama"]["instructions"]
    assert hallazgos["modelo:llama3"]["status"] == startup_check.UNVERIFIED


def test_los_modelos_que_faltan_dicen_como_descargarlos(con_modelos):
    con_modelos(["llama3:latest"])
    hallazgos = _por_componente()
    assert hallazgos["modelo:llama3"]["status"] == startup_check.AVAILABLE
    faltan = hallazgos["modelo:qwen3-vl:8b-instruct"]
    assert faltan["status"] == startup_check.UNSUPPORTED
    assert faltan["instructions"] == "ollama pull qwen3-vl:8b-instruct"


def test_abrir_programas_no_consta_como_que_falta_por_no_ser_cosa_del_escritorio(con_modelos):
    """Los dos adaptadores de escritorio lo declaran no soportado: lo lleva el lanzador de aplicaciones."""
    con_modelos(["llama3"])
    escritorio = _Escritorio()
    propias = escritorio.capabilities()
    escritorio.capabilities = lambda: {  # type: ignore[method-assign]
        **propias, Capability.LAUNCH: CapabilityReport(Capability.LAUNCH, CapabilityStatus.NO_SOPORTADO)}

    componentes = [nombre for nombre in _por_componente(desktop=escritorio) if nombre.startswith("capacidad:")]

    assert componentes == ["capacidad:" + Capability.SCREEN_CAPTURE.value]


def test_un_microfono_sin_permiso_ofrece_escribir_las_ordenes(con_modelos):
    con_modelos(["llama3"])
    microfono = _por_componente(ear=_oido(False, "SIN_PERMISO"))["microfono"]
    assert microfono["status"] == "SIN_PERMISO"
    assert microfono["instructions"] == "instrucciones"
    assert "--texto" in microfono["effect"]


def test_sin_modelo_de_transcripcion_se_avisa(con_modelos):
    con_modelos(["llama3"])
    assert _por_componente(ear=_oido(modelo=None))["whisper"]["status"] == startup_check.UNSUPPORTED
    assert _por_componente(ear=_oido())["whisper"]["status"] == startup_check.AVAILABLE


def test_con_el_modo_texto_no_se_mira_el_microfono(con_modelos):
    con_modelos(["llama3"])
    assert "microfono" not in _por_componente(ear=None)


def test_sin_boca_se_responde_por_escrito_y_se_dice_por_que(con_modelos):
    con_modelos(["llama3"])
    voz = _por_componente(mouth=None, mouth_error="falta libsndfile")["voz"]
    assert voz["status"] == startup_check.UNSUPPORTED
    assert voz["detail"] == "falta libsndfile"
    assert "por escrito" in voz["effect"]


def test_la_voz_de_respaldo_dice_que_le_pasa_al_modelo(con_modelos, tmp_path):
    con_modelos(["llama3"])
    boca = SimpleNamespace(tts_engine="pyttsx3", ONNX_MODEL_PATH=tmp_path / "falta.onnx")
    voz = _por_componente(mouth=boca)["voz"]
    assert voz["status"] == startup_check.AVAILABLE
    assert "respaldo" in voz["detail"] and "no existe" in voz["detail"]


def test_los_permisos_y_capacidades_del_escritorio_salen_uno_a_uno(con_modelos):
    con_modelos(["llama3"])
    permiso = PermissionStatus(next(iter(PermissionKind)), CapabilityStatus.SIN_PERMISO, "denegado", "abre Ajustes")
    hallazgos = _por_componente(desktop=_Escritorio(CapabilityStatus.SIN_PERMISO, [permiso]))
    assert hallazgos["capacidad:" + Capability.SCREEN_CAPTURE.value]["status"] == "SIN_PERMISO"
    assert hallazgos["permiso:" + permiso.kind.value]["instructions"] == "abre Ajustes"


def test_una_fuente_que_falla_no_oculta_las_demas(con_modelos):
    con_modelos(["llama3"])

    def estropeado(refresh: bool = False) -> Dict[str, Any]:
        raise RuntimeError("dispositivo desconectado")

    hallazgos = _por_componente(ear=SimpleNamespace(check_audio_input=estropeado))
    assert hallazgos["microfono"]["status"] == startup_check.UNVERIFIED
    assert "desconectado" in hallazgos["microfono"]["detail"]
    assert "voz" in hallazgos and "ollama" in hallazgos


def test_el_informe_cuenta_lo_que_falta_y_lo_escribe_como_aviso():
    avisos: List[str] = []
    registro = SimpleNamespace(
        info=lambda *args: None, warning=lambda texto, *args: avisos.append(texto % args))
    hallazgos = [
        {"component": "voz", "status": "DISPONIBLE", "detail": "", "instructions": "", "effect": ""},
        {"component": "whisper", "status": "NO_SOPORTADO", "detail": "falta", "instructions": "instala",
         "effect": "no te entiendo"},
    ]
    assert log_startup_findings(hallazgos, registro) == 1
    assert avisos == ["FALTA whisper (NO_SOPORTADO): falta instala Sin esto, no te entiendo."]


# ---------------------------------------------------------------------------
# Modelos de Ollama
# ---------------------------------------------------------------------------


def test_llama3_vale_con_su_etiqueta_por_defecto():
    assert ollama_server.missing_models(["llama3", "qwen3-vl:8b"], ["llama3:latest"]) == ["qwen3-vl:8b"]


class _Respuesta:
    def __init__(self, cuerpo: bytes) -> None:
        self.cuerpo = cuerpo

    def read(self) -> bytes:
        return self.cuerpo

    def __enter__(self) -> "_Respuesta":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


@pytest.mark.parametrize("cuerpo, esperado", [
    (b'{"models": [{"name": "llama3:latest"}, {"model": "otro"}]}', ["llama3:latest", "otro"]),
    (b"{}", []),
    (b"no es json", None),
])
def test_la_lista_de_modelos_se_lee_del_servidor(monkeypatch, cuerpo, esperado):
    monkeypatch.setattr(
        ollama_server, "_NO_PROXY_OPENER", SimpleNamespace(open=lambda url, timeout: _Respuesta(cuerpo)))
    assert ollama_server.list_models("http://127.0.0.1:1") == esperado


def test_los_modelos_son_los_que_descarga_el_instalador_y_usa_la_vision():
    for opcional in ("cv2", "pydantic"):  # los importa la vision
        pytest.importorskip(opcional)
    from src.eyes.vision.vision import DEFAULT_VISION_MODEL

    ruta = RAIZ / "docs" / "requirements" / "install_jarvis.py"
    spec = importlib.util.spec_from_file_location("instalador_jarvis", ruta)
    assert spec is not None and spec.loader is not None
    instalador = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(instalador)

    nombres = {nombre for nombre, _efecto in startup_check.OLLAMA_MODELS}
    assert nombres == set(instalador.OLLAMA_MODELS)
    assert DEFAULT_VISION_MODEL in nombres
