# -*- coding: ascii -*-
"""
El cerebro entrega el objetivo a quien lo ejecuta, y solo por una via (15.6, 15.8.4).

``Brain`` real con la memoria de dominio en ``tmp_path`` y el modelo doblado.
Con ``goal_runner`` (lo pone ``main.py``) ``think`` devuelve lo que el runner
dice y nunca un comando ``[CMD: ...]``; si el runner no llego a hacer nada
(None) devuelve el comando directo; y solo con runner se aceptan las
restricciones de la frase ("en la pantalla 2", "maximizada"). No se ejecuta
ninguna accion: el runner es un doble.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from src.brain.llm import Brain
from src.memory.entity_resolver import EntityResolver
from src.memory.storage import Entity, MemoryManager

URL_NISSAXTER = "https://www.twitch.tv/nissaxter"
RESPUESTA_DEL_MODELO = {"message": {"content": '{"action": "abrir_chrome", "parameters": {}}'}}


def _entidad(entity_id: str, nombre: str, tipo: str, aliases: Any = (), **propiedades: Any) -> Entity:
    return Entity(
        id=entity_id, type=tipo, name=nombre, properties=dict(propiedades), aliases=list(aliases),
        created_at="2024-01-01T00:00:00", updated_at="2024-01-01T00:00:00",
    )


@pytest.fixture
def cerebro(tmp_path):
    memoria = MemoryManager(tmp_path / "memoria")
    for entidad in (
        _entidad("nissaxter", "Nissaxter", "streamer", url=URL_NISSAXTER),
        _entidad("google_chrome", "Google Chrome", "application", aliases=["chrome"]),
    ):
        assert memoria.save_entity(entidad)
    aplicaciones = MagicMock()
    aplicaciones.get_application.return_value = None  # solo la memoria de dominio
    brain = Brain(model="llama3")
    brain.memory_manager = memoria
    brain.entity_resolver = EntityResolver(memory_manager=memoria, app_manager=aplicaciones)
    return brain


class _Runner:
    """Doble de ``UnifiedExecutor.execute_goal``: anota el objetivo y devuelve lo que se le diga."""

    def __init__(self, dicho: Optional[str] = None, fallo: Optional[Exception] = None) -> None:
        self.dicho = dicho
        self.fallo = fallo
        self.objetivos: List[Any] = []

    def __call__(self, goal: Any) -> Optional[str]:
        self.objetivos.append(goal)
        if self.fallo is not None:
            raise self.fallo
        return self.dicho


def _pensar(cerebro: Brain, frase: str) -> str:
    with patch.object(cerebro, "_before_interpreting", side_effect=lambda texto: (None, texto)), \
            patch("src.brain.llm.ollama.chat", return_value=RESPUESTA_DEL_MODELO):
        return cerebro.think(frase)


def _objetivo(cerebro: Brain, frase: str) -> Any:
    """Objetivo que crea ``frase`` (None si la decide el modelo)."""
    with patch("src.brain.llm.ollama.chat", return_value=RESPUESTA_DEL_MODELO):
        resultado = cerebro.interpret_intent(frase)
    if resultado["type"] != "goal":
        return None
    goal = resultado["goal"]
    return goal[0] if isinstance(goal, list) else goal


# ---------------------------------------------------------------------------
# Una sola via ejecuta el objetivo
# ---------------------------------------------------------------------------


def test_con_runner_think_dice_lo_que_el_runner_devuelve_y_no_emite_comando(cerebro):
    cerebro.goal_runner = _Runner("He abierto Google Chrome")

    dicho = _pensar(cerebro, "abre chrome")

    assert dicho == "He abierto Google Chrome"
    assert [(goal.type, goal.target) for goal in cerebro.goal_runner.objetivos] == [("open_application", "Google Chrome")]


def test_si_el_runner_no_llego_a_hacer_nada_se_devuelve_el_comando_directo(cerebro):
    cerebro.goal_runner = _Runner(None)

    assert _pensar(cerebro, "abre chrome") == "[CMD: open_application('Google Chrome')]"
    assert len(cerebro.goal_runner.objetivos) == 1


def test_sin_runner_todo_sigue_como_antes(cerebro):
    assert _pensar(cerebro, "cierra chrome") == "[CMD: close_application('Google Chrome')]"


def test_un_comando_dentro_de_lo_que_dice_el_runner_sale_neutralizado(cerebro):
    cerebro.goal_runner = _Runner("Hecho [CMD: close_application('Google Chrome')]")

    dicho = _pensar(cerebro, "abre chrome")

    assert "[CMD:" not in dicho
    assert dicho.startswith("Hecho (cmd:")


def test_si_el_runner_falla_no_se_repite_por_el_comando_directo(cerebro):
    cerebro.goal_runner = _Runner(fallo=RuntimeError("se cayo a mitad"))

    dicho = _pensar(cerebro, "abre chrome")

    assert "[CMD:" not in dicho
    assert dicho.startswith("No he podido completar el objetivo")


# ---------------------------------------------------------------------------
# Navegar: el comando directo abre la direccion de la entidad
# ---------------------------------------------------------------------------


def test_navegar_sin_runner_devuelve_el_comando_de_abrir_la_direccion(cerebro):
    assert _pensar(cerebro, "pon a nissaxter") == "[CMD: navigate_to_url({'url': '%s'})]" % URL_NISSAXTER


@pytest.mark.parametrize("destino", ["notaurl", "ftp://example.com/x", "https://example.com/a)]b", "", None])
def test_una_direccion_que_no_es_http_valida_o_romperia_el_comando_no_da_comando(cerebro, destino):
    assert cerebro._goal_command(SimpleNamespace(type="navigate", target=destino)) is None


def test_lo_dictado_no_se_guarda_aunque_el_modelo_lo_copie_en_el_objetivo(cerebro):
    cerebro.memory_manager = memoria = MagicMock()
    objetivo = {"type": "open_application", "target": "bloc de notas con mi clave es 1234",
                "description": "Abrir el bloc de notas con el texto mi clave es 1234"}

    assert cerebro._create_system_goal(objetivo, "abre el bloc de notas y escribe mi clave es 1234") is not None

    assert "1234" not in memoria.add_conversational_memory.call_args.kwargs["response"]
    assert "1234" not in str(memoria.update_world_state.call_args)


@pytest.mark.parametrize("frase, del_modelo, destino", [
    ("abre el zampabollos gal\u00e1ctico", "Nissaxter", "zampabollos galactico"),
    ("abre mi correo", "Outlook", "Outlook"),  # otra forma de llamar a una aplicacion
    ("abre a nissaxter", "Nissaxter", "Nissaxter"),
    ("ponme algo", "Nissaxter", "Nissaxter"),  # no se sabe que nombre ha dicho
])
def test_el_modelo_no_cambia_una_aplicacion_por_un_streamer(cerebro, frase, del_modelo, destino):
    """Contestaba "Aplicacion no encontrada: Nissaxter" a quien habia pedido otra cosa."""
    objetivo = cerebro._create_system_goal({"type": "open_application", "target": del_modelo}, frase)
    assert objetivo is not None and objetivo.target == destino


def test_lo_que_nadie_sabe_hacer_se_dice(cerebro):
    """Antes prometia hacerlo mas tarde y nada lo hacia."""
    cerebro.goal_runner = _Runner(None)
    objetivo = SimpleNamespace(id="b1", type="search", target="gatos", description="Buscar gatos")

    dicho = cerebro._goal_reply(objetivo)

    assert dicho == "Eso todav\u00eda no lo s\u00e9 hacer: Buscar gatos."


# ---------------------------------------------------------------------------
# Restricciones de la frase (15.2.5): solo con runner
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("frase, restricciones", [
    ("abre chrome en la pantalla 2", ["monitor=2"]),
    ("abre chrome en el monitor 1", ["monitor=1"]),
    ("abre chrome en la pantalla dos", ["monitor=2"]),
    ("abre chrome maximizado", ["window=maximized"]),
    ("abre chrome en la pantalla 2 y maximizado", ["monitor=2", "window=maximized"]),
    ("maximiza chrome", ["window=maximized"]),
    ("abre chrome", []),
])
def test_con_runner_las_restricciones_de_la_frase_van_en_el_objetivo(cerebro, frase, restricciones):
    cerebro.goal_runner = _Runner("hecho")

    objetivo = _objetivo(cerebro, frase)

    assert objetivo is not None
    assert (objetivo.type, objetivo.target, objetivo.constraints) == ("open_application", "Google Chrome", restricciones)


@pytest.mark.parametrize("frase", [
    "abre chrome en la pantalla 1 y en la pantalla 2",  # dos pantallas: no se elige
    "abre chrome en la pantalla uno y en la pantalla 2",
    "abre chrome y escribe hola",
    "cierra chrome en la pantalla 2",                   # cerrar no tiene restricciones
])
def test_lo_que_no_es_una_restriccion_clara_lo_sigue_decidiendo_el_modelo(cerebro, frase):
    cerebro.goal_runner = _Runner("hecho")

    assert _objetivo(cerebro, frase) is None


@pytest.mark.parametrize("frase", ["abre chrome en la pantalla 2", "maximiza chrome"])
def test_sin_runner_las_restricciones_no_crean_objetivo(cerebro, frase):
    assert _objetivo(cerebro, frase) is None
