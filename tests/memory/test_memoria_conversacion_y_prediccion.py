# -*- coding: ascii -*-
"""
Memoria de conversacion y memoria predictiva en un equipo limpio (5.4, 5.6).

Con un directorio de trabajo vacio, crear la memoria de conversacion no deja
carpetas con nombre de fichero (antes ``data/prediction_memory.json/`` impedia
guardar la memoria predictiva), el historial va a ``data/`` y la memoria
predictiva guarda su fichero sin temporales. De un comando se guarda el comando
y como fue, nunca las ventanas abiertas.
"""

from __future__ import annotations

import json
import pytest

import src.desktop.platform_contract as contrato
from src.memory.conversation import ConversationMemory, DomainMemory, Goal
from src.memory.prediction import EnhancedPredictionMemory, get_enhanced_prediction_memory, get_prediction_memory
from src.memory.storage import Entity


def _objetivo(goal_id: str = "g1") -> Goal:
    return Goal(goal_id, "open_application", "Chrome", "Abrir Chrome")


# ---------------------------------------------------------------------------
# Equipo limpio
# ---------------------------------------------------------------------------


def test_la_memoria_de_conversacion_no_crea_carpetas_con_nombre_de_fichero(tmp_path, monkeypatch):
    estaticos = tmp_path / "aliases_estaticos.json"
    estaticos.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ConversationMemory, "STATIC_COMMAND_ALIASES_FILE", str(estaticos))
    monkeypatch.setattr(ConversationMemory, "_static_alias_cache", None)

    memoria = ConversationMemory()

    assert not (tmp_path / "data" / "prediction_memory.json").exists()
    assert not (tmp_path / "data" / "jarvis_memory.json").exists()
    assert memoria.save_conversation("hola", "que tal") is True
    historial = json.loads((tmp_path / "data" / "conversational_memory.json").read_text(encoding="utf-8"))
    assert [entrada["content"] for entrada in historial] == ["hola", "que tal"]
    assert memoria.clear_predictive_data() is True


def test_la_memoria_predictiva_guarda_su_fichero_sin_temporales(tmp_path):
    ruta = tmp_path / "data" / "prediction_memory.json"
    memoria = EnhancedPredictionMemory(str(ruta))

    memoria.record_goal_execution(_objetivo(), True, 0.5, 1.0, {})

    assert [fichero.name for fichero in ruta.parent.iterdir()] == ["prediction_memory.json"]
    guardado = json.loads(ruta.read_text(encoding="utf-8"))
    assert [registro["goal_id"] for registro in guardado["goal_history"]] == ["g1"]


def test_lo_guardado_se_recupera_al_reiniciar(tmp_path):
    ruta = tmp_path / "prediction_memory.json"
    EnhancedPredictionMemory(str(ruta)).record_goal_execution(_objetivo(), True, 0.5, 1.0, {})

    reiniciada = EnhancedPredictionMemory(str(ruta))

    assert [registro["goal_id"] for registro in reiniciada.get_goal_prediction_history()] == ["g1"]


def test_una_carpeta_vacia_con_el_nombre_del_fichero_se_quita(tmp_path):
    ruta = tmp_path / "data" / "prediction_memory.json"
    ruta.mkdir(parents=True)

    EnhancedPredictionMemory(str(ruta)).record_goal_execution(_objetivo(), True, 0.5, 1.0, {})

    assert ruta.is_file()


def test_una_carpeta_con_contenido_no_se_borra_y_no_poder_guardar_no_lanza(tmp_path):
    ruta = tmp_path / "data" / "prediction_memory.json"
    ruta.mkdir(parents=True)
    (ruta / "conversational_memory.json").write_text("[]", encoding="utf-8")

    EnhancedPredictionMemory(str(ruta)).record_goal_execution(_objetivo(), True, 0.5, 1.0, {})

    assert (ruta / "conversational_memory.json").read_text(encoding="utf-8") == "[]"
    assert list(ruta.parent.glob("*.tmp")) == []


def test_la_tasa_de_exito_de_una_ruta_no_pasa_de_uno(tmp_path):
    memoria = EnhancedPredictionMemory(str(tmp_path / "prediction_memory.json"))

    for _ in range(25):
        memoria._update_path_cache(_objetivo(), True, 2.0, 1.0)
    memoria._update_path_cache(_objetivo(), False, 4.0, 3.0)

    ruta = memoria.get_cached_path("open_application", "Chrome")
    assert ruta is not None
    assert len(ruta["executions"]) == 20
    assert ruta["success_rate"] == pytest.approx(19 / 20)
    assert ruta["avg_time"] == pytest.approx((19 * 2.0 + 4.0) / 20)
    assert ruta["avg_cost"] == pytest.approx((19 * 1.0 + 3.0) / 20)


# ---------------------------------------------------------------------------
# Comandos ejecutados
# ---------------------------------------------------------------------------


def test_un_comando_se_guarda_y_ensena_sin_mirar_las_ventanas(tmp_path, monkeypatch):
    """Antes lanzaba siempre al convertirlo en objetivo, despues de leer los titulos de las ventanas."""
    def prohibido() -> None:
        raise AssertionError("no se mira el escritorio")

    monkeypatch.setattr(contrato, "get_desktop_platform", prohibido)
    ruta = tmp_path / "prediction_memory.json"
    memoria = EnhancedPredictionMemory(str(ruta))

    memoria.record_command("abrir_chrome", success=True, execution_time=1.5)
    memoria.record_command("abrir_chrome", success=False)

    reiniciada = EnhancedPredictionMemory(str(ruta))
    assert [e["command"] for e in reiniciada.data["events"]] == ["abrir_chrome", "abrir_chrome"]
    assert set(reiniciada.data["events"][0]) == {
        "timestamp", "datetime", "weekday", "hour", "command", "success", "source", "execution_time"}
    assert len(reiniciada.get_goal_prediction_history("open_application")) == 2  # releerlo no los duplica
    assert reiniciada.get_success_rate("open_application") == pytest.approx(0.5)


def test_se_puede_predecir_despues_de_haber_registrado_algo(tmp_path):
    """El historial de costes es una lista por tipo: leerlo como diccionario lanzaba."""
    memoria = EnhancedPredictionMemory(str(tmp_path / "prediction_memory.json"))
    memoria.record_command("abrir_chrome", execution_time=1.0)

    prediccion = memoria.predict_goal_from_input("abre spotify", {})

    assert prediccion.predicted_goal is not None
    assert (prediccion.predicted_goal.type, prediccion.predicted_goal.target) == ("open_application", "spotify")
    assert prediccion.estimated_cost == pytest.approx((5.0 + 1.0) / 2)


def test_sin_ninguna_senal_no_se_inventa_un_objetivo(tmp_path):
    memoria = EnhancedPredictionMemory(str(tmp_path / "prediction_memory.json"))
    memoria.data["entity_usage"] = {"sin_nombre": {"usage_count": 900}}

    prediccion = memoria.predict_goal_from_input("que hora es", {})

    assert prediccion.predicted_goal is None
    assert prediccion.confidence == pytest.approx(0.0)
    assert memoria._predict_entity_usage("que hora es")["likely_entities"] == []


def test_la_memoria_predictiva_del_proceso_es_una_sola():
    assert get_prediction_memory() is get_prediction_memory()
    assert get_prediction_memory() is get_enhanced_prediction_memory()


def test_un_fichero_ilegible_se_copia_antes_de_escribir_encima(tmp_path):
    ruta = tmp_path / "prediction_memory.json"
    ruta.write_text("{ cortado", encoding="utf-8")

    EnhancedPredictionMemory(str(ruta)).record_command("abrir_chrome")

    copias = [p for p in tmp_path.iterdir() if p.name != ruta.name]
    assert [p.read_text(encoding="utf-8") for p in copias] == ["{ cortado"]
    assert json.loads(ruta.read_text(encoding="utf-8"))["events"]


# ---------------------------------------------------------------------------
# Memoria de dominio de la conversacion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("buscada, encontrada", [
    ("pokimane", "pokimane"), ("  POKI ", "pokimane"), ("poki mane", None), ("", None), ("pok", None),
])
def test_la_entidad_de_dominio_se_busca_por_nombre_o_alias_exactos(buscada, encontrada):
    dominio = DomainMemory.__new__(DomainMemory)
    dominio.entities = {
        "pokimane": Entity(id="pokimane", type="streamer", name="Pokimane", properties={}, aliases=["Poki"],
                           created_at="2024-01-01T00:00:00", updated_at="2024-01-01T00:00:00"),
    }

    entidad = dominio.get_entity(buscada)

    assert (entidad.id if entidad else None) == encontrada
