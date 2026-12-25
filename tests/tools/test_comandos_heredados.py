# -*- coding: utf-8 -*-
"""
Comandos heredados ``abrir_<x>`` y ``cerrar_<x>`` (16.1, 16.3): 36.000 aliases de
``config/command_aliases.json`` apuntan a ellos y casi ninguno era una accion
registrada. Acaban en la misma accion que "abre X", con el nombre del catalogo.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

from src.hands.actions.action_registry import ActionRegistry, ActionType
from src.hands.apps import applications_core
from src.tools.executor import UnifiedExecutor

RAIZ = Path(__file__).resolve().parents[2]
CATALOGO = {"youtube": "YouTube", "stack overflow": "Stack Overflow", "stackoverflow": "Stack Overflow"}


@pytest.fixture
def ejecutor(monkeypatch):
    fachada = UnifiedExecutor()
    fachada.registry = ActionRegistry()
    pedidas: List[Any] = []

    def registrar(nombre: str) -> None:
        def accion(app_name: str = "") -> str:
            pedidas.append((nombre, app_name))
            return f"{nombre} {app_name}".strip()

        fachada.registry.register_action(
            name=nombre, description=nombre, action_type=ActionType.APPLICATION,
            parameters={"app_name": {"type": "str", "required": False}})(accion)

    for nombre in ("open_application", "close_application", "abrir_chrome"):
        registrar(nombre)
    fachada.pedidas = pedidas  # type: ignore[attr-defined]
    monkeypatch.setattr(applications_core, "get_application_manager", lambda: SimpleNamespace(
        get_application=lambda nombre: SimpleNamespace(name=CATALOGO[nombre]) if nombre in CATALOGO else None))
    return fachada


def test_abrir_y_cerrar_algo_del_catalogo_son_las_acciones_de_siempre(ejecutor):
    assert ejecutor.process_and_execute("[CMD: abrir_youtube]") == "open_application YouTube"
    assert ejecutor.process_and_execute("[CMD: cerrar_stack_overflow]") == "close_application Stack Overflow"
    assert ejecutor.last_outcome["success"] is True


def test_una_accion_registrada_con_ese_nombre_manda(ejecutor):
    ejecutor.process_and_execute("[CMD: abrir_chrome]")
    assert ejecutor.pedidas == [("abrir_chrome", "")]


@pytest.mark.parametrize("comando", ["abrir_desconocida", "abrir_", "mover_youtube", "abrir", "mejorate"])
def test_lo_que_no_se_conoce_no_se_inventa(ejecutor, comando):
    assert ejecutor.resolve_command(comando) is None
    assert ejecutor.get_command_info(comando) == {}
    assert "no encontrado" in ejecutor.process_and_execute(f"[CMD: {comando}]")
    assert ejecutor.pedidas == []


def test_la_comprobacion_de_alias_de_main_los_reconoce(ejecutor):
    assert ejecutor.get_command_info("abrir_youtube")["action"] == "open_application"


def test_todos_los_aliases_del_proyecto_llevan_a_algo_que_se_puede_ejecutar():
    """Con las acciones registradas de verdad y el catalogo inicial."""
    import src.hands  # noqa: F401 - registra las acciones

    semilla = json.loads((RAIZ / "data" / "knowledge" / "catalogo_inicial.json").read_text(encoding="utf-8"))
    conocidas = {nombre.lower().replace(" ", "") for entidad in semilla
                 for nombre in [entidad["name"], entidad["id"], *entidad["aliases"]]}
    registro = UnifiedExecutor().registry
    registradas = set(registro.get_all_actions())
    aliases = json.loads((RAIZ / "config" / "command_aliases.json").read_text(encoding="utf-8"))
    sin_destino = collections.Counter(
        comando for comando in aliases.values()
        if comando not in registradas and not (
            comando.startswith(("abrir_", "cerrar_")) and comando.split("_", 1)[1].replace("_", "") in conocidas))
    assert dict(sin_destino) == {}
    # Un alias es solo el nombre de la accion: si esta exige un parametro, la frase no hace nada.
    assert [accion for accion in sorted(registradas & set(aliases.values()))
            if not registro.validate_action(accion, {})] == []
