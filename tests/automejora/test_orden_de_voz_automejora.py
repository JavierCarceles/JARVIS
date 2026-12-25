# -*- coding: utf-8 -*-
"""
La orden de voz "jarvis mejorate ..." de principio a fin (19.1, 19.9, 20.8): que
se pregunta antes de empezar, cuando no se hace nada y que pasa con una mejora a
medias. El ciclo se sustituye por un doble que anota la operacion que recibe.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from src.automejora import ciclo, operacion, workspace
from src.automejora.puntero import Pointer

PUNTERO = "ESTADO\nCURRENT_PHASE: 1.1\nCURRENT_WORK_UNIT: 1.1.1\nCURRENT_WORK_STATUS: PENDIENTE\nLAST_COMPLETED_UNIT: 1.0.9\n\n"
ORDEN = "Jarvis, mej\u00f3rate: a\u00f1ade un modo oscuro"


class _Voz:
    """Contesta a las preguntas lo que se le programe y las anota."""

    def __init__(self, *respuestas: bool) -> None:
        self.respuestas = list(respuestas)
        self.preguntas: List[str] = []

    def __call__(self, pregunta: str) -> bool:
        self.preguntas.append(pregunta)
        return self.respuestas.pop(0)


@pytest.fixture
def ejecutadas(monkeypatch) -> List[Dict[str, Any]]:
    """Operaciones que se han llegado a poner en marcha."""
    vistas: List[Dict[str, Any]] = []

    def run(operacion_en_curso: Dict[str, Any], deps: ciclo.Deps) -> str:
        assert deps.lock_file.exists()  # corre con el cerrojo cogido
        vistas.append(dict(operacion_en_curso))
        return "Mejora terminada."

    monkeypatch.setattr(ciclo, "run", run)
    return vistas


@pytest.fixture
def deps(tmp_path) -> ciclo.Deps:
    raiz = tmp_path / "proyecto"
    (raiz / "mejora").mkdir(parents=True)
    (raiz / ciclo.POINTER_FILE).write_text(PUNTERO, encoding="utf-8")

    def nadie(*_args: Any) -> Any:
        raise AssertionError("no se tenia que usar")

    return ciclo.Deps(
        project_root=raiz, data_dir=tmp_path / "datos", provider=nadie, assistant=None, run_tests=nadie,
        ask=nadie, process_alive=lambda pid: True)


def _a_medias(deps: ciclo.Deps) -> Dict[str, Any]:
    op = operacion.new_operation(
        "quita el parpadeo", Pointer("1.1", "1.1.1", "PENDIENTE", "1.0.9"), 1, "20261225T040000")
    op["paso"] = operacion.STEP_QUEUE
    op["causa"] = "El asistente no esta auditado"
    operacion.save(deps.operation_file, op)
    return op


def _guardada(deps: ciclo.Deps) -> Dict[str, Any]:
    return json.loads(Path(deps.operation_file).read_text(encoding="utf-8"))


@pytest.mark.parametrize("frase", ["abre chrome", "mejora el brillo", None, ""])
def test_cualquier_otra_frase_sigue_su_camino(deps, ejecutadas, frase):
    voz = _Voz()
    assert ciclo.handle_voice_order(frase, voz, deps) is None
    assert (voz.preguntas, ejecutadas) == ([], [])


def test_sin_explicacion_no_se_pregunta_nada_ni_se_empieza(deps, ejecutadas):
    voz = _Voz()
    dicho = ciclo.handle_voice_order("jarvis mejorate", voz, deps)
    assert "que quieres que mejore" in str(dicho)
    assert (voz.preguntas, ejecutadas) == ([], [])


def test_antes_de_empezar_se_dice_que_se_envia_y_que_se_cambia(deps, ejecutadas):
    voz = _Voz(False)
    dicho = ciclo.handle_voice_order(ORDEN, voz, deps)
    assert "OpenAI" in voz.preguntas[0] and "cambiare" in voz.preguntas[0]
    assert "a\u00f1ade un modo oscuro" in voz.preguntas[0]
    assert "la unidad activa del roadmap, la 1.1.1" in voz.preguntas[0]  # se cerrara aunque se pida otra cosa
    assert dicho == "De acuerdo, no hago nada."
    assert ejecutadas == []
    assert not deps.operation_file.exists()


def test_con_un_si_se_ejecuta_una_vez_y_se_suelta_el_cerrojo(deps, ejecutadas):
    dicho = ciclo.handle_voice_order(ORDEN, _Voz(True), deps)
    assert dicho == "Mejora terminada."
    assert "[CMD:" not in str(dicho)
    assert [op["explicacion"] for op in ejecutadas] == ["a\u00f1ade un modo oscuro"]
    assert ejecutadas[0]["pid"] == os.getpid()
    assert not deps.lock_file.exists()


def test_una_mejora_a_medias_se_continua_si_se_dice_que_si(deps, ejecutadas):
    guardada = _a_medias(deps)
    voz = _Voz(True)
    ciclo.handle_voice_order(ORDEN, voz, deps)
    assert "quita el parpadeo" in voz.preguntas[0]
    assert len(voz.preguntas) == 1
    assert (ejecutadas[0]["id"], ejecutadas[0]["causa"]) == (guardada["id"], None)


def test_un_secreto_dictado_no_se_repite_ni_se_guarda(deps, ejecutadas):
    voz = _Voz(True)
    ciclo.handle_voice_order("jarvis mejorate entra con la clave hunter2 en la web", voz, deps)
    assert "hunter2" not in voz.preguntas[0]
    assert "hunter2" not in ejecutadas[0]["explicacion"]


def test_una_respuesta_que_no_se_entiende_no_tira_el_trabajo(deps, ejecutadas):
    guardada = _a_medias(deps)
    dicho = ciclo.handle_voice_order(ORDEN, _Voz(False, False), deps)
    assert str(dicho).startswith("La dejo como esta.")
    assert _guardada(deps) == guardada
    assert ejecutadas == []


def test_al_cancelar_se_deshace_lo_que_estaba_a_medio_incorporar(deps, ejecutadas, tmp_path):
    op = _a_medias(deps)
    for carpeta, valor in ((deps.project_root, 1), (tmp_path / "copia", 2)):
        (carpeta / "src").mkdir(parents=True)
        (carpeta / "src" / "demo.py").write_text(f"VALOR = {valor}\n", encoding="utf-8")
    workspace.incorporate(tmp_path / "copia", deps.project_root, workspace.Changes(modified=("src/demo.py",)),
                          deps.folder(op) / "respaldo" / "envio-1")
    op["prompts"] = [{"id": "P1", "estado": operacion.COLLECTED, "envio": "envio-1"}]
    operacion.save(deps.operation_file, op)

    dicho = ciclo.handle_voice_order(ORDEN, _Voz(False, True), deps)

    assert str(dicho).startswith("Mejora cancelada.") and "No he podido" not in str(dicho)
    assert (deps.project_root / "src" / "demo.py").read_text(encoding="utf-8") == "VALOR = 1\n"
    assert ejecutadas == []


def test_una_mejora_a_medias_se_cancela_si_se_confirma(deps, ejecutadas):
    _a_medias(deps)
    dicho = ciclo.handle_voice_order(ORDEN, _Voz(False, True), deps)
    assert str(dicho).startswith("Mejora cancelada.")
    assert _guardada(deps)["paso"] == operacion.STEP_CANCELLED
    assert ejecutadas == []
    # La siguiente orden ya empieza de nuevo.
    ciclo.handle_voice_order(ORDEN, _Voz(True), deps)
    assert ejecutadas[0]["explicacion"] == "a\u00f1ade un modo oscuro"


def test_si_otro_proceso_esta_mejorando_no_se_empieza_otra(deps, ejecutadas):
    deps.lock_file.parent.mkdir(parents=True, exist_ok=True)
    operacion.acquire(deps.lock_file, os.getpid() + 1, lambda pid: True)
    dicho = ciclo.handle_voice_order(ORDEN, _Voz(True), deps)
    assert "Ya hay una mejora en marcha" in str(dicho)
    assert ejecutadas == []
    assert deps.lock_file.exists()  # el cerrojo del otro no se toca


def test_si_el_puntero_no_se_puede_leer_no_se_empieza(deps, ejecutadas):
    (deps.project_root / ciclo.POINTER_FILE).write_text("sin puntero\n", encoding="utf-8")
    dicho = ciclo.handle_voice_order(ORDEN, _Voz(True), deps)
    assert "puntero" in str(dicho)
    assert ejecutadas == []


def test_un_proceso_mas_nuevo_que_el_cerrojo_no_es_quien_lo_cogio(tmp_path):
    """Windows reutiliza los numeros de proceso: sin esto, el cerrojo de un JARVIS muerto no se soltaria nunca."""
    pytest.importorskip("psutil")
    cerrojo = tmp_path / "cerrojo"
    cerrojo.write_text(str(os.getpid()), encoding="ascii")
    assert ciclo._process_alive(os.getpid(), cerrojo) is True

    os.utime(cerrojo, (1000.0, 1000.0))
    assert ciclo._process_alive(os.getpid(), cerrojo) is False


@pytest.mark.parametrize("salida, codigo, pasan", [
    (b"3 passed in 0.10s", 0, True),
    (b"2 skipped in 0.01s", 0, False),          # todo saltado: no se ha comprobado nada
    (b"1 failed, 2 passed in 0.10s", 1, False),
])
def test_solo_vale_si_algun_test_ha_pasado(tmp_path, monkeypatch, salida, codigo, pasan):
    def run(orden: Any, **opciones: Any) -> Any:
        opciones["stdout"].write(salida)
        return SimpleNamespace(returncode=codigo)

    monkeypatch.setattr(ciclo.subprocess, "run", run)
    assert ciclo._run_pytest(tmp_path, ["tests/test_x.py"]) == (pasan, salida.decode("ascii"))


def test_la_configuracion_ausente_o_ilegible_deja_todo_sin_configurar(tmp_path):
    assert ciclo.load_settings(tmp_path) == {}
    (tmp_path / "config").mkdir()
    (tmp_path / ciclo.SETTINGS_FILE).write_text("{", encoding="utf-8")
    assert ciclo.load_settings(tmp_path) == {}


def test_los_tests_de_la_copia_no_heredan_la_clave_del_proveedor(tmp_path, monkeypatch):
    """Los tests los ha escrito o cambiado el asistente: no deben poder leerla."""
    monkeypatch.setenv("OPENAI_API_KEY", "valor-de-prueba")
    monkeypatch.setenv("JARVIS_TEST_GUI_REAL", "1")
    entornos: List[Dict[str, str]] = []

    def run(orden: Any, **opciones: Any) -> Any:
        entornos.append(opciones["env"])
        raise OSError("no se ejecuta nada")

    monkeypatch.setattr(ciclo.subprocess, "run", run)
    paso, salida = ciclo._run_pytest(tmp_path, ["tests/test_x.py"])
    assert paso is False and "OSError" in salida
    assert "OPENAI_API_KEY" not in entornos[0] and "JARVIS_TEST_GUI_REAL" not in entornos[0]
