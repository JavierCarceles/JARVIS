# -*- coding: utf-8 -*-
"""
Costes aprendidos (18.1-18.7): de donde salen las muestras, cuando cambian un
coste, hasta donde, como se deshacen y que sobrevive a un reinicio.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, List

import pytest

from src.hands.actions.action_registry import ActionRegistry, ActionType
from src.hands.planner.learning_system import (
    MAX_COST_CHANGE,
    MAX_COST_HISTORY,
    MIN_COST_SAMPLES,
    LearningSystem,
    get_learning_system,
    learning_key,
)
from src.tools import usage

COSTE = 5.0
CLAVE = learning_key("open_application", "Bloc de notas")


def _abre(sistema: LearningSystem, segundos: float, exito: bool = True, app: str = "Bloc de notas",
          coste: float = COSTE) -> None:
    sistema.record_action_execution("open_application", exito, segundos, coste, application=app)


def _abre_varias(sistema: LearningSystem, veces: int, segundos: float, **campos: Any) -> None:
    for _ in range(veces):
        _abre(sistema, segundos, **campos)


# ---------------------------------------------------------------------------
# Cuando se ajusta un coste
# ---------------------------------------------------------------------------


def test_hacen_falta_muestras_suficientes():
    sistema = LearningSystem()
    _abre_varias(sistema, MIN_COST_SAMPLES - 1, 2.0)
    assert sistema.get_cost_adjustments() == {}
    _abre(sistema, 2.0)
    assert sistema.get_cost_adjustments()[CLAVE] < 0


@pytest.mark.parametrize("campos", [{"exito": False}, {"coste": 0.0}, {"coste": -1.0}])
def test_un_fallo_o_un_coste_sin_declarar_no_ensenan_nada(campos):
    sistema = LearningSystem()
    _abre_varias(sistema, 3 * MIN_COST_SAMPLES, 2.0, **campos)
    assert sistema.get_cost_adjustments() == {}


@pytest.mark.parametrize("segundos", [0.0, -3.0, float("nan"), float("inf"), "mucho"])
def test_una_duracion_imposible_no_cuenta(segundos):
    sistema = LearningSystem()
    _abre_varias(sistema, 3 * MIN_COST_SAMPLES, segundos)
    assert sistema.get_cost_adjustments() == {}


@pytest.mark.parametrize("segundos, limite", [(0.01, 1 - MAX_COST_CHANGE), (500.0, 1 + MAX_COST_CHANGE)])
def test_el_coste_nunca_se_aleja_del_declarado_mas_que_el_limite(segundos, limite):
    sistema = LearningSystem(learning_rate=1.0)
    _abre_varias(sistema, 50 * MIN_COST_SAMPLES, segundos)
    assert sistema.get_learned_costs()[CLAVE] == pytest.approx(COSTE * limite)


def test_duraciones_que_van_y_vienen_no_hacen_oscilar_el_coste():
    sistema = LearningSystem()
    for _ in range(40):
        _abre(sistema, 4.0)
        _abre(sistema, 6.0)  # de media, lo declarado
    assert abs(sistema.get_cost_adjustments().get(CLAVE, 0.0)) < COSTE * 0.02


def test_lo_aprendido_de_una_aplicacion_no_pasa_a_otra():
    sistema = LearningSystem()
    _abre_varias(sistema, 4 * MIN_COST_SAMPLES, 1.0)
    _abre(sistema, 9.0, app="Spotify")
    assert set(sistema.get_cost_adjustments()) == {CLAVE}


# ---------------------------------------------------------------------------
# Traza, vuelta atras y reinicio
# ---------------------------------------------------------------------------


def test_cada_ajuste_queda_anotado_y_se_puede_deshacer():
    sistema = LearningSystem()
    _abre_varias(sistema, 2 * MIN_COST_SAMPLES, 1.0)
    ajustes = sistema.cost_adjustments[CLAVE]
    assert len(ajustes) == 2
    assert ajustes[0]["old_cost"] == pytest.approx(COSTE)
    assert ajustes[1]["old_cost"] == pytest.approx(ajustes[0]["new_cost"])

    assert sistema.revert_cost_adjustment(CLAVE) is True
    assert sistema.get_learned_costs()[CLAVE] == pytest.approx(ajustes[0]["new_cost"])
    assert sistema.revert_cost_adjustment(CLAVE) is True
    assert sistema.get_learned_costs() == {} and sistema.get_cost_adjustments() == {}
    assert sistema.revert_cost_adjustment(CLAVE) is False


def test_la_traza_no_crece_sin_fin():
    sistema = LearningSystem(learning_rate=1.0)
    previo = {"old_cost": COSTE, "new_cost": COSTE, "estimated_cost": COSTE}
    sistema.cost_adjustments[CLAVE] = [dict(previo) for _ in range(MAX_COST_HISTORY)]
    _abre_varias(sistema, MIN_COST_SAMPLES, 1.0)
    assert len(sistema.cost_adjustments[CLAVE]) == MAX_COST_HISTORY
    assert sistema.cost_adjustments[CLAVE][-1]["new_cost"] == pytest.approx(COSTE * (1 - MAX_COST_CHANGE))


def test_si_cambia_el_coste_declarado_el_limite_es_el_del_nuevo():
    sistema = LearningSystem()
    _abre_varias(sistema, MIN_COST_SAMPLES, 1.0)
    _abre_varias(sistema, MIN_COST_SAMPLES, 30.0, coste=2 * COSTE)
    assert 0 < abs(sistema.get_cost_adjustments()[CLAVE]) <= 2 * COSTE * MAX_COST_CHANGE


def test_si_baja_el_coste_declarado_lo_aprendido_con_el_anterior_tambien_baja():
    sistema = LearningSystem()
    _abre_varias(sistema, 4 * MIN_COST_SAMPLES, 1.0)
    nuevo = COSTE / 5
    _abre_varias(sistema, MIN_COST_SAMPLES, nuevo * (1 + MAX_COST_CHANGE), coste=nuevo)
    assert sistema.get_learned_costs()[CLAVE] <= nuevo * (1 + MAX_COST_CHANGE) + 1e-9


def test_los_costes_sobreviven_a_un_reinicio_y_no_se_duplican(tmp_path):
    ruta = tmp_path / "costes.json"
    sistema = LearningSystem(storage_path=ruta)
    _abre_varias(sistema, 2 * MIN_COST_SAMPLES + 2, 1.0)
    assert sistema.flush() is True
    assert sistema.flush() is False  # nada nuevo que guardar

    otro = LearningSystem(storage_path=ruta)
    assert otro.get_cost_adjustments() == pytest.approx(sistema.get_cost_adjustments())
    assert otro.cost_samples[CLAVE]["count"] == 2 * MIN_COST_SAMPLES + 2
    _abre_varias(otro, MIN_COST_SAMPLES - 2, 1.0)  # las dos que ya habia cuentan
    assert len(otro.cost_adjustments[CLAVE]) == 3


def test_solo_se_guardan_sumas(tmp_path):
    ruta = tmp_path / "costes.json"
    sistema = LearningSystem(storage_path=ruta)
    sistema.record_action_execution(
        "open_application", True, 1.0, COSTE, context={"frase": "abre mi diario"}, application="Diario")
    sistema.flush()
    assert "frase" not in ruta.read_text(encoding="utf-8") and "abre mi" not in ruta.read_text(encoding="utf-8")


@pytest.mark.parametrize("contenido", ["{", "[]", '{"learned_costs": {"x": -1}, "cost_samples": {}, "cost_adjustments": {}}'])
def test_un_fichero_estropeado_se_aparta_y_se_empieza_de_nuevo(tmp_path, contenido):
    ruta = tmp_path / "costes.json"
    ruta.write_text(contenido, encoding="utf-8")
    sistema = LearningSystem(storage_path=ruta)
    assert sistema.get_learned_costs() == {}
    assert [p.read_text(encoding="utf-8") for p in tmp_path.glob("costes.json.corrupto-*")] == [contenido]
    _abre(sistema, 1.0)
    assert sistema.flush() is True
    assert json.loads(ruta.read_text(encoding="utf-8"))["schema_version"] == 3


# ---------------------------------------------------------------------------
# Una sola captura por accion
# ---------------------------------------------------------------------------


@pytest.fixture
def registro():
    registro = ActionRegistry()
    vistas: List[Any] = []
    registro.set_outcome_observer(lambda info, datos, exito, segundos: vistas.append(
        (info.name, datos, exito, segundos >= 0)))

    def registrar(nombre: str, funcion: Any) -> None:
        registro.register_action(
            name=nombre, description=nombre, action_type=ActionType.SYSTEM,
            parameters={"app_name": {"type": "str", "required": False}})(funcion)

    def falla(app_name: str = "") -> None:
        raise RuntimeError("no se pudo")

    registrar("bien", lambda app_name="": "hecho")
    registrar("mal", lambda app_name="": {"success": False, "error": "no"})
    registrar("lanza", falla)
    return SimpleNamespace(registro=registro, vistas=vistas)


def test_el_registro_avisa_una_vez_de_cada_accion_ejecutada(registro):
    registro.registro.execute_action("bien", {"app_name": "Paint"})
    registro.registro.execute_action("mal")
    with pytest.raises(RuntimeError):
        registro.registro.execute_action("lanza")
    assert registro.vistas == [
        ("bien", {"app_name": "Paint"}, True, True), ("mal", {}, False, True), ("lanza", {}, False, True)]


def test_un_rechazo_previo_no_es_una_muestra(registro):
    with pytest.raises(ValueError):
        registro.registro.execute_action("bien", {"no_existe": 1})
    with pytest.raises(ValueError):
        registro.registro.execute_action("nadie")
    assert registro.vistas == []


def test_un_observador_que_falla_no_estropea_la_accion(registro):
    def observador(*_args: Any) -> None:
        raise OSError("disco lleno")

    registro.registro.set_outcome_observer(observador)
    assert registro.registro.execute_action("bien") == "hecho"


def test_el_observador_de_jarvis_usa_el_nombre_del_catalogo_y_no_guarda_parametros(monkeypatch):
    """Con un alias, la clave es la misma que mira el planificador."""
    bloc = SimpleNamespace(name="Bloc de notas", metadata={"entity_id": "notepad"})
    monkeypatch.setattr(usage, "_catalog_application", {"libreta": bloc}.get)
    info = SimpleNamespace(name="open_application", cost=COSTE, application=None)
    for _ in range(MIN_COST_SAMPLES):
        usage.record_action_outcome(info, {"app_name": "libreta", "texto": "secreto"}, True, 1.0)
        usage.record_action_outcome(info, {"app_name": "desconocida"}, True, 1.0)
    sistema = get_learning_system()
    assert set(sistema.get_cost_adjustments()) == {CLAVE, "open_application"}
    assert all("secreto" not in str(evento.to_dict()) for evento in sistema.events)
