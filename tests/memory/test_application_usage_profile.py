# -*- coding: utf-8 -*-
"""
Perfil de uso (18.9): que se cuenta, cuando hay preferencia, que se guarda y que
control tiene el usuario. El reloj y el escritorio son dobles; no se abre nada.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

from src.ear import vocabulary
from src.hands.apps import applications_core
from src.hands.planner.learning_system import get_learning_system
from src.memory import application_usage
from src.memory.application_usage import (
    MAX_SECONDS_PER_DAY,
    POLL_SECONDS,
    ApplicationUsageProfile,
    ForegroundObserver,
    get_usage_profile,
)
from src.memory.prediction import EnhancedPredictionMemory
from src.tools import usage

LUNES = datetime(2026, 12, 21, 10, 0)


class _Reloj:
    """Hora que se cambia a mano."""

    def __init__(self) -> None:
        self.ahora = LUNES

    def __call__(self) -> float:
        return self.ahora.timestamp()

    def pasa(self, **tiempo: float) -> None:
        self.ahora += timedelta(**tiempo)


@pytest.fixture
def reloj() -> _Reloj:
    return _Reloj()


@pytest.fixture
def perfil(tmp_path, reloj) -> ApplicationUsageProfile:
    return ApplicationUsageProfile(tmp_path / "uso.json", clock=reloj)


def _usa(perfil: ApplicationUsageProfile, reloj: _Reloj, app: str, dias: int, veces_al_dia: int = 1) -> None:
    for _ in range(dias):
        for _ in range(veces_al_dia):
            perfil.record_launch(app)
        reloj.pasa(days=1)


# ---------------------------------------------------------------------------
# Cuando hay preferencia
# ---------------------------------------------------------------------------


def test_una_apertura_suelta_o_un_solo_dia_no_son_una_preferencia(perfil, reloj):
    assert perfil.priority("chrome") is None
    for _ in range(20):
        perfil.record_launch("chrome")
    assert perfil.priority("chrome") is None
    assert perfil.ranked() == []


def test_lo_que_mas_se_usa_va_delante(perfil, reloj):
    for _ in range(10):
        perfil.record_launch("spotify")
        if reloj.ahora.day % 3 == 0:
            perfil.record_launch("paint")
        reloj.pasa(days=1)
    orden = [app for app, _peso in perfil.ranked()]
    assert orden == ["spotify", "paint"]
    assert all(0.0 <= peso <= 1.0 for peso in perfil.weights().values())


def test_lo_que_se_deja_de_usar_va_perdiendo_peso(perfil, reloj):
    _usa(perfil, reloj, "chrome", dias=8)
    recien = perfil.priority("chrome")
    reloj.pasa(days=28)
    assert recien is not None
    assert perfil.priority("chrome") == pytest.approx(recien / 4, rel=0.05)


def test_la_hora_habitual_pesa(perfil, reloj):
    _usa(perfil, reloj, "correo", dias=5)
    por_la_manana, de_noche = perfil.priority("correo", hour=10), perfil.priority("correo", hour=23)
    assert por_la_manana is not None and de_noche is not None
    assert por_la_manana > de_noche


# ---------------------------------------------------------------------------
# Tiempo en primer plano: solo con permiso
# ---------------------------------------------------------------------------


class _Escritorio:
    def __init__(self) -> None:
        self.delante: Optional[str] = "chrome.exe"

    def get_foreground_window(self) -> Any:
        ventana = SimpleNamespace(
            app_identity=self.delante, title="Diagnostico medico.pdf", extra={}) if self.delante else None
        return SimpleNamespace(ok=ventana is not None, value=ventana)


def _observador(perfil: ApplicationUsageProfile, escritorio: _Escritorio) -> Any:
    ahora = [0.0]
    conocidas = {"chrome.exe": "google_chrome", "notepad.exe": "notepad"}
    observador = ForegroundObserver(perfil, escritorio, conocidas.get, clock=lambda: ahora[0])

    def pasa(segundos: float = POLL_SECONDS) -> None:
        ahora[0] += segundos
        observador.tick()

    return observador, pasa


def _segundos(perfil: ApplicationUsageProfile, app: str) -> float:
    entrada = perfil._apps.get(app)
    return float(entrada["foreground_seconds"]) if entrada else 0.0


def test_sin_activarlo_no_se_mide_nada(perfil):
    _observador_, pasa = _observador(perfil, _Escritorio())
    for _ in range(5):
        pasa()
    perfil.record_foreground("chrome", 100)
    assert perfil._apps == {}


def test_activado_cuenta_solo_lo_conocido_y_solo_lo_que_sigue_delante(perfil):
    perfil.set_tracking(True)
    escritorio = _Escritorio()
    _observador_, pasa = _observador(perfil, escritorio)
    pasa()
    pasa()
    assert _segundos(perfil, "google_chrome") == pytest.approx(POLL_SECONDS)
    escritorio.delante = "notepad.exe"
    pasa()  # acaba de cambiar: el hueco no es de ninguna
    pasa()
    assert _segundos(perfil, "google_chrome") == pytest.approx(POLL_SECONDS)
    assert _segundos(perfil, "notepad") == pytest.approx(POLL_SECONDS)
    escritorio.delante = "programa-privado.exe"
    pasa()
    pasa()
    assert set(perfil._apps) == {"google_chrome", "notepad"}


def test_un_sondeo_que_falla_no_para_los_siguientes(perfil, monkeypatch):
    monkeypatch.setattr(application_usage, "POLL_SECONDS", 0.001)
    observador, _pasa = _observador(perfil, _Escritorio())
    vueltas: List[int] = []

    def tick() -> None:
        vueltas.append(1)
        if len(vueltas) == 3:
            observador.stop()
        raise RuntimeError("el catalogo ha cambiado a mitad")

    monkeypatch.setattr(observador, "tick", tick)
    observador._loop()
    assert len(vueltas) == 3


def test_el_equipo_suspendido_o_una_ventana_olvidada_no_suman_sin_fin(perfil):
    perfil.set_tracking(True)
    _observador_, pasa = _observador(perfil, _Escritorio())
    pasa()
    pasa(8 * 3600)
    assert _segundos(perfil, "google_chrome") == pytest.approx(0.0)
    for _ in range(20):
        perfil.record_foreground("google_chrome", 3600)
    assert _segundos(perfil, "google_chrome") == pytest.approx(MAX_SECONDS_PER_DAY)


# ---------------------------------------------------------------------------
# Fichero y privacidad
# ---------------------------------------------------------------------------


def test_se_recupera_al_reiniciar_con_su_permiso(perfil, reloj, tmp_path):
    perfil.set_tracking(True)
    _usa(perfil, reloj, "chrome", dias=4)
    assert perfil.flush() is True and perfil.flush() is False

    otro = ApplicationUsageProfile(tmp_path / "uso.json", clock=reloj)

    assert otro.tracking_enabled is True
    assert otro.weights() == pytest.approx(perfil.weights())


def test_en_el_fichero_solo_hay_sumas_por_aplicacion(perfil, tmp_path):
    perfil.set_tracking(True)
    _observador_, pasa = _observador(perfil, _Escritorio())
    pasa()
    pasa()
    perfil.record_launch("google_chrome")
    perfil.flush()
    texto = (tmp_path / "uso.json").read_text(encoding="utf-8")
    assert "Diagnostico" not in texto and ".exe" not in texto and "pid" not in texto
    assert set(json.loads(texto)["apps"]["google_chrome"]) == {
        "launch_count", "foreground_seconds", "first_used_at", "last_used_at", "hours", "weekdays", "days"}


def test_lo_que_lleva_meses_sin_usarse_se_olvida(perfil, reloj, tmp_path):
    _usa(perfil, reloj, "viejo", dias=3)
    reloj.pasa(days=120)
    perfil.record_launch("nuevo")
    perfil.flush()
    assert set(ApplicationUsageProfile(tmp_path / "uso.json", clock=reloj)._apps) == {"nuevo"}


@pytest.mark.parametrize("contenido", [
    "{", "[]", '{"schema_version": 99, "apps": {}, "tracking_enabled": true}',
    '{"schema_version": 1, "apps": {"x": {"days": null}}, "tracking_enabled": true}',
])
def test_un_fichero_estropeado_se_aparta_y_queda_desactivado(tmp_path, reloj, contenido):
    ruta = tmp_path / "uso.json"
    ruta.write_text(contenido, encoding="utf-8")
    perfil = ApplicationUsageProfile(ruta, clock=reloj)
    assert perfil.tracking_enabled is False and perfil.weights() == {}
    assert [p.read_text(encoding="utf-8") for p in tmp_path.glob("uso.json.corrupto-*")] == [contenido]


# ---------------------------------------------------------------------------
# Lo que puede hacer el usuario
# ---------------------------------------------------------------------------


@pytest.fixture
def catalogo(monkeypatch) -> List[Any]:
    apps = [
        # Como en el catalogo real: el proceso de macOS ("Google Chrome") solo se reconoce por el alias.
        SimpleNamespace(name="Chrome", type="browser", executable="chrome", url="https://chrome.google.com",
                        metadata={"entity_id": "google_chrome", "aliases": ["google chrome"]}),
        SimpleNamespace(name="YouTube", type="video", executable="chrome.exe", url="https://www.youtube.com",
                        metadata={"entity_id": "youtube"}),
        SimpleNamespace(name="Paint", type="utility", executable="mspaint.exe", url=None, metadata={}),
    ]
    gestor = SimpleNamespace(
        applications={app.name.lower(): app for app in apps},
        get_application=lambda nombre: next(
            (a for a in apps if str(nombre).lower() in (a.name.lower(), *a.metadata.get("aliases", ()))), None))
    monkeypatch.setattr(applications_core, "get_application_manager", lambda: gestor)
    monkeypatch.setattr(usage, "start_usage_observer", lambda: True)
    return apps


def test_activar_consultar_parar_y_borrar(catalogo, monkeypatch, reloj):
    perfil = get_usage_profile()
    monkeypatch.setattr(perfil, "_clock", reloj)
    assert "no se mide" in usage.consultar_perfil_de_uso()

    assert "activado" in usage.activar_perfil_de_uso()
    assert perfil.tracking_enabled is True
    _usa(perfil, reloj, "google_chrome", dias=4)
    dicho = usage.consultar_perfil_de_uso()
    assert "se est\u00e1 midiendo" in dicho and "Chrome" in dicho

    usage.desactivar_perfil_de_uso()
    assert perfil.tracking_enabled is False
    perfil.record_launch("Paint")  # parado es parado: tampoco cuenta lo que se le pide a JARVIS
    assert set(perfil._apps) == {"google_chrome"}
    assert "1 aplicaciones" in usage.borrar_perfil_de_uso()
    assert perfil.weights() == {}
    assert json.loads(perfil.path.read_text(encoding="utf-8"))["apps"] == {}


def test_parado_sigue_parado_al_reiniciar(perfil, reloj, tmp_path):
    perfil.record_launch("paint")
    perfil.set_tracking(False)

    otro = ApplicationUsageProfile(tmp_path / "uso.json", clock=reloj)
    otro.record_launch("paint")

    assert otro._apps["paint"]["launch_count"] == 1
    otro.set_tracking(True)
    otro.record_launch("paint")
    assert otro._apps["paint"]["launch_count"] == 2


def test_borrar_no_deja_nada_en_ningun_fichero(catalogo, tmp_path):
    """Tampoco en los costes aprendidos (cuantas veces se ha abierto cada una) ni en las copias apartadas."""
    perfil, aprendido = get_usage_profile(), get_learning_system()
    abrir = SimpleNamespace(name="open_application", cost=5.0, application=None)
    for _ in range(3):
        usage.record_action_outcome(abrir, {"app_name": "Paint"}, True, 1.0)
    usage.save_learned()
    apartada = perfil.path.with_name(perfil.path.name + ".corrupto-1")
    apartada.write_text('{"apps": {"Paint": {}}}', encoding="utf-8")
    assert "Paint" in perfil.path.read_text(encoding="utf-8")
    assert aprendido.storage_path is not None and "paint" in aprendido.storage_path.read_text(encoding="utf-8")

    usage.borrar_perfil_de_uso()

    assert "Paint" not in perfil.path.read_text(encoding="utf-8")
    assert "paint" not in aprendido.storage_path.read_text(encoding="utf-8")
    assert not apartada.exists()


def test_mientras_se_mide_se_guarda_cada_cierto_tiempo(perfil, monkeypatch):
    monkeypatch.setattr(application_usage, "POLL_SECONDS", 0.001)
    monkeypatch.setattr(application_usage, "POLLS_PER_SAVE", 2)
    observador, _pasa = _observador(perfil, _Escritorio())
    vueltas: List[int] = []
    monkeypatch.setattr(observador, "tick", lambda: vueltas.append(1))

    def guardar() -> bool:
        observador.stop()
        return True

    monkeypatch.setattr(perfil, "flush", guardar)
    observador._loop()
    assert len(vueltas) == 2


def test_borrar_el_perfil_pide_confirmacion():
    from src.hands.actions.action_registry import get_action_registry

    assert "destructive" in get_action_registry().get_action("borrar_perfil_de_uso").tags


@pytest.mark.parametrize("proceso, app", [
    ("chrome.exe", "google_chrome"), ("mspaint.exe", "Paint"), ("google chrome", "google_chrome"),
    ("otro.exe", None), ("", None),
])
def test_un_proceso_se_asocia_a_su_programa_y_nunca_a_una_pagina(catalogo, proceso, app):
    assert usage._identify_process(proceso) == app


def test_solo_cuenta_como_uso_lo_que_se_ha_abierto_de_verdad(catalogo):
    abrir = SimpleNamespace(name="open_application", cost=5.0, application=None)
    cerrar = SimpleNamespace(name="close_application", cost=2.0, application=None)
    usage.record_action_outcome(abrir, {"app_name": "Paint"}, True, 1.0)
    usage.record_action_outcome(abrir, {"app_name": "Paint"}, False, 1.0)
    usage.record_action_outcome(cerrar, {"app_name": "Paint"}, True, 1.0)
    usage.record_action_outcome(abrir, {"app_name": "Desconocida"}, True, 1.0)
    # "abre chrome" es un alias de su propia accion: tambien es abrirlo.
    usage.record_action_outcome(SimpleNamespace(name="abrir_chrome", cost=5.0, application=None), {}, True, 1.0)
    assert {app: datos["launch_count"] for app, datos in get_usage_profile()._apps.items()} == {
        "Paint": 1, "google_chrome": 1}


# ---------------------------------------------------------------------------
# Para que sirve
# ---------------------------------------------------------------------------


def test_el_oido_escucha_antes_lo_que_mas_se_usa(catalogo, monkeypatch, reloj):
    perfil = get_usage_profile()
    monkeypatch.setattr(perfil, "_clock", reloj)
    _usa(perfil, reloj, "Paint", dias=6)
    pesos = {e.canonical: e.weight for e in vocabulary.collect_vocabulary() if e.kind == vocabulary.KIND_APPLICATION}
    assert pesos["Paint"] == pytest.approx(1.0)
    assert pesos["Chrome"] == pytest.approx(0.0)
    aviso = vocabulary.build_initial_prompt(vocabulary.collect_vocabulary(), max_chars=5000)
    assert aviso.index("Paint") < aviso.index("Chrome")


def test_lo_mas_usado_es_una_pista_y_nunca_el_destino_de_la_frase(tmp_path, monkeypatch, reloj):
    perfil = ApplicationUsageProfile(tmp_path / "uso.json", clock=reloj)
    _usa(perfil, reloj, "spotify", dias=6)
    monkeypatch.setattr(application_usage, "_profile", perfil)
    memoria = EnhancedPredictionMemory(str(tmp_path / "prediccion.json"))
    memoria.data["entity_usage"] = {"spotify": {"name": "Spotify", "usage_count": 9}}

    pista = memoria._predict_entity_usage("abre discord")

    assert [app for app, _peso in pista["frequent_entities"]] == ["spotify"]
    assert pista["likely_entities"] == []
    objetivo = memoria.predict_goal_from_input("abre discord", {}).predicted_goal
    assert objetivo is not None and objetivo.target == "discord"
